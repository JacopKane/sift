"""The realistic machine every scenario runs against, plus the steps both features share."""

from __future__ import annotations

import fcntl
import inspect
import os
import platform
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from langchain_core.callbacks import BaseCallbackHandler
from pytest_bdd import given, parsers, then, when

from sift.api import create_app
from sift.basket import Basket, item_for
from sift.classify import classify
from sift.config import settings
from sift.models import Classification, ScanNode, Verdict
from sift.quarantine import Quarantine, Receipt, Reclaimed
from sift.survey import candidates_for_model, survey
from tests import machine as machine_module
from tests.by_hand import judge_by_hand
from tests.machine import Machine


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    if machine_module.running_as_root():
        pytest.skip("root bypasses directory permissions, so the locked directory wouldn't lock")
    root = tmp_path.resolve()
    built = machine_module.build(root)
    yield built
    machine_module.unlock(root)


def pytest_bdd_apply_tag(tag: str, function: Callable[..., None]) -> bool | None:
    """What the tags in the feature files mean to pytest.

    A browser scenario carries one tag, and this is where it also becomes slow, so
    nobody has to remember both. Any other tag is left to pytest-bdd.
    """
    if tag == "browser":
        pytest.mark.slow(pytest.mark.browser(function))
        return True
    if tag == "person":
        pytest.mark.skip(reason="a person has to do this one")(pytest.mark.person(function))
        return True
    return None


SIFTS_OWN = {"manifest.json", "record.json"}
"""What sift keeps in a bin of its own, next to the things it holds."""


# --------------------------------------------------------------- helpers ----


def all_nodes(tree: ScanNode) -> Iterator[ScanNode]:
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.children)


def node_at(tree: ScanNode, path: Path) -> ScanNode | None:
    return next((node for node in all_nodes(tree) if node.path == path), None)


def tree_of(reports: list[ScanNode]) -> ScanNode:
    """The root is always reported last, and carries the assembled tree."""
    return reports[-1]


def index_of(reports: list[ScanNode], path: Path) -> int:
    for position, node in enumerate(reports):
        if node.path == path:
            return position
    raise AssertionError(f"{path} was never reported")


# ----------------------------------------------------------------- steps ----


@given("a machine that looks like a developer's Mac")
def a_developers_mac(machine: Machine) -> None:
    """Built by the `machine` fixture; this step exists to name it in Gherkin."""


@when("I survey the machine", target_fixture="reports")
def survey_the_machine(machine: Machine) -> list[ScanNode]:
    # The catalog is anchored at the machine root, so its ~/... rules resolve
    # against the fixture rather than against the real home directory.
    return list(survey(machine.root, home=machine.root))


class CallCounter(BaseCallbackHandler):
    """Counts real model invocations. Observation, not substitution."""

    def __init__(self) -> None:
        self.calls = 0

    def on_chat_model_start(self, *args: Any, **kwargs: Any) -> None:
        self.calls += 1

    def on_llm_start(self, *args: Any, **kwargs: Any) -> None:
        self.calls += 1


@pytest.fixture
def counter() -> CallCounter:
    return CallCounter()


@when("I ask the model about the candidates", target_fixture="classified")
def ask_the_model(reports: list[ScanNode], counter: CallCounter) -> list[Classification]:
    if not settings().api_key:
        pytest.skip(f"no API key configured for provider {settings().provider}")
    candidates = candidates_for_model(tree_of(reports))
    assert candidates, "the fixture should leave something for the model to judge"
    return classify(candidates, config={"callbacks": [counter]})


@then("the survey total matches every file that was written")
def total_matches(reports: list[ScanNode], machine: Machine) -> None:
    assert tree_of(reports).size_bytes == machine.readable_bytes


@then(parsers.parse('the survey includes "{relpath}"'))
def survey_includes(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    assert node_at(tree_of(reports), machine.path(relpath)) is not None


@then(parsers.parse('"{relpath}" is absent from the survey'))
def absent_from_survey(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    assert node_at(tree_of(reports), machine.path(relpath)) is None


@given("the machine has been surveyed", target_fixture="surveyed")
def the_machine_has_been_surveyed(machine: Machine) -> ScanNode:
    return list(survey(machine.root, home=machine.root))[-1]


@pytest.fixture
def beside(machine: Machine, tmp_path_factory: pytest.TempPathFactory) -> Path:
    # Beside the machine, not inside it, so a later survey of the same tree
    # never sees quarantined bytes. pytest makes the folder fresh, because the
    # name of a passed scenario's tmp_path can come back for the next scenario,
    # which would then find the old moves here.
    return tmp_path_factory.mktemp(f"quarantine-{machine.root.name}")


@pytest.fixture
def held(machine: Machine, beside: Path) -> Quarantine:
    trash = machine.path(".Trash")
    if trash.exists():
        # A scenario that gave this machine a Trash means that one. The record
        # stays outside it, as it does on a real Mac, and in the machine's own
        # .sift folder when the scenario made one.
        ours = machine.path(".sift")
        return Quarantine(trash, record=(ours if ours.exists() else beside) / "record.json")
    return Quarantine(beside)


@pytest.fixture
def contents_before(machine: Machine) -> dict[Path, bytes]:
    """Every file as it was when a step first asked, so ask before anything moves.

    Links are left out rather than followed: one that points somewhere unreadable
    would fail here, in the measuring, instead of in the code under test.
    """
    return {
        path: path.read_bytes()
        for path in machine.root.rglob("*")
        if not path.is_symlink() and path.is_file()
    }


@pytest.fixture
def sizes_before(contents_before: dict[Path, bytes]) -> dict[str, int]:
    return {str(path): len(contents) for path, contents in contents_before.items()}


@pytest.fixture
def lines_before(held: Quarantine) -> list[Reclaimed]:
    """The record as it was when a step first asked, so ask before anything moves."""
    return held.held()


@pytest.fixture
def basket() -> Basket:
    return Basket()


# ----------------------------------------------------- the page in use ----


@pytest.fixture
def client(machine: Machine, beside: Path) -> Iterator[TestClient]:
    # Entered as a context manager so every request in a scenario shares one
    # event loop, exactly as they would in the running app. A TestClient used
    # without this gives each request a loop of its own, which would hide the
    # very thing the responsiveness scenario is looking for.
    with TestClient(
        create_app(
            home=machine.root,
            quarantine=beside,
        ),
        base_url="http://127.0.0.1",
    ) as client:
        yield client


def layout(folder: Path) -> dict[str, tuple[int, int, bytes | str]]:
    """What is in *folder*, down to which file it is and not only what it says.

    The inode is what tells a thing that stayed, or moved and came back, from a
    copy that was put in its place.
    """
    found: dict[str, tuple[int, int, bytes | str]] = {}
    for path in [folder, *folder.rglob("*")]:
        seen = path.lstat()
        kind = stat.S_IFMT(seen.st_mode)
        holds: bytes | str = ""
        if stat.S_ISLNK(seen.st_mode):
            holds = os.readlink(path)
        elif stat.S_ISREG(seen.st_mode):
            holds = path.read_bytes()
        found[str(path.relative_to(folder))] = (kind, seen.st_ino, holds)
    return found


def press_empty(client: httpx2.Client, root: Path, basket: dict[str, Any]) -> Any:
    """Press Empty on a page that shows *basket*. Like the real page, it says what it shows."""
    said = ("path", "whole", "size_bytes", "excluding")
    shown = [{key: item[key] for key in said} for item in basket["items"]]
    return client.post("/api/basket/empty", params={"root": str(root)}, json={"shown": shown})


def shown_by(row: dict[str, Any]) -> dict[str, Any]:
    """What a press on *row* sends along, as the real page does, so sift can tell it from
    a newer row."""
    return {
        "size_bytes": row["size_bytes"],
        "excluding": row["excluding"],
        "folders": len(row["paths"]),
    }


class OpenPage:
    """The page with one survey on it, and the presses a person can make there."""

    def __init__(self, client: httpx2.Client, held: Quarantine, root: Path) -> None:
        self.client, self.held, self.root = client, held, root
        self.payload: dict[str, Any] = {}
        self.basket: dict[str, Any] = {"items": []}
        self.before: dict[str, tuple[int, int, bytes | str]] = {}

    def survey(self, judged: Sequence[str]) -> None:
        """Survey for real, then judge the candidates with these labels by hand."""
        response = self.client.get("/api/survey", params={"root": str(self.root)})
        assert "event: done" in response.text, response.text
        told = self.judge(judged)
        self.show(told["plan"], {})
        self.first_totals = {
            "total": told["plan"]["surveyed_bytes"],
            "reclaimable": told["plan"]["reclaimable_bytes"],
            "map": told["map"],
        }

    def judge(self, judged: Sequence[str]) -> dict[str, Any]:
        surveys = self.client.app.state.surveys  # type: ignore[attr-defined]
        return judge_by_hand(surveys, str(self.root), judged)

    def show(self, plan: dict[str, Any], chart: dict[str, Any]) -> None:
        self.plan, self.chart = plan, chart

    def rows(self) -> list[dict[str, Any]]:
        return [*self.plan["proposals"], *self.plan["irreplaceable"]]

    def row(self, label: str) -> dict[str, Any]:
        found = [row for row in self.rows() if row["label"] == label]
        assert len(found) == 1, f"{label} is in the list {len(found)} times"
        return found[0]

    def press_plus(self, row: dict[str, Any]) -> Any:
        return self.take(row["paths"][0], taking="row", **shown_by(row))

    def take(self, path: str | Path, taking: str | None, **shown: Any) -> Any:
        self.before = self.before or layout(self.root)
        says = {
            "root": str(self.root),
            "path": str(path),
            "taking": taking,
            **shown,
        }
        answer = self.client.post(
            "/api/basket", json={key: said for key, said in says.items() if said is not None}
        )
        if answer.status_code == 200:
            self.basket = answer.json()
        return answer

    def load_basket(self) -> Any:
        answer = self.client.get("/api/basket")
        assert answer.status_code == 200, answer.text
        self.basket = answer.json()
        return answer

    def put_row_in_basket(self, label: str) -> dict[str, Any]:
        response = self.press_plus(self.row(label))
        assert response.status_code == 200, response.text
        return dict(response.json())

    def press_empty(self) -> Any:
        return press_empty(self.client, self.root, self.basket)

    def empty(self) -> Receipt:
        response = self.press_empty()
        assert response.status_code == 200, response.text
        self.payload = response.json()
        self.basket = self.payload["basket"]
        self.show(self.payload["plan"], self.payload["chart"])
        return Receipt(
            moved=[e for e in self.held.held() if str(e.original) in self.payload["moved"]],
            freed_bytes=self.payload["freed_bytes"],
            refused=self.payload["refused"],
        )

    def undo(self) -> Receipt:
        response = self.client.post("/api/undo")
        assert response.status_code == 200, response.text
        told = response.json()
        return Receipt(refused=told["refused"], gone=told["gone"])


@pytest.fixture
def open_page() -> OpenPage | None:
    """None until a step opens the page. Without one, the basket is used directly."""
    return None


def small_enough_to_be_loose(downloads: Path) -> None:
    # The survey makes a row of its own for each big file, and these scenarios are
    # about the row for what is left.
    for name in ("screen-recording-2024-11-14.mp4", "dataset-export.zip"):
        (downloads / name).write_bytes(name.encode() * 800)


@given(
    'I survey Downloads itself, and "loose files in Downloads" is judged to rebuild itself',
    target_fixture="open_page",
)
def survey_downloads_itself(client: TestClient, held: Quarantine, machine: Machine) -> OpenPage:
    page = OpenPage(client, held, machine.path("Downloads"))
    # A real survey judges the loose files of a project in there too. Its folder is
    # then also one that stays, and what else is in it must keep its own line.
    projects = [folder.name for folder in page.root.iterdir() if folder.is_dir()]
    page.survey(judged=[f"loose files in {name}" for name in ("Downloads", *projects)])
    return page


@pytest.fixture
def row_to_take() -> str:
    """The row a scenario means by "that row", unless one of its steps names another."""
    return "loose files in Downloads"


@when("I put that row in the basket and empty it", target_fixture="receipt")
def put_that_row_in_and_empty(open_page: OpenPage, row_to_take: str) -> Receipt:
    open_page.put_row_in_basket(row_to_take)
    return open_page.empty()


def run(*command: str | Path) -> None:
    subprocess.run(command, check=True, capture_output=True)


@contextmanager
def busy_with(held: Quarantine) -> Iterator[int]:
    """Hold the lock on the record as a second sift does."""
    lock = os.open(held.record_path.parent, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield lock
    finally:
        os.close(lock)


def until_they_wait(function: Callable[..., Any], *work: Future[Any], at: str) -> None:
    """Return once one thread for each *work* waits in this *function* of sift, on the line
    that holds *at*.

    On a busy machine a fixed sleep can end before they get there. Only a thread that has
    nothing of ours above that line counts, because one that is anywhere else in the
    function, or deeper in what it calls, is not waiting there. Two looks in a row have to
    find them, because a thread passes that line on its way out too.
    """
    code = inspect.unwrap(function).__code__
    source, first = inspect.getsourcelines(code)
    (line,) = [first + number for number, text in enumerate(source) if at in text]
    looks_in_a_row = 0
    for _ in range(30_000):
        in_there = [
            innermost.f_code is code and innermost.f_lineno == line
            for innermost in sys._current_frames().values()
        ]
        looks_in_a_row = looks_in_a_row + 1 if in_there.count(True) == len(work) else 0
        if looks_in_a_row == 2:
            return
        assert not any(each.done() for each in work), "it did not wait"
        time.sleep(0.001)
    raise AssertionError(f"nothing came to wait in {code.co_name}")


class StopAt:
    """A breakpoint at the first call into *function* of sift, in the thread of `run`.

    Nothing of sift is replaced. The thread stops before the first line of that function
    until `go_on`, so a test can act at exactly that point, however slow the disk is.
    """

    def __init__(self, function: Callable[..., Any]) -> None:
        self._code = inspect.unwrap(function).__code__
        self._arrived = threading.Event()
        self._go_on = threading.Event()

    def run[Result](self, work: Callable[..., Result], *arguments: Any) -> Result:
        def at_each_call(frame: FrameType, event: str, _: Any) -> None:
            if event == "call" and frame.f_code is self._code:
                sys.settrace(None)  # Only the first call stops.
                self._arrived.set()
                if not self._go_on.wait(timeout=60):
                    raise AssertionError(f"nobody let it go on from {self._code.co_name}")

        sys.settrace(at_each_call)
        try:
            return work(*arguments)
        finally:
            sys.settrace(None)

    def until_it_arrives(self, work: Future[Any]) -> None:
        for _ in range(60_000):
            if self._arrived.wait(timeout=0.001):
                return
            assert not work.done(), f"it never came to {self._code.co_name}"
        raise AssertionError(f"nothing came to {self._code.co_name}")

    def go_on(self) -> None:
        self._go_on.set()


class EachTimeBefore:
    """A breakpoint before each line of *function* of sift that holds *at*, in the thread
    of `run`.

    Nothing of sift is replaced. Each time that thread gets there, it waits while
    *meanwhile* runs in a thread of its own with what the function holds at that moment,
    as another program would that acts in that very instant. A race that a timer hits
    only now and then is hit every time this way.
    """

    def __init__(
        self, function: Callable[..., Any], at: str, meanwhile: Callable[[dict[str, Any]], None]
    ) -> None:
        self._code = inspect.unwrap(function).__code__
        source, first = inspect.getsourcelines(self._code)
        self._lines = {first + number for number, text in enumerate(source) if at in text}
        assert self._lines, f"no line of {self._code.co_name} holds {at}"
        self._meanwhile = meanwhile
        self._failures: list[BaseException] = []
        self.arrivals = 0

    def run[Result](self, work: Callable[..., Result], *arguments: Any) -> Result:
        def before_each_line(frame: FrameType, event: str, _: Any) -> Any:
            if event == "line" and frame.f_lineno in self._lines:
                self.arrivals += 1
                # A daemon, so a thread that never ends cannot keep pytest from exiting.
                other = threading.Thread(
                    target=self._act, args=(dict(frame.f_locals),), daemon=True
                )
                other.start()
                other.join(timeout=60)
                assert not other.is_alive(), f"{self._code.co_name} waited for a minute"
            return before_each_line

        def at_each_call(frame: FrameType, event: str, _: Any) -> Any:
            return before_each_line if frame.f_code is self._code else None

        earlier = sys.gettrace()
        sys.settrace(at_each_call)
        try:
            result = work(*arguments)
        finally:
            sys.settrace(earlier)
        if self._failures:
            raise self._failures[0]
        return result

    def _act(self, held_there: dict[str, Any]) -> None:
        try:
            self._meanwhile(held_there)
        except BaseException as failure:
            self._failures.append(failure)


def only_on_a_mac(why: str) -> None:
    if platform.system() != "Darwin":
        pytest.skip(why)


# ------------------------------------------- reclaiming and the basket ----


def _verdict_for(tree: ScanNode, path: Path) -> Verdict | None:
    stack = [tree]
    while stack:
        node = stack.pop()
        if node.path == path:
            return node.verdict
        stack.extend(node.children)
    return None


@when(parsers.parse('I reclaim "{relpath}"'), target_fixture="receipt")
def i_reclaim(
    held: Quarantine,
    machine: Machine,
    surveyed: ScanNode,
    sizes_before: dict[str, int],
    relpath: str,
) -> Receipt:
    target = machine.path(relpath)
    return held.reclaim(target, verdict=_verdict_for(surveyed, target))


@when(parsers.parse('I put "{relpath}" in the basket'))
def i_put_in_the_basket(basket: Basket, machine: Machine, surveyed: ScanNode, relpath: str) -> None:
    basket.add(item_for(surveyed, machine.path(relpath)))


@when("I empty the basket", target_fixture="receipt")
def i_empty_the_basket(
    basket: Basket,
    held: Quarantine,
    sizes_before: dict[str, int],
    lines_before: list[Reclaimed],
    open_page: OpenPage | None,
) -> Receipt:
    if open_page is not None:
        return open_page.empty()
    # sizes_before and lines_before are asked for here so that they are measured now.
    # Left to the step that checks it, the first was measured after undo and agreed
    # with anything.
    return basket.empty_into(held, [item.shown for item in basket.items])


@when("I undo", target_fixture="undone")
def i_undo(held: Quarantine, open_page: OpenPage | None) -> Receipt:
    return open_page.undo() if open_page is not None else held.undo()


@then(parsers.parse('the manifest records "{relpath}" as irreplaceable'))
def manifest_records_verdict(held: Quarantine, machine: Machine, relpath: str) -> None:
    target = machine.path(relpath)
    entries = [entry for entry in held.held() if entry.original == target]
    assert entries, f"{relpath} is not in the manifest"
    assert all(entry.verdict is Verdict.IRREPLACEABLE for entry in entries), (
        "the manifest is the record of what happened; it has to say what each "
        "thing was judged to be at the moment it moved"
    )


@then(parsers.parse('"{relpath}" is gone from where it was'))
def gone_from_where_it_was(machine: Machine, relpath: str) -> None:
    assert not machine.path(relpath).exists()


@then(parsers.parse('"{relpath}" is back where it was'))
def back_where_it_was(machine: Machine, relpath: str) -> None:
    assert machine.path(relpath).exists()


@then("it is sitting in quarantine")
def sitting_in_quarantine(held: Quarantine, receipt: Receipt) -> None:
    assert receipt.moved
    for entry in receipt.moved:
        assert entry.held_at.exists()


@then("nothing was deleted")
def nothing_was_deleted(held: Quarantine, sizes_before: dict[str, int]) -> None:
    # Every byte that was on the machine is still somewhere: either where it was,
    # or in quarantine. A move preserves them; a delete would not.
    surviving = sum(path.stat().st_size for path in held.root.rglob("*") if path.is_file())
    for original, size in sizes_before.items():
        if Path(original).exists():
            surviving += size
    assert surviving >= sum(sizes_before.values())


@then("it still holds everything it held before")
def still_holds_everything(machine: Machine, sizes_before: dict[str, int]) -> None:
    for original, size in sizes_before.items():
        path = Path(original)
        assert path.exists(), f"{original} did not come back"
        assert path.stat().st_size == size, f"{original} came back a different size"


@then("quarantine is empty")
def quarantine_is_empty(held: Quarantine) -> None:
    assert held.held() == []
    leftovers = [slot for slot in held.root.iterdir() if slot.name not in SIFTS_OWN]
    assert not leftovers, f"quarantine still holds {leftovers}"


@then(parsers.parse("quarantine holds {count:d} items"))
def quarantine_holds(held: Quarantine, count: int) -> None:
    assert len(held.held()) == count


@then(parsers.parse('it reports freeing the size of "{relpath}"'))
def reports_freeing(receipt: Receipt, sizes_before: dict[str, int], relpath: str) -> None:
    expected = sum(size for original, size in sizes_before.items() if relpath in original)
    assert receipt.freed_bytes == expected, (
        f"reported freeing {receipt.freed_bytes} but the directory held {expected}"
    )


@given(parsers.parse('a file "{relpath}" holding "{contents}"'))
def a_file_holding(machine: Machine, relpath: str, contents: str) -> None:
    target = machine.path(relpath)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Padded past the minimum, so the scenario is about contents rather than about
    # the size floor. Written with distinct mtimes so "keep the oldest" is testable.
    target.write_bytes(contents.encode().ljust(8192, b"\0"))
    os.utime(target, (time.time() - len(relpath) * 100,) * 2)
