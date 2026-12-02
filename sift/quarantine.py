"""Reclaiming space, reversibly.

Nothing here deletes. Reclaiming *moves* a path into the bin this machine already
has and records where it came from; :func:`undo` reads that record and puts it
back. Emptying the bin is a separate act the person performs — and because it is
their own Trash, they already know how, and already trust it.

The reason is the verdicts. A plan built partly from a model's judgement will
sometimes be wrong — two frontier models disagreed about whether a source
directory was disposable — so the operation the plan drives has to be one that
can be taken back.
"""

from __future__ import annotations

import errno
import json
import os
import platform
import stat
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from itertools import accumulate
from pathlib import Path

from pydantic import BaseModel, Field

from sift.models import Verdict

MANIFEST = "manifest.json"

OURS = Path.home() / ".sift"
"""Where the record lives when the bin is not ours to put files in."""


def native_bin() -> Path:
    """Where this machine already puts things on their way out.

    Using the desktop's own bin is what makes "we never delete, you do" true
    rather than a promise: the files land somewhere the person already knows how
    to inspect, restore from and empty, with no second bin to learn.

    Only macOS is native so far. The freedesktop spec needs a `.trashinfo`
    sidecar written per file for a Linux desktop to offer "restore", and there is
    no Linux catalog yet for anything to reach it with — a half-native bin, where
    files appear but cannot be put back, is worse than an honest one of our own.
    """
    # platform.system() rather than sys.platform: the type checker narrows the
    # latter to whatever it is running on and declares the other branch dead.
    if platform.system() == "Darwin":
        return Path.home() / ".Trash"
    return OURS / "quarantine"


class Reclaimed(BaseModel):
    """One thing moved, and where it came from."""

    original: Path
    held_at: Path
    size_bytes: int
    at: str

    verdict: Verdict | None = None
    """What it was judged to be at the moment it moved.

    Kept because the manifest is the record of what happened, and a list of paths
    with no verdicts gives you no way, weeks later, to tell which of them you
    would be sorry to lose."""


class Part(BaseModel):
    """What may go out of a folder that stays.

    Being a part is said by having one of these and not by what its lists hold. So
    when nothing in them is left to take, nothing moves, and never the whole folder.
    """

    covered_files: list[Path] = Field(default_factory=list)
    """Files the survey saw. Each goes only while it is still an ordinary file."""

    covered_folders: list[Path] = Field(default_factory=list)
    """Folders the survey saw, each going with everything in it."""

    opened_folders: list[Path] = Field(default_factory=list)
    """Folders that stay because something kept is below them. The survey never lists
    links, so the links lying directly in these are found when they are taken."""

    excluding: list[Path] = Field(default_factory=list)
    """What stays whatever it has become, also if it is a link by now."""


class Receipt(BaseModel):
    moved: list[Reclaimed] = Field(default_factory=list)
    freed_bytes: int = 0
    refused: list[str] = Field(default_factory=list)


class Quarantine:
    def __init__(self, root: Path, *, record: Path | None = None) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        # Kept out of the bin when the bin is the person's own: a manifest.json
        # sitting in their Trash is our clutter in their space, and it would be
        # emptied along with everything else exactly when undo still needs it.
        self.manifest_path = record or root / MANIFEST
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self._entries: list[Reclaimed] | None = None

    @classmethod
    def native(cls) -> Quarantine:
        """The bin this machine already has, with our record kept beside it."""
        return cls(native_bin(), record=OURS / MANIFEST)

    def held(self) -> list[Reclaimed]:
        if not self.manifest_path.exists():
            return []
        raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        return [Reclaimed.model_validate(entry) for entry in raw]

    def reclaim(
        self,
        path: Path,
        *,
        verdict: Verdict | None = None,
        part: Part | None = None,
        surveyed_folders: Sequence[Path] = (),
    ) -> Receipt:
        """Move *path* aside whole, or leave it whole and say why.

        With a *part*, the folder at *path* stays and only what the part names goes,
        each thing under the same rule and with its own line.

        When one of *surveyed_folders* is a link by now, *path* leads to somebody
        else's files and nothing goes.

        No verdict refuses anything. It travels with the move and onto the
        manifest so the receipt can say what each thing was, but it is not a gate:
        a tool that says no is a tool people route around, usually with rm, which
        has no undo. The judgement is there to inform the choice, not to make it.

        What can refuse is the disk. A rename either happens or does not. The
        usual fallback, copying and then deleting the original, can stop halfway
        with the files gone and nothing written down.
        """
        try:
            if seen_at(path) is None:
                return Receipt(refused=[f"{path} is not there"])
            if not _are_real_folders(surveyed_folders):
                return Receipt(refused=[_not_what_the_survey_saw(path)])
        except OSError as failure:
            return Receipt(refused=[_why_it_stayed(path, failure)])

        try:
            # Read before anything moves. Read afterwards, a record inside the
            # folder that just moved looks empty, and the next thing to be written
            # down would erase every older line.
            self._cached()
        except Exception:
            # Broken JSON is not an OSError, and leaves undo just as blind.
            return Receipt(
                refused=[
                    f"{path} stayed where it is, because sift's record at "
                    f"{self.manifest_path} could not be read."
                ]
            )

        if part is not None:
            return self._take_part(path, part, verdict)
        slot = self._free_slot(path)
        if slot is None:
            return Receipt(refused=[_no_safe_place(path)])
        return self._take(path, slot, verdict)

    def _take_part(self, folder: Path, part: Part, verdict: Verdict | None) -> Receipt:
        """Take what *part* names out of *folder*, into one new folder in the bin.

        The places inside it are kept, so it looks in the Trash as it did before.
        """
        slot = self._new_slot(folder)
        if slot is None:
            return Receipt(refused=[_no_safe_place(folder)])

        moved: list[Reclaimed] = []
        refused: list[str] = []
        not_needed = {slot}
        for thing, why_it_must_stay in _look_again(folder, part):
            if why_it_must_stay:
                refused.append(why_it_must_stay)
                continue
            held_at = slot / thing.relative_to(folder)
            outcome = self._take(thing, held_at, verdict)
            moved.extend(outcome.moved)
            refused.extend(outcome.refused)
            if outcome.refused:
                not_needed.add(held_at.parent)
        # Only at the end, so the folder made for this stays ours until then.
        for made in not_needed:
            self._remove_empty_folders(made)
        return Receipt(
            moved=moved, freed_bytes=sum(entry.size_bytes for entry in moved), refused=refused
        )

    def _take(self, path: Path, held_at: Path, verdict: Verdict | None) -> Receipt:
        """Rename one thing to *held_at* and write it down, or put it back."""
        already_written = self._cached()
        try:
            # Measured first, because a folder that cannot be measured must not
            # have moved by the time we find out.
            size_bytes = size_of(path)
            held_at.parent.mkdir(parents=True, exist_ok=True)
            # A rename replaces a file without asking.
            if seen_at(held_at) is not None:
                return Receipt(refused=[_no_safe_place(path)])
            os.rename(path, held_at)
        except OSError as failure:
            return Receipt(refused=[_why_it_stayed(path, failure)])

        entry = Reclaimed(
            original=path,
            held_at=held_at,
            size_bytes=size_bytes,
            at=datetime.now(UTC).isoformat(),
            verdict=verdict,
        )
        # The slot is already claimed on disk by the move itself, so the manifest
        # is the only thing that needs appending. Re-reading it per item turned a
        # basket of sixty into sixty read-and-rewrite cycles of a growing file.
        try:
            self._record([*already_written, entry])
        except Exception:
            # Any failure, not only the disk's: without its line undo cannot find it.
            return Receipt(refused=[_put_back(entry)])
        return Receipt(moved=[entry], freed_bytes=entry.size_bytes)

    def _cached(self) -> list[Reclaimed]:
        if self._entries is None:
            self._entries = self.held()
        return self._entries

    def undo(self) -> Receipt:
        """Put everything back where it came from, newest first.

        Nothing that is there now is replaced. What cannot go back stays in the bin
        and keeps its line, so it can still be put back later.

        The bin belongs to the person, so it can be emptied from under us between
        reclaiming and undoing. Anything whose bytes are gone is reported rather
        than skipped: a receipt that lists nothing reads as "all restored".
        """
        restored: list[Reclaimed] = []
        still_held: list[Reclaimed] = []
        refused: list[str] = []
        for entry in reversed(self.held()):
            try:
                emptied = seen_at(entry.held_at) is None
            except OSError:
                still_held.append(entry)
                refused.append(
                    f"{entry.original} was not put back, because sift cannot tell whether "
                    f"it is still in the Trash at {entry.held_at}."
                )
                continue
            if emptied:
                refused.append(f"{entry.original}: emptied from the bin before undo")
                continue
            why_not = _restore(entry)
            if why_not:
                still_held.append(entry)
                refused.append(why_not)
                continue
            restored.append(entry)
            self._remove_empty_folders(entry.held_at.parent)

        self._record(still_held[::-1])
        return Receipt(moved=restored, freed_bytes=0, refused=refused)

    def _slots(self, path: Path) -> Iterator[Path]:
        """The names *path* could have in the bin.

        Two directories can share a name — every node_modules does — so the slot
        is numbered rather than named after the source.
        """
        return (self.root / f"{index:04d}-{path.name}" for index in range(10_000))

    def _free_slot(self, path: Path) -> Path | None:
        """Somewhere in quarantine nothing already occupies, if there is such a place."""
        for slot in self._slots(path):
            try:
                if seen_at(slot) is None:
                    return slot
            except OSError:
                continue  # Cannot tell, which here has to mean taken.
        return None

    def _new_slot(self, folder: Path) -> Path | None:
        """A new folder in the bin, made by us, for a part of *folder*."""
        for slot in self._slots(folder):
            try:
                # Fails when anything is there, so it can never be somebody else's.
                # Private, because the folder these things come out of may be.
                slot.mkdir(mode=0o700)
                return slot
            except FileExistsError:
                continue
            except OSError:
                return None
        return None

    def _remove_empty_folders(self, folder: Path) -> None:
        """Remove *folder* and those above it, up to the bin, as long as they are empty.

        Only sift makes folders between the bin and a thing it holds. rmdir refuses a
        folder with anything in it, so nothing that holds something can go.
        """
        while self.root in folder.parents:
            try:
                folder.rmdir()
            except OSError:
                return
            folder = folder.parent

    def _record(self, entries: list[Reclaimed]) -> None:
        self.manifest_path.write_text(
            json.dumps([entry.model_dump(mode="json") for entry in entries], indent=2),
            encoding="utf-8",
        )
        # Remembered only once written, or a line that failed would be written
        # along with the next thing that moves.
        self._entries = list(entries)


def _put_back(entry: Reclaimed) -> str:
    """Undo a move that could not be written down, and say what happened."""
    try:
        if seen_at(entry.original) is None:
            os.rename(entry.held_at, entry.original)
            return (
                f"{entry.original} could not be written down in sift's record, so it was put back."
            )
    except OSError:
        pass  # Said below, the same as when something new is at the old place.
    return (
        f"{entry.original} could not be written down in sift's record, and could not "
        f"be put back either. It is in the Trash at {entry.held_at}."
    )


def _restore(entry: Reclaimed) -> str | None:
    """Put one thing back, or say why it stays in the bin."""
    try:
        there = seen_at(entry.original)
    except OSError:
        return (
            f"{entry.original} stayed in the Trash, because sift cannot tell whether "
            "its old place is free."
        )

    was_empty_folder = there is not None and _removed_empty_folder(entry.original, there)
    if there is not None and not was_empty_folder:
        return f"{entry.original} stayed in the Trash, because something is in its place."

    try:
        entry.original.parent.mkdir(parents=True, exist_ok=True)
        os.rename(entry.held_at, entry.original)
    except OSError as failure:
        if was_empty_folder:
            with suppress(OSError):
                entry.original.mkdir()
        return (
            f"{entry.original} stayed in the Trash, because it could not be moved back: "
            f"{failure.strerror}"
        )
    return None


def _removed_empty_folder(place: Path, there: os.stat_result) -> bool:
    """Make room where only an empty folder is. rmdir refuses anything else."""
    if not stat.S_ISDIR(there.st_mode):
        return False
    try:
        place.rmdir()
    except OSError:
        return False
    return True


def seen_at(place: Path) -> os.stat_result | None:
    """What is at *place* itself, or None when nothing is, not even a broken link.

    Never what a link there points to. Only "no such file" and "not a directory" mean
    that nothing is there. Any other error means that we cannot tell, and goes to the
    caller, because a wrong "nothing is there" ends in a lost file or a lost line.
    """
    try:
        return os.lstat(place)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _look_again(folder: Path, part: Part) -> Iterator[tuple[Path, str | None]]:
    """Each thing in *part*, with the reason it must stay if it has one.

    Asked one at a time, just before each is taken, because the survey can be old. A
    file may have become a link, and so may a folder above it, and then the same path
    leads to somebody else's files.
    """
    links, unreadable = _links_in(folder, part)
    yield from ((opened, reason) for opened, reason in unreadable)
    for link in links:
        yield link, _why_it_must_stay(folder, link, stat.S_ISLNK)
    for file in part.covered_files:
        if file not in links:
            yield file, _why_it_must_stay(folder, file, stat.S_ISREG)
    for inner in part.covered_folders:
        if inner not in links:
            yield inner, _why_it_must_stay(folder, inner, stat.S_ISDIR)


def _links_in(folder: Path, part: Part) -> tuple[set[Path], list[tuple[Path, str]]]:
    """The links lying directly in the opened folders, and the folders we cannot read."""
    links: set[Path] = set()
    unreadable: list[tuple[Path, str]] = []
    for opened in part.opened_folders:
        try:
            if _is_still_inside(folder, opened):
                with os.scandir(opened) as entries:
                    links.update(Path(entry.path) for entry in entries if entry.is_symlink())
        except OSError as failure:
            unreadable.append((opened, _why_it_stayed(opened, failure)))
    # A folder that was to stay, and is a link by now, stays as that link.
    return links - {*part.excluding, *part.opened_folders}, unreadable


def _why_it_must_stay(folder: Path, thing: Path, is_kind: Callable[[int], bool]) -> str | None:
    try:
        seen = seen_at(thing)
        if seen is None:
            return f"{thing} is not there"
        if is_kind(seen.st_mode) and _is_still_inside(folder, thing.parent):
            return None
    except OSError as failure:
        return _why_it_stayed(thing, failure)
    return _not_what_the_survey_saw(thing)


def _is_still_inside(folder: Path, inner: Path) -> bool:
    """Whether *inner* is reached from *folder* through real folders and no link."""
    return _are_real_folders(
        accumulate(inner.relative_to(folder).parts, Path.joinpath, initial=folder)
    )


def _are_real_folders(places: Iterable[Path]) -> bool:
    return all(
        (seen := seen_at(place)) is not None and stat.S_ISDIR(seen.st_mode) for place in places
    )


def _not_what_the_survey_saw(thing: Path) -> str:
    return f"{thing} is no longer what the survey saw, so it stayed where it is."


def _no_safe_place(path: Path) -> str:
    return f"{path} has no safe place in the Trash, so it stayed where it is."


def _why_it_stayed(path: Path, failure: OSError) -> str:
    """What the system refused, in words a person can act on."""
    if failure.errno == errno.EXDEV:
        return (
            f"{path} is on another disk. sift only moves things within one disk, "
            "so it stayed where it is."
        )
    if failure.errno == errno.EINVAL:
        return f"{path} cannot be moved into itself, so it stayed where it is."
    if failure.errno in (errno.EACCES, errno.EPERM):
        if _is_locked(path):
            return f"{path} is locked, so it stayed where it is."
        if not os.access(path.parent, os.W_OK):
            return f"{path} sits in a folder that cannot be changed, so it stayed where it is."
        return f"{path} is protected by macOS or by its own permissions, so it stayed where it is."
    return f"{path} could not be moved, so it stayed where it is: {failure.strerror}"


def _is_locked(path: Path) -> bool:
    """Whether this is locked in Finder, or by the system in the same way."""
    try:
        # Only macOS and the BSDs have these flags.
        flags = getattr(os.lstat(path), "st_flags", 0)
    except OSError:
        return False
    return bool(flags & (stat.UF_IMMUTABLE | stat.SF_IMMUTABLE))


def size_of(path: Path) -> int:
    """How many bytes the files here hold. A link counts for nothing, as in the survey."""
    top = seen_at(path)
    # Asked for first, because rglob would walk into what a link points to.
    places = path.rglob("*") if top and stat.S_ISDIR(top.st_mode) else iter([path])
    return sum(
        seen.st_size
        for seen in map(seen_at, places)
        if seen is not None and stat.S_ISREG(seen.st_mode)
    )
