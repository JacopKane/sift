"""Steps for tests/features/reclaim.feature.

Real moves on a real temp filesystem. Nothing here is simulated: if a scenario
passes, the bytes actually moved and actually came back.
"""

from __future__ import annotations

import fcntl
import os
import platform
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Thread
from typing import IO, Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from sift.models import ScanNode, Verdict
from sift.quarantine import Quarantine, Receipt, Reclaimed, native_bin
from sift.survey import survey
from tests.machine import KB, LOCKED, Machine
from tests.older_sift.quarantine import Quarantine as OlderQuarantine
from tests.steps.conftest import (
    SIFTS_OWN,
    OpenPage,
    layout,
    only_on_a_mac,
    run,
    small_enough_to_be_loose,
)

scenarios("reclaim.feature")


# ------------------------------------------- what keeps a thing from moving ----


@given("macOS lets nobody move or delete the Downloads folder itself")
def downloads_is_protected(machine: Machine) -> Iterator[None]:
    # The rule macOS itself puts on Downloads, Documents and the rest of the home
    # folders. It covers the folder and not what is inside, which is how a copy
    # followed by a delete could empty it.
    only_on_a_mac("only macOS has the 'everyone deny delete' rule")
    downloads = machine.path("Downloads")
    run("chmod", "+a", "everyone deny delete", downloads)
    yield
    run("chmod", "-N", downloads)


@given("nobody may change the folder Sites/client-app")
def client_app_is_read_only(machine: Machine) -> None:
    machine.path("Sites/client-app").chmod(0o555)


@given(
    "the stick is another disk, and one photo on it is locked",
    target_fixture="surveyed",
)
def stick_is_another_disk(
    machine: Machine, held: Quarantine, empty_disk: Path
) -> Iterator[ScanNode]:
    stick = machine.path("USB stick")
    locked = stick / "old photos" / "beach.jpg"
    with _mounted(empty_disk, stick):
        try:
            locked.parent.mkdir()
            for name in ("attic.jpg", "beach.jpg", "city.jpg"):
                (locked.parent / name).write_bytes(name.encode() * 1000)
            run("chflags", "uchg", locked)
            # Surveyed again, because the stick was not plugged in the first time.
            yield _survey(machine)
        finally:
            # A copy that should not exist would be locked too, and pytest could then
            # never clear its old temp folders.
            run("chflags", "-R", "nouchg", held.root)


@given("the Trash itself is in the survey", target_fixture="surveyed")
def trash_is_in_the_survey(machine: Machine) -> ScanNode:
    thrown_away = machine.path(".Trash/old-notes.txt")
    thrown_away.parent.mkdir()
    thrown_away.write_bytes(b"thrown away last week")
    return _survey(machine)


@given("sift cannot write its record", target_fixture="held")
def record_cannot_be_written(machine: Machine, tmp_path_factory: pytest.TempPathFactory) -> Any:
    kept_in = tmp_path_factory.mktemp("read-only")
    held = _with_an_older_line(machine, kept_in / "record.json")
    kept_in.chmod(0o555)
    yield held
    kept_in.chmod(0o755)


@given("the disk that holds the record is full", target_fixture="held")
def record_disk_is_full(
    machine: Machine, tmp_path_factory: pytest.TempPathFactory, empty_disk: Path
) -> Iterator[Quarantine]:
    disk = tmp_path_factory.mktemp("full") / "disk"
    with _mounted(empty_disk, disk):
        held = _with_an_older_line(machine, disk / "sift" / "record.json")
        with open(disk / "everything else", "wb", buffering=0) as filler:
            for size in (64 * KB, KB, 1):
                with suppress(OSError):
                    while filler.write(b"x" * size):
                        pass
        yield held


def _with_an_older_line(machine: Machine, record: Path) -> Quarantine:
    """A sift that moved something before, so there is a line to lose."""
    machine.path(".Trash").mkdir()
    held = Quarantine(machine.path(".Trash"), record=record)
    assert held.reclaim(machine.path("Sites/old-project/target")).moved
    return held


@pytest.fixture(scope="session")
def empty_disk(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The image of a small empty disk. Made once, because making one takes a second."""
    if shutil.which("hdiutil") is None:
        pytest.skip("hdiutil is missing, so there is no second disk to mount")
    image = tmp_path_factory.mktemp("empty-disk") / "disk.dmg"
    run("hdiutil", "create", "-size", "5m", "-fs", "HFS+", "-volname", "disk", image)
    return image


@contextmanager
def _mounted(empty_disk: Path, place: Path) -> Iterator[None]:
    """A small second disk at *place*, with nothing on it yet."""
    image = place.parent / f"{place.name}.dmg"
    shutil.copyfile(empty_disk, image)
    run("hdiutil", "attach", image, "-nobrowse", "-mountpoint", place)
    try:
        yield
    finally:
        run("hdiutil", "detach", "-force", place)


@given("nobody may look into the Trash")
def nobody_may_look_into_the_trash(machine: Machine) -> None:
    machine.path(".Trash").mkdir(mode=0o000)


@given("it holds sift's own record", target_fixture="surveyed")
@given("it is sift's own record", target_fixture="surveyed")
def it_holds_the_record(machine: Machine) -> ScanNode:
    # One line of an older sift and one of this one, so there is a line to lose in both.
    trash, ours = machine.path(".Trash"), machine.path(".sift")
    older = OlderQuarantine(trash, record=ours / "manifest.json")
    assert older.reclaim(machine.path("Sites/old-project/target")).moved
    earlier = Quarantine(trash, record=ours / "record.json")
    assert earlier.reclaim(machine.path("Sites/client-app/node_modules")).moved
    return _survey(machine)


def _survey(machine: Machine) -> ScanNode:
    return list(survey(machine.root, home=machine.root))[-1]


# ------------------------------------------------ taking a part of a folder ----


def _lines(held: Quarantine) -> dict[Path, Path]:
    """Where each thing in the record was, and where it is now."""
    entries = held.held()
    lines = {entry.original: entry.held_at for entry in entries}
    assert len(lines) == len(entries), "the record names one place twice"
    return lines


def _moved_by_rename(page: OpenPage, lines: dict[Path, Path]) -> None:
    """Each thing is in the Trash, is the very same one, and is gone from its place."""
    for original, held_at in lines.items():
        assert held_at.lstat().st_ino == page.before[str(original.relative_to(page.root))][1]
        assert not os.path.lexists(original)


@given(
    'Downloads holds "dataset-export.zip", "invoice-2023.pdf" and a project "old-site" '
    'with its own "node_modules"'
)
def downloads_with_an_old_site(machine: Machine) -> None:
    downloads = machine.path("Downloads")
    small_enough_to_be_loose(downloads)
    (downloads / "invoice-2023.pdf").write_bytes(b"invoice " * 500)
    for name, size in {
        "old-site/package.json": KB,
        "old-site/src/index.js": 8 * KB,
        "old-site/node_modules/react/index.js": 300 * KB,
    }.items():
        (downloads / name).parent.mkdir(parents=True, exist_ok=True)
        (downloads / name).write_bytes(b"x" * size)


@given('after that a link and a folder "new-idea" appear in Downloads', target_fixture="loose")
def link_and_folder_appear(open_page: OpenPage) -> dict[str, int]:
    downloads = open_page.root
    # What the survey could see, written down from the disk and not from sift.
    loose = {path.name: path.stat().st_size for path in downloads.iterdir() if path.is_file()}
    (downloads / "shortcut").symlink_to(downloads / "old-site")
    (downloads / "new-idea").mkdir()
    (downloads / "new-idea" / "plan.txt").write_bytes(b"made after the survey")
    return loose


@when(
    'I put the rows "loose files in Downloads" and "node_modules" in the basket',
    target_fixture="in_basket",
)
def put_both_rows_in(open_page: OpenPage) -> dict[str, Any]:
    open_page.put_row_in_basket("loose files in Downloads")
    return open_page.put_row_in_basket("node_modules")


@then("the basket shows the size of those files and of node_modules, not of all of Downloads")
def basket_shows_those_sizes(in_basket: dict[str, Any], loose: dict[str, int]) -> None:
    assert sorted(item["size_bytes"] for item in in_basket["items"]) == sorted(
        [sum(loose.values()), 300 * KB]
    )
    assert in_basket["total_bytes"] == sum(loose.values()) + 300 * KB


@then(
    'every loose file is in the Trash, and so is "node_modules", '
    "each with its own line in the record"
)
def loose_files_and_node_modules_held(
    open_page: OpenPage, held: Quarantine, loose: dict[str, int]
) -> None:
    lines = _lines(held)
    assert set(lines) == {
        open_page.root / "old-site" / "node_modules",
        *(open_page.root / name for name in loose),
    }
    _moved_by_rename(open_page, lines)


@then('the rest of "old-site", the link and "new-idea" never moved')
def the_rest_never_moved(open_page: OpenPage) -> None:
    now = layout(open_page.root)
    for name in ("old-site/src/index.js", "old-site/package.json", "shortcut", "new-idea/plan.txt"):
        assert now[name] == open_page.before[name]
    assert {name for name in now if "/" not in name} == {".", "old-site", "shortcut", "new-idea"}


@then("both rows are gone, and the list, the map and the totals shrank by what moved")
def rows_gone_and_everything_shrank(
    open_page: OpenPage, loose: dict[str, int], surveyed_before: dict[str, int]
) -> None:
    moved = sum(loose.values()) + 300 * KB
    assert open_page.payload["freed_bytes"] == moved
    labels = [row["label"] for row in open_page.rows()]
    assert "loose files in Downloads" not in labels and "node_modules" not in labels, labels
    assert all("covered_files" not in row for row in open_page.rows()), "not for the page"
    plan, chart = open_page.plan, open_page.chart
    assert surveyed_before["total"] - plan["surveyed_bytes"] == moved
    assert surveyed_before["reclaimable"] - plan["reclaimable_bytes"] == moved
    assert surveyed_before["map"] - chart["size_bytes"] == moved
    assert chart["verdict"] is None, "the map still shows the verdict of a row that is gone"
    assert {child["name"] for child in chart["children"]} == {"old-site"}


@pytest.fixture
def surveyed_before(open_page: OpenPage) -> dict[str, int]:
    return open_page.first_totals


@then("everything is back where it was, with no new folder beside it")
def everything_is_back(open_page: OpenPage, held: Quarantine) -> None:
    assert layout(open_page.root) == open_page.before
    assert held.held() == []
    assert {slot.name for slot in held.root.iterdir()} <= SIFTS_OWN


@given('a project "app" with a big "logs" folder and "config/local/keep.txt"')
def a_project_app(machine: Machine) -> None:
    for name, size in {
        "README.md": KB,
        "src/main.py": 4 * KB,
        "logs/january.log": 700 * KB,
        "logs/older/december.log": 800 * KB,
        "config/app.ini": KB,
        "config/local/draft.txt": KB,
        # Big enough for the survey to make it a row of its own, which is what
        # makes the rest of the folder a row that leaves it alone.
        "config/local/keep.txt": 1200 * KB,
    }.items():
        target = machine.path("Sites/app") / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((name.encode() * size)[:size])


@given(
    'in "app" a link to "keep.txt", and a link into a folder that nobody may read',
    target_fixture="links",
)
def two_links_in_app(machine: Machine) -> dict[Path, str]:
    app = machine.path("Sites/app")
    # One beside the kept file, inside a folder that has to stay, and one at the top.
    links = {
        app / "config" / "current": "local/keep.txt",
        app / "private": str(machine.path(LOCKED) / "secret.bin"),
    }
    for link, target in links.items():
        link.symlink_to(target)
    return links


@given(
    'the row "the rest of app", which leaves "config/local/keep.txt" alone',
    target_fixture="open_page",
)
def the_rest_of_app(client: TestClient, held: Quarantine, machine: Machine) -> OpenPage:
    page = OpenPage(client, held, machine.path("Sites"))
    page.survey(judged=["the rest of app"])
    assert page.row("the rest of app")["excluding"] == [
        str(machine.path("Sites/app/config/local/keep.txt"))
    ]
    return page


@pytest.fixture
def row_to_take() -> str:
    return "the rest of app"


@given('after that survey a folder "new-idea" appears in "app"')
def new_idea_in_app(machine: Machine) -> None:
    (machine.path("Sites/app/new-idea")).mkdir()
    (machine.path("Sites/app/new-idea/plan.txt")).write_bytes(b"made after the survey")


@then('"keep.txt", the two folders above it and "new-idea" never moved')
def kept_and_new_never_moved(open_page: OpenPage, receipt: Receipt) -> None:
    assert receipt.refused == []
    now = layout(open_page.root)
    stayed = {
        f"app/{name}"
        for name in (
            "config",
            "config/local",
            "config/local/keep.txt",
            "new-idea",
            "new-idea/plan.txt",
        )
    }
    assert {name for name in now if name.startswith("app/")} == stayed
    for name in ("app", *stayed):
        assert now[name] == open_page.before[name]


@then("both links are in the Trash as links")
def both_links_in_the_trash(open_page: OpenPage, held: Quarantine, links: dict[Path, str]) -> None:
    lines = _lines(held)
    for link, target in links.items():
        assert lines[link].is_symlink()
        assert os.readlink(lines[link]) == target


@then("everything else the survey saw is in the Trash, each thing with its own line in the record")
def everything_else_in_the_trash(
    open_page: OpenPage, held: Quarantine, links: dict[Path, str]
) -> None:
    lines = _lines(held)
    app = open_page.root / "app"
    things = {
        app / name
        for name in ("README.md", "src", "logs", "config/app.ini", "config/local/draft.txt")
    }
    assert set(lines) == things | set(links)
    _moved_by_rename(open_page, lines)
    # One folder in the Trash, with the places inside it kept.
    (slot,) = {held.root / held_at.relative_to(held.root).parts[0] for held_at in lines.values()}
    assert lines == {thing: slot / thing.relative_to(app) for thing in lines}
    assert "the rest of app" not in [row["label"] for row in open_page.rows()]
    assert str(app) not in [path for row in open_page.rows() for path in row["paths"]]


@when(
    'a link to nowhere appears where "logs" was, and I undo',
    target_fixture="undone",
)
def link_to_nowhere_and_undo(open_page: OpenPage) -> Receipt:
    (open_page.root / "app" / "logs").symlink_to("/nowhere/at/all")
    return open_page.undo()


@then('that link is untouched, "logs" is still in the Trash with its line, and the answer says why')
def link_untouched_logs_still_held(open_page: OpenPage, held: Quarantine, undone: Receipt) -> None:
    logs = open_page.root / "app" / "logs"
    assert os.readlink(logs) == "/nowhere/at/all"
    lines = _lines(held)
    assert set(lines) == {logs}
    assert stat.S_ISDIR(lines[logs].lstat().st_mode)
    assert {name: seen for name, seen in layout(lines[logs]).items() if name != "."} == {
        name.removeprefix("app/logs/"): seen
        for name, seen in open_page.before.items()
        if name.startswith("app/logs/")
    }
    assert len(undone.refused) == 1, undone.refused
    assert str(logs) in undone.refused[0] and "something is in its place" in undone.refused[0]


@then("everything else is back, and both links point where they did")
def everything_else_is_back(open_page: OpenPage, links: dict[Path, str]) -> None:
    now = layout(open_page.root)
    assert set(now) == {n for n in open_page.before if not n.startswith("app/logs/")}
    assert {n: seen for n, seen in now.items() if n != "app/logs"} == {
        n: seen for n, seen in open_page.before.items() if not n.startswith("app/logs")
    }
    assert {link: os.readlink(link) for link in links} == links


@given(
    'a project "app" with a "config" folder, and the row "the rest of app"',
    target_fixture="open_page",
)
def app_and_the_row(client: TestClient, held: Quarantine, machine: Machine) -> OpenPage:
    a_project_app(machine)
    return the_rest_of_app(client, held, machine)


@given(
    'after that survey "config" is replaced by a link to a folder elsewhere',
    target_fixture="elsewhere",
)
def config_became_a_link(machine: Machine) -> Path:
    # The same names as the survey saw in "config", because then every path the row
    # knows leads to a file here.
    elsewhere = machine.path("Elsewhere")
    for name in ("app.ini", "local/draft.txt", "local/keep.txt"):
        (elsewhere / name).parent.mkdir(parents=True, exist_ok=True)
        (elsewhere / name).write_bytes(b"the only copy of another " + name.encode())
    (elsewhere / "current").symlink_to("local/keep.txt")
    config = machine.path("Sites/app/config")
    config.rename(machine.path("Sites/config as it was"))
    config.symlink_to(elsewhere)
    return elsewhere


@then("nothing behind that link moved")
def nothing_behind_the_link_moved(
    open_page: OpenPage, held: Quarantine, elsewhere: Path, receipt: Receipt
) -> None:
    app = open_page.root / "app"
    for name in ("app.ini", "local/draft.txt"):
        assert f"{app / 'config' / name} is no longer what the survey saw" in str(receipt.refused)
    assert len(receipt.refused) == 2, receipt.refused
    _untouched_behind_the_link(app, held, elsewhere)

    # Nor does it when the list still names one thing behind it, as it does here for
    # the file the row left alone, and that is taken by itself.
    assert open_page.take(app / "config/local/keep.txt", taking="folder").status_code == 200
    (why,) = open_page.empty().refused
    assert f"{app / 'config/local/keep.txt'} is no longer what the survey saw" in why
    _untouched_behind_the_link(app, held, elsewhere)


def _untouched_behind_the_link(app: Path, held: Quarantine, elsewhere: Path) -> None:
    assert {name: holds for name, (_, _, holds) in layout(elsewhere).items()} == {
        ".": "",
        "app.ini": b"the only copy of another app.ini",
        "local": "",
        "local/draft.txt": b"the only copy of another local/draft.txt",
        "local/keep.txt": b"the only copy of another local/keep.txt",
        "current": "local/keep.txt",
    }
    assert os.readlink(app / "config") == str(elsewhere)
    # The rest of the row did go, so it was not the whole row that stayed.
    assert set(_lines(held)) == {app / name for name in ("README.md", "src", "logs")}


@given(
    'after that survey "README.md" and "src" are replaced by links, '
    'and a new link "latest" appears',
    target_fixture="new_links",
)
def readme_and_src_became_links(machine: Machine) -> dict[str, str]:
    app, aside = machine.path("Sites/app"), machine.path("as it was")
    aside.mkdir()
    new_links = {name: str(aside / name) for name in ("README.md", "src")}
    for name, place in new_links.items():
        (app / name).rename(place)
        (app / name).symlink_to(place)
    (app / "latest").symlink_to("logs/january.log")
    return new_links


@then(
    '"README.md" and "src" stay as links, and the receipt says that they are not what '
    "the survey saw"
)
def became_links_and_stayed(
    open_page: OpenPage, receipt: Receipt, new_links: dict[str, str]
) -> None:
    app = open_page.root / "app"
    assert {name: os.readlink(app / name) for name in new_links} == new_links
    assert sorted(receipt.refused) == [
        f"{app / name} is no longer what the survey saw, so it stayed where it is."
        for name in sorted(new_links)
    ]


@then('"latest" is in the Trash as a link, with everything else of that row')
def latest_went_as_a_link(open_page: OpenPage, held: Quarantine) -> None:
    app, lines = open_page.root / "app", _lines(held)
    assert set(lines) == {
        app / name for name in ("latest", "logs", "config/app.ini", "config/local/draft.txt")
    }
    assert os.readlink(lines[app / "latest"]) == "logs/january.log"


# -------------------------------------------- what has become something else ----


def _make_backup(place: Path, kind: str, says: bytes) -> None:
    if kind == "folder":
        place.mkdir()
        (place / "letters.txt").write_bytes(says * 500)
    else:
        # Big enough for the survey to make it a row of its own.
        place.write_bytes(says * (1200 * KB // len(says)))


@given(
    parsers.parse('a {kind} "backup" in Sites, with a row of its own'),
    target_fixture="open_page",
)
def backup_with_its_row(
    client: TestClient, held: Quarantine, machine: Machine, kind: str
) -> OpenPage:
    page = OpenPage(client, held, machine.path("Sites"))
    _make_backup(page.root / "backup", kind, b"as the survey saw it ")
    page.survey(judged=["backup"])
    assert page.row("backup")["paths"] == [str(page.root / "backup")]
    return page


@given(
    parsers.parse('its row is in the basket, and after that "backup" has become {something_else}'),
    target_fixture="became",
)
def backup_became(open_page: OpenPage, machine: Machine, something_else: str) -> dict[str, Any]:
    open_page.put_row_in_basket("backup")
    place, elsewhere = open_page.root / "backup", machine.path("Archive/clients-2021")
    place.rename(machine.path("moved away"))
    if something_else == "a folder of photos":
        place.mkdir()
        (place / "beach.jpg").write_bytes(b"the only copy of a photo")
    elif something_else == "a file":
        place.write_bytes(b"the only copy of a letter")
    elif something_else == "a pipe":
        os.mkfifo(place)
    else:
        to_a_file = something_else == "a link to another file"
        assert to_a_file or something_else == "a link to a folder elsewhere"
        place.symlink_to(elsewhere / "final-delivery.zip" if to_a_file else elsewhere)
    return layout(open_page.root)


@then(
    '"backup" never moved, and the receipt says that it is no longer what the survey saw',
)
def backup_never_moved(
    open_page: OpenPage, held: Quarantine, receipt: Receipt, became: dict[str, Any]
) -> None:
    assert layout(open_page.root) == became
    assert held.held() == []
    backup = open_page.root / "backup"
    _says_in_words(receipt, f"{backup} is no longer what the survey saw")


@then("the same happens when I take it as the button on an Ask answer does")
def the_same_for_an_ask_answer(
    open_page: OpenPage, held: Quarantine, became: dict[str, Any]
) -> None:
    assert open_page.take(open_page.root / "backup", taking="folder").status_code == 200
    backup_never_moved(open_page, held, open_page.empty(), became)


@when(
    parsers.parse('"backup" is a {kind} again, with new contents, and I take its row'),
    target_fixture="receipt",
)
def backup_is_itself_again(open_page: OpenPage, machine: Machine, kind: str) -> Receipt:
    backup = open_page.root / "backup"
    backup.rename(machine.path("what it had become"))
    _make_backup(backup, kind, b"edited since ")
    open_page.put_row_in_basket("backup")
    return open_page.empty()


@then('"backup" is in the Trash with its new contents')
def backup_is_held(open_page: OpenPage, held: Quarantine, receipt: Receipt) -> None:
    assert receipt.refused == []
    lines = _lines(held)
    assert set(lines) == {open_page.root / "backup"}
    (held_at,) = lines.values()
    contents = held_at / "letters.txt" if held_at.is_dir() else held_at
    assert contents.read_bytes().startswith(b"edited since ")


@given('Downloads with the pipes "player.pipe" and "old.pipe"')
def downloads_with_pipes(machine: Machine) -> None:
    for name in ("player.pipe", "old.pipe"):
        os.mkfifo(machine.path("Downloads") / name)


@given(
    'I survey Downloads, and after that "old.pipe" has become a file', target_fixture="open_page"
)
def survey_then_pipe_became_a_file(
    client: TestClient, held: Quarantine, machine: Machine
) -> OpenPage:
    page = OpenPage(client, held, machine.path("Downloads"))
    page.survey(judged=[])
    (page.root / "old.pipe").rename(machine.path("moved away"))
    (page.root / "old.pipe").write_bytes(b"the only copy of a letter")
    return page


@when(
    "I take both, as the button on an Ask answer does, and empty the basket",
    target_fixture="receipt",
)
def take_both_pipes(open_page: OpenPage) -> Receipt:
    for name in ("player.pipe", "old.pipe"):
        assert open_page.take(open_page.root / name, taking="folder").status_code == 200
    return open_page.empty()


@then('"player.pipe" is in the Trash as the same pipe')
def player_pipe_held(open_page: OpenPage, held: Quarantine) -> None:
    lines = _lines(held)
    assert set(lines) == {open_page.root / "player.pipe"}
    _moved_by_rename(open_page, lines)
    assert lines[open_page.root / "player.pipe"].is_fifo()


@then(
    '"old.pipe" never moved, and the receipt says that it is no longer what the survey saw',
)
def old_pipe_never_moved(open_page: OpenPage, receipt: Receipt) -> None:
    assert layout(open_page.root) == {
        name: seen for name, seen in open_page.before.items() if name != "player.pipe"
    }
    assert receipt.refused == [
        f"{open_page.root / 'old.pipe'} is no longer what the survey saw, so it stayed where it is."
    ]


@then('"player.pipe" is back, and still the same pipe')
def player_pipe_is_back(open_page: OpenPage, held: Quarantine) -> None:
    assert layout(open_page.root) == open_page.before
    assert held.held() == []


# --------------------------------------------- when the surveyed folder is a link ----


@given(
    'a link "My downloads" to Downloads, with a pipe among the loose files there',
    target_fixture="pipe",
)
def link_to_downloads(machine: Machine) -> str:
    downloads = machine.path("Downloads")
    small_enough_to_be_loose(downloads)
    (downloads / "trip").mkdir()
    (downloads / "trip" / "tickets.txt").write_bytes(b"ticket " * 500)
    os.mkfifo(downloads / "player.pipe")
    machine.path("My downloads").symlink_to(downloads)
    return "player.pipe"


@given('a link "Old Mac" to the folder that holds Downloads')
def link_above_downloads(machine: Machine) -> None:
    machine.path("Old Mac").symlink_to(machine.path("Downloads").parent)


@given(
    parsers.parse(
        'I survey "{surveyed}", and its loose files and its folder "trip" are judged '
        "to rebuild themselves"
    ),
    target_fixture="open_page",
)
def survey_that_folder(
    client: TestClient, held: Quarantine, machine: Machine, surveyed: str
) -> OpenPage:
    page = OpenPage(client, held, machine.path(surveyed))
    page.survey(judged=[f"loose files in {page.root.name}", "trip"])
    return page


@when("I put both rows in the basket and empty it", target_fixture="receipt")
def put_both_in_and_empty(open_page: OpenPage) -> Receipt:
    for row in open_page.rows():
        assert open_page.press_plus(row).status_code == 200
    return open_page.empty()


@then('"trip" and every loose file are in the Trash, and the link is where it was')
def trip_and_loose_files_held(
    open_page: OpenPage, held: Quarantine, machine: Machine, pipe: str
) -> None:
    at_the_top = {name for name in open_page.before if name != "." and "/" not in name}
    lines = _lines(held)
    assert len(lines) > 5
    assert set(lines) == {open_page.root / name for name in at_the_top - {pipe}}
    _moved_by_rename(open_page, lines)
    assert os.readlink(open_page.root) == str(machine.path("Downloads"))


@then("only the pipe stayed, and the receipt says that it is not an ordinary file")
def only_the_pipe_stayed(open_page: OpenPage, receipt: Receipt, pipe: str) -> None:
    assert os.listdir(open_page.root) == [pipe]
    assert receipt.refused == [
        f"{open_page.root / pipe} is not an ordinary file, so it stayed where it is."
    ]


@given(
    parsers.parse(
        'after that "{replaced}" is replaced by {something_else} with the same names in it'
    ),
    target_fixture="elsewhere",
)
def surveyed_folder_replaced(
    machine: Machine, open_page: OpenPage, replaced: str, something_else: str
) -> Path:
    place = machine.path(replaced)
    inner = open_page.root.relative_to(place)
    is_folder = something_else == "a real folder"
    assert is_folder or something_else == "a link to another folder"
    names = [(path.name, path.is_dir()) for path in open_page.root.iterdir() if not path.is_fifo()]
    place.rename(machine.path("as it was"))
    in_its_place = place if is_folder else machine.path("Elsewhere")
    elsewhere = in_its_place / inner
    elsewhere.mkdir(parents=True)
    for name, is_dir in names:
        (elsewhere / name).mkdir() if is_dir else None
        target = elsewhere / name / "tickets.txt" if is_dir else elsewhere / name
        target.write_bytes(b"the only copy of another " + name.encode())
    if not is_folder:
        place.symlink_to(in_its_place)
    return elsewhere


@then("nothing in there moved, and the receipt says that it is no longer what the survey saw")
def nothing_in_there_moved(
    open_page: OpenPage, held: Quarantine, receipt: Receipt, elsewhere: Path
) -> None:
    now = layout(elsewhere)
    assert {name: seen for name, seen in now.items() if name != "."} == {
        name: seen for name, seen in open_page.before.items() if name != "."
    }
    assert held.held() == []
    assert receipt.refused
    for why in receipt.refused:
        assert "is no longer what the survey saw" in why, receipt.refused
    for row in (open_page.root, open_page.root / "trip"):
        assert any(str(row) in why for why in receipt.refused), receipt.refused


@given(
    "I survey Downloads itself and put the whole of it in the basket, which no button does",
    target_fixture="open_page",
)
def survey_and_take_all_of_it(client: TestClient, held: Quarantine, machine: Machine) -> OpenPage:
    page = OpenPage(client, held, machine.path("Downloads"))
    page.survey(judged=[])
    assert page.take(page.root, taking="folder").status_code == 200
    return page


@given("after that it is replaced by a file")
def surveyed_folder_became_a_file(open_page: OpenPage, machine: Machine) -> None:
    open_page.root.rename(machine.path("moved away"))
    open_page.root.write_bytes(b"the only copy of a letter")


@then("that file never moved, and the receipt says that it is no longer what the survey saw")
def that_file_never_moved(open_page: OpenPage, held: Quarantine, receipt: Receipt) -> None:
    assert open_page.root.read_bytes() == b"the only copy of a letter"
    assert held.held() == []
    _says_in_words(receipt, f"{open_page.root} is no longer what the survey saw")


# ------------------------------------------------ killed, or two at the same time ----


class SiftOfItsOwn(OpenPage):
    """A sift in its own process, and the page it shows of Downloads."""

    def __init__(self, machine: Machine, held: Quarantine) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tests.own_process", machine.root, held.root],
            cwd=Path(__file__).parents[2],
            stdout=subprocess.PIPE,
            text=True,
        )
        super().__init__(httpx2.Client(timeout=60), held, machine.path("Downloads"))
        self.answer: httpx2.Response | None = None
        self.emptying = Thread(target=self._press_empty)

    def wait_until_it_listens(self) -> None:
        assert self.process.stdout is not None
        self.client.base_url = f"http://127.0.0.1:{int(self.process.stdout.readline())}"

    def judge(self, judged: Sequence[str]) -> dict[str, Any]:
        says = {"root": str(self.root), "judged": judged}
        answer = self.client.post("/judged-by-hand", json=says)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def _press_empty(self) -> None:
        # No answer comes when sift is killed, and that is what one scenario does.
        with suppress(httpx2.TransportError):
            self.answer = self.client.post("/api/basket/empty", params={"root": str(self.root)})

    def empty_until_the_first_files_moved(self) -> None:
        self.emptying.start()
        while len(self.still_in_place()) == 5000 and self.emptying.is_alive():
            time.sleep(0.001)

    def still_in_place(self) -> list[str]:
        return os.listdir(self.root)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.communicate()
        if self.emptying.ident:
            self.emptying.join()
        self.client.close()


@given(
    "Downloads with 5,000 loose files, and their row in the basket",
    target_fixture="first_sift",
)
def five_thousand_loose_files(machine: Machine, held: Quarantine) -> Iterator[SiftOfItsOwn]:
    # Started first, so that it gets ready while the files are written.
    first_sift = SiftOfItsOwn(machine, held)
    try:
        downloads = machine.path("Downloads")
        small_enough_to_be_loose(downloads)
        for number in range(5000 - len(os.listdir(downloads))):
            (downloads / f"report-{number:04d}.txt").write_bytes(b"the only copy of %d" % number)
        first_sift.wait_until_it_listens()
        first_sift.survey(judged=["loose files in Downloads"])
        first_sift.put_row_in_basket("loose files in Downloads")
        yield first_sift
    finally:
        first_sift.stop()


@when("I empty it, and sift is killed as soon as the first files are in the Trash")
def empty_and_kill(first_sift: SiftOfItsOwn) -> None:
    first_sift.empty_until_the_first_files_moved()
    first_sift.stop()


@then("more than 0 and fewer than 5,000 files have moved")
def some_files_have_moved(first_sift: SiftOfItsOwn) -> None:
    assert 0 < 5000 - len(first_sift.still_in_place()) < 5000


@then("every file is in its old place, or in the Trash with its line")
def every_file_is_somewhere(first_sift: SiftOfItsOwn, held: Quarantine) -> None:
    now, in_trash = layout(first_sift.root), layout(held.root)
    through_its_line = {
        str(line.original.relative_to(first_sift.root)): in_trash.get(
            str(line.held_at.relative_to(held.root))
        )
        for line in held.held()
        if first_sift.root in line.original.parents
    }
    lost = [
        name
        for name, was in first_sift.before.items()
        if was not in (now.get(name), through_its_line.get(name))
    ]
    assert not lost, f"{len(lost)} files are in neither place, such as {lost[:3]}"


@when("I start sift again and undo")
def start_again_and_undo(client: TestClient) -> None:
    assert client.post("/api/undo").status_code == 200


@then("all 5,000 files are back")
def all_files_are_back(first_sift: SiftOfItsOwn) -> None:
    assert len(first_sift.still_in_place()) == 5000
    assert layout(first_sift.root) == first_sift.before


@given(
    "a sift that is emptying 5,000 loose files, and the first ones are in the Trash",
    target_fixture="first_sift",
)
def a_sift_that_is_emptying(
    machine: Machine, held: Quarantine, second_sift: OpenPage
) -> Iterator[SiftOfItsOwn]:
    for first_sift in five_thousand_loose_files(machine, held):
        first_sift.empty_until_the_first_files_moved()
        yield first_sift


@pytest.fixture
def second_sift(client: TestClient, held: Quarantine, machine: Machine) -> OpenPage:
    """This process, with node_modules already in its basket, so it is quick to come."""
    page = OpenPage(client, held, machine.path("Sites/client-app"))
    page.survey(judged=[])
    assert page.take(page.root / "node_modules", taking="folder").status_code == 200
    return page


@when("a second sift empties node_modules", target_fixture="second_answer")
def second_sift_empties(first_sift: SiftOfItsOwn, second_sift: OpenPage) -> dict[str, Any]:
    return _while_emptying(first_sift, second_sift, "/api/basket/empty")


@when("a second sift undoes", target_fixture="second_answer")
def second_sift_undoes(first_sift: SiftOfItsOwn, second_sift: OpenPage) -> dict[str, Any]:
    return _while_emptying(first_sift, second_sift, "/api/undo")


@when("another tab of the same sift undoes", target_fixture="second_answer")
def another_tab_undoes(first_sift: SiftOfItsOwn) -> dict[str, Any]:
    return _while_emptying(first_sift, first_sift, "/api/undo")


@when(
    "another tab of the same sift puts node_modules in the basket, and empties it too",
    target_fixture="second_answer",
)
def another_tab_empties_too(first_sift: SiftOfItsOwn, machine: Machine) -> dict[str, Any]:
    page = OpenPage(first_sift.client, first_sift.held, machine.path("Sites/client-app"))
    assert "event: done" in page.client.get("/api/survey", params={"root": str(page.root)}).text
    taken = page.take(page.root / "node_modules", taking="folder")
    assert taken.status_code == 200, taken.text
    return _while_emptying(first_sift, page, "/api/basket/empty")


@then("what the second emptying moved is node_modules, and nothing else was tried twice")
def second_moved_only_node_modules(second_answer: dict[str, Any], machine: Machine) -> None:
    assert second_answer["moved"] == [str(machine.path("Sites/client-app/node_modules"))]


def _while_emptying(first: SiftOfItsOwn, second: OpenPage, press: str) -> dict[str, Any]:
    assert 0 < len(first.still_in_place()) < 5000, "the emptying is not in its middle"
    answer = second.client.post(press, params={"root": str(second.root)})
    stayed_until_then = len(first.still_in_place())
    assert answer.status_code == 200, answer.text
    return {**answer.json(), "stayed_until_then": stayed_until_then}


@then("that waits until the emptying is done")
def that_waited(first_sift: SiftOfItsOwn, second_answer: dict[str, Any]) -> None:
    assert second_answer["refused"] == []
    if "restored" in second_answer:
        assert len(second_answer["restored"]) == 5000, "it did not wait for all of them"
    else:
        assert second_answer["stayed_until_then"] == 0, "it did not wait for the first one"
    first_sift.emptying.join()
    assert first_sift.answer is not None
    emptied = first_sift.answer.json()
    assert len(emptied["moved"]) == 5000 and emptied["refused"] == []


@then("at the end both emptyings in the record, and Undo returns both")
def both_in_the_record(
    first_sift: SiftOfItsOwn, second_sift: OpenPage, held: Quarantine, client: TestClient
) -> None:
    lines = held.held()
    node_modules = second_sift.root / "node_modules"
    assert {entry.original for entry in lines} == {
        node_modules,
        *(first_sift.root / name for name in first_sift.before if name != "."),
    }
    by_emptying = {entry.original == node_modules: entry.emptying for entry in lines}
    assert len({entry.emptying for entry in lines}) == 2, by_emptying
    assert client.post("/api/undo").json()["refused"] == []
    assert layout(second_sift.root) == second_sift.before
    all_back_and_no_line(first_sift, held)


@then("at the end all 5,000 files back, and no line left")
def all_back_and_no_line(first_sift: SiftOfItsOwn, held: Quarantine) -> None:
    all_files_are_back(first_sift)
    assert held.held() == []
    assert {slot.name for slot in held.root.iterdir()} <= SIFTS_OWN


@given("another sift is busy with the record", target_fixture="busy")
def another_sift_is_busy(held: Quarantine) -> Iterator[IO[str]]:
    with open(held.lock_path, "a") as busy:
        fcntl.flock(busy, fcntl.LOCK_EX)
        yield busy


@when(
    parsers.parse('a sift empties "Library/Caches", another one {does}, and both have to wait'),
    target_fixture="both_things",
)
def two_sifts_wait(machine: Machine, held: Quarantine, busy: IO[str], does: str) -> list[Path]:
    caches, node_modules = (
        machine.path(name) for name in ("Library/Caches", "Sites/client-app/node_modules")
    )
    other = Quarantine(held.root)
    both = [
        Thread(target=Quarantine(held.root).reclaim, args=[caches]),
        Thread(target=other.reclaim, args=[node_modules])
        if does == "empties node_modules"
        else Thread(target=other.undo),
    ]
    for sift in both:
        sift.start()
        # Long enough to get as far as it can, so that they also wait in this order.
        time.sleep(0.2)
    assert caches.exists() and node_modules.exists(), "they did not wait"
    fcntl.flock(busy, fcntl.LOCK_UN)
    for sift in both:
        sift.join()
    return [caches, node_modules]


@then("both things are in their old place, or in the Trash with their line")
def both_are_somewhere(both_things: list[Path], held: Quarantine) -> None:
    with_a_line = {line.original for line in held.held() if line.held_at.exists()}
    assert [thing for thing in both_things if not thing.exists()] == [
        thing for thing in both_things if thing in with_a_line
    ]


# ------------------------------------------------------ the record of an older sift ----


@pytest.fixture
def older(machine: Machine, held: Quarantine) -> OlderQuarantine:
    """An older sift that keeps running, with the same Trash and its own record."""
    return OlderQuarantine(held.root)


@given('an older sift moved client-app\'s "node_modules" to the Trash', target_fixture="three")
def older_moved_node_modules(machine: Machine, older: OlderQuarantine) -> dict[Path, Any]:
    three = [
        machine.path(name)
        for name in ("Sites/client-app/node_modules", "Library/Caches", "Sites/old-project/target")
    ]
    before = {path: layout(path) for path in three}
    assert older.reclaim(three[0]).moved
    return before


@given('this sift then moved "Library/Caches"')
def this_sift_moved_caches(machine: Machine, held: Quarantine) -> None:
    assert held.reclaim(machine.path("Library/Caches")).moved


@given('the older sift, still running, then moved old-project\'s "target"')
def older_moved_target(machine: Machine, older: OlderQuarantine) -> None:
    assert older.reclaim(machine.path("Sites/old-project/target")).moved


@when("I undo in this sift", target_fixture="undone")
def undo_in_this_sift(held: Quarantine, left_by_older: bytes) -> Receipt:
    return held.undo()


@pytest.fixture
def left_by_older(older: OlderQuarantine) -> bytes:
    """The older record as it was when a step first asked."""
    return older.manifest_path.read_bytes()


@then("each of the three is back where it was, or the answer says why not")
def each_of_the_three(three: dict[Path, Any], undone: Receipt, held: Quarantine) -> None:
    assert undone.refused == [], "nothing is in the way, so there is no why not"
    assert {path: layout(path) for path in three} == three
    # And they do not come up again from the older record, which still names two.
    assert held.held() == []
    assert held.undo() == Receipt()


@then("the older sift's own record file is exactly as the older sift left it")
def older_record_untouched(older: OlderQuarantine, left_by_older: bytes) -> None:
    assert older.manifest_path.read_bytes() == left_by_older


@given(
    'the Trash was emptied, and the older sift put another-app\'s "node_modules" in the same place',
    target_fixture="in_trash",
)
def older_used_a_place_twice(machine: Machine, older: OlderQuarantine) -> Path:
    (first,) = older.held()
    shutil.rmtree(first.held_at)
    another = machine.path("Sites/another-app/node_modules")
    another.mkdir(parents=True)
    (another / "theirs.js").write_bytes(b"of another-app")
    (moved,) = older.reclaim(another).moved
    assert moved.held_at == first.held_at
    return moved.held_at


@given('npm install made a new "node_modules" in another-app')
def npm_install_in_another_app(machine: Machine) -> None:
    machine.path("Sites/another-app/node_modules/new").mkdir(parents=True)


@then(
    'nothing of another-app\'s is in client-app, and its old "node_modules" is still in the Trash'
)
def nothing_in_client_app(machine: Machine, in_trash: Path, held: Quarantine) -> None:
    assert not machine.path("Sites/client-app/node_modules").exists()
    assert (in_trash / "theirs.js").read_bytes() == b"of another-app"
    assert [entry.held_at for entry in held.held()] == [in_trash]


@given('an older sift moved another "client-app" to the Trash, and then the Trash was emptied')
def older_moved_another_client_app(machine: Machine, older: OlderQuarantine) -> None:
    another = machine.path("Archive/client-app")
    another.mkdir(parents=True)
    (moved,) = older.reclaim(another).moved
    shutil.rmtree(moved.held_at)


@given(
    'the older sift moved "Sites/client-app/node_modules", and then "Sites/client-app" '
    "to the same place",
    target_fixture="client_app_before",
)
def older_moved_both(machine: Machine, older: OlderQuarantine) -> dict[str, Any]:
    client_app = machine.path("Sites/client-app")
    before = layout(client_app)
    places = [
        older.reclaim(path).moved[0].held_at for path in (client_app / "node_modules", client_app)
    ]
    assert places[1] == older.held()[0].held_at != places[0]
    return before


@then("client-app is back where it was, with its node_modules in it")
def client_app_is_back(
    machine: Machine, client_app_before: dict[str, Any], undone: Receipt
) -> None:
    assert undone.refused == []
    assert layout(machine.path("Sites/client-app")) == client_app_before


@given("an older sift left a record file that is broken")
def older_record_is_broken(older: OlderQuarantine) -> None:
    older.manifest_path.write_text('[{"original": "/Users/', encoding="utf-8")


@then("the receipt says that nothing was taken over from the older record")
def receipt_says_older_is_broken(
    receipt: Receipt, older: OlderQuarantine, left_by_older: bytes
) -> None:
    (why,) = receipt.refused
    assert str(older.manifest_path) in why and "nothing was taken over" in why


@then("the answer to that says it too")
def undo_says_older_is_broken(
    undone: Receipt, older: OlderQuarantine, left_by_older: bytes
) -> None:
    receipt_says_older_is_broken(undone, older, left_by_older)


@given(
    'I reclaimed "Sites/old-project/target", and after that sift\'s record was damaged',
    target_fixture="damaged",
)
def own_record_is_damaged(machine: Machine, held: Quarantine) -> Path:
    assert held.reclaim(machine.path("Sites/old-project/target")).moved
    record = held.root / "record.json"
    record.write_bytes(record.read_bytes()[:40])
    return record


@then("both answers say that the record could not be read, and it is as the damage left it")
def both_say_it_could_not_be_read(receipt: Receipt, undone: Receipt, damaged: Path) -> None:
    for answer in (receipt, undone):
        assert answer.moved == []
        assert "record" in answer.refused[0] and "could not be read" in answer.refused[0]
    assert len(damaged.read_bytes()) == 40


# ------------------------------------------------------------------ the rest ----


@when("sift picks where reclaimed things go", target_fixture="chosen_bin")
def sift_picks_a_bin() -> Path:
    return native_bin()


@when("the bin is emptied by something other than sift")
def the_bin_is_emptied(held: Quarantine) -> None:
    # Exactly what happens when someone empties the Trash from Finder while a
    # basket is still on the receipt. Ours is the record; theirs are the bytes.
    for entry in held.held():
        if entry.held_at.exists():
            shutil.rmtree(entry.held_at, ignore_errors=True)
            entry.held_at.unlink(missing_ok=True)


@then("it is a bin the desktop already empties, not one we invented")
def bin_is_the_platforms_own(chosen_bin: Path) -> None:
    if platform.system() == "Darwin":
        assert chosen_bin.exists(), (
            f"{chosen_bin} is not there, so it is not the bin this machine already has"
        )
        assert ".sift" not in chosen_bin.parts, (
            f"{chosen_bin} is a bin we invented; macOS already has one and the "
            "person already knows how to empty it"
        )
    else:
        # No catalog for this platform yet, so nothing can reach the bin anyway.
        # Falling back to our own is the honest answer, not a half-native one.
        assert ".sift" in chosen_bin.parts


@then("it says what it could not bring back")
def says_what_it_could_not(undone: Receipt) -> None:
    assert undone.refused, (
        "the bytes were emptied from under us and undo said nothing — silence here "
        "reads as 'restored' when nothing was"
    )


@then(
    parsers.parse('every file that was in "{relpath}" is still there, with the same contents'),
    target_fixture="taken",
)
def every_file_is_still_there(
    machine: Machine, contents_before: dict[Path, bytes], relpath: str
) -> Path:
    taken = machine.path(relpath)
    inside = {path: was for path, was in contents_before.items() if path.is_relative_to(taken)}
    assert inside, f"{relpath} held no files, so this would prove nothing"
    missing = [str(path) for path in inside if not path.exists()]
    assert not missing, f"no longer where they were: {missing}"
    changed = [str(path) for path, was in inside.items() if path.read_bytes() != was]
    assert not changed, f"not what they were: {changed}"
    return taken


@then("no copy of it is in the Trash")
def no_copy_in_the_trash(held: Quarantine, taken: Path) -> None:
    # One scenario closes the Trash. What is in it has to be seen all the same.
    held.root.chmod(0o700)
    copies = [slot for slot in held.root.iterdir() if slot.name.endswith(f"-{taken.name}")]
    assert not copies, f"{taken} stayed, and {copies} is in the Trash as well"


@then("the record has no line for it")
def record_has_no_line(held: Quarantine, taken: Path, lines_before: list[Reclaimed]) -> None:
    lines = held.held()
    assert taken not in [entry.original for entry in lines], f"{taken} never moved"
    assert lines == lines_before, "nothing moved, and the record is not what it was"


@then(parsers.parse("the receipt says in words that it {reason}"))
def receipt_says_why(receipt: Receipt, taken: Path, reason: str) -> None:
    _says_in_words(receipt, f"{taken} {reason}")


def _says_in_words(receipt: Receipt, words: str) -> None:
    assert not receipt.moved, f"it stayed, and the receipt says {receipt.moved} moved"
    assert receipt.freed_bytes == 0
    assert len(receipt.refused) == 1, f"expected one reason, got {receipt.refused}"
    assert words in receipt.refused[0], f"{receipt.refused[0]!r} does not say {words!r}"
    assert "Errno" not in receipt.refused[0], "an error number is not a reason in words"


def _verdict_for(tree: ScanNode, path: Path) -> Verdict | None:
    stack = [tree]
    while stack:
        node = stack.pop()
        if node.path == path:
            return node.verdict
        stack.extend(node.children)
    return None
