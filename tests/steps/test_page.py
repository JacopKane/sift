"""Steps for tests/features/page.feature.

The real page, served by the real sift, clicked in a real browser on a pretend
Mac. For the fingerprint, the real page source and the real committed build.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from playwright.sync_api import Locator, Request, expect, sync_playwright
from playwright.sync_api import Page as BrowserPage
from pytest_bdd import given, parsers, scenarios, then, when

from scripts.record_media import sift_on
from sift.survey import candidates_for_model, survey
from tests import machine as machine_module
from tests.machine import DEMO_MARK, Machine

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


@then("the page says how many things went unjudged, and why")
def says_what_went_unjudged(demo: Machine, browser_page: BrowserPage) -> None:
    surveyed = deque(survey(demo.path("Downloads"), home=demo.root), maxlen=1)[0]
    unjudged = len(candidates_for_model(surveyed))
    assert unjudged > 0

    notice = browser_page.get_by_role("alert")
    expect(notice).to_contain_text(f"{unjudged} things went unjudged")
    why = re.search(r"could not be reached \((.+)\)\.", notice.inner_text())
    assert why, notice.inner_text()
    # Sift's own words, and only about its own key. The library may have found another
    # one, and then "there is no key" would be wrong.
    assert why[1].startswith("sift has no key for "), f"the reason given is {why[1]!r}"


@when('I press Shift+Tab from "Try again" beside that message')
def shift_tab_from_try_again(browser_page: BrowserPage) -> None:
    browser_page.get_by_role("alert").get_by_role("button", name="Try again").focus()
    browser_page.keyboard.press("Shift+Tab")


@then('the keys are on the message, which sift names "Message from sift"')
def keys_on_the_message(browser_page: BrowserPage) -> None:
    # A long message scrolls in its own box. Only a box the keys can reach can be
    # scrolled without a mouse, and not every browser lets them reach it by itself.
    expect(browser_page.get_by_role("group", name="Message from sift")).to_be_focused()


@when('I press "Try again" beside that message', target_fixture="asked_first")
def try_again_beside_the_notice(browser_page: BrowserPage, requests_sent: list[str]) -> Request:
    """The first thing the press asks sift for. `requests_sent` starts listening before it."""
    with browser_page.expect_request(lambda request: "/api/" in request.url) as asked:
        browser_page.get_by_role("alert").get_by_role("button", name="Try again").click()
    return asked.value


@then("sift surveys Downloads again, and does not run Undo")
def surveys_again_without_undo(
    demo: Machine, browser_page: BrowserPage, requests_sent: list[str], asked_first: Request
) -> None:
    address = urlsplit(asked_first.url)
    assert (asked_first.method, address.path) == ("GET", "/api/survey"), asked_first.url
    assert parse_qs(address.query)["root"] == [str(demo.path("Downloads"))]
    # Without a key the new survey ends on the same notice. Waiting for it gives a late
    # request time to arrive before the list is read.
    expect(browser_page.get_by_role("alert")).to_contain_text("things went unjudged")
    assert not [sent for sent in requests_sent if "/api/undo" in sent], requests_sent


# ---------------------------------------------------- emptying and undoing ----

EMPTIED = 30_000
"""Milliseconds for an emptying, which starts after a count of five seconds."""


@pytest.fixture
def requests_sent(browser_page: BrowserPage) -> list[str]:
    """Method and address of each request the page sends after the first step that asks."""
    sent: list[str] = []
    browser_page.on("request", lambda request: sent.append(f"{request.method} {request.url}"))
    return sent


def status_line(browser_page: BrowserPage, starts_with: str) -> Locator:
    return browser_page.get_by_role("status").filter(
        has_text=re.compile(f"^{re.escape(starts_with)}")
    )


def row_folders(demo: Machine, label: str) -> list[Path]:
    """Every folder in Downloads that the row *label* stands for, as the demo was built."""
    downloads = demo.path("Downloads")
    folders = set()
    for file in map(demo.path, demo.files):
        parts = file.relative_to(downloads).parts if file.is_relative_to(downloads) else ()
        if len(parts) > 2 and parts[1] == label:
            folders.add(downloads / parts[0] / label)
    return sorted(folders)


@when(parsers.parse('I put "{label}" in the Trash panel and empty it'), target_fixture="emptied")
def put_in_and_empty(demo: Machine, browser_page: BrowserPage, label: str) -> Path:
    """One of the folders that left. The row holds several, and one press takes all of them."""
    there = row_folders(demo, label)
    assert len(there) > 1, "the row should hold more than one folder, as on a real Mac"
    browser_page.get_by_role("button", name=f"Add {label} to the Trash").click()
    browser_page.get_by_role("button", name=re.compile("^Empty")).click()
    expect(status_line(browser_page, "moved ")).to_be_visible(timeout=EMPTIED)
    left = [folder for folder in there if folder.exists()]
    assert not left, f"left: {left}"
    return there[0]


@then(
    parsers.parse(
        'the row "{label}" is no longer in the list, and every folder it stood for is in the Trash'
    )
)
def row_gone_and_all_in_the_trash(demo: Machine, browser_page: BrowserPage, label: str) -> None:
    expect(browser_page.get_by_role("button", name=f"Add {label} to the Trash")).to_have_count(0)
    there = row_folders(demo, label)
    assert not [folder for folder in there if folder.exists()]
    assert len(list(demo.path(".Trash").glob(f"*-{label}"))) == len(there)


@when(parsers.parse('something new stands where that "{name}" was'))
def something_new_in_its_place(emptied: Path, name: str) -> None:
    assert emptied.name == name
    emptied.mkdir()
    (emptied / "new.txt").write_text("made after the emptying")


@when("I press Undo")
def press_undo(browser_page: BrowserPage) -> None:
    browser_page.get_by_role("button", name="Undo the last emptying").click()


@then(
    parsers.parse(
        'the page says that "{name}" stayed in the Trash, because something is in its place'
    )
)
def says_why_it_stayed(browser_page: BrowserPage, emptied: Path, name: str) -> None:
    assert emptied.name == name
    expect(browser_page.get_by_role("alert")).to_contain_text(
        f"{emptied} stayed in the Trash, because something is in its place."
    )


@when('I move the new one aside, and press "Try again" beside that reason')
def move_aside_and_try_again(
    emptied: Path, browser_page: BrowserPage, requests_sent: list[str]
) -> None:
    assert (emptied / "new.txt").is_file()
    emptied.rename(emptied.with_name(f"{emptied.name}-new"))
    browser_page.get_by_role("alert").get_by_role("button", name="Try again").click()


@then(parsers.parse('that "{name}" is back where it was, and the page did not survey again'))
def back_without_a_survey(
    demo: Machine,
    browser_page: BrowserPage,
    requests_sent: list[str],
    emptied: Path,
    name: str,
) -> None:
    assert emptied.name == name
    # The whole line, because the first Undo already said "put 1 back, 1 could not go back".
    expect(status_line(browser_page, "put 1 back")).to_have_text("put 1 back")
    expect(browser_page.get_by_role("alert")).to_have_count(0)
    folders = row_folders(demo, name)
    files = [
        demo.path(file)
        for file in demo.files
        if any(demo.path(file).is_relative_to(folder) for folder in folders)
    ]
    assert emptied in folders
    assert all(file.is_file() for file in files)
    assert [sent for sent in requests_sent if "/api/" in sent] == [
        f"POST {browser_page.url}api/undo"
    ]


class OtherSift:
    """Holds the lock on the record, as a second sift does while it empties or undoes."""

    def __init__(self, record_folder: Path) -> None:
        self.record_folder = record_folder
        self.lock: int | None = None

    def hold(self) -> None:
        self.lock = os.open(self.record_folder, os.O_RDONLY)
        fcntl.flock(self.lock, fcntl.LOCK_EX)

    def let_go(self) -> None:
        if self.lock is not None:
            os.close(self.lock)  # Which unlocks it.
            self.lock = None


@pytest.fixture
def other_sift(demo: Machine) -> Iterator[OtherSift]:
    other = OtherSift(demo.path(".sift"))
    yield other
    other.let_go()


def undo_button(browser_page: BrowserPage) -> Locator:
    return browser_page.get_by_role("button", name="Undo the last emptying")


def empty_button(browser_page: BrowserPage) -> Locator:
    return browser_page.get_by_role("button", name=re.compile("^Empty"))


def try_again_button(browser_page: BrowserPage) -> Locator:
    return browser_page.get_by_role("alert").get_by_role("button", name="Try again")


@when(parsers.parse('I put "{label}" in the Trash panel and press Empty'), target_fixture="picked")
def put_in_and_press_empty(demo: Machine, browser_page: BrowserPage, label: str) -> list[Path]:
    """Every folder the row holds. One press takes all of them, and none has moved yet."""
    there = row_folders(demo, label)
    assert len(there) > 1, "the row should hold more than one folder, as on a real Mac"
    browser_page.get_by_role("button", name=f"Add {label} to the Trash").click()
    expect(browser_page.get_by_role("complementary", name="Trash")).to_contain_text(label)
    empty_button(browser_page).click()
    expect(status_line(browser_page, "Moving ")).to_be_visible()
    return there


@when("another sift holds the record, and I press Undo during the count")
def hold_and_undo(
    browser_page: BrowserPage, other_sift: OtherSift, requests_sent: list[str]
) -> None:
    other_sift.hold()
    with browser_page.expect_request(lambda request: request.url.endswith("/api/undo")):
        undo_button(browser_page).click()


@then("the count stops, and Undo and Empty are off")
def count_stops_and_buttons_off(browser_page: BrowserPage) -> None:
    # Well inside the five seconds, so a count that went on would still show.
    expect(status_line(browser_page, "Moving ")).to_have_count(0, timeout=1000)
    expect(undo_button(browser_page)).to_have_attribute("aria-disabled", "true")
    expect(empty_button(browser_page)).to_have_attribute("aria-disabled", "true")


@then("pressing Undo or Empty again sends nothing")
def pressing_again_sends_nothing(browser_page: BrowserPage, requests_sent: list[str]) -> None:
    # Forced, because Playwright will not press what says it is off, and a person can.
    undo_button(browser_page).click(force=True)
    empty_button(browser_page).click(force=True)
    # One second, or a count that started could end inside the wait.
    expect(status_line(browser_page, "Moving ")).to_have_count(0, timeout=1000)
    browser_page.wait_for_timeout(1000)
    assert [sent for sent in requests_sent if "/api/" in sent] == [
        f"POST {browser_page.url}api/undo"
    ]


@when("the other sift lets go")
def other_sift_lets_go(other_sift: OtherSift) -> None:
    other_sift.let_go()


@then(parsers.parse('Undo answers, and "{label}" stays in the Trash panel and in its place'))
def undo_answers_and_it_stays(
    browser_page: BrowserPage, requests_sent: list[str], picked: list[Path], label: str
) -> None:
    expect(status_line(browser_page, "nothing to undo")).to_be_visible()
    expect(undo_button(browser_page)).to_have_attribute("aria-disabled", "false")
    # Longer than the count, so an emptying it had started would have come by now.
    browser_page.wait_for_timeout(6000)
    expect(browser_page.get_by_role("complementary", name="Trash")).to_contain_text(label)
    assert all(folder.is_dir() for folder in picked)
    assert not [sent for sent in requests_sent if "/api/basket/empty" in sent]


@when("another sift holds the record until the count is over")
def hold_until_the_count_is_over(
    browser_page: BrowserPage, other_sift: OtherSift, requests_sent: list[str]
) -> None:
    other_sift.hold()
    # Ten seconds, because the count before it takes five.
    with browser_page.expect_request(
        lambda request: "/api/basket/empty" in request.url, timeout=10_000
    ):
        pass


@then('the emptying waits, and Undo, Empty and "Try again" beside that message are off')
def emptying_waits_and_buttons_off(browser_page: BrowserPage, picked: list[Path]) -> None:
    expect(undo_button(browser_page)).to_have_attribute("aria-disabled", "true")
    expect(empty_button(browser_page)).to_have_attribute("aria-disabled", "true")
    expect(try_again_button(browser_page)).to_have_attribute("aria-disabled", "true")
    expect(status_line(browser_page, "moved ")).to_have_count(0)
    assert all(folder.is_dir() for folder in picked)


@then('pressing Undo, Empty or "Try again" meanwhile sends nothing')
def pressing_meanwhile_sends_nothing(browser_page: BrowserPage, requests_sent: list[str]) -> None:
    # Forced, because Playwright will not press what says it is off, and a person can.
    undo_button(browser_page).click(force=True)
    empty_button(browser_page).click(force=True)
    # A survey now and the answer of the emptying would both draw the map.
    try_again_button(browser_page).click(force=True)
    # A second count would show at once, and stay for five seconds.
    expect(status_line(browser_page, "Moving ")).to_have_count(0, timeout=1000)
    browser_page.wait_for_timeout(1000)
    asked = [sent for sent in requests_sent if "/api/" in sent]
    assert len(asked) == 1, asked
    assert asked[0].startswith(f"POST {browser_page.url}api/basket/empty?"), asked


@then(
    parsers.parse(
        'the emptying answers, and every "{label}" of the row is in the Trash with no Undo sent'
    )
)
def emptying_answers_without_undo(
    demo: Machine,
    browser_page: BrowserPage,
    requests_sent: list[str],
    picked: list[Path],
    label: str,
) -> None:
    expect(status_line(browser_page, "moved ")).to_be_visible(timeout=EMPTIED)
    expect(undo_button(browser_page)).to_have_attribute("aria-disabled", "false")
    left = [folder for folder in picked if folder.exists()]
    assert not left, f"left: {left}"
    # An Undo that went through after the emptying would have brought them back.
    assert len(list(demo.path(".Trash").glob(f"*-{label}"))) == len(picked)
    assert not [sent for sent in requests_sent if "/api/undo" in sent], requests_sent


@when('another sift holds the record, and I press "Try again" beside that reason')
def hold_and_try_again(
    browser_page: BrowserPage, other_sift: OtherSift, requests_sent: list[str]
) -> None:
    other_sift.hold()
    with browser_page.expect_request(lambda request: request.url.endswith("/api/undo")):
        try_again_button(browser_page).click()


@then('"Try again" is off, and pressing it again sends nothing')
def try_again_is_off(browser_page: BrowserPage, requests_sent: list[str]) -> None:
    expect(try_again_button(browser_page)).to_have_attribute("aria-disabled", "true")
    # Forced, because Playwright will not press what says it is off, and a person can.
    try_again_button(browser_page).click(force=True)
    browser_page.wait_for_timeout(1000)
    assert [sent for sent in requests_sent if "/api/" in sent] == [
        f"POST {browser_page.url}api/undo"
    ]


@then(parsers.parse('Undo answers once, and the page still says why "{name}" stayed in the Trash'))
def undo_answers_once(
    browser_page: BrowserPage, requests_sent: list[str], emptied: Path, name: str
) -> None:
    assert emptied.name == name
    # On again only when the Undo that waited has answered.
    expect(try_again_button(browser_page)).to_have_attribute("aria-disabled", "false")
    expect(browser_page.get_by_role("alert")).to_contain_text(
        f"{emptied} stayed in the Trash, because something is in its place."
    )
    assert (emptied / "new.txt").is_file()
    assert [sent for sent in requests_sent if "/api/" in sent] == [
        f"POST {browser_page.url}api/undo"
    ]


# ------------------------------------------------ a link on another website ----


class OtherWebsite(NamedTuple):
    address: str
    sift: str
    link: str
    """Sift's address with Downloads in it, which the website links to."""


@given(
    "sift runs on it, and another website has a link to sift with Downloads in it",
    target_fixture="other_website",
)
def sift_and_another_website(demo: Machine, scratch: Path) -> Iterator[OtherWebsite]:
    """A real page on a real server. Only its name differs from sift's, as a website's does."""
    folder = scratch / "other-website"
    folder.mkdir()
    serve = partial(SimpleHTTPRequestHandler, directory=str(folder))
    with sift_on(demo.root) as sift, ThreadingHTTPServer(("127.0.0.1", 0), serve) as website:
        link = f"{sift}?root={quote(str(demo.path('Downloads')))}"
        (folder / "index.html").write_text(f'<a href="{link}">Free up your disk</a>')
        # After the page has loaded, and with no click, as a page can do to its own tab.
        goes = f'setTimeout(() => (location.href = "{link}"), 100)'
        (folder / "sends.html").write_text(
            f'<script>addEventListener("load", () => {goes})</script>'
        )
        serving = threading.Thread(target=website.serve_forever)
        serving.start()
        try:
            # Sift is at 127.0.0.1, so to the browser this name is another website.
            yield OtherWebsite(f"http://localhost:{website.server_port}/", sift, link)
        finally:
            website.shutdown()
            serving.join()


@when(parsers.parse("I open that website, and {how_i_get_to_sift}"))
def open_the_website(
    browser_page: BrowserPage,
    other_website: OtherWebsite,
    requests_sent: list[str],
    how_i_get_to_sift: str,
) -> None:
    """`requests_sent` is asked for here, so it listens before the tab goes to sift."""
    if how_i_get_to_sift == "I click the link":
        browser_page.goto(other_website.address)
        browser_page.get_by_role("link", name="Free up your disk").click()
    elif how_i_get_to_sift == "the website sends the tab by itself":
        browser_page.goto(f"{other_website.address}sends.html")
    else:
        raise AssertionError(f"nothing does {how_i_get_to_sift!r}")
    browser_page.wait_for_url(re.compile(f"^{re.escape(other_website.sift)}"))


@then("I am on sift's first screen, and its address names no folder")
def on_the_first_screen(browser_page: BrowserPage, other_website: OtherWebsite) -> None:
    places = browser_page.get_by_role("region", name="Drop a folder to analyse")
    expect(places).to_contain_text("Where should I look?")
    expect(places.get_by_role("button", name=re.compile("^Downloads"))).to_be_visible()
    assert browser_page.url == other_website.sift


@then("sift was never asked to survey")
def never_asked_to_survey(browser_page: BrowserPage, requests_sent: list[str]) -> None:
    # One second, so a request that came late would be in the list too.
    browser_page.wait_for_timeout(1000)
    # The first screen asks for the places. That request shows the list was listening
    # when sift's page loaded, so an empty list cannot pass for "never asked".
    assert [sent for sent in requests_sent if "/api/places" in sent], requests_sent
    assert not [sent for sent in requests_sent if "/api/survey" in sent], requests_sent


@when("I type the same address myself")
def type_the_same_address(browser_page: BrowserPage, other_website: OtherWebsite) -> None:
    browser_page.goto(other_website.link)


@then("sift surveys Downloads at once")
def surveys_downloads_at_once(
    demo: Machine, browser_page: BrowserPage, requests_sent: list[str]
) -> None:
    # Without a key the survey ends on this notice, and nothing was clicked to get it.
    expect(browser_page.get_by_role("alert")).to_contain_text("things went unjudged")
    asked = [urlsplit(sent.split(" ", 1)[1]) for sent in requests_sent if "/api/survey" in sent]
    assert [parse_qs(address.query)["root"] for address in asked] == [[str(demo.path("Downloads"))]]


# ---------------------------------------------------------------- recording ----


class Recording(NamedTuple):
    home: Path
    pictures: Path
    outside: Path
    """A temp folder beside the demo home, which a wrong Trash or record leads to."""


class Stopped(NamedTuple):
    before: dict[Path, int]
    run: subprocess.CompletedProcess[str]


def record(recording: Recording) -> subprocess.CompletedProcess[str]:
    """Run the recorder on the one shot that really moves something.

    With a harmless shot, a recorder that lost its checks would still look safe.
    """
    command: list[str | Path] = ["--home", recording.home, "--out", recording.pictures, "basket"]
    return subprocess.run(
        [sys.executable, "-m", "scripts.record_media", *command],
        cwd=REPO,
        capture_output=True,
        text=True,
    )


def everything_under(folder: Path) -> dict[Path, int]:
    """Each file and where it is. Folders are left out, as sift makes its own at start."""
    return {
        path.relative_to(folder): path.lstat().st_size
        for path in folder.rglob("*")
        if not path.is_dir()
    }


def new_recording(parent: Path) -> Recording:
    parent.mkdir()
    recording = Recording(parent / "home", parent / "pictures", parent / "outside")
    machine_module.build_demo(recording.home)
    recording.pictures.mkdir()
    recording.outside.mkdir()
    return recording


def lead_outside(link: Path, outside: Path) -> None:
    link.symlink_to(outside, target_is_directory=True)


@given(
    parsers.parse("a recording on the demo machine, but {what_is_wrong}"),
    target_fixture="recording",
)
def recording_with_something_wrong(scratch: Path, what_is_wrong: str) -> Recording:
    # First the same shot with nothing wrong, so that stopping is not all it can do.
    good = new_recording(scratch / "good")
    finished = record(good)
    assert finished.returncode == 0, finished.stderr
    assert [picture.name for picture in good.pictures.iterdir()] == ["basket.png"]
    assert list((good.home / ".Trash").glob("*-node_modules")), "the shot moved nothing"

    if what_is_wrong == "the page shows the real user's name":
        return new_recording(scratch / pwd.getpwuid(os.getuid()).pw_name)

    recording = new_recording(scratch / "demo")
    if what_is_wrong == "the Trash is outside the demo home":
        lead_outside(recording.home / ".Trash", recording.outside)
    elif what_is_wrong == "the record is outside the demo home":
        lead_outside(recording.home / ".sift", recording.outside)
    elif what_is_wrong == "the home is not a demo home":
        # A temp folder like the others, so a recorder that lost this check clicks there.
        (recording.home / DEMO_MARK).unlink()
    else:
        raise AssertionError(f"nothing stages {what_is_wrong!r}")
    return recording


@when("I start the recorder", target_fixture="stopped")
def start_the_recorder(recording: Recording) -> Stopped:
    before = everything_under(recording.home)
    return Stopped(before, record(recording))


@then(parsers.parse("it stops before the first click, and says {what_i_read}"))
def stops_before_the_first_click(recording: Recording, stopped: Stopped, what_i_read: str) -> None:
    said = {
        "where the Trash is": f"the Trash is at {recording.outside}",
        "where the record is": f"the record is at {recording.outside / 'record.json'}",
        "which words on the page it found": pwd.getpwuid(os.getuid()).pw_name,
        "which folder it refused": f"{recording.home} is not a demo home",
    }[what_i_read]
    assert stopped.run.returncode != 0, stopped.run.stdout
    assert "click" not in stopped.run.stdout, stopped.run.stdout
    assert said in stopped.run.stderr, stopped.run.stderr


@then("nothing moved and no picture was saved")
def nothing_moved(recording: Recording, stopped: Stopped) -> None:
    assert everything_under(recording.home) == stopped.before
    assert list(recording.outside.iterdir()) == []
    assert list(recording.pictures.iterdir()) == []
