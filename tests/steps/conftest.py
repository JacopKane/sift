"""The realistic machine every scenario runs against, plus the steps both features share."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from pytest_bdd import given, parsers, then, when

from sift.basket import Basket, item_for
from sift.classify import classify
from sift.config import settings
from sift.models import Classification, ScanNode, Verdict
from sift.quarantine import Quarantine, Receipt
from sift.survey import candidates_for_model, survey
from tests import machine as machine_module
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
        return Quarantine(trash, record=(ours if ours.exists() else beside) / "manifest.json")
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
def basket() -> Basket:
    return Basket()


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


@when(parsers.parse('I reclaim "{relpath}" but not "{kept}"'), target_fixture="receipt")
def i_reclaim_excluding(
    held: Quarantine, machine: Machine, sizes_before: dict[str, int], relpath: str, kept: str
) -> Receipt:
    return held.reclaim(machine.path(relpath), excluding=[machine.path(kept)])


@when(parsers.parse('I put "{relpath}" in the basket'))
def i_put_in_the_basket(basket: Basket, machine: Machine, surveyed: ScanNode, relpath: str) -> None:
    basket.add(item_for(surveyed, machine.path(relpath)))


@when("I empty the basket", target_fixture="receipt")
def i_empty_the_basket(basket: Basket, held: Quarantine, sizes_before: dict[str, int]) -> Receipt:
    # sizes_before is asked for here so that it is measured now. Left to the step
    # that checks it, it was first measured after undo and agreed with anything.
    return basket.empty_into(held)


@when("I undo", target_fixture="undone")
def i_undo(held: Quarantine) -> Receipt:
    return held.undo()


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
    leftovers = [slot for slot in held.root.iterdir() if slot.name != "manifest.json"]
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
