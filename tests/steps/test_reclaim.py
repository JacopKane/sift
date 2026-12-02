"""Steps for tests/features/reclaim.feature.

Real moves on a real temp filesystem. Nothing here is simulated: if a scenario
passes, the bytes actually moved and actually came back.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from sift.models import ScanNode, Verdict
from sift.quarantine import Quarantine, Receipt, native_bin
from sift.survey import survey
from tests.machine import LOCKED, Machine

scenarios("reclaim.feature")


# ------------------------------------------- what keeps a thing from moving ----


@given("macOS lets nobody move or delete the Downloads folder itself")
def downloads_is_protected(machine: Machine) -> Iterator[None]:
    # The rule macOS itself puts on Downloads, Documents and the rest of the home
    # folders. It covers the folder and not what is inside, which is how a copy
    # followed by a delete could empty it.
    if platform.system() != "Darwin":
        pytest.skip("only macOS has the 'everyone deny delete' rule")
    downloads = machine.path("Downloads")
    _run("chmod", "+a", "everyone deny delete", downloads)
    yield
    _run("chmod", "-N", downloads)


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

    _run("hdiutil", "create", "-size", "5m", "-fs", "HFS+", "-volname", "stick", image)
    _run("hdiutil", "attach", image, "-nobrowse", "-mountpoint", stick)
    try:
        locked.parent.mkdir()
        for name in ("attic.jpg", "beach.jpg", "city.jpg"):
            (locked.parent / name).write_bytes(name.encode() * 1000)
        _run("chflags", "uchg", locked)
        # Surveyed again, because the stick was not plugged in the first time.
        yield _survey(machine)
    finally:
        _run("hdiutil", "detach", "-force", stick)
        # A copy that should not exist would be locked too, and pytest could then
        # never clear its old temp folders.
        _run("chflags", "-R", "nouchg", held.root)


@given("the Trash itself is in the survey", target_fixture="surveyed")
def trash_is_in_the_survey(machine: Machine) -> ScanNode:
    thrown_away = machine.path(".Trash/old-notes.txt")
    thrown_away.parent.mkdir()
    thrown_away.write_bytes(b"thrown away last week")
    return _survey(machine)


@given("a link in it points into a folder that nobody may read")
def link_into_an_unreadable_folder(machine: Machine) -> None:
    link = machine.path("Sites/client-app/node_modules/private")
    link.symlink_to(machine.path(LOCKED) / "secret.bin")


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


def _run(*command: str | Path) -> None:
    subprocess.run(command, check=True, capture_output=True)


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


@then("the receipt says in words that sift cannot take a part of a folder yet")
def receipt_says_no_parts_yet(receipt: Receipt) -> None:
    _says_in_words(receipt, "sift cannot take a part of a folder yet")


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
