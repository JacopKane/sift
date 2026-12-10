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

import ctypes
import errno
import fcntl
import json
import os
import platform
import stat
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence, Set
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum, auto
from functools import cache, partial
from itertools import accumulate, groupby
from operator import itemgetter
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

from pydantic import BaseModel, Field

from sift.models import Verdict

RECORD = "record.json"

OLDER_RECORD = "manifest.json"
"""What sift wrote until now. Only read, because an older sift can still be writing it."""

OLDER_NUMBERS = 10_000
"""An older sift numbers what it puts in the bin from 0 up to this."""

OURS = Path.home() / ".sift"
"""Where the record lives when the bin is not ours to put files in."""

RENAME_EXCL = 0x00000004
"""From <sys/stdio.h> on macOS. renamex_np then refuses when anything is at the target."""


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

    inode: int | None = None
    """Which thing it is, because something else can be at its place in the bin by now.
    On a Mac's own disks it survives a rename and a remount. The device number may not."""

    parent_led_to: Path | None = None
    """The folder it came out of, with every link followed. An older sift did not write
    this down."""

    parent_mode: int | None = None
    """Who may look into that folder, for when undo has to make it again."""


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


class Rows(BaseModel):
    """How many of the things that were picked went which way, each counted once.

    One pick can be hundreds of lines in the record, and nobody picked those one by one.
    """

    moved: int = 0
    in_part: int = 0
    stayed: int = 0
    gone: int = 0
    already_back: int = 0


class Receipt(BaseModel):
    moved: list[Reclaimed] = Field(default_factory=list)
    freed_bytes: int = 0

    refused: list[str] = Field(default_factory=list)
    """Why each thing stayed. After an undo, why it could not go back."""

    gone: list[str] = Field(default_factory=list)
    """What undo did not find in the bin any more. Not refused, because nothing is left
    to put back, and its line has left the record."""

    about_the_record: list[str] = Field(default_factory=list)
    """What is wrong with an older record. It stopped nothing."""

    rows: Rows = Field(default_factory=Rows)

    already_back: list[Path] = Field(default_factory=list)
    """What undo found in its old place. Either it never left, or it went back earlier, and
    the record still named it."""


@dataclass(frozen=True)
class _Ready:
    """One thing that may go, as far as could be told before the lock."""

    thing: Path
    wanted: Wanted
    size_bytes: int
    is_kind: Callable[[int], bool] | None
    """What it must still be. None for a folder taken whole, which is in the list of
    surveyed folders, and for a thing that no survey saw."""


class _Stayed(NamedTuple):
    """One thing that did not move in an emptying."""

    picked: Path
    thing: Path
    why: str


class _Record(NamedTuple):
    lines: list[Reclaimed]

    places: set[Path]
    """Every place in the bin that a line of either record names, old ones too."""

    complaints: list[str]
    """What the person should know when a record could not be read."""

    first_number: int = 0
    """Where to start numbering what goes into the bin, to miss the names of a record that
    we cannot read."""


class _Fate(Enum):
    """What undo found out about one line. Only a kept line stays in the record."""

    RESTORED = auto()
    ALREADY_BACK = auto()
    GONE = auto()
    TAKEN_AGAIN = auto()
    """A newer line says where it is."""
    KEPT = auto()


class _Outcome(NamedTuple):
    fate: _Fate
    why: str | None = None


@dataclass(frozen=True)
class _Newer:
    """What undo knows from the newer lines, which it went through first."""

    places: set[Path] = field(default_factory=set)
    things: set[tuple[Path, int | None]] = field(default_factory=set)

    not_back: dict[Path, Path] = field(default_factory=dict)
    """The real place of each thing that is not back, in one spelling for upper and lower
    case, and that place as its line has it."""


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

    @classmethod
    def native(cls) -> Quarantine:
        """The bin this machine already has, with our record kept beside it."""
        return cls(native_bin(), record=OURS / RECORD)

    def held(self) -> list[Reclaimed]:
        return self._read().lines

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
            return self._receipt([], [_all_of(w.path, self._record_not_read) for w in chosen])

        # A folder before what is in it. The other way round both would move, and the
        # folder, measured while it still held the other, would count it again.
        outermost_first = sorted(chosen, key=lambda wanted: len(wanted.path.parts))
        # Measured before the lock, because a big folder can take minutes.
        looked_at = [
            found if isinstance(found, _Ready) else _Stayed(wanted.path, wanted.path, found)
            for wanted in outermost_first
            for found in _look_over(wanted, places_of_the_record)
        ]
        ready = [found for found in looked_at if isinstance(found, _Ready)]
        stayed = [found for found in looked_at if isinstance(found, _Stayed)]
        if not ready:
            return self._receipt([], stayed)

        try:
            with self._nobody_else() as folder:
                moved, stayed_after_all, complaints = self._write_down_and_move(ready, folder)
        except _CannotReadRecord:
            why = self._record_not_read
        except _CannotWriteRecord:
            why = _not_written_down
        else:
            return self._receipt(moved, [*stayed, *stayed_after_all], complaints)
        still_wanted = dict.fromkeys(item.wanted.path for item in ready)
        return self._receipt([], [*stayed, *(_all_of(path, why) for path in still_wanted)])

    def _receipt(
        self,
        moved: list[Reclaimed],
        stayed: Sequence[_Stayed],
        complaints: Sequence[str] = (),
    ) -> Receipt:
        """What an emptying did, line by line and counted by pick."""
        # A thing can be picked twice, by itself and with the folder it is in, or in two
        # spellings. It moves once. Not being there the second time is not staying.
        taken = {_as_one_place(line.original) for line in moved}
        stayed = [
            left
            for left in stayed
            if _is_there(left.thing)
            or not taken & {(place := _as_one_place(left.thing)), *place.parents}
        ]
        return Receipt(
            moved=moved,
            freed_bytes=sum(line.size_bytes for line in moved),
            # A whole row can stay for one reason, and then it is said once.
            refused=list(dict.fromkeys(left.why for left in stayed)),
            about_the_record=list(complaints),
            rows=_count(
                moved={self._picked(line)[1] for line in moved},
                stayed={left.picked for left in stayed},
            ),
        )

    def _picked(self, line: Reclaimed) -> tuple[str | None, Path]:
        """The emptying and the pick that a line belongs to.

        A part keeps its relative place below its name in the bin, so its depth there
        says how far up the picked folder is.
        """
        inside = self.root in line.held_at.parents
        depth = len(line.held_at.relative_to(self.root).parts) if inside else 1
        return line.emptying, [line.original, *line.original.parents][depth - 1]

    def _write_down_and_move(
        self, ready: Sequence[_Ready], folder: int
    ) -> tuple[list[Reclaimed], list[_Stayed], list[str]]:
        """One emptying, with the lock on *folder* held. Every line is written once, then
        things move.

        When the folder is replaced meanwhile, the rest stays. What has moved by then has
        its line in the old folder, wherever that is now.
        """
        lines, places, complaints, first_number = self._read_locked(folder)
        slots = self._slots_for(ready, self._names_of(places), first_number)
        placed = [(item, slot) for item in ready if (slot := slots[item.wanted.path])]
        stayed = [_all_of(path, _no_safe_place) for path, slot in slots.items() if slot is None]
        if not placed:
            return [], stayed, complaints

        now, emptying = datetime.now(UTC).isoformat(), uuid4().hex
        led_to = {
            parent: Path(os.path.realpath(parent))
            for parent in {item.thing.parent for item, _ in placed}
        }
        planned = [
            Reclaimed(
                original=item.thing,
                held_at=slot / item.thing.relative_to(item.wanted.path),
                size_bytes=item.size_bytes,
                at=now,
                verdict=item.wanted.verdict,
                emptying=emptying,
                inode=_inode_at(item.thing),
                parent_led_to=led_to[item.thing.parent],
                parent_mode=_mode_of(item.thing.parent),
            )
            for item, slot in placed
        ]
        self._write([*lines, *planned], folder)
        # Asked again, because another sift may have replaced the record since the first
        # time, and the line above just did. Nobody else can while we hold the lock.
        try:
            places_of_the_record = self._places_of_the_record()
        except OSError as failure:
            raise _CannotReadRecord from failure

        for_parts = {slot for item, slot in placed if item.wanted.part}
        not_needed = {slot for slot in for_parts if _made_new_folder(slot)}
        not_made = for_parts - not_needed
        moved: list[Reclaimed] = []
        for (item, slot), line in zip(placed, planned, strict=True):
            if slot in not_made:
                stayed.append(_all_of(item.wanted.path, _no_safe_place))
                continue
            why_it_stayed = (
                _rename(item, line, places_of_the_record)
                if self._is_in(folder)
                else _not_written_down(item.thing)
            )
            if why_it_stayed is None:
                # The inode can be new. An app may have saved the file since we wrote the
                # line, and an empty file on an exFAT disk gets another one when it moves.
                moved.append(_with_inode_in_the_bin(line))
                continue
            stayed.append(_Stayed(item.wanted.path, item.thing, why_it_stayed))
            if item.wanted.part:
                not_needed.add(line.held_at.parent)
        # Only at the end, so the folders made for this stay ours until then.
        for slot in not_needed:
            self._remove_empty_folders(slot)

        if moved != planned:
            # When this fails, the extra lines name things that never moved. Their place
            # in the bin is empty, or holds what somebody else put there first. Undo
            # leaves both alone by the inode, and everything that moved has its line.
            with suppress(_CannotWriteRecord):
                self._write([*lines, *moved], folder)
        return moved, stayed, complaints

    def undo(self) -> Receipt:
        """Put everything back where it came from, newest first.

        Nothing that is there now is replaced. What cannot go back stays in the bin
        and keeps its line, so it can still be put back later.

        The bin belongs to the person, so it can be emptied from under us between
        reclaiming and undoing. Anything whose bytes are gone is reported rather
        than skipped: a receipt that lists nothing reads as "all restored".
        """
        try:
            with self._nobody_else() as folder:
                return self._put_everything_back(folder)
        except _CannotReadRecord:
            why = f"sift's record at {self.record_path} could not be read"
        except _CannotWriteRecord:
            why = f"sift cannot lock the folder of its record at {self.record_path}"
        return Receipt(refused=[f"Nothing was put back, because {why}."])

    def _put_everything_back(self, folder: int) -> Receipt:
        lines, _, complaints, _ = self._read_locked(folder)
        refused: list[str] = []
        gone: list[str] = []
        picked: dict[_Fate, set[tuple[str | None, Path]]] = {fate: set() for fate in _Fate}
        restored: list[Reclaimed] = []
        already_back: list[Path] = []
        still_held: list[Reclaimed] = []
        newer = _Newer()
        for entry in _newest_first(lines):
            outcome = self._put_back(entry, newer)
            newer.places.add(entry.held_at)
            newer.things.add((entry.original, entry.inode))
            picked[outcome.fate].add(self._picked(entry))
            if outcome.why:
                (gone if outcome.fate is _Fate.GONE else refused).append(outcome.why)
            if outcome.fate is _Fate.KEPT:
                still_held.append(entry)
                newer.not_back[_as_one_place(_real_place(entry))] = entry.original
            elif outcome.fate is _Fate.ALREADY_BACK:
                already_back.append(entry.original)
            elif outcome.fate is _Fate.RESTORED:
                restored.append(entry)
                self._remove_empty_folders(entry.held_at.parent)

        # When this fails, the extra lines name things that are back.
        with suppress(_CannotWriteRecord):
            self._write(still_held[::-1], folder)
        return Receipt(
            moved=restored,
            refused=refused,
            gone=gone,
            about_the_record=complaints,
            already_back=already_back,
            rows=_count(
                moved=picked[_Fate.RESTORED],
                stayed=picked[_Fate.KEPT],
                gone=picked[_Fate.GONE],
                already_back=picked[_Fate.ALREADY_BACK],
            ),
        )

    def _put_back(self, entry: Reclaimed, newer: _Newer) -> _Outcome:
        """Put one thing back if it is in the bin, and say what becomes of its line."""
        try:
            in_the_bin = self._seen_in_the_bin(entry.held_at)
        except OSError:
            return _kept(
                f"{entry.original} was not put back, because sift cannot look into the "
                f"Trash at {entry.held_at}."
            )
        if entry.inode is None:
            # A line without an inode can only go by which line for this place is newest.
            is_it = in_the_bin is not None and entry.held_at not in newer.places
        else:
            is_it = in_the_bin is not None and in_the_bin.st_ino == entry.inode
            if not is_it and (entry.original, entry.inode) in newer.things:
                return _Outcome(_Fate.TAKEN_AGAIN)
        if in_the_bin is not None and not is_it:
            return _kept(
                f"{entry.original} was not put back, because what is at {entry.held_at} does "
                "not look like the thing sift moved there. sift left it alone."
            )
        # If something is in the place of that folder now, it is a different folder.
        above = _as_one_place(_real_place(entry)).parents
        outer = next((up for up in above if up in newer.not_back), None)
        if outer:
            return _kept(
                f"{entry.original} was not put back, because {newer.not_back[outer]} is not "
                "back yet, and it came out of that."
            )
        if in_the_bin is None:
            return _not_in_the_bin(entry)
        why_not = _restore(entry)
        return _kept(why_not) if why_not else _Outcome(_Fate.RESTORED)

    def _seen_in_the_bin(self, place: Path) -> os.stat_result | None:
        seen = seen_at(place)
        if seen is None:
            # Raises when the bin itself is gone. Then its disk is probably not mounted, and
            # that does not mean it was emptied.
            os.lstat(self.root)
        return seen

    @contextmanager
    def _nobody_else(self) -> Iterator[int]:
        """Keep every other emptying and undo waiting, also those of another sift.

        Gives the locked folder, which :meth:`_write` needs.

        The folder is opened anew each time, because the lock belongs to the opening and
        not to the process. One that stayed open would let two requests of the same
        sift in together.

        It is not a file in the folder, because somebody can delete that meanwhile, and
        the next sift would lock a new one. The folder cannot go without the record.
        """
        try:
            folder = os.open(self.record_path.parent, os.O_RDONLY)
        except OSError as failure:
            raise _CannotWriteRecord from failure
        try:
            try:
                fcntl.flock(folder, fcntl.LOCK_EX)
            except OSError as failure:
                raise _CannotWriteRecord from failure
            yield folder
        finally:
            os.close(folder)  # Which unlocks it.

    def _is_in(self, folder: int) -> bool:
        """Whether the record is still in this folder, and not in one that took its place."""
        try:
            return os.path.samestat(os.fstat(folder), os.stat(self.record_path.parent))
        except OSError:
            return False

    def _read_locked(self, folder: int) -> _Record:
        """Read the record in the locked folder.

        That folder can have been replaced while we waited for the lock. Then the record
        we read can be the one of another sift, and writing it into our folder would erase
        the lines there.
        """
        record = self._read()
        if not self._is_in(folder):
            raise _CannotWriteRecord
        return record

    def _read(self) -> _Record:
        try:
            ours = _lines_in(self.record_path)
        except Exception as failure:
            # Broken JSON is not an OSError, and leaves undo just as blind.
            raise _CannotReadRecord from failure
        try:
            older = _lines_once_written(self.older_record_path)
        except Exception:
            complaint = (
                f"The record of an older sift at {self.older_record_path} could not be read, "
                "so nothing was taken over from it."
            )
            # It can name any place that an older sift gives, so we give none of those.
            return _Record(ours or [], _places_in(ours), [complaint], OLDER_NUMBERS)
        return _Record(_joined(ours, older or []), _places_in(ours) | _places_in(older), [])

    def _write(self, lines: Sequence[Reclaimed], folder: int) -> None:
        """Replace the record in one step, so that a half written one is never read.

        It goes into the locked folder, even when that has another name by now. The record
        at the path can be the one of another sift then.
        """
        new = f"{RECORD}.new"
        try:
            in_folder = partial(os.open, mode=0o666, dir_fd=folder)
            with open(new, "w", encoding="utf-8", opener=in_folder) as file:
                json.dump([line.model_dump(mode="json") for line in lines], file, indent=2)
                file.flush()
                os.fsync(file.fileno())
            os.replace(new, self.record_path.name, src_dir_fd=folder, dst_dir_fd=folder)
        except Exception as failure:
            # Any failure counts, because without its line undo cannot find a thing.
            raise _CannotWriteRecord from failure

    def _places_of_the_record(self) -> set[tuple[int, int]]:
        """The record, the older one, and every folder they are in.

        Which thing each is, and not how it is spelled, because a disk may not tell
        .SIFT from .sift. A link to the folder counts, and so does what it leads to.
        """
        files = (self.record_path, self.older_record_path)
        spelled = {way for file in files for way in (file.absolute(), file.resolve())}
        places = {place for file in spelled for place in (file, *file.parents)}
        return {(seen.st_dev, seen.st_ino) for seen in map(seen_at, places) if seen}

    def _record_not_read(self, path: Path) -> str:
        return (
            f"{path} stayed where it was, because sift's record at {self.record_path} "
            "could not be read."
        )

    def _names_of(self, places: Iterable[Path]) -> set[str]:
        """The names at the top of the bin that *places* are at or under."""
        return {
            _as_one_name(place.relative_to(self.root).parts[0])
            for place in places
            if self.root in place.parents
        }

    def _slots_for(
        self, ready: Sequence[_Ready], named: set[str], first: int
    ) -> dict[Path, Path | None]:
        """A free place in the bin for each thing that was chosen, if there is one.

        Two directories can share a name — every node_modules does — so the slot
        is numbered rather than named after the source.

        A name that a record still has is not free, even after the bin was emptied.
        Undo would find the new thing where it looks for the old one.
        """
        slots: dict[Path, Path | None] = {}
        # Nothing has moved yet, so the disk cannot say what this emptying gave away.
        not_given_away: dict[str, Iterator[int]] = {}
        for path in dict.fromkeys(item.wanted.path for item in ready):
            numbers = not_given_away.setdefault(
                _as_one_name(path.name), iter(range(first, first + 10_000))
            )
            slots[path] = next(
                (
                    slot
                    for number in numbers
                    if _as_one_name((slot := self._slot(number, path)).name) not in named
                    and self._is_free(slot)
                ),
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


def _count(
    moved: Set[Any],
    stayed: Set[Any],
    gone: Set[Any] = frozenset(),
    already_back: Set[Any] = frozenset(),
) -> Rows:
    """Count each pick once, also when its things went different ways."""
    return Rows(
        moved=len(moved - stayed - gone),
        in_part=len(moved & (stayed | gone)),
        stayed=len(stayed - moved),
        gone=len(gone - moved - stayed),
        already_back=len(already_back - moved - stayed - gone),
    )


def _all_of(picked: Path, why: Callable[[Path], str]) -> _Stayed:
    return _Stayed(picked, picked, why(picked))


def _lines_in(record: Path) -> list[Reclaimed] | None:
    """The lines of a record, or None when there is no such file."""
    if seen_at(record) is None:
        return None
    return [Reclaimed.model_validate(line) for line in json.loads(record.read_text("utf-8"))]


def _lines_once_written(older_record: Path) -> list[Reclaimed] | None:
    """The lines of an older sift. It writes in place, so half a record can be there."""
    for _ in range(5):
        with suppress(Exception):
            return _lines_in(older_record)
        time.sleep(0.05)
    return _lines_in(older_record)


def _joined(ours: list[Reclaimed] | None, older: list[Reclaimed]) -> list[Reclaimed]:
    """Our lines, with those of an older sift that we do not have yet.

    The first time they all come. After that the older record still names what undo
    has long put back, so a line comes only when its thing is in the bin. It also comes
    when we have an earlier line for that place. An older sift takes only a free one, so
    ours had left by then.
    """
    # It can name one place twice, when the Trash was emptied in between. What is
    # there now came with the newest line.
    new = list({line.held_at: line for line in older}.values())
    if ours is not None:
        named = {line.held_at: line.at for line in ours}
        new = [
            line
            for line in new
            if named.get(line.held_at, "") < line.at and _is_there(line.held_at)
        ]
    # Oldest first, which is what undo goes by. Ours stay in the order they were written
    # in, because the clock can have been set back in between.
    written = zip(accumulate((line.at for line in ours or []), max), ours or [], strict=True)
    taken_over = [(line.at, line) for line in map(_with_inode_in_the_bin, new)]
    return [line for _, line in sorted([*written, *taken_over], key=itemgetter(0))]


def _places_in(lines: list[Reclaimed] | None) -> set[Path]:
    return {line.held_at for line in lines or []}


def _inode_at(place: Path) -> int | None:
    try:
        seen = seen_at(place)
    except OSError:
        return None
    return seen.st_ino if seen else None


def _with_inode_in_the_bin(line: Reclaimed) -> Reclaimed:
    """*line* with the thing that is in the bin now, if we can see one."""
    inode = _inode_at(line.held_at)
    return line if inode in (None, line.inode) else line.model_copy(update={"inode": inode})


def _as_one_name(name: str) -> str:
    """The same for every spelling that a Mac disk takes for one name."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _as_one_place(place: Path) -> Path:
    return Path(_as_one_name(str(place)))


def _mode_of(folder: Path) -> int | None:
    try:
        return stat.S_IMODE(os.stat(folder).st_mode)
    except OSError:
        return None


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


def _rename(
    item: _Ready, line: Reclaimed, places_of_the_record: set[tuple[int, int]]
) -> str | None:
    """Move one thing that is written down, or say why it stayed."""
    # Asked again just before, because waiting for the lock can take long.
    why_it_must_stay = _why_it_must_stay(item.wanted, item.thing, item.is_kind)
    if why_it_must_stay:
        return why_it_must_stay
    try:
        seen = os.lstat(item.thing)
        if (seen.st_dev, seen.st_ino) in places_of_the_record:
            return _holds_the_record(item.thing)
        line.held_at.parent.mkdir(parents=True, exist_ok=True)
    except OSError as failure:
        return _why_it_stayed(item.thing, failure)
    try:
        _rename_if_free(item.thing, line.held_at)
    except FileExistsError:
        # Somebody else put something there after the name was picked.
        return _no_safe_place(item.thing)
    except OSError as failure:
        return _why_it_stayed(item.thing, failure)
    return None


@cache
def _renamex_np() -> Any:
    """The Mac's own rename that can refuse to replace, or None on another system."""
    if platform.system() != "Darwin":
        return None
    renamex_np = ctypes.CDLL(None, use_errno=True).renamex_np
    renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    renamex_np.restype = ctypes.c_int
    return renamex_np


def _rename_if_free(source: Path, target: Path) -> None:
    """Rename in one step, and raise FileExistsError when anything is at *target*.

    A look first and a plain rename after leave a gap. Whatever an app saves at *target*
    in that gap, the rename replaces without asking, and nobody is told.
    """
    renamex_np = _renamex_np()
    if renamex_np is not None:
        if renamex_np(os.fsencode(source), os.fsencode(target), RENAME_EXCL) == 0:
            return
        number = ctypes.get_errno()
        # exFAT cannot do it, and the Trash on a stick can be on exFAT. The app's own
        # Trash is on the home disk, which can.
        if number != errno.ENOTSUP:
            raise OSError(number, os.strerror(number), str(source), None, str(target))
    if seen_at(target) is not None:
        raise FileExistsError(
            errno.EEXIST, os.strerror(errno.EEXIST), str(source), None, str(target)
        )
    os.rename(source, target)


def _newest_first(lines: list[Reclaimed]) -> list[Reclaimed]:
    """The last emptying first, and in each one a folder before what was in it.

    Only when a folder is back can we see whether a thing is in its old place there.
    """
    # Each line of an older sift is an emptying of its own, also when two name one place.
    emptyings = [list(same) for _, same in groupby(lines, lambda line: line.emptying or id(line))]
    return [
        line
        for emptying in reversed(emptyings)
        for line in sorted(emptying, key=lambda line: len(line.original.parts))
    ]


def _real_place(entry: Reclaimed) -> Path:
    """Where it was, with the links followed if the line says where they led."""
    return (entry.parent_led_to or entry.original.parent) / entry.original.name


def _kept(why: str) -> _Outcome:
    return _Outcome(_Fate.KEPT, why)


def _not_in_the_bin(entry: Reclaimed) -> _Outcome:
    """What became of a thing that has left the bin, or was never in it."""
    try:
        in_its_place = seen_at(entry.original)
    except OSError:
        return _kept(
            f"{entry.original} is not in the Trash, and sift cannot tell what is in its old place."
        )
    if in_its_place is None:
        return _Outcome(
            _Fate.GONE,
            f"{entry.original} is not in the Trash, and nothing is in its old place, so there "
            "is nothing to put back.",
        )
    if in_its_place.st_ino == entry.inode:
        return _Outcome(_Fate.ALREADY_BACK)
    return _Outcome(
        _Fate.GONE,
        f"{entry.original} is not in the Trash, and something is in its old place, "
        "which sift left alone.",
    )


def _restore(entry: Reclaimed) -> str | None:
    """Put one thing back, or say why it stays in the bin.

    An empty folder makes room for a folder, because a rename replaces it in one step.
    A rename refuses any other folder, and replaces a file without asking.
    """
    taken = f"{entry.original} stayed in the Trash, because something is in its place."
    try:
        seen_at(entry.original)
    except OSError:
        return (
            f"{entry.original} stayed in the Trash, because sift cannot tell what is in its place."
        )
    why_not_there = _why_the_folder_is_another(entry)
    if why_not_there:
        return f"{entry.original} stayed in the Trash, because {why_not_there}"

    mode = 0o777 if entry.parent_mode is None else entry.parent_mode
    try:
        # Outside the try below, because a file in the place of the folder is no answer
        # that something is in the place of the thing.
        entry.original.parent.mkdir(mode=mode, parents=True, exist_ok=True)
        try:
            _rename_if_free(entry.held_at, entry.original)
        except FileExistsError:
            # Asked of the thing in the Trash and not of the old place, because what is
            # there can have changed since. A link to a folder is no folder.
            if not stat.S_ISDIR(os.lstat(entry.held_at).st_mode):
                return taken
            # Only an empty folder makes room for a folder. A rename refuses any other.
            try:
                os.rename(entry.held_at, entry.original)
            except OSError as failure:
                if failure.errno in (errno.ENOTEMPTY, errno.EISDIR, errno.ENOTDIR):
                    return taken
                raise
    except OSError as failure:
        if failure.errno in (errno.ENOTEMPTY, errno.EISDIR):
            return taken
        return (
            f"{entry.original} stayed in the Trash, because it could not be moved back: "
            f"{failure.strerror}"
        )
    return None


def _why_the_folder_is_another(entry: Reclaimed) -> str | None:
    """Why the old folder no longer leads where it did, or None when it does.

    A folder that is gone counts as the same one. Undo makes it again.
    """
    parent = entry.original.parent
    leads_to = Path(os.path.realpath(parent))
    if entry.parent_led_to is None and leads_to != Path(os.path.abspath(parent)):
        return f"there is a link in {parent}, and an older sift did not write down where that led."
    if entry.parent_led_to not in (None, leads_to):
        return f"{parent} no longer leads to {entry.parent_led_to}."
    return None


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
            return _holds_the_record(thing)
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


def _holds_the_record(thing: Path) -> str:
    return f"{thing} holds sift's own record, so it stayed where it is."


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
