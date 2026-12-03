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
import fcntl
import json
import os
import platform
import stat
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import accumulate
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field

from sift.models import Verdict

RECORD = "record.json"

OLDER_RECORD = "manifest.json"
"""What sift wrote until now. Only read, because an older sift can still be writing it."""

LOCK = "record.lock"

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

    Kept because the record says what happened, and a list of paths
    with no verdicts gives you no way, weeks later, to tell which of them you
    would be sorry to lose."""

    emptying: str | None = None
    """Which emptying it moved in. An older sift did not write this down."""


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


class Wanted(BaseModel):
    """One thing the person chose, or the part of it that goes."""

    path: Path
    verdict: Verdict | None = None
    part: Part | None = None
    """What goes when the folder at *path* itself stays. None takes it whole."""

    was_type: int | None = None
    """The file type bits the survey saw at *path*, when it was no folder. Only a thing
    of that type goes."""

    surveyed_folders: list[Path] = Field(default_factory=list)
    """The folders the survey walked through to get to *path*, and *path* itself when it
    was one. None was a link then, except perhaps the one in *survey_top*."""

    survey_top: tuple[Path, Path] | None = None
    """The folder a person named for the survey, and where it led. It may be a link or
    lie below one."""


class Receipt(BaseModel):
    moved: list[Reclaimed] = Field(default_factory=list)
    freed_bytes: int = 0
    refused: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class _Ready:
    """One thing that may go, as far as could be told before the lock."""

    thing: Path
    wanted: Wanted
    size_bytes: int
    is_kind: Callable[[int], bool] | None
    """What it must still be. None for a folder taken whole, which is in the list of
    surveyed folders, and for a thing that no survey saw."""


class _CannotReadRecord(Exception):
    pass


class _CannotWriteRecord(Exception):
    pass


class Quarantine:
    """The bin, and the record of what is in it.

    The record is always ahead of the disk. A line is written before its thing moves,
    and leaves only after the thing is back. So when sift is killed at any moment, a
    line can be there for a thing that never moved, and never the other way round.
    """

    def __init__(self, root: Path, *, record: Path | None = None) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        # Kept out of the bin when the bin is the person's own: a record.json
        # sitting in their Trash is our clutter in their space, and it would be
        # emptied along with everything else exactly when undo still needs it.
        self.record_path = record or root / RECORD
        self.record_path.parent.mkdir(parents=True, exist_ok=True)
        self.older_record_path = self.record_path.with_name(OLDER_RECORD)
        self.lock_path = self.record_path.with_name(LOCK)

    @classmethod
    def native(cls) -> Quarantine:
        """The bin this machine already has, with our record kept beside it."""
        return cls(native_bin(), record=OURS / RECORD)

    def held(self) -> list[Reclaimed]:
        return self._read()[0]

    def reclaim(
        self,
        path: Path,
        *,
        verdict: Verdict | None = None,
        part: Part | None = None,
        surveyed_folders: Sequence[Path] = (),
    ) -> Receipt:
        """Move one thing aside. See :meth:`reclaim_all`."""
        return self.reclaim_all(
            [Wanted(path=path, verdict=verdict, part=part, surveyed_folders=list(surveyed_folders))]
        )

    def reclaim_all(self, chosen: Sequence[Wanted]) -> Receipt:
        """Move each thing aside whole, or leave it whole and say why.

        With a part, the folder stays and only what the part names goes, each thing
        under the same rule and with its own line.

        A surveyed link is followed while it leads where it did. When it leads elsewhere,
        or a folder between it and the thing is a link by now, the path leads to somebody
        else's files and nothing goes.

        One thing that stays does not strand the rest.

        No verdict refuses anything. It travels with the move and onto the
        record so the receipt can say what each thing was, but it is not a gate:
        a tool that says no is a tool people route around, usually with rm, which
        has no undo. The judgement is there to inform the choice, not to make it.

        What can refuse is the disk. A rename either happens or does not. The
        usual fallback, copying and then deleting the original, can stop halfway
        with the files gone and nothing written down.
        """
        try:
            places_of_the_record = self._places_of_the_record()
        except OSError:
            return Receipt(refused=[self._record_not_read(wanted.path) for wanted in chosen])

        # A folder before what is in it. The other way round both would move, and the
        # folder, measured while it still held the other, would count it again.
        outermost_first = sorted(chosen, key=lambda wanted: len(wanted.path.parts))
        # Measured before the lock, because a big folder can take minutes.
        looked_at = [
            found
            for wanted in outermost_first
            for found in _look_over(wanted, places_of_the_record)
        ]
        ready = [found for found in looked_at if isinstance(found, _Ready)]
        refused = [found for found in looked_at if isinstance(found, str)]
        if not ready:
            return Receipt(refused=refused)

        try:
            with self._nobody_else():
                outcome = self._write_down_and_move(ready)
        except _CannotReadRecord:
            why = self._record_not_read
        except _CannotWriteRecord:
            why = _not_written_down
        else:
            return outcome.model_copy(update={"refused": [*refused, *outcome.refused]})
        still_wanted = dict.fromkeys(item.wanted.path for item in ready)
        return Receipt(refused=[*refused, *map(why, still_wanted)])

    def _write_down_and_move(self, ready: Sequence[_Ready]) -> Receipt:
        """One emptying, with the lock held. Every line is written once, then things move."""
        lines, complaints = self._read()
        slots = self._slots_for(ready)
        placed = [(item, slot) for item in ready if (slot := slots[item.wanted.path])]
        refused = [_no_safe_place(path) for path, slot in slots.items() if slot is None]
        if not placed:
            return Receipt(refused=[*complaints, *refused])

        now, emptying = datetime.now(UTC).isoformat(), uuid4().hex
        planned = [
            Reclaimed(
                original=item.thing,
                held_at=slot / item.thing.relative_to(item.wanted.path),
                size_bytes=item.size_bytes,
                at=now,
                verdict=item.wanted.verdict,
                emptying=emptying,
            )
            for item, slot in placed
        ]
        self._write([*lines, *planned])

        folders = {slot for item, slot in placed if item.wanted.part}
        not_needed = {folder for folder in folders if _made_new_folder(folder)}
        not_made = folders - not_needed
        moved: list[Reclaimed] = []
        for (item, slot), line in zip(placed, planned, strict=True):
            if slot in not_made:
                refused.append(_no_safe_place(item.wanted.path))
                continue
            why_it_stayed = _rename(item, line)
            if why_it_stayed is None:
                moved.append(line)
                continue
            refused.append(why_it_stayed)
            if item.wanted.part:
                not_needed.add(line.held_at.parent)
        # Only at the end, so the folders made for this stay ours until then.
        for folder in not_needed:
            self._remove_empty_folders(folder)

        if len(moved) < len(planned):
            # When this fails, the extra lines name things that are not in the bin.
            # Undo leaves those alone, and everything that moved has its line.
            with suppress(_CannotWriteRecord):
                self._write([*lines, *moved])
        return Receipt(
            moved=moved,
            freed_bytes=sum(line.size_bytes for line in moved),
            # A whole row can stay for one reason, and then it is said once.
            refused=[*complaints, *dict.fromkeys(refused)],
        )

    def undo(self) -> Receipt:
        """Put everything back where it came from, newest first.

        Nothing that is there now is replaced. What cannot go back stays in the bin
        and keeps its line, so it can still be put back later.

        The bin belongs to the person, so it can be emptied from under us between
        reclaiming and undoing. Anything whose bytes are gone is reported rather
        than skipped: a receipt that lists nothing reads as "all restored".
        """
        try:
            with self._nobody_else():
                return self._put_everything_back()
        except _CannotReadRecord:
            why = f"sift's record at {self.record_path} could not be read"
        except _CannotWriteRecord:
            why = f"sift cannot write beside its record at {self.record_path}"
        return Receipt(refused=[f"Nothing was put back, because {why}."])

    def _put_everything_back(self) -> Receipt:
        lines, refused = self._read()
        restored: list[Reclaimed] = []
        still_held: list[Reclaimed] = []
        for entry in reversed(lines):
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

        # When this fails, the extra lines name things that are back.
        with suppress(_CannotWriteRecord):
            self._write(still_held[::-1])
        return Receipt(moved=restored, freed_bytes=0, refused=refused)

    @contextmanager
    def _nobody_else(self) -> Iterator[None]:
        """Keep every other emptying and undo waiting, also those of another sift.

        The file is opened anew each time, because the lock belongs to the opening and
        not to the process. One that stayed open would let two requests of the same
        sift in together. It is never replaced, or two sifts could each lock their own.
        """
        try:
            lock = open(self.lock_path, "a")  # noqa: SIM115 - closed below, which unlocks
        except OSError as failure:
            raise _CannotWriteRecord from failure
        with lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
            except OSError as failure:
                raise _CannotWriteRecord from failure
            yield

    def _read(self) -> tuple[list[Reclaimed], list[str]]:
        """Every line there is, and what the person should know about reading them."""
        try:
            ours = _lines_in(self.record_path)
        except Exception as failure:
            # Broken JSON is not an OSError, and leaves undo just as blind.
            raise _CannotReadRecord from failure
        try:
            older = _lines_in(self.older_record_path)
        except Exception:
            return ours or [], [
                f"The record of an older sift at {self.older_record_path} could not be read, "
                "so nothing was taken over from it."
            ]
        return _joined(ours, older or []), []

    def _write(self, lines: Sequence[Reclaimed]) -> None:
        """Replace the record in one step, so that a half written one is never read."""
        new = self.record_path.with_name(f"{RECORD}.new")
        try:
            with open(new, "w", encoding="utf-8") as file:
                json.dump([line.model_dump(mode="json") for line in lines], file, indent=2)
                file.flush()
                os.fsync(file.fileno())
            os.replace(new, self.record_path)
        except Exception as failure:
            # Any failure counts, because without its line undo cannot find a thing.
            raise _CannotWriteRecord from failure

    def _places_of_the_record(self) -> set[tuple[int, int]]:
        """The record, the older one, the lock, and every folder they are in.

        Which thing each is, and not how it is spelled, because a disk may not tell
        .SIFT from .sift. A link to the folder counts, and so does what it leads to.
        """
        files = (self.record_path, self.older_record_path, self.lock_path)
        spelled = {way for file in files for way in (file.absolute(), file.resolve())}
        places = {place for file in spelled for place in (file, *file.parents)}
        return {(seen.st_dev, seen.st_ino) for seen in map(seen_at, places) if seen}

    def _record_not_read(self, path: Path) -> str:
        return (
            f"{path} stayed where it was, because sift's record at {self.record_path} "
            "could not be read."
        )

    def _slots_for(self, ready: Sequence[_Ready]) -> dict[Path, Path | None]:
        """A free place in the bin for each thing that was chosen, if there is one.

        Two directories can share a name — every node_modules does — so the slot
        is numbered rather than named after the source.
        """
        slots: dict[Path, Path | None] = {}
        # Nothing has moved yet, so the disk cannot say what this emptying gave away.
        not_given_away: dict[str, Iterator[int]] = {}
        for path in dict.fromkeys(item.wanted.path for item in ready):
            numbers = not_given_away.setdefault(_as_one_name(path.name), iter(range(10_000)))
            slots[path] = next(
                (slot for number in numbers if self._is_free(slot := self._slot(number, path))),
                None,
            )
        return slots

    def _slot(self, number: int, path: Path) -> Path:
        return self.root / f"{number:04d}-{path.name}"

    def _is_free(self, slot: Path) -> bool:
        try:
            return seen_at(slot) is None
        except OSError:
            return False  # Cannot tell, which here has to mean taken.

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


def _lines_in(record: Path) -> list[Reclaimed] | None:
    """The lines of a record, or None when there is no such file."""
    if seen_at(record) is None:
        return None
    return [Reclaimed.model_validate(line) for line in json.loads(record.read_text("utf-8"))]


def _joined(ours: list[Reclaimed] | None, older: list[Reclaimed]) -> list[Reclaimed]:
    """Our lines, with those of an older sift that we do not have yet.

    The first time they all come. After that the older record still names what undo
    has long put back, so a line comes only when its thing is in the bin.
    """
    # It can name one place twice, when the Trash was emptied in between. What is
    # there now came with the newest line.
    new = list({line.held_at: line for line in older}.values())
    if ours is not None:
        named = {line.held_at for line in ours}
        new = [line for line in new if line.held_at not in named and _is_there(line.held_at)]
    lines = [*(ours or []), *new]
    # Oldest first, which is what undo goes by.
    return sorted(lines, key=lambda line: line.at) if new else lines


def _as_one_name(name: str) -> str:
    """The same for every spelling that a Mac disk takes for one name."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _is_there(place: Path) -> bool:
    """Whether something is at *place* for sure. When we cannot tell, we ask again later."""
    try:
        return seen_at(place) is not None
    except OSError:
        return False


def _made_new_folder(slot: Path) -> bool:
    """Make the folder in the bin for a part, if nothing is in its place."""
    try:
        # Fails when anything is there, so it can never be somebody else's.
        # Private, because the folder these things come out of may be.
        slot.mkdir(mode=0o700)
        return True
    except OSError:
        return False


def _rename(item: _Ready, line: Reclaimed) -> str | None:
    """Move one thing that is written down, or say why it stayed."""
    # Asked again just before, because waiting for the lock can take long.
    why_it_must_stay = _why_it_must_stay(item.wanted, item.thing, item.is_kind)
    if why_it_must_stay:
        return why_it_must_stay
    try:
        line.held_at.parent.mkdir(parents=True, exist_ok=True)
        # A rename replaces a file without asking.
        if seen_at(line.held_at) is not None:
            return _no_safe_place(item.thing)
        os.rename(item.thing, line.held_at)
    except OSError as failure:
        return _why_it_stayed(item.thing, failure)
    return None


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


def _look_over(
    wanted: Wanted, places_of_the_record: set[tuple[int, int]]
) -> Iterator[_Ready | str]:
    """Each thing that goes, measured, or the reason why it stays."""
    if wanted.part is None:
        yield _ready(wanted, wanted.path, _same_type(wanted.was_type), places_of_the_record)
        return
    why_all_of_it_stays = _why_it_must_stay(wanted, wanted.path, None)
    if why_all_of_it_stays:
        yield why_all_of_it_stays
        return
    links, unreadable = _links_in(wanted, wanted.part)
    yield from unreadable
    kinds = {
        **dict.fromkeys(wanted.part.covered_folders, stat.S_ISDIR),
        **dict.fromkeys(wanted.part.covered_files, stat.S_ISREG),
        **dict.fromkeys(links, stat.S_ISLNK),
    }
    for thing, is_kind in kinds.items():
        yield _ready(wanted, thing, is_kind, places_of_the_record)


def _same_type(was_type: int | None) -> Callable[[int], bool] | None:
    return None if was_type is None else lambda mode: stat.S_IFMT(mode) == was_type


def _ready(
    wanted: Wanted,
    thing: Path,
    is_kind: Callable[[int], bool] | None,
    places_of_the_record: set[tuple[int, int]],
) -> _Ready | str:
    why_it_must_stay = _why_it_must_stay(wanted, thing, is_kind)
    if why_it_must_stay:
        return why_it_must_stay
    try:
        seen = os.lstat(thing)
        if (seen.st_dev, seen.st_ino) in places_of_the_record:
            return f"{thing} holds sift's own record, so it stayed where it is."
        # Measured first, because a folder that cannot be measured must not have
        # moved by the time we find out.
        return _Ready(thing, wanted, size_of(thing), is_kind)
    except OSError as failure:
        return _why_it_stayed(thing, failure)


def _links_in(wanted: Wanted, part: Part) -> tuple[set[Path], list[str]]:
    """The links lying directly in the opened folders, and why some cannot be read.

    Links newer than the survey count too, because it lists no links at all. One in the
    place of a file or folder the survey saw does not.
    """
    links: set[Path] = set()
    unreadable: list[str] = []
    for opened in part.opened_folders:
        try:
            if _is_still_inside(wanted, opened):
                with os.scandir(opened) as entries:
                    links.update(Path(entry.path) for entry in entries if entry.is_symlink())
        except OSError as failure:
            unreadable.append(_why_it_stayed(opened, failure))
    seen = {
        *part.excluding,
        *part.opened_folders,
        *part.covered_files,
        *part.covered_folders,
    }
    return links - seen, unreadable


def _why_it_must_stay(
    wanted: Wanted, thing: Path, is_kind: Callable[[int], bool] | None
) -> str | None:
    """Whether *thing* is still what the survey saw, and what went wrong if not.

    The survey can be old. A file may have become a link, and so may a folder above
    it, and then the same path leads to somebody else's files.
    """
    try:
        if seen_at(wanted.path) is None:
            return f"{wanted.path} is not there"
        if not _are_as_surveyed(wanted.surveyed_folders, wanted.survey_top):
            return _not_what_the_survey_saw(wanted.path)
        if is_kind is None:
            return None
        seen = seen_at(thing)
        if seen is None:
            return f"{thing} is not there"
        if thing != wanted.path and not _is_still_inside(wanted, thing.parent):
            return _not_what_the_survey_saw(thing)
    except OSError as failure:
        return _why_it_stayed(thing, failure)
    if is_kind(seen.st_mode):
        return None
    # A row counts a pipe among its files, so it can be just what the survey saw.
    if is_kind is stat.S_ISREG and not (stat.S_ISDIR(seen.st_mode) or stat.S_ISLNK(seen.st_mode)):
        return f"{thing} is not an ordinary file, so it stayed where it is."
    return _not_what_the_survey_saw(thing)


def _is_still_inside(wanted: Wanted, inner: Path) -> bool:
    """Whether *inner* is reached from the folder that was chosen as the survey did."""
    folder = wanted.path
    ways = accumulate(inner.relative_to(folder).parts, Path.joinpath, initial=folder)
    return _are_as_surveyed(ways, wanted.survey_top)


def _are_as_surveyed(folders: Iterable[Path], survey_top: tuple[Path, Path] | None) -> bool:
    """Whether each is a real folder, and the surveyed one still leads where it did."""
    for folder in folders:
        place = folder
        if survey_top and folder == survey_top[0]:
            place = Path(os.path.realpath(folder))
            if place != survey_top[1]:
                return False
        if (seen := seen_at(place)) is None or not stat.S_ISDIR(seen.st_mode):
            return False
    return True


def _not_what_the_survey_saw(thing: Path) -> str:
    return f"{thing} is no longer what the survey saw, so it stayed where it is."


def _not_written_down(path: Path) -> str:
    return f"{path} could not be written down in sift's record, so it stayed where it is."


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
