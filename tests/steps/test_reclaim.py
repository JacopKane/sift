"""Steps for tests/features/reclaim.feature.

Real moves on a real temp filesystem. Nothing here is simulated: if a scenario
passes, the bytes actually moved and actually came back.
"""

from __future__ import annotations

import fcntl
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from threading import Thread, Timer
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from sift.models import ScanNode, Verdict
from sift.quarantine import (
    Part,
    Quarantine,
    Receipt,
    Reclaimed,
    Wanted,
    _rename,
    _rename_if_free,
    _restore,
    native_bin,
    size_of,
)
from sift.survey import survey
from tests.machine import KB, LOCKED, Machine
from tests.older_sift.quarantine import Quarantine as OlderQuarantine
from tests.older_sift.quarantine import Reclaimed as OlderReclaimed
from tests.steps.conftest import (
    SIFTS_OWN,
    EachTimeBefore,
    OpenPage,
    StopAt,
    busy_with,
    layout,
    only_on_a_mac,
    quarantine_is_empty,
    run,
    small_enough_to_be_loose,
    until_they_wait,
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
    return _disk_image(tmp_path_factory.mktemp("empty-disk") / "disk.dmg", "HFS+")


def _disk_image(image: Path, kind: str) -> Path:
    if shutil.which("hdiutil") is None:
        pytest.skip("hdiutil is missing, so there is no second disk to mount")
    run("hdiutil", "create", "-size", "5m", "-fs", kind, "-volname", "disk", image)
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
    assert len(undone.refused) == 1 and not undone.gone, undone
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


@when(
    "I empty that row, and while sift waits a link takes the place of Downloads",
    target_fixture="waited",
)
def downloads_replaced_while_it_waits(
    machine: Machine, open_page: OpenPage, busy: int
) -> tuple[Receipt, dict[str, Any], dict[str, Any]]:
    loose = [path for path in open_page.root.iterdir() if path.is_file()]
    assert len(loose) > 1, "with one file a reason for each file is also said once"
    open_page.put_row_in_basket("loose files in Downloads")
    # No with block. After a failure it would wait for a thread that waits for the lock.
    emptying = ThreadPoolExecutor().submit(open_page.empty)
    until_they_wait(Quarantine._nobody_else, emptying, at="fcntl.flock(")
    surveyed_folder_replaced(machine, open_page, "Downloads", "a link to another folder")
    before = layout(machine.root)
    fcntl.flock(busy, fcntl.LOCK_UN)
    return emptying.result(timeout=10), before, layout(machine.root)


@then("nothing moved, and the receipt says once that Downloads is no longer what the survey saw")
def said_once(
    open_page: OpenPage,
    held: Quarantine,
    waited: tuple[Receipt, dict[str, Any], dict[str, Any]],
) -> None:
    receipt, before, after = waited
    assert before == after
    assert open_page.payload["moved"] == [] and held.held() == []
    assert receipt.refused == [
        f"{open_page.root} is no longer what the survey saw, so it stayed where it is."
    ]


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
            self.answer = self.press_empty()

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
def start_again_and_undo(client: TestClient, first_sift: SiftOfItsOwn) -> None:
    never_moved = {str(first_sift.root / name) for name in first_sift.still_in_place()}
    answer = client.post("/api/undo")
    assert answer.status_code == 200
    # Nothing was emptied from the Trash, so the answer may not say so of anything.
    assert answer.json()["refused"] == answer.json()["gone"] == []
    assert len(answer.json()["restored"]) == 5000 - len(never_moved)
    assert set(answer.json()["already_back"]) == never_moved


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
    return _while_emptying(first_sift, second_sift.press_empty)


@when("a second sift undoes", target_fixture="second_answer")
def second_sift_undoes(first_sift: SiftOfItsOwn, second_sift: OpenPage) -> dict[str, Any]:
    return _while_emptying(first_sift, lambda: second_sift.client.post("/api/undo"))


@when("another tab of the same sift undoes", target_fixture="second_answer")
def another_tab_undoes(first_sift: SiftOfItsOwn) -> dict[str, Any]:
    return _while_emptying(first_sift, lambda: first_sift.client.post("/api/undo"))


@when(
    "another tab of the same sift puts node_modules in the basket, and empties it too",
    target_fixture="second_answer",
)
def another_tab_empties_too(first_sift: SiftOfItsOwn, machine: Machine) -> dict[str, Any]:
    page = OpenPage(first_sift.client, first_sift.held, machine.path("Sites/client-app"))
    assert "event: done" in page.client.get("/api/survey", params={"root": str(page.root)}).text
    taken = page.take(page.root / "node_modules", taking="folder")
    assert taken.status_code == 200, taken.text
    return _while_emptying(first_sift, page.press_empty)


@then("what the second emptying moved is node_modules, and nothing else was tried twice")
def second_moved_only_node_modules(second_answer: dict[str, Any], machine: Machine) -> None:
    assert second_answer["moved"] == [str(machine.path("Sites/client-app/node_modules"))]


def _while_emptying(first: SiftOfItsOwn, press: Callable[[], Any]) -> dict[str, Any]:
    assert 0 < len(first.still_in_place()) < 5000, "the emptying is not in its middle"
    answer = press()
    stayed_until_then = len(first.still_in_place())
    assert answer.status_code == 200, answer.text
    return {**answer.json(), "stayed_until_then": stayed_until_then}


@then("that waits until the emptying is done")
def that_waited(first_sift: SiftOfItsOwn, second_answer: dict[str, Any]) -> None:
    assert second_answer["refused"] == []
    if "restored" in second_answer:
        assert second_answer["gone"] == []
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
    undone = client.post("/api/undo").json()
    assert undone["refused"] == undone["gone"] == []
    assert layout(second_sift.root) == second_sift.before
    all_back_and_no_line(first_sift, held)


@then("at the end all 5,000 files back, and no line left")
def all_back_and_no_line(first_sift: SiftOfItsOwn, held: Quarantine) -> None:
    all_files_are_back(first_sift)
    assert held.held() == []
    assert {slot.name for slot in held.root.iterdir()} <= SIFTS_OWN


@given("another sift is busy with the record", target_fixture="busy")
def another_sift_is_busy(held: Quarantine) -> Iterator[int]:
    with busy_with(held) as busy:
        yield busy


@when(
    parsers.parse('a sift empties "Library/Caches", another one {does}, and both have to wait'),
    target_fixture="both_things",
)
def two_sifts_wait(
    machine: Machine, held: Quarantine, busy: int, does: str
) -> tuple[list[Path], set[Path]]:
    """Both things, and those that must be in the Trash, going by the answers of both sifts."""
    caches, node_modules = (
        machine.path(name) for name in ("Library/Caches", "Sites/client-app/node_modules")
    )
    other = Quarantine(held.root)
    # No with block. After a failure it would wait for threads that wait for the lock.
    pool = ThreadPoolExecutor()
    first = pool.submit(Quarantine(held.root).reclaim, caches)
    # One after the other, so that they also wait in this order.
    until_they_wait(Quarantine._nobody_else, first, at="fcntl.flock(")
    undoes = does == "undoes"
    second = pool.submit(other.undo) if undoes else pool.submit(other.reclaim, node_modules)
    until_they_wait(Quarantine._nobody_else, first, second, at="fcntl.flock(")
    assert caches.exists() and node_modules.exists(), "they did not wait"
    fcntl.flock(busy, fcntl.LOCK_UN)
    (emptied,) = first.result(timeout=10).moved
    moved = {line.original for line in second.result(timeout=10).moved}
    assert emptied.original == caches
    if undoes:
        return [caches, node_modules], {caches} - moved
    assert moved == {node_modules}
    return [caches, node_modules], {caches, node_modules}


@then("both things are in their old place, or in the Trash with their line")
def both_are_somewhere(both_things: tuple[list[Path], set[Path]], held: Quarantine) -> None:
    things, in_the_trash = both_things
    assert {line.original for line in held.held() if line.held_at.exists()} == in_the_trash
    assert {thing for thing in things if not thing.exists()} == in_the_trash


@dataclass
class SiftThatReads:
    """A sift that empties one thing, and reads the older record until we say what is in it."""

    emptying: Thread
    older_record: int


@given(
    'a sift that is emptying "Library/Caches", and is still reading the record of an older sift',
    target_fixture="first",
)
def a_sift_that_reads(machine: Machine, held: Quarantine) -> Iterator[SiftThatReads]:
    # It reads that with its lock held, and a pipe keeps it there until somebody writes.
    os.mkfifo(held.older_record_path)
    emptying = Thread(target=held.reclaim, args=[machine.path("Library/Caches")], daemon=True)
    emptying.start()
    yield SiftThatReads(emptying, _read_by(emptying.is_alive, held.older_record_path))
    emptying.join(timeout=10)


def _read_by(is_at_work: Callable[[], bool], pipe: Path) -> int:
    """Where to write into that pipe, once a sift has begun to read it."""
    while True:
        assert is_at_work(), "it did not read the older record"
        with suppress(OSError):  # Nobody reads it yet.
            return os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)


@when(
    "every file beside the record is deleted, and a second sift starts to empty node_modules",
    target_fixture="second_emptying",
)
def second_sift_without_the_files(machine: Machine, held: Quarantine) -> Thread:
    for beside in held.record_path.parent.iterdir():
        if beside != held.record_path and not beside.is_dir():
            beside.unlink()
    node_modules = machine.path("Sites/client-app/node_modules")
    second = Thread(target=Quarantine(held.root).reclaim, args=[node_modules], daemon=True)
    second.start()
    return second


@then("the second one waits until the first one is done")
def second_one_waits(first: SiftThatReads, second_emptying: Thread) -> None:
    second_emptying.join(timeout=0.3)
    waited = second_emptying.is_alive()
    os.write(first.older_record, b"[]")
    os.close(first.older_record)
    first.emptying.join(timeout=10)
    second_emptying.join(timeout=10)
    assert waited, "it did not wait"


@then("both things are in the Trash, each with its line")
def both_are_in_the_trash(machine: Machine, held: Quarantine) -> None:
    both = {machine.path("Library/Caches"), machine.path("Sites/client-app/node_modules")}
    assert {line.original for line in held.held() if line.held_at.exists()} == both
    assert not any(thing.exists() for thing in both)


# ------------------------------------------- the folder of the record is replaced ----


@dataclass
class SiftInItsMiddle:
    """A sift that empties or undoes loose files, with its record in a folder of its own."""

    quarantine: Quarantine
    reports: Path
    before: dict[str, Any]
    receipts: list[Receipt]
    work: Thread

    @property
    def folder(self) -> Path:
        return self.quarantine.record_path.parent

    @property
    def renamed(self) -> Path:
        return self.folder.with_name("sift-before")


@given(
    parsers.parse(
        "a sift that is {busy_with_what} 800 loose files and one that cannot move, "
        "and the first ones are {there}"
    ),
    target_fixture="first",
)
def a_sift_in_its_middle(machine: Machine, busy_with_what: str) -> Iterator[SiftInItsMiddle]:
    reports = machine.path("Documents/reports")
    reports.mkdir()
    for number in range(800):
        (reports / f"report-{number:04d}.txt").write_bytes(b"the only copy of %d" % number)
    # With one that stays, the record has to be written again at the end.
    closed = reports / "closed"
    closed.mkdir()
    (closed / "contract.txt").write_bytes(b"the only copy")
    closed.chmod(0o555)
    before = layout(reports)
    quarantine = Quarantine(machine.path(".Trash"), record=machine.path(".sift/record.json"))
    part = Part(covered_files=[path for path in reports.rglob("*") if path.is_file()])
    if busy_with_what == "undoing":
        assert len(quarantine.reclaim(reports, part=part).moved) == 800
    receipts: list[Receipt] = []

    def work() -> None:
        undoing = busy_with_what == "undoing"
        receipts.append(quarantine.undo() if undoing else quarantine.reclaim(reports, part=part))

    first = SiftInItsMiddle(quarantine, reports, before, receipts, Thread(target=work))
    at_first = len(os.listdir(reports))
    first.work.start()
    while len(os.listdir(reports)) == at_first and first.work.is_alive():
        time.sleep(0.001)
    yield first
    first.work.join()
    closed.chmod(0o755)


@when(
    "the folder of its record gets another name, and a second sift empties node_modules "
    "with a new one",
    target_fixture="second",
)
def folder_is_replaced(machine: Machine, first: SiftInItsMiddle) -> Quarantine:
    assert 1 < len(os.listdir(first.reports)) < 801, "it is not in its middle"
    first.folder.rename(first.renamed)
    second = Quarantine(first.quarantine.root, record=first.quarantine.record_path)
    assert second.reclaim(machine.path("Sites/client-app/node_modules")).refused == []
    first.work.join()
    return second


@then("each record names exactly what that sift has in the Trash")
def each_names_its_own(machine: Machine, first: SiftInItsMiddle, second: Quarantine) -> None:
    old = Quarantine(second.root, record=first.renamed / "record.json")
    in_old = {line.original for line in old.held() if line.held_at.exists()}
    assert {line.original for line in second.held()} == {
        machine.path("Sites/client-app/node_modules")
    }
    assert in_old == {line.original for line in old.held()}
    assert in_old == {
        first.reports / name for name in first.before if not (first.reports / name).exists()
    }


@then("of the loose files, those that had not moved stayed")
def the_rest_stayed(first: SiftInItsMiddle) -> None:
    (receipt,) = first.receipts
    stayed = [path for path in first.reports.rglob("*") if path.is_file()]
    assert len(stayed) > 1
    assert sorted(receipt.refused) == sorted(
        f"{path} could not be written down in sift's record, so it stayed where it is."
        for path in stayed
    )


@then("of the loose files, every one is back")
def every_one_is_back(first: SiftInItsMiddle) -> None:
    assert layout(first.reports) == first.before


@when("I undo with the new record, then put the first one back and undo with that")
def undo_with_both(machine: Machine, first: SiftInItsMiddle, second: Quarantine) -> None:
    assert len(second.undo().moved) == 1
    first.folder.rename(machine.path("sift-after"))
    first.renamed.rename(first.folder)
    assert Quarantine(second.root, record=second.record_path).undo().refused == []


@then("node_modules and all the loose files are back where they were")
def all_of_it_is_back(machine: Machine, first: SiftInItsMiddle) -> None:
    assert machine.path("Sites/client-app/node_modules").is_dir()
    assert layout(first.reports) == first.before
    assert first.quarantine.held() == []


@given(
    '"Library/Caches" is in the Trash, and another sift is busy with the record',
    target_fixture="busy",
)
def caches_moved_and_busy(machine: Machine, held: Quarantine) -> Iterator[int]:
    # The record stays outside the Trash, as on a real Mac, so that its folder can go.
    machine.path(".sift").mkdir()
    held = Quarantine(held.root, record=machine.path(".sift/record.json"))
    assert held.reclaim(machine.path("Library/Caches")).moved
    with busy_with(held) as busy:
        yield busy


@when(
    parsers.parse(
        "a sift {does} and has to wait, and a folder with a newer record takes the place "
        "of the first"
    ),
    target_fixture="waited",
)
def replaced_while_it_waits(
    machine: Machine, held: Quarantine, busy: int, does: str
) -> tuple[Receipt, dict[str, Any], dict[str, Any]]:
    sifts_own = machine.path(".sift")
    waiting = Quarantine(held.root, record=sifts_own / "record.json")
    node_modules = machine.path("Sites/client-app/node_modules")
    pool = ThreadPoolExecutor()
    work = (
        pool.submit(waiting.undo)
        if does == "undoes"
        else pool.submit(waiting.reclaim, node_modules)
    )
    until_they_wait(Quarantine._nobody_else, work, at="fcntl.flock(")
    sifts_own.rename(machine.path("sift-before"))
    newer = Quarantine(held.root, record=sifts_own / "record.json")
    assert newer.reclaim(machine.path("Sites/old-project/target")).moved
    before = layout(machine.root)
    fcntl.flock(busy, fcntl.LOCK_UN)
    return work.result(timeout=10), before, layout(machine.root)


@given(
    '"Library/Caches" is in the Trash, and an undo is still reading the record of an older sift',
    target_fixture="reading",
)
def an_undo_that_reads(
    machine: Machine, held: Quarantine
) -> Iterator[tuple[Quarantine, Future[Receipt], int]]:
    held = Quarantine(held.root, record=machine.path(".sift/record.json"))
    assert held.reclaim(machine.path("Library/Caches")).moved
    os.mkfifo(held.older_record_path)
    with ThreadPoolExecutor() as pool:
        undo = pool.submit(held.undo)
        older_record = _read_by(lambda: not undo.done(), held.older_record_path)
        yield held, undo, older_record


@when(
    "a folder with a newer record takes the place of the first, and the undo reads on",
    target_fixture="waited",
)
def replaced_while_it_reads(
    machine: Machine, reading: tuple[Quarantine, Future[Receipt], int]
) -> tuple[Receipt, dict[str, Any], dict[str, Any]]:
    held, undo, older_record = reading
    held.older_record_path.unlink()  # The undo has it open. Nothing else should wait for it.
    held.record_path.parent.rename(machine.path("sift-before"))
    newer = Quarantine(held.root, record=held.record_path)
    assert newer.reclaim(machine.path("Sites/old-project/target")).moved
    before = layout(machine.root)
    os.write(older_record, b"[]")
    os.close(older_record)
    return undo.result(timeout=10), before, layout(machine.root)


@then("it says that it cannot use the record, nothing moved, and both records are as they were")
def nothing_changed(waited: tuple[Receipt, dict[str, Any], dict[str, Any]]) -> None:
    receipt, before, after = waited
    assert before == after
    assert receipt.moved == [] and len(receipt.refused) == 1
    assert "sift's record" in receipt.refused[0] or "its record" in receipt.refused[0]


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
    assert undone.refused == undone.gone == [], "nothing is in the way, so there is no why not"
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
    assert undone.refused == undone.gone == []
    assert layout(machine.path("Sites/client-app")) == client_app_before


@given("an older sift left a record file that is broken")
def older_record_is_broken(older: OlderQuarantine) -> None:
    older.manifest_path.write_text('[{"original": "/Users/', encoding="utf-8")


@then("the receipt says that nothing was taken over from the older record")
def receipt_says_older_is_broken(
    receipt: Receipt, older: OlderQuarantine, left_by_older: bytes
) -> None:
    (why,) = receipt.about_the_record
    assert str(older.manifest_path) in why and "nothing was taken over" in why
    assert receipt.refused == [], "nothing stayed"


@then("the answer to that says it too")
def undo_says_older_is_broken(
    undone: Receipt, older: OlderQuarantine, left_by_older: bytes
) -> None:
    receipt_says_older_is_broken(undone, older, left_by_older)


@given("the older record is half written for a moment", target_fixture="whole_record")
def half_written_for_a_moment(older: OlderQuarantine) -> Iterator[bytes]:
    whole = older.manifest_path.read_bytes()
    older.manifest_path.write_bytes(whole[:40])
    rest = Timer(0.1, older.manifest_path.write_bytes, [whole])
    rest.start()
    yield whole
    rest.join()


@given("the older record is half written for as long as sift looks", target_fixture="whole_record")
def half_written(older: OlderQuarantine) -> bytes:
    whole = older.manifest_path.read_bytes()
    older.manifest_path.write_bytes(whole[:40])
    return whole


@then("the receipt says nothing about the older record")
def says_nothing_about_the_record(second: Second) -> None:
    assert second.about_the_record == []


@then("the receipt says that the older record could not be read")
def says_older_could_not_be_read(second: Second, older: OlderQuarantine) -> None:
    (why,) = second.about_the_record
    assert f"{older.manifest_path} could not be read" in why


@when("the older record is whole again, and the older sift undoes what is in it")
def older_undoes_a_whole_record(older: OlderQuarantine, whole_record: bytes) -> None:
    older.manifest_path.write_bytes(whole_record)
    older.undo()


@given(
    'after that the clock was set back a day, and I emptied all of "client-app"',
    target_fixture="second",
)
def emptied_outer_a_day_earlier(
    machine: Machine, held: Quarantine, project_before: dict[str, Any]
) -> Second:
    # What the record looks like then, because no test may set the clock of this Mac.
    lines = json.loads(held.record_path.read_bytes())
    for line in lines:
        line["at"] = (datetime.fromisoformat(line["at"]) + timedelta(days=1)).isoformat()
    held.record_path.write_text(json.dumps(lines))
    return emptied_outer(machine, held, project_before)


@given(
    'I reclaimed "Sites/old-project/target", and after that sift\'s record was damaged',
    target_fixture="damaged",
)
def own_record_is_damaged(machine: Machine, held: Quarantine) -> tuple[Path, bytes]:
    assert held.reclaim(machine.path("Sites/old-project/target")).moved
    record = held.root / "record.json"
    record.write_bytes(record.read_bytes()[:40])
    return record, record.read_bytes()


@then("both answers say that the record could not be read, and it is as the damage left it")
def both_say_it_could_not_be_read(
    receipt: Receipt, undone: Receipt, damaged: tuple[Path, bytes]
) -> None:
    for answer in (receipt, undone):
        assert answer.moved == []
        assert "record" in answer.refused[0] and "could not be read" in answer.refused[0]
    record, as_the_damage_left_it = damaged
    assert record.read_bytes() == as_the_damage_left_it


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
    assert undone.gone, (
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


# ----------------------------------------------- names in the Trash that are in use ----


THINGS = {
    "the node_modules of client-app": "Sites/client-app/node_modules",
    "the node_modules of another-app": "Sites/another-app/node_modules",
    "the loose files of shop/app, notes.txt with it": "Sites/shop/app",
    "the loose files of blog/app, notes.txt with it": "Sites/blog/app",
    "the whole of blog/app, notes.txt with it": "Sites/blog/app",
    "the folder Assets of the blog": "Sites/blog/Assets",
    "the folder assets of the shop": "Sites/shop/assets",
}


def _thing(machine: Machine, name: str) -> tuple[Path, Part | None]:
    """The thing itself, made when the machine has none, and the part of it that goes."""
    folder = machine.path(THINGS[name])
    if not folder.exists():
        folder.mkdir(parents=True)
        for file in ("notes.txt", "todo.txt"):
            (folder / file).write_text(f"the only {file} of {folder}")
    loose = name.startswith("the loose files")
    return folder, Part(covered_files=sorted(folder.iterdir())) if loose else None


def _empty_the_trash(held: Quarantine) -> None:
    """What Finder does. The record of a real Mac is elsewhere, so it stays."""
    for slot in held.root.iterdir():
        if slot.name not in SIFTS_OWN:
            shutil.rmtree(slot)


def _reasons_for(answer: Receipt, place: Path) -> list[str]:
    return [why for why in (*answer.refused, *answer.gone) if why.startswith(f"{place} ")]


@given(
    parsers.parse("I emptied {name}, and then the Trash was emptied in Finder"),
    target_fixture="first",
)
def emptied_and_gone(machine: Machine, held: Quarantine, name: str) -> list[Reclaimed]:
    path, part = _thing(machine, name)
    moved = held.reclaim(path, part=part).moved
    assert len(moved) == (2 if part else 1)
    _empty_the_trash(held)
    return moved


@given(
    parsers.parse(
        "a sift from before the names in the Trash began at 10000 emptied {name}, "
        "and then the Trash was emptied in Finder"
    ),
    target_fixture="first",
)
def emptied_before_the_new_names(machine: Machine, held: Quarantine, name: str) -> list[Reclaimed]:
    emptied_and_gone(machine, held, name)
    # Its record, as such a sift wrote it. That is the only place its names are left,
    # because Finder emptied the Trash.
    lines = json.loads(held.record_path.read_bytes())
    for line in lines:
        top, *below = Path(line["held_at"]).relative_to(held.root).parts
        number, dash, rest = top.partition("-")
        line["held_at"] = str(held.root.joinpath(f"{int(number) % 10_000:04d}{dash}{rest}", *below))
    held.record_path.write_text(json.dumps(lines))
    return held.held()


@given(
    parsers.parse("an older sift moved {name}, and then the Trash was emptied in Finder"),
    target_fixture="first",
)
def older_moved_and_gone(
    machine: Machine, held: Quarantine, older: OlderQuarantine, name: str
) -> list[OlderReclaimed]:
    path, _ = _thing(machine, name)
    moved = older.reclaim(path).moved
    assert len(moved) == 1
    _empty_the_trash(held)
    return moved


@given('I emptied "Library/Caches"')
def emptied_caches(machine: Machine, held: Quarantine) -> None:
    assert held.reclaim(machine.path("Library/Caches")).moved


@dataclass(frozen=True)
class Second:
    """The thing that moved after the Trash was emptied."""

    path: Path
    before: dict[str, Any]
    held_at: Path
    about_the_record: list[str] = field(default_factory=list)


@when(parsers.re("I empty (?P<name>the (?!basket).*)"), target_fixture="second")
def empty_the_second(machine: Machine, held: Quarantine, name: str) -> Second:
    path, part = _thing(machine, name)
    before = layout(path)
    receipt = held.reclaim(path, part=part)
    assert len(receipt.moved) == (2 if part else 1)
    return Second(path, before, receipt.moved[0].held_at, receipt.about_the_record)


@then("it gets a new name in the Trash")
def a_new_name(held: Quarantine, first: list[Reclaimed], second: Second) -> None:
    names = [line.held_at.relative_to(held.root).parts[0] for line in first]
    given = second.held_at.relative_to(held.root).parts[0]
    assert given.lower() not in {name.lower() for name in names}


@then("it gets a new name in the Trash, one that an older sift never gives")
def a_name_no_older_sift_gives(held: Quarantine, first: list[Reclaimed], second: Second) -> None:
    a_new_name(held, first, second)
    given = second.held_at.relative_to(held.root).parts[0]
    # Every name the older sift's _free_slot can give, so also every one its record holds.
    older_gives = {f"{index:04d}-{second.path.name}".lower() for index in range(10_000)}
    assert given.lower() not in older_gives


@then("the second is back in its own place, and nothing is in the place of the first")
def second_back_first_nowhere(second: Second, first: list[Reclaimed]) -> None:
    assert layout(second.path) == second.before
    assert [line.original for line in first if os.path.lexists(line.original)] == []


@then("the answer says once that the first is gone")
def says_once_that_it_is_gone(held: Quarantine, first: list[Reclaimed], undone: Receipt) -> None:
    for line in first:
        (why,) = _reasons_for(undone, line.original)
        assert "is not in the Trash" in why and why in undone.gone
    assert held.held() == []
    assert held.undo() == Receipt(), "it said it again"


@given(
    parsers.parse(
        "an older sift moved {name} to the same place, and a new one was made where that was"
    ),
    target_fixture="second",
)
def older_moved_the_second(
    machine: Machine, older: OlderQuarantine, first: list[Reclaimed], name: str
) -> Second:
    path, _ = _thing(machine, name)
    before = layout(path)
    (moved,) = older.reclaim(path).moved
    assert moved.held_at in (first[0].held_at, first[0].held_at.parent)
    path.mkdir()
    (path / "new.txt").write_text("made since then")
    return Second(path, before, moved.held_at)


@then("the second is still in the Trash, as it was moved, and nothing is in the place of the first")
def second_still_in_the_trash(second: Second, first: list[Reclaimed], held: Quarantine) -> None:
    assert _layout_of(second.held_at) == second.before
    assert [line.original for line in first if os.path.lexists(line.original)] == []
    assert (second.path / "new.txt").read_text() == "made since then"
    assert second.path in {line.original for line in held.held()}


@then("the answer says that something else is where the first was in the Trash")
def says_something_else_is_there(undone: Receipt, first: list[Reclaimed], held: Quarantine) -> None:
    for line in first:
        (why,) = _reasons_for(undone, line.original)
        assert f"what is at {line.held_at} does not look like the thing sift moved" in why
    assert {line.original for line in first} <= {line.original for line in held.held()}


@when("the new one is put aside, and I undo", target_fixture="undone")
def new_one_put_aside(second: Second, held: Quarantine) -> Receipt:
    second.path.rename(second.path.with_name("put aside"))
    return held.undo()


@when("the older sift undoes what is in its own record")
def older_undoes(older: OlderQuarantine) -> None:
    older.undo()


@then("the second is in the Trash with its line, and nothing is in the place of the first")
def second_is_left_alone(second: Second, first: list[OlderReclaimed], held: Quarantine) -> None:
    assert _layout_of(second.held_at) == second.before
    assert [line.original for line in first if os.path.lexists(line.original)] == []
    assert {line.original: line.held_at for line in held.held()}[second.path] == second.held_at


@dataclass(frozen=True)
class SameName:
    """A thing of this sift, and one of the same name for an older sift."""

    ours: Path
    theirs: Path
    before: dict[Path, Any]


@given(
    parsers.parse(
        'a {kind} "{name}" in client-app for this sift, '
        "and one of the same name in another-app for an older sift"
    ),
    target_fixture="same_name",
)
def two_of_one_name(machine: Machine, kind: str, name: str) -> SameName:
    places = [machine.path(f"Sites/{project}/{name}") for project in ("client-app", "another-app")]
    for place in places:
        if not os.path.lexists(place):
            place.parent.mkdir(parents=True, exist_ok=True)
            if kind == "file":
                place.write_text(f"the {name} of {place.parent.name}")
            else:
                place.mkdir()
                (place / "own.txt").write_text(f"only in the {name} of {place.parent.name}")
        assert place.is_file() if kind == "file" else place.is_dir()
    return SameName(*places, before={place: layout(place) for place in places})


@when(
    "the older sift empties its own, and this sift empties its own just after the older one "
    "picked a name in the Trash"
)
def both_empty_at_once(held: Quarantine, older: OlderQuarantine, same_name: SameName) -> None:
    def this_sift_empties(_: dict[str, Any]) -> None:
        assert held.reclaim(same_name.ours).moved

    # Between its look at the name and its move, where the older sift takes no lock.
    meanwhile = EachTimeBefore(
        OlderQuarantine.reclaim,
        at="shutil.move(str(path), str(held_at))",
        meanwhile=this_sift_empties,
    )
    assert meanwhile.run(older.reclaim, same_name.theirs).moved
    assert meanwhile.arrivals == 1


def _own_lines(held: Quarantine, older: OlderQuarantine) -> dict[str, dict[Path, Path]]:
    """What each record names by itself. held() would also take in the older one."""
    ours = json.loads(held.record_path.read_bytes())
    return {
        "this sift": {Path(line["original"]): Path(line["held_at"]) for line in ours},
        "the older sift": {line.original: line.held_at for line in older.held()},
    }


@then("each is in the Trash where exactly one record names it, with what it held before")
def each_named_once(held: Quarantine, older: OlderQuarantine, same_name: SameName) -> None:
    lines = _own_lines(held, older)
    assert list(lines["this sift"]) == [same_name.ours]
    assert list(lines["the older sift"]) == [same_name.theirs]
    for record in lines.values():
        for original, held_at in record.items():
            assert not os.path.lexists(original)
            assert _layout_of(held_at) == same_name.before[original]


@then("no place in the Trash is named by both records")
def no_place_named_twice(held: Quarantine, older: OlderQuarantine) -> None:
    ours, theirs = (
        {held_at.relative_to(held.root).parts[0].lower() for held_at in record.values()}
        for record in _own_lines(held, older).values()
    )
    assert not ours & theirs


@when("each sift undoes what is in its own record", target_fixture="undone")
def each_undoes(held: Quarantine, older: OlderQuarantine) -> Receipt:
    older.undo()
    return held.undo()


@then("both are back in their own places, each with its own contents")
def both_back(same_name: SameName, undone: Receipt, held: Quarantine) -> None:
    assert undone.refused == undone.gone == []
    assert {place: _layout_of(place) for place in same_name.before} == same_name.before
    assert held.held() == []


@given("somebody put another node_modules in the same place in the Trash", target_fixture="other")
def somebody_put_another(first: list[Reclaimed]) -> dict[str, Any]:
    (first[0].held_at / "theirs").mkdir(parents=True)
    return layout(first[0].held_at)


@then("that other one is still in the Trash, and nothing is in the place of the first")
def other_one_is_still_there(first: list[Reclaimed], other: dict[str, Any]) -> None:
    assert _layout_of(first[0].held_at) == other
    assert not os.path.lexists(first[0].original)


@when("that other one is gone from the Trash, and I undo", target_fixture="undone")
def other_one_is_gone(held: Quarantine) -> Receipt:
    _empty_the_trash(held)
    return held.undo()


@given("a file in Downloads whose name is as long as this disk allows", target_fixture="long_name")
def file_with_a_long_name(machine: Machine) -> Path:
    small_enough_to_be_loose(machine.path("Downloads"))
    place = machine.path("Downloads") / ("n" * os.pathconf(machine.root, "PC_NAME_MAX"))
    place.write_text("the only copy")
    return place


@when("I take that file by itself", target_fixture="receipt")
def take_the_long_name(held: Quarantine, long_name: Path) -> Receipt:
    return held.reclaim(long_name)


@then("it never moved, and the receipt says that it has no safe place in the Trash")
def long_name_never_moved(receipt: Receipt, long_name: Path) -> None:
    _says_in_words(receipt, f"{long_name} has no safe place in the Trash")
    assert long_name.read_text() == "the only copy"


@when(
    "I take it as one of the loose files in Downloads, and undo",
    target_fixture="seen_in_trash",
)
def take_it_with_its_row(
    client: TestClient, held: Quarantine, long_name: Path
) -> tuple[Path, OpenPage]:
    page = OpenPage(client, held, long_name.parent)
    page.survey(judged=["loose files in Downloads"])
    page.put_row_in_basket("loose files in Downloads")
    assert page.empty().refused == []
    held_at = _lines(held)[long_name]
    assert held_at.read_text() == "the only copy"
    undone = page.undo()
    assert undone.refused == undone.gone == []
    return held_at, page


@then("it was in the Trash under its whole name, and it is back")
def long_name_is_back(seen_in_trash: tuple[Path, OpenPage], long_name: Path) -> None:
    held_at, page = seen_in_trash
    assert held_at.name == long_name.name
    assert layout(page.root) == page.before


# --------------------------------------------------------------------------- undo ----


@dataclass
class SinceThen:
    """The old node_modules, and what was made in its place."""

    place: Path
    old: dict[str, Any]
    held_at: Path
    made: dict[str, Any] = field(default_factory=dict)
    empty_folder: tuple[Any, ...] = ()
    caches: dict[str, Any] = field(default_factory=dict)
    caches_held_at: Path = Path()


@given(
    'I emptied "Library/Caches", and after that "Sites/client-app/node_modules"',
    target_fixture="since_then",
)
def emptied_both(machine: Machine, request: pytest.FixtureRequest) -> SinceThen:
    # A Trash like the real one, with the record elsewhere, or a Trash that nobody may
    # look into would hide the record too.
    machine.path(".Trash").mkdir()
    held: Quarantine = request.getfixturevalue("held")
    place = machine.path("Sites/client-app/node_modules")
    old, caches = layout(place), layout(machine.path("Library/Caches"))
    (moved_caches,) = held.reclaim(machine.path("Library/Caches")).moved
    (moved,) = held.reclaim(place).moved
    return SinceThen(place, old, moved.held_at, caches=caches, caches_held_at=moved_caches.held_at)


@given("since then nothing")
def since_then_nothing() -> None:
    """Named, because the table starts with it."""


@given("since then an empty node_modules folder was made")
def an_empty_one(since_then: SinceThen) -> None:
    since_then.place.mkdir()


@given("since then an empty one was made, and the old one was locked")
def an_empty_one_and_a_lock(since_then: SinceThen) -> Iterator[None]:
    _make_tagged_folder(since_then.place)
    since_then.empty_folder = _all_about(since_then.place)
    run("chflags", "uchg", since_then.held_at)
    yield
    run("chflags", "nouchg", since_then.held_at)


@given("since then npm install made a new node_modules")
def a_new_one(since_then: SinceThen) -> None:
    (since_then.place / "react").mkdir(parents=True)
    (since_then.place / "react/index.js").write_text("the new one")
    since_then.made = layout(since_then.place)


@given("since then a file called node_modules was made")
def a_file_there(since_then: SinceThen) -> None:
    since_then.place.write_text("a file")
    since_then.made = layout(since_then.place)


@given("since then a link to nowhere called node_modules was made")
def a_link_to_nowhere_there(since_then: SinceThen) -> None:
    since_then.place.symlink_to("nowhere")
    since_then.made = layout(since_then.place)


@given("since then a file called client-app took its folder's place")
def a_file_for_the_folder(since_then: SinceThen) -> Iterator[None]:
    folder = since_then.place.parent
    folder.rename(folder.with_name("put aside"))
    folder.write_text("a file")
    yield
    assert folder.read_text() == "a file"


@given(parsers.parse("since then nobody may {do_what}"))
def nobody_may(machine: Machine, do_what: str) -> Iterator[None]:
    folder, mode = {
        "look into client-app": (machine.path("Sites/client-app"), 0o000),
        "change client-app": (machine.path("Sites/client-app"), 0o555),
        "look into the Trash": (machine.path(".Trash"), 0o000),
    }[do_what]
    folder.chmod(mode)
    yield
    folder.chmod(0o755)


@given("since then node_modules was deleted from the Trash in Finder")
def deleted_from_the_trash(since_then: SinceThen) -> None:
    shutil.rmtree(since_then.held_at)


@given("since then the same, and npm install made a new one")
def deleted_and_a_new_one(since_then: SinceThen) -> None:
    deleted_from_the_trash(since_then)
    a_new_one(since_then)


def _layout_of(place: Path) -> dict[str, Any] | None:
    return layout(place) if os.path.lexists(place) else None


@pytest.fixture
def open_again(undone: Receipt, machine: Machine) -> None:
    """After undo has seen it closed, what is in there has to be seen all the same."""
    for folder in ("Sites/client-app", ".Trash"):
        machine.path(folder).chmod(0o755)


@then(parsers.parse("the old node_modules is {where}, and its line is {line}"))
def old_one_is(
    since_then: SinceThen, held: Quarantine, open_again: None, where: str, line: str
) -> None:
    it = since_then
    assert (_layout_of(it.place) == it.old) == (where == "back")
    assert _layout_of(it.held_at) == (it.old if where == "still in the Trash" else None)
    assert (it.place in _lines(held)) == (line == "kept")


@then("no file or link that was made there since then is lost")
def nothing_made_since_is_lost(since_then: SinceThen) -> None:
    if since_then.made:
        assert layout(since_then.place) == since_then.made


@then("an empty folder that did not make room is as it was made")
def empty_folder_is_as_made(since_then: SinceThen) -> None:
    if since_then.empty_folder:
        assert _all_about(since_then.place) == since_then.empty_folder


def _make_tagged_folder(place: Path) -> None:
    place.mkdir(mode=0o700)
    run("xattr", "-w", "com.apple.metadata:_kMDItemUserTags", "Red", place)


def _all_about(place: Path) -> tuple[Any, ...]:
    """What is there, who may look into it, and its Finder tag."""
    tag = subprocess.run(["xattr", "-l", place], check=True, capture_output=True).stdout
    return layout(place), place.stat().st_mode, tag


WORDS = {
    "that something is in its place": "stayed in the Trash, because something is in its place.",
    "that sift cannot tell what is in its place": (
        "stayed in the Trash, because sift cannot tell what is in its place."
    ),
    "that it could not be moved back": "stayed in the Trash, because it could not be moved back: ",
    "that sift cannot look into the Trash": (
        "was not put back, because sift cannot look into the Trash at "
    ),
    "once, that it is no longer in the Trash": (
        "is not in the Trash, and nothing is in its old place, "
    ),
    "once, that it is gone and a new one is in place": (
        "is not in the Trash, and something is in its old place, "
    ),
}


@then(parsers.re(f"the answer says (?P<what_i_read>that it is back|{'|'.join(WORDS)})"))
def the_answer_says(
    since_then: SinceThen, undone: Receipt, held: Quarantine, what_i_read: str
) -> None:
    if what_i_read == "that it is back":
        assert since_then.place in [line.original for line in undone.moved]
        assert undone.refused == undone.gone == []
        return
    (why,) = _reasons_for(undone, since_then.place)
    assert why.startswith(f"{since_then.place} {WORDS[what_i_read]}")
    assert (why in undone.gone) == what_i_read.startswith("once, ")
    assert since_then.place not in [line.original for line in undone.moved]
    if what_i_read.startswith("once"):
        assert held.undo() == Receipt(), "it said it again"


@then(parsers.re('"Library/Caches" is (?P<caches>back|still in the Trash)'))
def caches_are(
    machine: Machine,
    since_then: SinceThen,
    undone: Receipt,
    held: Quarantine,
    open_again: None,
    caches: str,
) -> None:
    place = machine.path("Library/Caches")
    back = caches == "back"
    assert _layout_of(place) == (since_then.caches if back else None)
    assert _layout_of(since_then.caches_held_at) == (None if back else since_then.caches)
    assert (place in _lines(held)) != back
    assert (place in [line.original for line in undone.moved]) == back


@given(
    parsers.re('(?P<a_sift>this sift|an older sift) moved "(?P<thing>[^"]*)" to the Trash'),
    target_fixture="moved_away",
)
def a_sift_moved(
    machine: Machine, held: Quarantine, older: OlderQuarantine, a_sift: str, thing: str
) -> SinceThen:
    place = machine.path(thing)
    old = layout(place)
    which: Any = {"this sift": held, "an older sift": older}[a_sift]
    (moved,) = which.reclaim(place).moved
    return SinceThen(place, old, moved.held_at)


@given(
    parsers.parse('after that "{above}" was put aside, with a link to another folder in its place'),
    target_fixture="another_folder",
)
def folder_above_became_a_link(machine: Machine, moved_away: SinceThen, above: str) -> Path:
    another = machine.path("Archive/another")
    inside = moved_away.place.parent.relative_to(machine.path(above))
    (another / inside).mkdir(parents=True)
    machine.path(above).rename(machine.path("put aside"))
    machine.path(above).symlink_to(another)
    return another / inside


@then("nothing is in that other folder")
def nothing_in_the_other_folder(another_folder: Path) -> None:
    assert list(another_folder.iterdir()) == []


@then("the thing is still in the Trash with its line, and the answer says why")
def thing_is_still_in_the_trash(moved_away: SinceThen, held: Quarantine, undone: Receipt) -> None:
    assert layout(moved_away.held_at) == moved_away.old
    assert _lines(held) == {moved_away.place: moved_away.held_at}
    (why,) = _reasons_for(undone, moved_away.place)
    assert "stayed in the Trash" in why and str(moved_away.place.parent) in why


@then("the thing is still in the Trash with its line, because something is in its place")
def thing_is_still_there_because(moved_away: SinceThen, held: Quarantine, undone: Receipt) -> None:
    thing_is_still_in_the_trash(moved_away, held, undone)
    assert undone.refused == [f"{moved_away.place} {WORDS['that something is in its place']}"]


@when(
    parsers.parse('the link is gone, "{above}" is back in its place, and I undo'),
    target_fixture="undone",
)
def folder_above_is_back(machine: Machine, held: Quarantine, above: str) -> Receipt:
    machine.path(above).rename(machine.path("the link"))
    machine.path("put aside").rename(machine.path(above))
    return held.undo()


@then("the thing is back where it was")
def thing_is_back(moved_away: SinceThen, held: Quarantine, undone: Receipt) -> None:
    assert undone.refused == undone.gone == []
    assert layout(moved_away.place) == moved_away.old
    assert held.held() == []


# ------------------------------------------------------- a record that lags behind ----


@pytest.fixture
def record_disk(tmp_path_factory: pytest.TempPathFactory, empty_disk: Path) -> Iterator[Path]:
    disk = tmp_path_factory.mktemp("small") / "disk"
    with _mounted(empty_disk, disk):
        yield disk


def _fill(disk: Path, leaving: int) -> None:
    """Use up all room on *disk* but about this much."""
    filler = disk / "everything else"
    with open(filler, "wb", buffering=0) as file, suppress(OSError):
        while file.write(b"x" * KB):
            pass
    os.truncate(filler, filler.stat().st_size - leaving)


@given(
    "the record is on a small disk, with room for one more record of 400 files, and not for two",
    target_fixture="held",
)
def room_for_one_more_record(machine: Machine, record_disk: Path) -> Quarantine:
    held = Quarantine(machine.path("Trash of its own"), record=record_disk / "record.json")
    _fill(record_disk, leaving=ROOM)
    return held


ROOM = 320 * KB
"""More than a record of 400 files takes, and less than two. The step that empties checks it."""


@given("a row of 400 files, one of them locked", target_fixture="row_of_400")
def row_with_a_locked_file(machine: Machine) -> Iterator[Path]:
    only_on_a_mac("only macOS can lock a file in Finder")
    folder = machine.path("Reports")
    folder.mkdir()
    for number in range(400):
        (folder / f"report-{number:03d}.txt").write_text(f"the only copy of {number}")
    locked = folder / "report-200.txt"
    run("chflags", "uchg", locked)
    yield locked
    run("chflags", "nouchg", locked)


@when(
    'I empty that row, and with it "client-app" and the "node_modules" in it',
    target_fixture="before",
)
def empty_that_row(machine: Machine, held: Quarantine, row_of_400: Path) -> dict[str, Any]:
    project = machine.path("Sites/client-app")
    before = {**layout(row_of_400.parent), **layout(project)}
    part = Part(covered_files=sorted(row_of_400.parent.iterdir()))
    receipt = held.reclaim_all(
        [
            Wanted(path=row_of_400.parent, part=part),
            Wanted(path=project),
            Wanted(path=project / "node_modules"),
        ]
    )
    assert len(receipt.moved) == 400
    # And not node_modules, which went with client-app.
    assert receipt.refused == [f"{row_of_400} is locked, so it stayed where it is."]
    assert held.record_path.stat().st_size < ROOM < 2 * held.record_path.stat().st_size
    return before


@then("the record still names the locked file, because it could not be written again")
def record_still_names_it(held: Quarantine, row_of_400: Path) -> None:
    assert len(held.held()) == 402
    assert row_of_400 in _lines(held)


@then("everything is in its own place, and the answer says what never left by itself")
def everything_in_its_place(
    machine: Machine, row_of_400: Path, before: dict[str, Any], undone: Receipt
) -> None:
    project = machine.path("Sites/client-app")
    assert {**layout(row_of_400.parent), **layout(project)} == before
    assert undone.refused == undone.gone == []
    assert len(undone.moved) == 400
    assert set(undone.already_back) == {row_of_400, project / "node_modules"}


@given(
    'the record is on a small disk, and I emptied "Library/Caches"',
    target_fixture="held",
)
def caches_with_a_record_elsewhere(machine: Machine, record_disk: Path) -> Quarantine:
    held = Quarantine(machine.path("Trash of its own"), record=record_disk / "record.json")
    assert held.reclaim(machine.path("Library/Caches")).moved
    return held


@given("after that the disk is full")
def disk_is_full(record_disk: Path) -> None:
    _fill(record_disk, leaving=0)


@when(
    'there is room again, I empty "Library/Caches" again, and a new one is made in its place',
    target_fixture="since_then",
)
def room_again(machine: Machine, held: Quarantine, record_disk: Path) -> SinceThen:
    place = machine.path("Library/Caches")
    assert place in _lines(held), "the record was written, so this would prove nothing"
    os.truncate(record_disk / "everything else", 0)
    old = layout(place)
    (moved,) = held.reclaim(place).moved
    (place / "new").mkdir(parents=True)
    return SinceThen(place, old, moved.held_at, made=layout(place))


@then(
    'the answer says only that "Library/Caches" stayed in the Trash, '
    "because something is in its place"
)
def says_only_that_it_stayed(since_then: SinceThen, undone: Receipt) -> None:
    assert undone.gone == []
    (why,) = undone.refused
    assert why.startswith(f"{since_then.place} {WORDS['that something is in its place']}")
    assert undone.moved == [] and undone.already_back == []


@then("it is still in the Trash with its line, and so is its place")
def still_with_its_line(since_then: SinceThen, held: Quarantine) -> None:
    assert layout(since_then.held_at) == since_then.old
    assert layout(since_then.place) == since_then.made
    assert _lines(held) == {since_then.place: since_then.held_at}


@given(
    "a folder with 5,000 files, and sift's own record in the survey",
    target_fixture="held",
)
def folder_and_record(machine: Machine, tmp_path_factory: pytest.TempPathFactory) -> Quarantine:
    ours = machine.path(".sift")
    for number in range(5000):
        # Each in a folder of its own, so it still measures while the other sift goes on.
        own_folder = machine.path("Big") / f"{number:04d}"
        own_folder.mkdir(parents=True)
        (own_folder / "photo.txt").write_text("the only copy")
    machine.path("Small").mkdir()
    for number in range(150):
        (machine.path("Small") / f"{number:04d}.txt").write_text("the only copy")
    held = Quarantine(machine.path(".Trash"), record=ours / "record.json")
    assert held.reclaim(machine.path("Library/Caches")).moved
    return held


@when("I take both, while another sift empties one thing after the other", target_fixture="receipt")
def take_both_meanwhile(machine: Machine, held: Quarantine) -> Receipt:
    other = Quarantine(held.root, record=held.record_path)
    small = sorted(machine.path("Small").iterdir())

    def empty(things: list[Path]) -> None:
        for thing in things:
            assert other.reclaim(thing).moved

    both = [Wanted(path=machine.path("Big")), Wanted(path=held.record_path)]
    # It measures the folder before it looks at the record, so the record it looks at is
    # the one the other sift has just put in place of the one it knew.
    measuring = StopAt(size_of)
    with ThreadPoolExecutor() as pool:
        taking_both = pool.submit(measuring.run, held.reclaim_all, both)
        try:
            measuring.until_it_arrives(taking_both)
            pool.submit(empty, small[:1]).result(timeout=60)
        finally:
            measuring.go_on()
        pool.submit(empty, small[1:]).result(timeout=60)
        receipt = taking_both.result(timeout=60)
    _, after_caches, *_ = [line.original for line in held.held()]
    assert after_caches == small[0], "nobody replaced the record meanwhile"
    return receipt


@then("the record never moved, and the receipt says that it holds sift's own record")
def record_never_moved(held: Quarantine, receipt: Receipt) -> None:
    assert [why for why in receipt.refused if "holds sift's own record" in why] == [
        f"{held.record_path} holds sift's own record, so it stayed where it is."
    ]
    assert held.record_path not in [line.original for line in receipt.moved]


@then("the folder and all the other things are in the Trash, each with its line")
def all_the_others_are_held(machine: Machine, held: Quarantine) -> None:
    lines = _lines(held)
    assert set(lines) == {
        machine.path("Library/Caches"),
        machine.path("Big"),
        *(machine.path("Small") / f"{number:04d}.txt" for number in range(150)),
    }
    assert all(held_at.exists() for held_at in lines.values())


@pytest.fixture
def project_before(machine: Machine) -> dict[str, Any]:
    return layout(machine.path("Sites/client-app"))


@given(
    parsers.re('I emptied "(?P<inner>[^"]*node_modules)"(?P<and_then>, and Finder put it back|)'),
    target_fixture="inner",
)
def emptied_inner(
    machine: Machine, held: Quarantine, project_before: dict[str, Any], inner: str, and_then: str
) -> Reclaimed:
    if "Client-App" in inner:
        only_on_a_mac("elsewhere that is another folder than client-app")
    (moved,) = held.reclaim(machine.path(inner)).moved
    if and_then:
        moved.held_at.rename(moved.original)
    return moved


@given('after that I emptied all of "client-app"', target_fixture="second")
def emptied_outer(machine: Machine, held: Quarantine, project_before: dict[str, Any]) -> Second:
    project = machine.path("Sites/client-app")
    (moved,) = held.reclaim(project).moved
    return Second(project, project_before, moved.held_at)


@given('somebody made a new "client-app" in its place', target_fixture="made")
def a_new_client_app(second: Second) -> dict[str, Any]:
    second.path.mkdir()
    (second.path / "new.txt").write_text("made since then")
    return layout(second.path)


@then("the new one is as it was made, and all that was taken is in the Trash with its line")
def new_one_is_as_made(
    second: Second, inner: Reclaimed, held: Quarantine, made: dict[str, Any]
) -> None:
    assert layout(second.path) == made
    assert _lines(held) == {second.path: second.held_at, inner.original: inner.held_at}
    in_the_trash = (inner.held_at / "react", second.held_at / "node_modules/react")
    assert [place.exists() for place in in_the_trash].count(True) == 1


@then('the answer says that "node_modules" waits for "client-app"')
def says_that_it_waits(second: Second, inner: Reclaimed, undone: Receipt) -> None:
    (why,) = _reasons_for(undone, inner.original)
    assert f"was not put back, because {second.path} is not back yet" in why


@then('the old "client-app" is back with its "node_modules" in it')
def old_one_is_back(second: Second, held: Quarantine, undone: Receipt) -> None:
    assert undone.refused == undone.gone == []
    assert layout(second.path) == second.before
    assert held.held() == []


@given(
    "after that a folder with a Finder tag was made in its place, with nothing in it",
    target_fixture="tagged",
)
def tagged_folder_in_its_place(moved_away: SinceThen) -> tuple[Any, ...]:
    _make_tagged_folder(moved_away.place)
    return _all_about(moved_away.place)


@then("that folder is as it was made")
def tagged_folder_is_as_made(moved_away: SinceThen, tagged: tuple[Any, ...]) -> None:
    assert _all_about(moved_away.place) == tagged


@when("that folder is put aside, and I undo", target_fixture="undone")
def tagged_folder_put_aside(moved_away: SinceThen, held: Quarantine) -> Receipt:
    moved_away.place.rename(moved_away.place.with_name("put aside"))
    return held.undo()


@given(
    'a private folder "Documents/letters", and I emptied "drafts" out of it',
    target_fixture="drafts",
)
def drafts_out_of_a_private_folder(machine: Machine, held: Quarantine) -> Reclaimed:
    drafts = machine.path("Documents/letters/drafts")
    drafts.mkdir(parents=True)
    drafts.parent.chmod(0o700)
    (moved,) = held.reclaim(drafts).moved
    return moved


@given("after that the private folder was deleted")
def private_folder_was_deleted(drafts: Reclaimed) -> None:
    drafts.original.parent.rmdir()


@then('"drafts" is back, and still nobody else may look into "letters"')
def drafts_are_back_in_private(drafts: Reclaimed, undone: Receipt) -> None:
    assert undone.refused == undone.gone == [] and drafts.original.is_dir()
    assert stat.S_IMODE(drafts.original.parent.stat().st_mode) == 0o700


@given(
    "a USB stick with an empty file, and a Trash of its own on it",
    target_fixture="held",
)
def stick_with_an_empty_file(machine: Machine) -> Iterator[Quarantine]:
    # exFAT is what most sticks have, and it has no number of its own for an empty file.
    stick = machine.path("USB stick")
    with _mounted(_disk_image(machine.root / "exfat.dmg", "ExFAT"), stick):
        (stick / "empty.txt").touch()
        # The record stays off the stick, because there macOS puts a file of its own beside
        # each file it writes.
        yield Quarantine(stick / "Trash", record=machine.path(".sift") / "record.json")


@when("I take that file from the stick, and undo", target_fixture="undone")
def take_from_the_stick(machine: Machine, held: Quarantine) -> Receipt:
    place = machine.path("USB stick/empty.txt")
    was = place.lstat().st_ino
    (moved,) = held.reclaim(place).moved
    assert moved.held_at.lstat().st_ino != was, "it kept its number, so this proves nothing"
    return held.undo()


@then("it is back, and quarantine is empty")
def empty_file_is_back(machine: Machine, held: Quarantine, undone: Receipt) -> None:
    assert undone.refused == undone.gone == []
    assert machine.path("USB stick/empty.txt").exists()
    quarantine_is_empty(held)


@given(
    "I emptied a file that has a second name, and the second name was put in its old place",
    target_fixture="twice",
)
def emptied_a_file_with_two_names(machine: Machine, held: Quarantine) -> list[Reclaimed]:
    place, second_name = machine.path("Downloads/letter.txt"), machine.path("Downloads/copy.txt")
    place.write_text("the only copy")
    os.link(place, second_name)
    moved = held.reclaim(place).moved
    second_name.rename(place)
    return moved


@given("I emptied that too, so one file is in the Trash twice")
def emptied_that_too(held: Quarantine, twice: list[Reclaimed]) -> None:
    twice += held.reclaim(twice[0].original).moved
    assert len({line.held_at for line in twice}) == 2
    assert len({line.held_at.lstat().st_ino for line in twice}) == 1


@then("one of them is in the old place")
def one_is_back(twice: list[Reclaimed], undone: Receipt) -> None:
    assert twice[0].original.read_text() == "the only copy"
    assert [line.held_at for line in undone.moved] == [twice[1].held_at]


@then("the other is still in the Trash with its line, because something is in its place")
def the_other_keeps_its_line(twice: list[Reclaimed], held: Quarantine, undone: Receipt) -> None:
    assert twice[0].held_at.exists()
    assert _lines(held) == {twice[0].original: twice[0].held_at}
    assert undone.gone == []
    (why,) = undone.refused
    assert why == f"{twice[0].original} {WORDS['that something is in its place']}"


@given(
    'a USB stick that tells capitals apart, with a folder "App" and a locked folder "app"',
    target_fixture="held",
)
def stick_that_tells_capitals_apart(machine: Machine) -> Iterator[Quarantine]:
    stick = machine.path("USB stick")
    with _mounted(_disk_image(machine.root / "capitals.dmg", "HFSX"), stick):
        for name in ("App", "app"):
            (stick / name).mkdir()
            (stick / name / "notes.txt").write_text(f"the only copy in {name}")
        run("chflags", "uchg", stick / "app")
        yield Quarantine(stick / "Trash", record=machine.path(".sift") / "record.json")


@when("I empty both", target_fixture="receipt")
def empty_both(machine: Machine, held: Quarantine) -> Receipt:
    stick = machine.path("USB stick")
    return held.reclaim_all([Wanted(path=stick / name) for name in ("App", "app")])


@then('the answer says that 1 thing moved and 1 stayed, and gives a reason for "app"')
def says_that_app_stayed(machine: Machine, receipt: Receipt) -> None:
    stick = machine.path("USB stick")
    assert [line.original for line in receipt.moved] == [stick / "App"]
    assert (receipt.rows.moved, receipt.rows.stayed) == (1, 1)
    assert receipt.refused == [f"{stick / 'app'} is locked, so it stayed where it is."]
    assert (stick / "app/notes.txt").read_text() == "the only copy in app"


@dataclass(frozen=True)
class Stick:
    place: Path
    image: Path

    def plug_in(self) -> None:
        run("hdiutil", "attach", self.image, "-nobrowse", "-mountpoint", self.place)

    def pull_out(self) -> None:
        run("hdiutil", "detach", "-force", self.place)


@given("I emptied a photo on a USB stick that has a Trash of its own", target_fixture="held")
def photo_on_a_stick(machine: Machine, stick: Stick) -> Quarantine:
    (stick.place / "beach.jpg").write_text("the only copy")
    held = Quarantine(stick.place / "Trash", record=machine.path(".sift") / "record.json")
    assert held.reclaim(stick.place / "beach.jpg").moved
    return held


@pytest.fixture
def stick(machine: Machine, empty_disk: Path) -> Iterator[Stick]:
    stick = Stick(machine.path("USB stick"), machine.path("stick.dmg"))
    shutil.copyfile(empty_disk, stick.image)
    stick.plug_in()
    yield stick
    if stick.place.is_mount():
        stick.pull_out()


@when("the stick is out, and I undo", target_fixture="undone")
def stick_is_out(stick: Stick, held: Quarantine) -> Receipt:
    stick.pull_out()
    assert not held.root.exists()
    return held.undo()


@then("the photo still has its line, and the answer says that sift cannot look into the Trash")
def photo_keeps_its_line(stick: Stick, held: Quarantine, undone: Receipt) -> None:
    photo = stick.place / "beach.jpg"
    assert undone.gone == []
    (why,) = undone.refused
    assert why.startswith(f"{photo} {WORDS['that sift cannot look into the Trash']}")
    assert set(_lines(held)) == {photo}


@when("the stick is in again, and I undo", target_fixture="undone")
def stick_is_in_again(stick: Stick, held: Quarantine) -> Receipt:
    stick.plug_in()
    return held.undo()


@then("the photo is back on the stick")
def photo_is_back(stick: Stick, held: Quarantine, undone: Receipt) -> None:
    assert undone.refused == undone.gone == []
    assert (stick.place / "beach.jpg").read_text() == "the only copy"
    assert held.held() == []


# ------------------------------------------- nothing is replaced in that very instant ----


def _save_only_if_free(place: Path, words: bytes) -> None:
    """Save as an app does that never replaces anything itself."""
    with place.open("xb") as file:
        file.write(words)


def _is_mine(place: Path, inode: int, words: bytes) -> bool:
    """Whether the very file is there, and not only one with the same words."""
    seen = place.lstat()
    return stat.S_ISREG(seen.st_mode) and seen.st_ino == inode and place.read_bytes() == words


@given("after that another file with words of its own was saved in its place")
def another_file_in_its_place(moved_away: SinceThen) -> None:
    _save_only_if_free(moved_away.place, b"saved by an app since then")


@then("that file still has its own words")
def that_file_has_its_words(moved_away: SinceThen) -> None:
    assert moved_away.place.read_bytes() == b"saved by an app since then"


@when("that file is put aside, and I undo", target_fixture="undone")
def that_file_put_aside(moved_away: SinceThen, held: Quarantine) -> Receipt:
    moved_away.place.rename(moved_away.place.with_name("put aside"))
    return held.undo()


@dataclass
class Race:
    """Loose files of mine, and what another program does just as sift moves them."""

    inodes: dict[Path, int]
    words: dict[Path, bytes]
    held_at: dict[Path, Path] = field(default_factory=dict)

    theirs: dict[Path, bytes] = field(default_factory=dict)
    """What the other program saved, by where it saved it."""

    first_at: dict[Path, Path] = field(default_factory=dict)
    """Each file of mine where the other program was first, and where that was."""

    @property
    def every_second(self) -> list[Path]:
        return sorted(self.words)[1::2]

    def others(self) -> list[Path]:
        return [place for place in self.words if place not in self.first_at]


@given(
    parsers.re(r"6 loose files in Downloads, (?P<how>and I emptied them|each picked by itself)"),
    target_fixture="race",
)
def six_loose_files(machine: Machine, held: Quarantine, how: str) -> Race:
    race = Race({}, {})
    for number in range(6):
        place = machine.path(f"Downloads/notes-{number}.txt")
        race.words[place] = f"the only copy of notes {number}".encode()
        place.write_bytes(race.words[place])
        race.inodes[place] = place.lstat().st_ino
    if how == "and I emptied them":
        receipt = held.reclaim_all([Wanted(path=place) for place in race.words])
        race.held_at = {line.original: line.held_at for line in receipt.moved}
        assert set(race.held_at) == set(race.words)
    return race


@given(
    "an app that saves a new file in the place of every second one, "
    "each time just as Undo moves it back",
    target_fixture="other_program",
)
def app_that_saves_meanwhile(race: Race) -> EachTimeBefore:
    def save(held_there: dict[str, Any]) -> None:
        place = held_there["entry"].original
        if place in race.every_second:
            race.theirs[place] = f"what the app saved as {place.name}".encode()
            _save_only_if_free(place, race.theirs[place])
            race.first_at[place] = place

    return EachTimeBefore(_restore, at="(entry.held_at, entry.original)", meanwhile=save)


@when("I undo while that app runs", target_fixture="undone")
def undo_while_the_app_runs(held: Quarantine, other_program: EachTimeBefore) -> Receipt:
    undone = other_program.run(held.undo)
    assert other_program.arrivals == 6
    return undone


@then("every file that the app saved is still there, with what the app wrote")
def what_the_app_saved_is_there(race: Race) -> None:
    assert len(race.theirs) == 3
    for place, words in race.theirs.items():
        assert place.read_bytes() == words


@then(
    "where the app was first, the old file is still in the Trash with its line, "
    "and the answer says that something is in its place"
)
def old_files_still_held(race: Race, held: Quarantine, undone: Receipt) -> None:
    assert _lines(held) == {place: race.held_at[place] for place in race.first_at}
    for place in race.first_at:
        assert _is_mine(race.held_at[place], race.inodes[place], race.words[place])
    assert sorted(undone.refused) == sorted(
        f"{place} {WORDS['that something is in its place']}" for place in race.first_at
    )
    assert undone.gone == []


@then("every other file is back where it was")
def every_other_file_is_back(race: Race) -> None:
    assert len(race.others()) == 3
    for place in race.others():
        assert _is_mine(place, race.inodes[place], race.words[place])
        assert not race.held_at[place].exists()


@when("the app's files are put aside, and I undo", target_fixture="undone")
def apps_files_put_aside(race: Race, held: Quarantine) -> Receipt:
    for place in race.theirs:
        place.rename(place.with_name(f"{place.name} from the app"))
    return held.undo()


@then("all 6 files are back where they were, and quarantine is empty")
def all_six_are_back(race: Race, held: Quarantine, undone: Receipt) -> None:
    assert undone.refused == undone.gone == []
    for place in race.words:
        assert _is_mine(place, race.inodes[place], race.words[place])
    assert held.held() == []


@given(
    "somebody who puts a file of his own in the Trash under the name sift is about to use "
    "for every second one, each time just as sift moves it",
    target_fixture="other_program",
)
def somebody_puts_files_in_the_trash(race: Race) -> EachTimeBefore:
    def put(held_there: dict[str, Any]) -> None:
        line: Reclaimed = held_there["line"]
        if line.original in race.every_second:
            race.theirs[line.held_at] = f"his own file, as {line.held_at.name}".encode()
            _save_only_if_free(line.held_at, race.theirs[line.held_at])
            race.first_at[line.original] = line.held_at

    return EachTimeBefore(_rename, at="(item.thing, line.held_at)", meanwhile=put)


@when("I empty them while he does that", target_fixture="receipt")
def empty_while_he_does_that(
    race: Race, held: Quarantine, other_program: EachTimeBefore
) -> Receipt:
    receipt = other_program.run(held.reclaim_all, [Wanted(path=place) for place in race.words])
    assert other_program.arrivals == 6
    return receipt


@then("everything he put in the Trash is still there, with what he wrote")
def what_he_put_is_there(race: Race) -> None:
    assert len(race.theirs) == 3
    for place, words in race.theirs.items():
        assert place.read_bytes() == words


@then(
    "where he was first, my file never moved, has no line, and the receipt says that it "
    "has no safe place in the Trash"
)
def where_he_was_first(race: Race, held: Quarantine, receipt: Receipt) -> None:
    for place in race.first_at:
        assert _is_mine(place, race.inodes[place], race.words[place])
    assert not set(race.first_at) & set(_lines(held))
    assert sorted(receipt.refused) == sorted(
        f"{place} has no safe place in the Trash, so it stayed where it is."
        for place in race.first_at
    )


@then("every other file of mine is in the Trash with its line")
def every_other_file_held(race: Race, held: Quarantine) -> None:
    lines = _lines(held)
    assert len(race.others()) == 3
    assert set(lines) == set(race.others())
    for place in race.others():
        assert _is_mine(lines[place], race.inodes[place], race.words[place])
        assert not place.exists()


@then("every file of mine is in its old place, and everything he put in the Trash is still there")
def mine_back_and_his_kept(race: Race, held: Quarantine, undone: Receipt) -> None:
    assert undone.refused == undone.gone == []
    for place in race.words:
        assert _is_mine(place, race.inodes[place], race.words[place])
    what_he_put_is_there(race)
    assert held.held() == []


class AppInTheGap:
    """An app that saves a file at the target in the gap between a look and a plain rename.

    Both breakpoints above stop sift before it calls _rename_if_free, so the look that
    a disk without renamex_np falls back to refuses there too. Only this one tells the
    one-step rename from a look and a plain rename.
    """

    def __init__(self) -> None:
        self.saved: dict[Path, bytes] = {}
        self.breakpoint = EachTimeBefore(
            _rename_if_free, at="os.rename(source, target)", meanwhile=self._save
        )

    def _save(self, held_there: dict[str, Any]) -> None:
        target: Path = held_there["target"]
        self.saved[target] = f"what the app saved as {target.name}".encode()
        _save_only_if_free(target, self.saved[target])


@given(
    "an app that saves a file in its place just after a look finds the place free "
    "and before a plain rename",
    target_fixture="app_in_the_gap",
)
def app_in_the_gap() -> AppInTheGap:
    only_on_a_mac("only macOS has renamex_np, so elsewhere sift always looks first")
    return AppInTheGap()


@when("I undo while that app waits for the plain rename", target_fixture="undone")
def undo_while_the_app_waits(held: Quarantine, app_in_the_gap: AppInTheGap) -> Receipt:
    return app_in_the_gap.breakpoint.run(held.undo)


@then("whatever the app saved is still there, with what the app wrote")
def what_the_app_saved_in_the_gap(app_in_the_gap: AppInTheGap) -> None:
    for place, words in app_in_the_gap.saved.items():
        assert place.read_bytes() == words, f"sift replaced what the app saved at {place}"


@then("sift never took the look and the plain rename, and the thing is back where it was")
def never_took_the_plain_rename(
    app_in_the_gap: AppInTheGap, moved_away: SinceThen, held: Quarantine, undone: Receipt
) -> None:
    assert app_in_the_gap.breakpoint.arrivals == 0
    thing_is_back(moved_away, held, undone)
