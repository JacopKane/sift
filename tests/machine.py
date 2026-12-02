"""Builds a temp tree that looks like a real developer's Mac.

Tests run against this rather than two-file toys. The scanner's job is to stay
correct on a machine where an active project, stale build output, package caches,
a locked directory and a symlink are all present at once — and that interaction
is the only place the interesting bugs live.

Sizes are kept small; the *shape* is what makes the fixture realistic, not the
gigabytes.

Pictures are the exception, because there the gigabytes show. `build_demo` adds to
the same machine what a screen needs, and a scale factor makes the files big.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

KB = 1024

FILES: dict[str, int] = {
    # A project you're actively working on.
    "Sites/client-app/package.json": 2 * KB,
    "Sites/client-app/src/main.ts": 6 * KB,
    "Sites/client-app/node_modules/react/index.js": 300 * KB,
    "Sites/client-app/node_modules/lodash/index.js": 700 * KB,
    "Sites/client-app/node_modules/.bin/tsc": 40 * KB,
    # No manifest beside it, so no rule claims it: this is what a genuinely
    # opaque directory looks like, and it is what the model gets asked about.
    "Sites/client-app/mockups/home-v3.png": 180 * KB,
    # An older one, with a Cargo.toml sitting beside its target/ directory.
    "Sites/old-project/Cargo.toml": 1 * KB,
    "Sites/old-project/src/lib.rs": 12 * KB,
    "Sites/old-project/target/debug/app": 900 * KB,
    "Sites/old-project/target/debug/deps/core.rlib": 450 * KB,
    # Where macOS actually hides space.
    "Library/Caches/com.apple.Safari/cache.db": 250 * KB,
    # A recognised directory nested inside another recognised directory: the pip
    # cache has its own rule, and it lives inside ~/Library/Caches which also has
    # one. Counting both would report the same bytes twice.
    "Library/Caches/pip/http/ab/cd/blob": 310 * KB,
    "Library/Developer/Xcode/DerivedData/App-abc/Build/app.o": 800 * KB,
    "Library/Developer/Xcode/DerivedData/App-abc/Index/index.db": 200 * KB,
    # Genuinely ambiguous: a shipped release cannot be rebuilt, but old ones are
    # dead weight. The catalog calls this `review` rather than guessing.
    "Library/Developer/Xcode/Archives/2024-11-14/App.xcarchive/Info.plist": 430 * KB,
    ".npm/_cacache/content-v2/sha512/ab/cd/blob": 380 * KB,
    # Credentials: never-delete whatever they contain.
    ".ssh/id_ed25519": 1 * KB,
    ".ssh/known_hosts": 3 * KB,
    # Things you would hate to lose.
    "Documents/contract-signed.pdf": 90 * KB,
    "Archive/clients-2021/final-delivery.zip": 640 * KB,
    # Downloads, shaped after a real one: 8.6 GB over 124 files, where two files
    # were 97% of it and 93 PDFs were noise. The long tail is not the problem.
    "Downloads/screen-recording-2024-11-14.mp4": 5200 * KB,
    "Downloads/dataset-export.zip": 3100 * KB,
    "Downloads/installer.dmg": 520 * KB,
    "Downloads/invoice-2024-01.pdf": 3 * KB,
    "Downloads/invoice-2024-02.pdf": 3 * KB,
    "Downloads/invoice-2024-03.pdf": 4 * KB,
    "Downloads/notes.txt": 4 * KB,
}

LOCKED = "Library/Application Support/locked"
"""Made unreadable. Its contents must never reach the total."""

LOCKED_CONTENTS = 999 * KB

SYMLINK = "shortcut-to-app"
SYMLINK_TARGET = "Sites/client-app"


DEMO_FILES: dict[str, int] = {
    "Desktop/Bakery Menu Draft.txt": 2 * KB,
    # Two projects in Downloads. This is not in FILES, because a project turns
    # Downloads from one folder nobody can name into loose files around a known one,
    # and other scenarios are about the first of those.
    "Downloads/old-site/package.json": 1 * KB,
    "Downloads/old-site/src/main.js": 4 * KB,
    "Downloads/old-site/node_modules/webpack/lib/index.js": 1200 * KB,
    "Downloads/old-site/node_modules/jquery/dist/jquery.js": 280 * KB,
    "Downloads/Acme Landing Page/package.json": 1 * KB,
    "Downloads/Acme Landing Page/src/main.js": 8 * KB,
    "Downloads/Acme Landing Page/node_modules/vite/dist/index.js": 900 * KB,
    "Downloads/Acme Landing Page/node_modules/svelte/compiler/index.js": 640 * KB,
    "Downloads/Coastal Walk Raw Clip.mov": 2400 * KB,
    "Downloads/Harbour Festival Promo.mov": 4200 * KB,
}

DEMO_COPIES = {
    "Downloads/Harbour Festival Promo copy.mov": "Downloads/Harbour Festival Promo.mov",
}
"""Byte for byte the same file twice, for the duplicates."""

DEMO_AGES: dict[str, int] = {
    "Downloads": 200,
    "Downloads/screen-recording-2024-11-14.mp4": 748,
    "Downloads/dataset-export.zip": 900,
    "Downloads/installer.dmg": 500,
    "Downloads/old-site": 1200,
    "Downloads/Acme Landing Page": 40,
    "Downloads/Garden Club Archive": 2000,
}
"""Days since a file was last opened. The longest path that covers a file wins."""

ARCHIVE_YEARS = 10

DEMO_MARK = ".sift-demo-home"
"""Only build_demo leaves this file, so the recorder can tell its home from a real one."""

GROWS_FROM = 100 * KB
"""Scaling leaves smaller files alone. A text file stays a text file."""


@dataclass(frozen=True)
class Machine:
    root: Path
    files: Mapping[str, int] = field(default_factory=lambda: FILES)

    @property
    def readable_bytes(self) -> int:
        """Everything the scanner should be able to see and count, exactly once."""
        return sum(self.files.values())

    def path(self, relpath: str) -> Path:
        return self.root / relpath


def _filler(relpath: str, size: int) -> bytes:
    """Distinct bytes per file, deterministically.

    Writing zeros everywhere would make any two files of equal size genuinely
    byte-identical, so duplicate detection would find pairs the fixture never
    meant to create. Real files differ; so do these.
    """
    seed = relpath.encode()
    return (seed * (size // len(seed) + 1))[:size]


def build(root: Path) -> Machine:
    for relpath, size in FILES.items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_filler(relpath, size))

    locked = root / LOCKED
    locked.mkdir(parents=True, exist_ok=True)
    (locked / "secret.bin").write_bytes(b"\0" * LOCKED_CONTENTS)
    locked.chmod(0o000)

    (root / SYMLINK).symlink_to(root / SYMLINK_TARGET)

    return Machine(root=root)


def build_demo(home: Path, scale: int = 1) -> Machine:
    """The same machine, as a home folder that looks real on screen.

    *home* must not exist yet, so this can never build over somebody's files.
    """
    home.mkdir()
    (home / DEMO_MARK).touch()
    build(home)

    extra = DEMO_FILES | _archive(years=min(scale, ARCHIVE_YEARS))
    for relpath, size in extra.items():
        target = home / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_filler(relpath, size))

    files = {
        relpath: size * scale if size >= GROWS_FROM else size
        for relpath, size in (FILES | extra).items()
    }
    if scale > 1:
        _grow(home, {relpath: size for relpath, size in files.items() if size >= GROWS_FROM})
    for copy, original in DEMO_COPIES.items():
        _clone(home / original, home / copy)
        files[copy] = files[original]

    for relpath in files:
        _last_opened(home / relpath, days_ago=_age(relpath))
    return Machine(root=home, files=files)


def _archive(years: int) -> dict[str, int]:
    """Many small folders, because a scan is only worth watching if it takes a while.

    One day a year has a film in it. The map draws folders as they are read, so the
    films are what fills it bit by bit.
    """
    folder = "Downloads/Garden Club Archive"
    first = 2021 - years
    letters = {
        f"{folder}/{year}/{month:02}/{day:02}/letter.txt": 4 * KB
        for year in range(first, 2021)
        for month in range(1, 13)
        for day in range(1, 29)
    }
    films = {
        f"{folder}/{year}/06/14/Summer Fair {year}.mov": (200 + 60 * (year - first)) * KB
        for year in range(first, 2021)
    }
    return letters | films


def _grow(home: Path, sizes: Mapping[str, int]) -> None:
    """Make files as big as *sizes* says, at the disk cost of the biggest one.

    Every other file is a clone of it, cut to length. APFS counts a clone in full
    and stores only what differs, which a sparse file would not do for the first
    half: it holds no blocks, so it shows up as nothing.
    """
    biggest = max(sizes, key=lambda relpath: sizes[relpath])
    block = _filler(biggest, 1024 * KB)
    with (home / biggest).open("wb") as growing:
        for _ in range(sizes[biggest] // len(block) + 1):
            growing.write(block)
        growing.truncate(sizes[biggest])

    for relpath, size in sizes.items():
        if relpath == biggest:
            continue
        _clone(home / biggest, home / relpath)
        with (home / relpath).open("r+b") as clone:
            clone.write(_filler(relpath, 4 * KB))
            clone.truncate(size)


def _clone(source: Path, target: Path) -> None:
    if platform.system() == "Darwin":
        subprocess.run(["cp", "-c", source, target], check=True)
    else:
        shutil.copyfile(source, target)


def _age(relpath: str) -> int:
    covering = [top for top in DEMO_AGES if f"{relpath}/".startswith(f"{top}/")]
    return DEMO_AGES[max(covering, key=len)] if covering else 0


def _last_opened(path: Path, days_ago: int) -> None:
    when = time.time() - days_ago * 86_400
    os.utime(path, (when, when))


def unlock(root: Path) -> None:
    """Restore permissions so temp cleanup can't fail."""
    for path in sorted(root.rglob("*"), reverse=True):
        if not path.is_symlink() and path.is_dir():
            path.chmod(0o755)


def running_as_root() -> bool:
    """Root bypasses directory permissions, so the locked directory wouldn't lock."""
    return os.geteuid() == 0
