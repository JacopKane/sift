"""Steps for tests/features/page.feature.

The real page, served by the real sift, clicked in a real browser on a pretend
Mac. For the fingerprint, the real page source and the real committed build.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from playwright.sync_api import Locator, expect, sync_playwright
from playwright.sync_api import Page as BrowserPage
from pytest_bdd import given, parsers, scenarios, then, when

from scripts.record_media import sift_on
from sift.survey import candidates_for_model, survey
from tests import machine as machine_module
from tests.machine import Machine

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


# ------------------------------------------------------- clicking the page ----


@pytest.fixture
def scratch() -> Iterator[Path]:
    """A temp folder whose path does not carry the user's name, as pytest's own does.

    The recorder refuses a page that shows that name, and the page shows paths.
    """
    with tempfile.TemporaryDirectory(prefix="sift-demo-") as folder:
        yield Path(folder).resolve()
        machine_module.unlock(Path(folder).resolve())


@pytest.fixture
def browser_page() -> Iterator[BrowserPage]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser.new_page(viewport={"width": 1280, "height": 800})
        browser.close()


@given(
    "the demo machine has Downloads and Desktop but no Pictures, and there is no model key",
    target_fixture="demo",
)
def demo_machine(scratch: Path) -> Machine:
    # No key, because sift_on gives sift an environment and a folder without one.
    demo = machine_module.build_demo(scratch / "home")
    assert demo.path("Downloads").is_dir()
    assert demo.path("Desktop").is_dir()
    assert not demo.path("Pictures").exists()
    return demo


@when("I open sift")
def open_sift(demo: Machine, browser_page: BrowserPage) -> Iterator[None]:
    with sift_on(demo.root) as address:
        browser_page.goto(address)
        yield


@then('"Where should I look?" offers Downloads and Desktop, and not Pictures')
def offers_the_places_that_exist(browser_page: BrowserPage) -> None:
    places = browser_page.get_by_role("region", name="Drop a folder to analyse")
    expect(places).to_contain_text("Where should I look?")
    expect(places.get_by_role("button", name=re.compile("^Downloads"))).to_be_visible()
    expect(places.get_by_role("button", name=re.compile("^Desktop"))).to_be_visible()
    expect(places.get_by_role("button", name=re.compile("^Pictures"))).to_have_count(0)


@when(parsers.parse('I pick Downloads, which holds the project "{project}"'))
def pick_downloads(demo: Machine, browser_page: BrowserPage, project: str) -> None:
    assert demo.path(f"Downloads/{project}/package.json").is_file()
    browser_page.get_by_role("button", name=re.compile("^Downloads")).click()


def row_named(browser_page: BrowserPage, label: str) -> Locator:
    return browser_page.get_by_role("listitem").filter(
        has=browser_page.get_by_role("button", name=re.compile(f"^Why {re.escape(label)} is "))
    )


@then(parsers.parse('the row "{label}" says "{verdict}", its size, its age and "{way_back}"'))
def row_says(
    demo: Machine, browser_page: BrowserPage, label: str, verdict: str, way_back: str
) -> None:
    row = row_named(browser_page, label)
    expect(row).to_have_count(1)
    expect(row).to_contain_text(verdict)

    inside = [
        demo.path(file) for file in demo.files if file.startswith("Downloads/") and label in file
    ]
    total = sum(file.stat().st_size for file in inside)
    expect(row).to_contain_text(f"{total / 1024 / 1024:.1f} MB")
    # 40 days since the newest of these projects was opened, as the fixture set it.
    expect(row).to_contain_text("5w ago")

    row.get_by_role("button", name=re.compile("^Why ")).click()
    expect(row).to_contain_text(way_back)


@then("the page says how many folders went unjudged, and why")
def says_what_went_unjudged(demo: Machine, browser_page: BrowserPage) -> None:
    surveyed = deque(survey(demo.path("Downloads"), home=demo.root), maxlen=1)[0]
    unjudged = len(candidates_for_model(surveyed))
    assert unjudged > 0

    notice = browser_page.get_by_role("alert")
    expect(notice).to_contain_text(f"{unjudged} folders went unjudged")
    why = re.search(r"could not be reached \((.+)\)\.", notice.inner_text())
    assert why, notice.inner_text()
    # Sift's own words, and only about its own key. The library may have found another
    # one, and then "there is no key" would be wrong.
    assert why[1].startswith("sift has no key for "), f"the reason given is {why[1]!r}"
