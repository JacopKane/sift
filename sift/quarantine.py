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
import shutil
from datetime import UTC, datetime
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
        excluding: list[Path] | None = None,
    ) -> Receipt:
        """Move *path* aside whole, or leave it whole and say why.

        No verdict refuses anything. It travels with the move and onto the
        manifest so the receipt can say what each thing was, but it is not a gate:
        a tool that says no is a tool people route around, usually with rm, which
        has no undo. The judgement is there to inform the choice, not to make it.

        What can refuse is the disk. A rename either happens or does not. The
        usual fallback, copying and then deleting the original, can stop halfway
        with the files gone and nothing written down.
        """
        if not path.exists():
            return Receipt(refused=[f"{path} is not there"])
        if excluding:
            return Receipt(
                refused=[f"{path} stayed whole, because sift cannot take a part of a folder yet."]
            )

        try:
            # Read before anything moves. Read afterwards, a record inside the
            # folder that just moved looks empty, and the next thing to be written
            # down would erase every older line.
            already_written = self._cached()
        except Exception:
            # Broken JSON is not an OSError, and leaves undo just as blind.
            return Receipt(
                refused=[
                    f"{path} stayed where it is, because sift's record at "
                    f"{self.manifest_path} could not be read."
                ]
            )

        try:
            # Measured first, because a folder that cannot be measured must not
            # have moved by the time we find out.
            size_bytes = _size_of(path)
            held_at = self._free_slot(path)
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

        The bin belongs to the person, so it can be emptied from under us between
        reclaiming and undoing. Anything whose bytes are gone is reported rather
        than skipped: a receipt that lists nothing reads as "all restored".
        """
        restored: list[Reclaimed] = []
        gone: list[str] = []
        for entry in reversed(self.held()):
            if not entry.held_at.exists():
                gone.append(f"{entry.original}: emptied from the bin before undo")
                continue
            entry.original.parent.mkdir(parents=True, exist_ok=True)
            if entry.original.exists() and not any(entry.original.iterdir()):
                entry.original.rmdir()  # the empty shell left by an excluding move
            shutil.move(str(entry.held_at), str(entry.original))
            restored.append(entry)

        self._record([])
        self._entries = []
        return Receipt(moved=restored, freed_bytes=0, refused=gone)

    def _free_slot(self, path: Path) -> Path:
        """Somewhere in quarantine nothing already occupies.

        Two directories can share a name — every node_modules does — so the slot
        is numbered rather than named after the source.
        """
        for index in range(10_000):
            slot = self.root / f"{index:04d}-{path.name}"
            if not slot.exists():
                return slot
        raise RuntimeError("quarantine is full; empty it before reclaiming more")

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
        if _is_free(entry.original):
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


def _is_free(place: Path) -> bool:
    """Whether nothing at all is there, not even a broken link.

    A rename replaces a file without asking, so a program that saved its file again
    in the meantime would lose it. os.path.lexists would call a place it may not
    look at free, so any other error is left to the caller.
    """
    try:
        os.lstat(place)
    except FileNotFoundError:
        return True
    return False


def _why_it_stayed(path: Path, failure: OSError) -> str:
    """What the system refused, in words a person can act on."""
    inside = Path(failure.filename) if failure.filename else path
    if inside != path and os.path.islink(inside):
        return f"{path} holds a link that sift cannot follow, so it stayed where it is: {inside}"
    if failure.errno == errno.EXDEV:
        return (
            f"{path} is on another disk. sift only moves things within one disk, "
            "so it stayed where it is."
        )
    if failure.errno == errno.EINVAL:
        return f"{path} cannot be moved into itself, so it stayed where it is."
    if failure.errno in (errno.EACCES, errno.EPERM):
        if not os.access(path.parent, os.W_OK):
            return f"{path} sits in a folder that cannot be changed, so it stayed where it is."
        return f"{path} is protected by macOS or by its own permissions, so it stayed where it is."
    return f"{path} could not be moved, so it stayed where it is: {failure.strerror}"


def _size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(child.stat().st_size for child in path.rglob("*") if child.is_file())
