"""Steps for tests/features/page.feature.

The real page source and the real committed build, read from disk.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import NamedTuple

import pytest
from pytest_bdd import given, scenarios, then, when

REPO = Path(__file__).resolve().parents[2]

FINGERPRINTED = ("src", "static", "package-lock.json", "svelte.config.js", "vite.config.ts")
"""What the built page is made from, inside `web/`. svelte.config.js holds the same list."""

scenarios("page.feature")


class Page(NamedTuple):
    source: Path
    built: Path


def files_under(path: Path) -> list[Path]:
    if path.name.startswith("."):
        return []
    if path.is_dir():
        return [file for child in path.iterdir() for file in files_under(child)]
    return [path]


def fingerprint(source: Path) -> str:
    """The same sum svelte.config.js works out, so a build can be checked without npm."""
    names = sorted(
        file.relative_to(source).as_posix()
        for part in FINGERPRINTED
        for file in files_under(source / part)
    )
    lines = [
        f"{hashlib.sha256((source / name).read_bytes()).hexdigest()}  {name}\n" for name in names
    ]
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def check_built_from_source(page: Page) -> None:
    carried = json.loads((page.built / "_app" / "version.json").read_text())["version"]
    expected = fingerprint(page.source)
    assert carried == expected, (
        f"The built page carries {carried}, but its source has the fingerprint {expected}. "
        "Build the page again with `npm run build` in web/, and commit the result."
    )


@given("the page source and the built page in this repo", target_fixture="page")
def page_in_this_repo() -> Page:
    return Page(source=REPO / "web", built=REPO / "sift" / "api" / "static")


@then("the built page carries the fingerprint of that source")
def built_page_carries_fingerprint(page: Page) -> None:
    check_built_from_source(page)


@when("one word changes in a copy of the source", target_fixture="changed_copy")
def one_word_changes(page: Page, tmp_path: Path) -> Page:
    copy = tmp_path / "web"
    copy.mkdir()
    for part in FINGERPRINTED:
        original = page.source / part
        if original.is_dir():
            shutil.copytree(original, copy / part)
        else:
            shutil.copy2(original, copy / part)
    copied = Page(source=copy, built=page.built)
    # Proves the copy itself is faithful, so only the changed word can fail it.
    check_built_from_source(copied)

    start = copy / "src" / "lib" / "components" / "Start.svelte"
    before = start.read_text()
    assert before.count("Where should I look?") == 1
    start.write_text(before.replace("Where should I look?", "Where could I look?"))
    return copied


@then("this check fails on the copy, and says to build the page again")
def check_fails_on_the_copy(changed_copy: Page) -> None:
    with pytest.raises(AssertionError, match="Build the page again with `npm run build`"):
        check_built_from_source(changed_copy)
