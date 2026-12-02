"""Steps for tests/features/reclaim.feature.

Real moves on a real temp filesystem. Nothing here is simulated: if a scenario
passes, the bytes actually moved and actually came back.
"""

from __future__ import annotations

import os
import platform
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from sift.models import ScanNode, Verdict
from sift.quarantine import Quarantine, Receipt, native_bin
from sift.survey import survey
from tests.machine import KB, LOCKED, Machine
from tests.steps.conftest import (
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
    machine: Machine, held: Quarantine, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[ScanNode]:
    if shutil.which("hdiutil") is None:
        pytest.skip("hdiutil is missing, so there is no second disk to mount")
    image = tmp_path_factory.mktemp("stick") / "stick.dmg"
    stick = machine.path("USB stick")
    locked = stick / "old photos" / "beach.jpg"

    run("hdiutil", "create", "-size", "5m", "-fs", "HFS+", "-volname", "stick", image)
    run("hdiutil", "attach", image, "-nobrowse", "-mountpoint", stick)
    try:
        locked.parent.mkdir()
        for name in ("attic.jpg", "beach.jpg", "city.jpg"):
            (locked.parent / name).write_bytes(name.encode() * 1000)
        run("chflags", "uchg", locked)
        # Surveyed again, because the stick was not plugged in the first time.
        yield _survey(machine)
    finally:
        run("hdiutil", "detach", "-force", stick)
        # A copy that should not exist would be locked too, and pytest could then
        # never clear its old temp folders.
        run("chflags", "-R", "nouchg", held.root)


@given("the Trash itself is in the survey", target_fixture="surveyed")
def trash_is_in_the_survey(machine: Machine) -> ScanNode:
    thrown_away = machine.path(".Trash/old-notes.txt")
    thrown_away.parent.mkdir()
    thrown_away.write_bytes(b"thrown away last week")
    return _survey(machine)


@given("sift cannot write its record")
def record_cannot_be_written(held: Quarantine) -> None:
    held.manifest_path.write_text("[]", encoding="utf-8")
    held.manifest_path.chmod(0o444)


@given("it holds sift's own record", target_fixture="surveyed")
def it_holds_the_record(machine: Machine) -> ScanNode:
    # Written by an earlier sift, so the one under test starts without having read
    # it, and there is an older line to lose.
    earlier = Quarantine(machine.path(".Trash"), record=machine.path(".sift/manifest.json"))
    assert earlier.reclaim(machine.path("Sites/old-project/target")).moved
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
    assert [slot.name for slot in held.root.iterdir()] == ["manifest.json"]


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
    copies = [slot for slot in held.root.iterdir() if slot.name.endswith(f"-{taken.name}")]
    assert not copies, f"{taken} stayed, and {copies} is in the Trash as well"


@then("the record has no line for it")
def record_has_no_line(held: Quarantine, taken: Path) -> None:
    # What it would write next counts too. A line kept in memory for something
    # that stayed would reach the record with the next thing that moves.
    lines = [entry for entry in [*held.held(), *held._cached()] if entry.original == taken]
    assert not lines, f"{taken} never moved, and the record says it did"
    assert held._cached() == held.held(), "the next thing that moves would erase older lines"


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
