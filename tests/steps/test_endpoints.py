"""Steps for tests/features/endpoints.feature.

Real HTTP against the real app, over a real temp filesystem, with quarantine
pointed somewhere disposable. Nothing here calls a model.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from sift.basket import Basket
from sift.quarantine import Quarantine, Receipt
from tests.machine import KB, Machine
from tests.steps.conftest import (
    OpenPage,
    busy_with,
    layout,
    only_on_a_mac,
    press_empty,
    run,
    shown_by,
    small_enough_to_be_loose,
    until_they_wait,
)

scenarios("endpoints.feature")

THIS_COMPUTER = "http://127.0.0.1"
NODE_MODULES = "Sites/client-app/node_modules"
EMPTIED_EARLIER = "Sites/old-project/target"
SENT = ("Host", "Origin", "Sec-Fetch-Site")


@when("the browser surveys the machine", target_fixture="surveyed_plan")
def browser_surveys_for_endpoints(client: TestClient, machine: Machine) -> dict[str, Any]:
    response = client.get("/api/survey", params={"root": str(machine.root)})
    assert response.status_code == 200
    done = [frame for frame in response.text.split("\r\n\r\n") if "event: done" in frame]
    payload = json.loads(done[-1].split("data: ", 1)[1])
    return cast(dict[str, Any], payload["plan"])


@when(parsers.parse('the browser baskets "{relpath}"'), target_fixture="reply")
def browser_baskets(
    client: TestClient, machine: Machine, surveyed_plan: dict[str, Any], relpath: str
) -> Any:
    path = str(machine.path(relpath))
    rows = [*surveyed_plan["proposals"], *surveyed_plan["irreplaceable"]]
    (row,) = [row for row in rows if path in row["paths"]]
    return client.post(
        "/api/basket",
        json={
            "root": str(machine.root),
            "path": path,
            "taking": "row",
            **shown_by(row),
        },
    )


@when("the browser empties the basket", target_fixture="emptied")
def browser_empties(client: TestClient, machine: Machine, reply: Any) -> dict[str, Any]:
    response = press_empty(client, machine.root, basket=reply.json())
    assert response.status_code == 200, response.text
    return dict(response.json())


@when("the browser asks for duplicates", target_fixture="duplicates")
def browser_asks_duplicates(client: TestClient, machine: Machine) -> dict[str, Any]:
    response = client.get("/api/duplicates", params={"root": str(machine.root)})
    assert response.status_code == 200, response.text
    return dict(response.json())


@when("the browser sends a dropped folder", target_fixture="dropped")
def browser_sends_dropped(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/api/dropped",
        json={
            "name": "dropped-project",
            "files": [
                {"path": "package.json", "size_bytes": 2048},
                {"path": "node_modules/react/index.js", "size_bytes": 900_000},
                {"path": "src/main.ts", "size_bytes": 6000},
            ],
        },
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


@then("the response says what was freed")
def response_says_freed(emptied: dict[str, Any]) -> None:
    assert emptied["freed_bytes"] > 0
    assert emptied["moved"]


@then("the browser can undo it")
def browser_can_undo(client: TestClient, machine: Machine) -> None:
    response = client.post("/api/undo")
    assert response.status_code == 200
    assert response.json()["restored"]
    assert machine.path("Sites/client-app/node_modules").exists()


@then("the basket says it cannot be replaced")
def basket_says_cannot_be_replaced(reply: Any) -> None:
    assert reply.status_code == 200, reply.text
    verdicts = [item["verdict"] for item in reply.json()["items"]]
    assert "irreplaceable" in verdicts, (
        f"it went in unlabelled: {verdicts} — the browser has nothing to colour it with"
    )


@then(parsers.parse("it is told about a set of {count:d} identical files"))
def told_about_a_set(duplicates: dict[str, Any], count: int) -> None:
    sets = duplicates["sets"]
    assert sets, "no duplicate sets were reported"
    assert any(1 + len(entry["copies"]) == count for entry in sets)


@then("it is told how much deleting the copies would free")
def told_how_much(duplicates: dict[str, Any]) -> None:
    assert duplicates["reclaimable_bytes"] > 0


@then("it gets back a plan for what was dropped")
def gets_a_plan_for_dropped(dropped: dict[str, Any]) -> None:
    labels = [item["label"] for item in dropped["plan"]["proposals"]]
    assert "node_modules" in labels, labels
    assert dropped["chart"]["name"] == "dropped-project"


@then("nothing on the server's disk was read")
def nothing_on_server_read(dropped: dict[str, Any]) -> None:
    # Every path in the answer is under the dropped folder's own name, so none of
    # it came from a real filesystem the server walked.
    def paths(node: dict[str, Any]) -> list[str]:
        found = [node["path"]]
        for child in node["children"]:
            found.extend(paths(child))
        return found

    for path in paths(dropped["chart"]):
        assert not Path(path).is_absolute(), f"{path} looks like a real filesystem path"


@then(parsers.parse('"{relpath}" is gone from where it was'))
def endpoint_gone(machine: Machine, relpath: str) -> None:
    assert not machine.path(relpath).exists()


@then(parsers.parse('"{relpath}" is back where it was'))
def endpoint_back(machine: Machine, relpath: str) -> None:
    assert machine.path(relpath).exists()


@given(parsers.parse("{count:d} large files, half of them copies of the other half"))
def large_duplicate_files(machine: Machine, count: int) -> None:
    """Enough bytes that hashing them takes long enough to notice.

    Real files with real random contents — the point is the time the hashing
    actually costs, which a stub could not spend.
    """
    folder = machine.root / "Footage"
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(count // 2):
        blob = os.urandom(6 * 1024 * 1024)
        (folder / f"clip-{index}.mov").write_bytes(blob)
        (folder / f"clip-{index} copy.mov").write_bytes(blob)


@when("the browser starts looking for duplicates", target_fixture="scan")
def browser_starts_duplicates(client: TestClient, machine: Machine) -> Future[float]:
    pool = ThreadPoolExecutor(max_workers=2)

    def run() -> float:
        response = client.get("/api/duplicates", params={"root": str(machine.root)})
        assert response.status_code == 200, response.text
        return time.monotonic()

    return pool.submit(run)


@when("the browser asks for the page while that is still running", target_fixture="page")
def browser_asks_for_page(client: TestClient, scan: Future[float]) -> float:
    # Give the scan a head start so "finished first" cannot be a coincidence of
    # scheduling. If the request were being served on the event loop, this whole
    # call would queue behind it and arrive after.
    time.sleep(0.05)
    assert not scan.done(), "the duplicate scan finished too fast to prove anything"
    response = client.get("/")
    assert response.status_code == 200
    return time.monotonic()


@then("the page comes back before the duplicate scan does")
def page_comes_back_first(page: float, scan: Future[float]) -> None:
    assert page < scan.result(timeout=60), (
        "the page waited for the duplicate scan — a long job is holding the event loop, "
        "so the whole interface freezes while it runs"
    )


@then("the plan it gets back no longer offers it")
def plan_no_longer_offers(emptied: dict[str, Any], machine: Machine) -> None:
    gone = str(machine.path("Sites/client-app/node_modules"))
    plan = emptied.get("plan")
    assert plan is not None, (
        "emptying returned no plan, so the browser is still showing what it just "
        "moved — which reads as the delete having done nothing"
    )
    offered = [path for item in plan["proposals"] for path in item["paths"]]
    assert gone not in offered, f"{gone} is on disk no longer but still on offer"


@then("the map it gets back no longer draws it")
def map_no_longer_draws(emptied: dict[str, Any], machine: Machine) -> None:
    gone = str(machine.path("Sites/client-app/node_modules"))

    def paths(node: dict[str, Any]) -> list[str]:
        found = [node["path"]]
        for child in node["children"]:
            found.extend(paths(child))
        return found

    assert gone not in paths(emptied["chart"]), "the map still shows what was reclaimed"


@then("the totals came down by what was freed")
def totals_came_down(emptied: dict[str, Any], surveyed_plan: dict[str, Any]) -> None:
    before = surveyed_plan["surveyed_bytes"]
    after = emptied["plan"]["surveyed_bytes"]
    assert after < before, f"the disk got smaller but the total did not: {before} -> {after}"
    assert before - after == emptied["freed_bytes"], (
        f"freed {emptied['freed_bytes']} but the total moved by {before - after}"
    )


@then("nothing is counted twice in what comes back")
def nothing_counted_twice(emptied: dict[str, Any]) -> None:
    plan = emptied["plan"]
    seen: list[str] = [path for item in plan["proposals"] for path in item["paths"]]
    seen += [path for item in plan["irreplaceable"] for path in item["paths"]]
    assert len(seen) == len(set(seen)), (
        "a path is listed twice — rebuilding a plan from a tree the verdicts were "
        f"already written onto counts every judged item once from each source: {seen}"
    )
    claimed = sum(item["size_bytes"] for item in [*plan["proposals"], *plan["irreplaceable"]])
    assert claimed <= plan["surveyed_bytes"], (
        f"the plan promises {claimed} bytes out of {plan['surveyed_bytes']} surveyed"
    )


# ------------------------------------------- who is allowed to ask ----


def _headers_from(who: str) -> list[dict[str, str]]:
    """Every set of headers a browser could send for *who*.

    A website reaches sift in more than one way and the headers differ, so one
    refused request proves little. Each set has to get the same answer.
    """
    if who == "sift's own page":
        # A person can open sift by any of these names, on any port.
        addresses = [
            f"{name}{port}"
            for name in ("127.0.0.1", "localhost", "[::1]")
            for port in ("", ":8765")
        ]
        return [
            {"Host": address, "Origin": f"http://{address}", "Sec-Fetch-Site": "same-origin"}
            for address in addresses
        ]
    if who == "an address that only pretends to be this computer":
        # A website can point its own name at 127.0.0.1. The browser then sees one
        # origin, so only the Host still names the website.
        pretenders = ("other.example", "127.0.0.1.other.example", "localhost.other.example")
        return [
            {"Host": name, "Origin": f"http://{name}", "Sec-Fetch-Site": "same-origin"}
            for name in pretenders
        ]
    return [
        {"Origin": who, "Sec-Fetch-Site": "cross-site"},
        {"Origin": who},  # a browser older than Sec-Fetch-Site
        {"Origin": "null"},  # the same browser, from a sandboxed frame
        {"Sec-Fetch-Site": "cross-site"},  # an image or a link, which sends no Origin
    ]


def _on_disk(*roots: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for root in roots for path in root.rglob("*") if path.is_file()}


@given(
    '"node_modules" is in the basket, and an earlier emptying can be undone',
    target_fixture="disk_before",
)
def basket_and_earlier_emptying(
    client: TestClient, machine: Machine, held: Quarantine
) -> dict[Path, bytes]:
    plan = browser_surveys_for_endpoints(client, machine)
    browser_empties(client, machine, browser_baskets(client, machine, plan, EMPTIED_EARLIER))
    reply = browser_baskets(client, machine, plan, NODE_MODULES)

    assert [item["path"] for item in reply.json()["items"]] == [str(machine.path(NODE_MODULES))]
    assert [entry.original for entry in held.held()] == [machine.path(EMPTIED_EARLIER)]
    return _on_disk(machine.root, held.root)


@when(parsers.parse("{who} asks sift to {action}"), target_fixture="answers")
def asks_sift_to(client: TestClient, machine: Machine, who: str, action: str) -> list[Any]:
    method, url, params = {
        "empty the basket": ("POST", "/api/basket/empty", {"root": str(machine.root)}),
        "undo": ("POST", "/api/undo", {}),
        "survey Downloads with the model": (
            "GET",
            "/api/survey",
            {"root": str(machine.path("Downloads")), "judge": "true"},
        ),
    }[action]
    # Empty is sent with the basket the page shows, as sift's own page sends it, so
    # only the guard can be what refuses a website.
    return [
        client.request(
            method,
            url,
            params=params,
            headers=headers,
            json=_what_the_page_shows(client) if action == "empty the basket" else None,
        )
        for headers in _headers_from(who)
    ]


def _what_the_page_shows(client: TestClient) -> dict[str, Any]:
    basket = client.get("/api/basket").json()
    said = ("path", "whole", "size_bytes", "excluding")
    return {"shown": [{key: item[key] for key in said} for item in basket["items"]]}


@then(parsers.parse("sift answers {code:d}"))
def sift_answers(answers: list[Any], code: int) -> None:
    given = [
        (answer.status_code, {name: answer.request.headers.get(name) for name in SENT})
        for answer in answers
    ]
    assert all(status == code for status, _ in given), f"expected {code} every time, got {given}"


@then("nothing moved")
@then("nothing came back")
def disk_is_as_it_was(machine: Machine, held: Quarantine, disk_before: dict[Path, bytes]) -> None:
    # The whole machine, the Trash and the record in it, byte for byte.
    assert _on_disk(machine.root, held.root) == disk_before


@then("nothing was read and no model was asked")
def nothing_read_no_model(client: TestClient, machine: Machine, answers: list[Any]) -> None:
    for answer in answers:
        assert "event:" not in answer.text, f"a survey ran: {answer.text[:200]}"
    # Sift keeps every folder it has read, and reads before it asks the model. So a
    # folder it says it never surveyed was neither read nor sent anywhere.
    reply = client.get("/api/duplicates", params={"root": str(machine.path("Downloads"))})
    assert reply.status_code == 409, "sift has already read Downloads"


@then("node_modules is in the Trash with its line")
def node_modules_in_the_trash(
    machine: Machine, held: Quarantine, disk_before: dict[Path, bytes]
) -> None:
    original = machine.path(NODE_MODULES)
    assert not original.exists()
    lines = [entry for entry in held.held() if entry.original == original]
    assert len(lines) == 1, f"expected one line for node_modules, found {lines}"
    in_trash = {
        path.relative_to(lines[0].held_at): data
        for path, data in _on_disk(lines[0].held_at).items()
    }
    assert in_trash == {
        path.relative_to(original): data
        for path, data in disk_before.items()
        if path.is_relative_to(original)
    }


@when("a website asks for sift's page", target_fixture="pages")
def website_asks_for_the_page(client: TestClient) -> list[Any]:
    # FastAPI's /docs can send the same requests, so its two pages count as sift's.
    in_a_frame = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "iframe"}
    return [client.get(url, headers=in_a_frame) for url in ("/", "/docs", "/redoc")]


@then("sift tells the browser that no page may put it in a frame")
def no_page_may_frame_it(pages: list[Any]) -> None:
    told = {
        page.request.url.path: (page.status_code, page.headers.get("content-security-policy"))
        for page in pages
    }
    assert told == dict.fromkeys(("/", "/docs", "/redoc"), (200, "frame-ancestors 'none'"))


def _visits_sent_by(who: str) -> list[dict[str, str]]:
    """What a browser says about a visit to a page, for each way *who* can start one.

    A visit to a page carries no Origin, so Sec-Fetch-Site is all that names the sender.
    """
    if who == "a browser too old to say who sent it":
        return [{}]
    senders = {
        "https://other.example": [
            {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-User": "?1"},  # a click on its link
            {"Sec-Fetch-Site": "cross-site"},  # the website set the tab's address by itself
        ],
        "a page on another port of this computer": [{"Sec-Fetch-Site": "same-site"}],
        "the command line, or a typed address": [{"Sec-Fetch-Site": "none"}],
        "sift's own page": [{"Sec-Fetch-Site": "same-origin"}],
    }
    a_visit = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    return [a_visit | sender for sender in senders[who]]


@when(
    parsers.parse("{who} sends the browser to sift's page with Downloads in the link"),
    target_fixture="visits",
)
def sends_the_browser_to_the_page(client: TestClient, machine: Machine, who: str) -> list[Any]:
    link = {"root": str(machine.path("Downloads"))}
    # Followed as a browser follows it, which says the same about the sender each time.
    return [
        client.get("/", params=link, headers=said, follow_redirects=True)
        for said in _visits_sent_by(who)
    ]


@then(parsers.parse("the browser ends on {where}"))
def browser_ends_on(machine: Machine, visits: list[Any], where: str) -> None:
    folders_named = {
        "the plain page, which names no folder": [],
        "the page that names Downloads": [str(machine.path("Downloads"))],
    }[where]
    for visit in visits:
        said = {
            name: visit.request.headers.get(name) for name in ("Sec-Fetch-Site", "Sec-Fetch-User")
        }
        assert visit.status_code == 200, f"{said} got {visit.status_code}"
        assert visit.headers["content-type"].startswith("text/html"), said
        # The page surveys the folder in its address, so the address is what decides.
        ended_on = parse_qs(urlsplit(str(visit.url)).query).get("root", [])
        assert ended_on == folders_named, f"{said} ended on {visit.url}"
        # A copy the browser kept from a typed visit would survey for a website too.
        kept = {
            f"{answer.status_code} {answer.url}": answer.headers.get("cache-control")
            for answer in [*visit.history, visit]
        }
        assert set(kept.values()) == {"no-store"}, f"{said} got {kept}"


# --------------------------------------------- one survey, open in two tabs ----


@given("one survey of Downloads is open in two tabs", target_fixture="tabs")
def one_survey_in_two_tabs(
    client: TestClient, held: Quarantine, machine: Machine
) -> tuple[OpenPage, OpenPage]:
    downloads = machine.path("Downloads")
    small_enough_to_be_loose(downloads)
    (downloads / "old-site" / "src").mkdir(parents=True)
    (downloads / "old-site" / "package.json").write_bytes(b"{}")
    (downloads / "old-site" / "src" / "index.js").write_bytes(b"the only copy")
    first, second = (OpenPage(client, held, downloads) for _ in range(2))
    first.survey(judged=["loose files in Downloads"])
    second.show(first.plan, first.chart)
    return first, second


@given('I emptied the row "loose files in Downloads" in the first tab', target_fixture="left")
def emptied_in_the_first_tab(tabs: tuple[OpenPage, OpenPage]) -> dict[str, Any]:
    tabs[0].put_row_in_basket("loose files in Downloads")
    assert tabs[0].empty().moved
    assert tabs[0].root.exists(), "the row for loose files took the whole of Downloads"
    left = layout(tabs[0].root)
    assert "old-site" in left
    return left


@when("I press + on that same row in the second tab", target_fixture="replies")
def press_plus_in_the_second_tab(tabs: tuple[OpenPage, OpenPage]) -> list[Any]:
    row = tabs[1].row("loose files in Downloads")
    # The second press is the one a page sends that was opened before sift was
    # updated. It does not say whether it means the row or the folder.
    return [tabs[1].press_plus(row), tabs[1].take(row["paths"][0], taking=None)]


@then("sift answers that the row is out of date and to survey again")
def answers_out_of_date(replies: list[Any]) -> None:
    for reply in replies:
        assert reply.status_code == 409, reply.text
        assert "out of date" in reply.json()["detail"]
        assert "survey" in reply.json()["detail"].lower()


@then('the basket is still empty, and "old-site" and everything else in Downloads never moved')
def basket_empty_and_nothing_moved(
    tabs: tuple[OpenPage, OpenPage], held: Quarantine, left: dict[str, Any]
) -> None:
    lines = held.held()
    emptied = tabs[1].empty()
    assert not tabs[1].payload["moved"] and not emptied.refused, "something was in the basket"
    assert layout(tabs[1].root) == left
    assert held.held() == lines


@when(
    'I take the whole folder "old-site", as the button on an Ask answer does',
    target_fixture="reply",
)
def take_the_whole_folder(tabs: tuple[OpenPage, OpenPage]) -> Any:
    return tabs[1].take(tabs[1].root / "old-site", taking="folder")


@then('the whole of "old-site" is in the basket')
def whole_folder_in_the_basket(
    reply: Any, tabs: tuple[OpenPage, OpenPage], left: dict[str, Any]
) -> None:
    assert reply.status_code == 200, reply.text
    inside = [seen for name, seen in left.items() if name.startswith("old-site/")]
    size = sum(len(holds) for _, _, holds in inside)
    assert [(item["path"], item["size_bytes"]) for item in reply.json()["items"]] == [
        (str(tabs[1].root / "old-site"), size)
    ]


# ------------------------------------- a tab from before the last survey ----


BIG_ENOUGH_FOR_A_ROW = 1200 * KB


@given(parsers.parse('a project "app" with {what_is_in_it}'))
def app_with(machine: Machine, what_is_in_it: str) -> None:
    files = {
        "one big film": {"holiday/film.iso": BIG_ENOUGH_FOR_A_ROW, "holiday/notes.txt": KB},
        "two big films": {
            "holiday/film.iso": BIG_ENOUGH_FOR_A_ROW,
            "holiday/notes.txt": KB,
            "other.iso": BIG_ENOUGH_FOR_A_ROW,
        },
        "its own node_modules": {"node_modules/react/index.js": 300 * KB},
        "its own src": {"src/index.js": 3 * KB},
    }[what_is_in_it]
    for name, size in {"package.json": KB, "README.md": 2 * KB, **files}.items():
        place = machine.path("Sites/app") / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes((name.encode() * size)[:size])


def _row_of_app(tab: OpenPage) -> dict[str, Any]:
    (row,) = [row for row in tab.rows() if row["paths"] == [str(tab.root / "app")]]
    return row


@given(
    parsers.parse('a tab that shows the row "{row}", which leaves "{kept}" alone'),
    target_fixture="old_tab",
)
def old_tab_shows(
    client: TestClient, held: Quarantine, machine: Machine, row: str, kept: str
) -> OpenPage:
    tab = OpenPage(client, held, machine.path("Sites"))
    tab.survey(judged=[row])
    assert str(tab.root / "app" / kept) in tab.row(row)["excluding"]
    return tab


@given(
    parsers.parse(
        '"{kept}" is moved away, a second tab surveys and shows "{newer_row}", '
        'and "{kept}" comes back'
    ),
    target_fixture="newer_tab",
)
def second_tab_surveys_without_it(
    client: TestClient,
    held: Quarantine,
    machine: Machine,
    old_tab: OpenPage,
    kept: str,
    newer_row: str,
) -> OpenPage:
    place, away = old_tab.root / "app" / kept, machine.path("moved away")
    place.rename(away)
    newer_tab = OpenPage(client, held, old_tab.root)
    newer_tab.survey(judged=[newer_row])
    away.rename(place)
    # Or the size alone would tell the two apart, and this would show nothing.
    assert _row_of_app(newer_tab)["size_bytes"] == _row_of_app(old_tab)["size_bytes"]
    return newer_tab


@when("I press + on that row in the first tab", target_fixture="replies")
def press_plus_in_the_old_tab(old_tab: OpenPage) -> list[Any]:
    row = _row_of_app(old_tab)
    # The second press is the one a page sends that was opened before sift was
    # updated. It does not say what the row leaves alone.
    unsaid = old_tab.take(
        row["paths"][0], taking="row", size_bytes=row["size_bytes"], folders=len(row["paths"])
    )
    return [old_tab.press_plus(row), unsaid]


@then('the basket is still empty, and nothing in "app" moved')
def basket_empty_and_app_as_it_was(old_tab: OpenPage, held: Quarantine) -> None:
    # Not with old_tab.empty(), which would give this tab a new list. It has to keep the old one.
    emptied = old_tab.press_empty()
    assert emptied.status_code == 200, emptied.text
    assert emptied.json()["moved"] == [] and emptied.json()["refused"] == [], "something moved"
    assert layout(old_tab.root) == old_tab.before
    assert held.held() == []


@when(
    "the second tab surveys once more, and I press + in the first tab again",
    target_fixture="reply",
)
def survey_once_more_and_press(old_tab: OpenPage, newer_tab: OpenPage) -> Any:
    row = _row_of_app(old_tab)
    newer_tab.survey(judged=[row["label"]])
    return old_tab.press_plus(row)


@then(parsers.parse('that row is in the basket, and emptying it leaves "{kept}" where it is'))
def emptying_leaves_it(old_tab: OpenPage, reply: Any, kept: str) -> None:
    assert reply.status_code == 200, reply.text
    assert reply.json()["total_bytes"] == _row_of_app(old_tab)["size_bytes"]
    receipt = old_tab.empty()
    assert receipt.refused == []
    assert receipt.freed_bytes == reply.json()["total_bytes"]
    stayed = layout(old_tab.root / "app" / kept)
    prefix = f"app/{kept}"
    assert stayed == {
        name.removeprefix(prefix).removeprefix("/") or ".": seen
        for name, seen in old_tab.before.items()
        if name == prefix or name.startswith(f"{prefix}/")
    }


# ------------------------------------------ a row for the folders of two projects ----


FOLDER_OF_ROW = {"node_modules": "node_modules", "source": "src"}


@dataclass
class TabWithRow:
    tab: OpenPage
    row: dict[str, Any]
    """The row as this tab shows it, from before anything was pressed."""

    def now(self) -> dict[str, Any] | None:
        """The same row in what the tab shows now. None when it is gone from the list."""
        return _row_for_both(self.tab, self.row["label"])

    def unchanged(self, folder: Path) -> bool:
        """Whether *folder* holds the very same things as before the press."""
        inside = str(folder.relative_to(self.tab.root))

        def under(seen: dict[str, Any]) -> dict[str, Any]:
            return {name: it for name, it in seen.items() if name.startswith(inside)}

        return under(layout(self.tab.root)) == under(self.tab.before)


def _row_for_both(tab: OpenPage, label: str) -> dict[str, Any] | None:
    """The row for that folder of client-app or of app.

    Found by its folders, because three rules give a row the label "source".
    """
    wanted = {str(tab.root / project / FOLDER_OF_ROW[label]) for project in ("client-app", "app")}
    found = [row for row in tab.rows() if row["label"] == label and wanted & set(row["paths"])]
    assert len(found) <= 1, found
    return found[0] if found else None


def _size(folder: str | Path) -> int:
    return sum(file.stat().st_size for file in Path(folder).rglob("*") if file.is_file())


@given(
    parsers.parse('a tab that shows one row "{label}" for both projects in Sites'),
    target_fixture="shown",
)
def tab_with_a_row_for_both(
    client: TestClient, held: Quarantine, machine: Machine, label: str
) -> TabWithRow:
    tab = OpenPage(client, held, machine.path("Sites"))
    tab.survey(judged=[])
    row = _row_for_both(tab, label)
    assert row is not None, f"there is no row {label}"
    assert sorted(row["paths"]) == sorted(
        str(tab.root / project / FOLDER_OF_ROW[label]) for project in ("app", "client-app")
    )
    tab.before = layout(tab.root)
    return TabWithRow(tab, row)


@when("I press + on that row", target_fixture="replies")
def press_plus_on_the_row(shown: TabWithRow) -> list[Any]:
    return [shown.tab.press_plus(shown.row)]


@then(
    "the basket shows both folders, each with its own size, "
    "and together they are the size of the row"
)
def basket_shows_both(shown: TabWithRow, replies: list[Any]) -> None:
    (reply,) = replies
    assert reply.status_code == 200, reply.text
    items = {item["path"]: (item["whole"], item["size_bytes"]) for item in reply.json()["items"]}
    assert items == {path: (True, _size(path)) for path in shown.row["paths"]}
    assert reply.json()["total_bytes"] == shown.row["size_bytes"]


@when("I press Empty in that tab", target_fixture="emptied")
def press_empty_in_that_tab(shown: TabWithRow) -> dict[str, Any]:
    shown.tab.empty()
    return shown.tab.payload


@then("both folders are in the Trash, each with its own line in the record")
def both_in_the_trash(shown: TabWithRow, held: Quarantine) -> None:
    lines = held.held()
    assert sorted(str(line.original) for line in lines) == sorted(shown.row["paths"])
    # The line is written before the thing moves, so a line alone does not prove a move.
    assert all(line.held_at.exists() and not line.original.exists() for line in lines)


@then(parsers.parse("the answer says that {count:d} things moved and nothing stayed"))
def things_moved(emptied: dict[str, Any], count: int) -> None:
    assert (emptied["rows"], emptied["refused"]) == (_rows(moved=count), [])


@then(
    'the list has no row "node_modules", and the map and the totals came down '
    "by the size of the row"
)
def no_row_and_totals_down(shown: TabWithRow, emptied: dict[str, Any]) -> None:
    assert shown.now() is None, "the row is still in the list"
    assert not set(shown.row["paths"]) & set(_paths_in_map(emptied["chart"]))
    before, after = shown.tab.first_totals, emptied["plan"]
    assert before["total"] - after["surveyed_bytes"] == shown.row["size_bytes"]
    assert before["reclaimable"] - after["reclaimable_bytes"] == shown.row["size_bytes"]


def _paths_in_map(node: dict[str, Any]) -> list[str]:
    return [node["path"], *(path for child in node["children"] for path in _paths_in_map(child))]


@then(parsers.parse("the answer says that {count:d} things came back and nothing stayed"))
def things_came_back(undone: dict[str, Any], count: int) -> None:
    assert (undone["rows"], undone["refused"]) == (_rows(moved=count), [])


@then("both folders are back where they were, with everything they held")
def both_back(shown: TabWithRow) -> None:
    assert layout(shown.tab.root) == shown.tab.before


@given(parsers.parse('since that survey nobody may change the folder "{project}"'))
def nobody_may_change(machine: Machine, project: str) -> Iterator[None]:
    folder = machine.path(f"Sites/{project}")
    folder.chmod(0o555)
    yield
    folder.chmod(0o755)


@then('the "node_modules" of "client-app" is in the Trash, and the one of "app" never moved')
def only_client_app_moved(shown: TabWithRow, held: Quarantine) -> None:
    (line,) = held.held()
    assert line.original == shown.tab.root / "client-app/node_modules"
    assert line.held_at.exists() and not line.original.exists()
    assert shown.unchanged(shown.tab.root / "app/node_modules")


@then(
    'the answer says that 1 thing moved and 1 stayed, and gives a reason for the one of "app" '
    "and for nothing else"
)
def one_moved_one_stayed(emptied: dict[str, Any], shown: TabWithRow) -> None:
    assert emptied["rows"] == _rows(moved=1, stayed=1)
    assert emptied["refused"] == [
        f"{shown.tab.root / 'app/node_modules'} sits in a folder that cannot be changed, "
        "so it stayed where it is."
    ]


@then(
    'the row "node_modules" is still in the list, for 1 folder, with the size of the one of "app"'
)
def row_for_app_alone(shown: TabWithRow) -> None:
    row, stayed = shown.now(), shown.tab.root / "app/node_modules"
    assert row is not None, "the row is gone"
    assert (row["paths"], row["size_bytes"]) == ([str(stayed)], _size(stayed))


@then("the basket shows one of the two folders, with that folder's own size")
def basket_shows_one(shown: TabWithRow, replies: list[Any]) -> None:
    (reply,) = replies
    assert reply.status_code == 200, reply.text
    (item,) = reply.json()["items"]
    assert item["path"] in shown.row["paths"]
    assert (item["whole"], item["size_bytes"]) == (True, _size(item["path"]))
    assert item["verdict"] == "irreplaceable"


@then('that one folder is in the Trash, and the other "src" never moved')
def one_src_moved(shown: TabWithRow, held: Quarantine) -> None:
    (line,) = held.held()
    assert str(line.original) in shown.row["paths"]
    assert line.held_at.exists() and not line.original.exists()
    (other,) = [Path(path) for path in shown.row["paths"] if Path(path) != line.original]
    assert shown.unchanged(other)


@then('the row "source" is still in the list, for 1 folder')
def source_for_one(shown: TabWithRow, held: Quarantine) -> None:
    row = shown.now()
    assert row is not None, "the row is gone"
    (line,) = held.held()
    (path,) = row["paths"]
    assert Path(path) != line.original


@given(
    'since then a third project got a "node_modules", "client-app" lost as many bytes '
    "of its own, and another tab surveyed again"
)
def third_project_same_size(client: TestClient, held: Quarantine, shown: TabWithRow) -> None:
    added = 200 * KB
    third = shown.tab.root / "third"
    (third / "node_modules").mkdir(parents=True)
    (third / "package.json").write_bytes(b"{}")
    (third / "node_modules" / "x.js").write_bytes(b"x" * added)
    shrunk = shown.tab.root / "client-app" / "node_modules" / "lodash" / "index.js"
    os.truncate(shrunk, shrunk.stat().st_size - added)
    other_tab = OpenPage(client, held, shown.tab.root)
    other_tab.survey(judged=[])
    (newer,) = [row for row in other_tab.rows() if row["label"] == "node_modules"]
    # Or the size alone would tell the two apart, and this would show nothing.
    assert len(newer["paths"]) == 3
    assert newer["size_bytes"] == shown.row["size_bytes"]
    shown.tab.before = layout(shown.tab.root)


@when(
    "I press + on that row, and so does a page that was open before sift counted folders",
    target_fixture="replies",
)
def press_plus_also_without_a_count(shown: TabWithRow) -> list[Any]:
    row = shown.row
    uncounted = {"size_bytes": row["size_bytes"], "excluding": row["excluding"]}
    return [
        shown.tab.press_plus(row),
        shown.tab.take(row["paths"][0], taking="row", **uncounted),
    ]


@then("the basket stays empty, and nothing in Sites moved")
def basket_empty_and_sites_as_it_was(shown: TabWithRow, held: Quarantine) -> None:
    # Not with tab.empty(), which would give this tab a new list. It has to keep the old one.
    emptied = shown.tab.press_empty()
    assert emptied.status_code == 200, emptied.text
    assert emptied.json()["moved"] == [] and emptied.json()["refused"] == [], "something moved"
    assert layout(shown.tab.root) == shown.tab.before
    assert held.held() == []


# ------------------------------------------- what the page shows afterwards ----


def _rows(**counts: int) -> dict[str, int]:
    return {"moved": 0, "in_part": 0, "stayed": 0, "gone": 0, "already_back": 0, **counts}


@given(
    parsers.parse(
        'the page is open in two tabs, and I put "{relpath}" in the basket in the second'
    ),
    target_fixture="tabs",
)
def two_tabs_and_one_thing(
    client: TestClient, held: Quarantine, machine: Machine, relpath: str
) -> tuple[OpenPage, OpenPage]:
    first, second = (OpenPage(client, held, machine.path("Sites")) for _ in range(2))
    first.survey(judged=[])
    second.survey(judged=[])
    assert second.take(machine.path(relpath), taking="folder").status_code == 200
    return first, second


@when("I load the first tab again", target_fixture="reply")
def load_again(tabs: tuple[OpenPage, OpenPage]) -> Any:
    return tabs[0].load_basket()


@then('it shows that "target" is in the basket, with its size and what it was judged to be')
def shows_target(reply: Any, tabs: tuple[OpenPage, OpenPage], machine: Machine) -> None:
    assert reply.status_code == 200, reply.text
    target = machine.path("Sites/old-project/target")
    size = sum(path.stat().st_size for path in target.rglob("*") if path.is_file())
    assert reply.json() == {
        "items": [
            {
                "path": str(target),
                "whole": True,
                "size_bytes": size,
                "verdict": "regenerable",
                "excluding": [],
            }
        ],
        "total_bytes": size,
    }


@when(
    parsers.parse(
        'I empty the basket in the first tab, and put "{relpath}" in it in the second meanwhile'
    )
)
def empty_while_the_second_adds(
    tabs: tuple[OpenPage, OpenPage], held: Quarantine, machine: Machine, relpath: str
) -> None:
    OpenPage(tabs[1].client, held, machine.root).survey(judged=[])
    with ThreadPoolExecutor() as pool, busy_with(held) as lock:
        # The emptying has read the basket, and waits for this.
        emptying = pool.submit(tabs[0].empty)
        until_they_wait(Quarantine._nobody_else, emptying, at="fcntl.flock(")
        added = tabs[1].client.post(
            "/api/basket",
            json={
                "root": str(machine.root),
                "path": str(machine.path(relpath)),
                "taking": "folder",
            },
        )
        assert added.status_code == 200, added.text
        assert len(added.json()["items"]) == 2
        fcntl.flock(lock, fcntl.LOCK_UN)
        assert len(emptying.result(timeout=30).moved) == 1


@then(
    parsers.parse('the answer to the first tab shows "{relpath}" in the basket, and nothing else')
)
def answer_shows_what_is_held(
    tabs: tuple[OpenPage, OpenPage], client: TestClient, machine: Machine, relpath: str
) -> None:
    basket = tabs[0].payload["basket"]
    assert [item["path"] for item in basket["items"]] == [str(machine.path(relpath))]
    assert basket == client.get("/api/basket").json()


# ------------------------------------------- the basket changed in another tab ----


NODE_MODULES, TARGET = "Sites/client-app/node_modules", "Sites/old-project/target"
PICKED = {
    "node_modules": NODE_MODULES,
    "target": TARGET,
    "the rest of app": "Sites/app",
    "loose files in trip": "Sites/trip",
}


def _survey_and_pick(tab: OpenPage, machine: Machine, label: str) -> None:
    """Press + next to that row. No rule knows "app" and "trip", so those need an answer."""
    tab.survey(judged=[] if label in ("node_modules", "target") else [label])
    path = str(machine.path(PICKED[label]))
    (row,) = [row for row in tab.rows() if path in row["paths"]]
    assert tab.take(path, taking="row", **shown_by(row)).status_code == 200


@given(
    parsers.parse('two tabs that both show "{label}" in the basket'),
    target_fixture="tabs",
)
def two_tabs_that_show(
    client: TestClient, held: Quarantine, machine: Machine, label: str
) -> tuple[OpenPage, OpenPage]:
    app_with(machine, "one big film")
    root = machine.path("Sites")
    if label == "loose files in trip":
        # Nothing but loose files, so that row and the whole folder have the same size.
        # The link in it goes only with the whole folder.
        root = machine.path("Sites/trip")
        root.mkdir()
        (root / "tickets.txt").write_bytes(b"t" * 5 * KB)
        (root / "photos").symlink_to(machine.path("Documents"))
    first, second = (OpenPage(client, held, root) for _ in range(2))
    _survey_and_pick(first, machine, label)
    second.load_basket()
    assert [item["path"] for item in second.basket["items"]] == [str(machine.path(PICKED[label]))]
    return first, second


@given('since then, in the second tab, I put "target" in the basket too')
def put_target_in_too(tabs: tuple[OpenPage, OpenPage], machine: Machine) -> None:
    _survey_and_pick(tabs[1], machine, "target")
    assert len(tabs[1].basket["items"]) == 2


@given("since then, in the second tab, I surveyed and picked it again after it grew")
def picked_again_bigger(tabs: tuple[OpenPage, OpenPage], machine: Machine) -> None:
    (machine.path(TARGET) / "newer.rlib").write_bytes(b"n" * 5 * KB)
    _survey_and_pick(tabs[1], machine, "target")
    _differ_only_in("size_bytes", tabs)


@given(
    "since then, in the second tab, I surveyed and picked it again "
    "after its film went to another folder"
)
def picked_again_with_the_film_elsewhere(tabs: tuple[OpenPage, OpenPage], machine: Machine) -> None:
    app = machine.path("Sites/app")
    (app / "films").mkdir()
    (app / "holiday/film.iso").rename(app / "films/film.iso")
    _survey_and_pick(tabs[1], machine, "the rest of app")
    _differ_only_in("excluding", tabs)


@given(
    "since then, in the second tab, I put the whole of trip in the basket, which has the same size"
)
def took_the_whole_folder(tabs: tuple[OpenPage, OpenPage]) -> None:
    assert tabs[1].take(tabs[1].root, taking="folder").status_code == 200
    _differ_only_in("whole", tabs)


def _differ_only_in(what: str, tabs: tuple[OpenPage, OpenPage]) -> None:
    (first,), (second,) = (tab.basket["items"] for tab in tabs)
    assert {key for key in first if first[key] != second[key]} == {what}


@when("I press Empty in the first tab", target_fixture="refusal")
def press_empty_in_the_first_tab(
    tabs: tuple[OpenPage, OpenPage], lay_of_sites: dict[str, Any]
) -> Any:
    return tabs[0].press_empty()


@pytest.fixture
def lay_of_sites(machine: Machine) -> dict[str, Any]:
    """What is in Sites at the moment a step first asks for it."""
    return layout(machine.path("Sites"))


@then("it is told that the basket changed in another tab, and nothing moved")
def told_that_it_changed(
    refusal: Any, machine: Machine, held: Quarantine, lay_of_sites: dict[str, Any]
) -> None:
    _is_told_that_it_changed(refusal)
    assert layout(machine.path("Sites")) == lay_of_sites
    assert held.held() == []


def _is_told_that_it_changed(refusal: Any) -> None:
    assert refusal.status_code == 409, refusal.text
    said = refusal.json()["detail"]
    assert "changed in another tab" in said and "nothing moved" in said
    assert "press Empty again" in said


@then("the answer shows the basket as the second tab left it")
def shows_what_the_second_left(refusal: Any, tabs: tuple[OpenPage, OpenPage]) -> None:
    assert refusal.json()["basket"] == tabs[1].basket
    assert tabs[1].load_basket().json() == refusal.json()["basket"]


@when("I look at that basket in the first tab, and press Empty again")
def look_and_press_again(refusal: Any, tabs: tuple[OpenPage, OpenPage]) -> None:
    tabs[0].basket = refusal.json()["basket"]
    assert tabs[0].empty().refused == []


@then("everything that basket shows is in the Trash, and everything else is where it was")
def only_what_it_shows_moved(
    refusal: Any,
    machine: Machine,
    held: Quarantine,
    tabs: tuple[OpenPage, OpenPage],
    lay_of_sites: dict[str, Any],
) -> None:
    sites = machine.path("Sites")

    def goes(path: Path) -> bool:
        return any(
            path.is_relative_to(item["path"])
            and not any(
                path.is_relative_to(kept) or Path(kept).is_relative_to(path)
                for kept in item["excluding"]
            )
            for item in refusal.json()["basket"]["items"]
        )

    assert layout(sites) == {
        name: seen for name, seen in lay_of_sites.items() if not goes(sites / name)
    }
    assert all(line.held_at.exists() for line in held.held())
    assert tabs[0].basket["items"] == []


@when("I press Empty in a page that was open before sift was updated", target_fixture="refusal")
def press_empty_in_an_old_page(
    client: TestClient, machine: Machine, lay_of_sites: dict[str, Any]
) -> Any:
    # Such a page sends nothing else.
    return client.post("/api/basket/empty", params={"root": str(machine.path("Sites"))})


@then("it is told to load the page again, and nothing moved")
def told_to_load_again(
    refusal: Any,
    machine: Machine,
    held: Quarantine,
    tabs: tuple[OpenPage, OpenPage],
    lay_of_sites: dict[str, Any],
) -> None:
    assert refusal.status_code == 409, refusal.text
    said = refusal.json()["detail"]
    # Such a page shows only these words, and pressing Empty again would not help there.
    assert "oad the page again" in said and "nothing moved" in said
    assert layout(machine.path("Sites")) == lay_of_sites
    assert held.held() == []
    assert refusal.json()["basket"] == tabs[0].load_basket().json() == tabs[1].basket


@when(
    "I empty the basket in the first tab, and press Empty in that old page again",
    target_fixture="second_answer",
)
def empty_and_press_in_the_old_page(
    client: TestClient, machine: Machine, tabs: tuple[OpenPage, OpenPage]
) -> Any:
    assert tabs[0].empty().refused == []
    return client.post("/api/basket/empty", params={"root": str(machine.path("Sites"))})


@then('"node_modules" moved once, and the old page is told that nothing was left to move')
def moved_once(second_answer: Any, held: Quarantine, machine: Machine) -> None:
    assert second_answer.status_code == 200, second_answer.text
    assert second_answer.json()["rows"] == _rows()
    assert second_answer.json()["refused"] == []
    assert [line.original for line in held.held()] == [machine.path(NODE_MODULES)]


@when(
    "the first tab names it twice as it empties, with a wrong size before the right one",
    target_fixture="refusal",
)
def names_it_twice(tabs: tuple[OpenPage, OpenPage], lay_of_sites: dict[str, Any]) -> Any:
    (right,) = tabs[0].basket["items"]
    said_twice = {"items": [{**right, "size_bytes": right["size_bytes"] + 1}, right]}
    return press_empty(tabs[0].client, tabs[0].root, said_twice)


@given(
    "the second tab is emptying it, and has to wait for another sift",
    target_fixture="waiting",
)
def second_tab_waits(
    tabs: tuple[OpenPage, OpenPage], held: Quarantine
) -> Iterator[tuple[ThreadPoolExecutor, int, Future[Receipt]]]:
    with ThreadPoolExecutor() as pool, busy_with(held) as lock:
        emptying = pool.submit(tabs[1].empty)
        until_they_wait(Quarantine._nobody_else, emptying, at="fcntl.flock(")
        yield pool, lock, emptying


@when(
    'I press Empty in the first tab too, and "target" is put in the basket before its turn',
    target_fixture="refusal",
)
def target_added_before_its_turn(
    client: TestClient,
    held: Quarantine,
    machine: Machine,
    tabs: tuple[OpenPage, OpenPage],
    waiting: tuple[ThreadPoolExecutor, int, Future[Receipt]],
) -> Any:
    pool, lock, _ = waiting
    pressed = pool.submit(tabs[0].press_empty)
    # The second tab holds the basket while it waits for the Trash, so this one waits for that.
    until_they_wait(Basket.empty_into, pressed, at="with self._emptying")
    third = OpenPage(client, held, machine.path("Sites"))
    _survey_and_pick(third, machine, "target")
    assert len(third.basket["items"]) == 2
    fcntl.flock(lock, fcntl.LOCK_UN)
    return pressed.result(timeout=30)


@then('the second tab moved "node_modules", and nothing else')
def second_moved_node_modules(
    waiting: tuple[ThreadPoolExecutor, int, Future[Receipt]], held: Quarantine, machine: Machine
) -> None:
    _, _, emptying = waiting
    assert emptying.result(timeout=30).refused == []
    _only_node_modules_is_held(held, machine)


@then(
    'the first tab is told that the basket changed, and shows only "target", which is where it was'
)
def told_and_shows_target(refusal: Any, machine: Machine, client: TestClient) -> None:
    _is_told_that_it_changed(refusal)
    basket = refusal.json()["basket"]
    assert [item["path"] for item in basket["items"]] == [str(machine.path(TARGET))]
    assert basket == client.get("/api/basket").json()
    assert machine.path(TARGET).exists()


def _only_node_modules_is_held(held: Quarantine, machine: Machine) -> None:
    (line,) = held.held()
    assert line.original == machine.path(NODE_MODULES)
    # The line is written before the thing moves, so a line alone does not prove a move.
    assert line.held_at.exists() and not line.original.exists()


@when("I take everything out in the first tab", target_fixture="cleared")
def take_everything_out(
    client: TestClient, waiting: tuple[ThreadPoolExecutor, int, Future[Receipt]]
) -> Future[Any]:
    cleared = waiting[0].submit(client.delete, "/api/basket")
    until_they_wait(Basket.clear, cleared, at="with self._emptying")
    return cleared


@then('that waits too, and it is told that the basket is empty only after "node_modules" moved')
def cleared_after_it_moved(
    waiting: tuple[ThreadPoolExecutor, int, Future[Receipt]],
    cleared: Future[Any],
    held: Quarantine,
    machine: Machine,
) -> None:
    _, lock, emptying = waiting
    assert not cleared.done(), f"it was told {cleared.result().json()}"
    assert machine.path(NODE_MODULES).exists()
    fcntl.flock(lock, fcntl.LOCK_UN)
    assert cleared.result(timeout=30).json() == {"items": [], "total_bytes": 0}
    _only_node_modules_is_held(held, machine)
    assert emptying.result(timeout=30).refused == []


@given('a disk that takes "sites" for "Sites"')
def ignores_capitals(machine: Machine) -> None:
    if not machine.path("sites").exists():
        pytest.skip("this disk tells capitals apart")


@given(
    'I put "node_modules" in the basket in a survey of "Sites", and again in one of "sites"',
    target_fixture="tab",
)
def picked_in_two_spellings(client: TestClient, held: Quarantine, machine: Machine) -> OpenPage:
    for spelled in ("Sites", "sites"):
        tab = OpenPage(client, held, machine.path(spelled))
        tab.survey(judged=[])
        picked = tab.root / "client-app/node_modules"
        assert tab.take(picked, taking="folder").status_code == 200
    assert len(tab.basket["items"]) == 2
    return tab


@when("I empty that basket", target_fixture="reply")
def empty_that_basket(tab: OpenPage) -> Any:
    return tab.press_empty()


@then("the answer says that 1 thing moved and nothing stayed")
def one_moved(reply: Any) -> None:
    assert reply.status_code == 200, reply.text
    assert (reply.json()["rows"], reply.json()["refused"]) == (_rows(moved=1), [])


@then("the answer says that 1 thing came back and nothing stayed")
def one_came_back(undone: dict[str, Any], machine: Machine) -> None:
    assert (undone["rows"], undone["refused"]) == (_rows(moved=1), [])
    assert machine.path(NODE_MODULES).is_dir()


LOOSE = "loose files in Downloads"


@pytest.fixture
def page(client: TestClient, held: Quarantine, machine: Machine) -> OpenPage:
    downloads = machine.path("Downloads")
    small_enough_to_be_loose(downloads)
    # With a folder in there that a rule knows, the files beside it are a row of their own.
    (downloads / "old-site/node_modules").mkdir(parents=True)
    (downloads / "old-site/package.json").write_bytes(b"{}")
    (downloads / "old-site/node_modules/react.js").write_bytes(b"r" * 300 * KB)
    page = OpenPage(client, held, machine.root)
    page.survey(judged=[LOOSE])
    return page


def _pick(page: OpenPage, machine: Machine, *relpaths: str) -> None:
    page.put_row_in_basket(LOOSE)
    for relpath in relpaths:
        assert page.take(machine.path(relpath), taking="folder").status_code == 200


@given(
    'I picked "node_modules", "Documents", the contract in Documents, "target" '
    "and the loose files in Downloads"
)
def picked_five(page: OpenPage, machine: Machine) -> None:
    contract = "Documents/contract-signed.pdf"
    _pick(page, machine, NODE_MODULES, "Documents", contract, TARGET)


@given(
    'two of the loose files are locked, and nobody may change the folder that holds "target"',
    target_fixture="locked",
)
def two_locked(machine: Machine, held: Quarantine) -> Iterator[list[Path]]:
    only_on_a_mac("only macOS and the BSDs can lock a file")
    downloads = machine.path("Downloads")
    locked = [downloads / name for name in ("installer.dmg", "invoice-2024-02.pdf")]
    run("chflags", "uchg", *locked)
    machine.path("Sites/old-project").chmod(0o555)
    yield locked
    machine.path("Sites/old-project").chmod(0o755)
    run("chflags", "-R", "nouchg", downloads, held.root)


@when("I empty all of that", target_fixture="emptied")
def empty_all(page: OpenPage) -> dict[str, Any]:
    page.empty()
    return page.payload


@then("the answer says that 2 things moved, 1 moved only in part and 1 stayed")
def counts_what_i_picked(emptied: dict[str, Any], machine: Machine) -> None:
    assert len(emptied["moved"]) > 4, "the row of loose files is many lines in the record"
    assert not machine.path("Documents").exists()
    assert emptied["rows"] == _rows(moved=2, in_part=1, stayed=1)


@then('it gives a reason for "target" and for each locked file, and for nothing else')
def reasons_for_what_stayed(emptied: dict[str, Any], machine: Machine, locked: list[Path]) -> None:
    assert sorted(emptied["refused"]) == sorted(
        [
            *(f"{file} is locked, so it stayed where it is." for file in locked),
            f"{machine.path(TARGET)} sits in a folder that cannot be changed, "
            "so it stayed where it is.",
        ]
    )


@then(
    "the list has no row for what moved, and the row of loose files holds only the two locked ones"
)
def list_after_emptying(page: OpenPage, machine: Machine, locked: list[Path]) -> None:
    listed = {path for row in page.rows() for path in row["paths"]}
    assert str(machine.path(TARGET)) in listed
    assert not {str(machine.path(path)) for path in (NODE_MODULES, "Documents")} & listed
    assert page.row(LOOSE)["size_bytes"] == sum(file.stat().st_size for file in locked)


@given(
    'I emptied "Library/Caches", "node_modules", "target", "Documents" '
    "and the loose files in Downloads",
    target_fixture="held_at",
)
def emptied_five(page: OpenPage, machine: Machine, held: Quarantine) -> dict[Path, Path]:
    _pick(page, machine, "Library/Caches", NODE_MODULES, TARGET, "Documents")
    assert page.empty().refused == []
    return {line.original: line.held_at for line in held.held()}


@given('since then new things are where "node_modules" and one of the loose files were')
def new_things_in_place(machine: Machine, held_at: dict[Path, Path]) -> None:
    machine.path(NODE_MODULES).mkdir()
    (machine.path(NODE_MODULES) / "new.js").write_text("made since then")
    machine.path("Downloads/notes.txt").write_text("made since then")


@given('"target" was deleted from the Trash in Finder, and "Documents" was put back by hand')
def deleted_and_put_back(machine: Machine, held_at: dict[Path, Path]) -> None:
    shutil.rmtree(held_at[machine.path(TARGET)])
    held_at[machine.path("Documents")].rename(machine.path("Documents"))


@when("I press Undo", target_fixture="undone")
@when("I press Undo again", target_fixture="undone")
def press_undo(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/undo")
    assert response.status_code == 200, response.text
    return dict(response.json())


@then(
    "the answer says that 1 thing came back, 1 only in part, 1 could not, "
    "1 was in its place already and 1 is gone"
)
def counts_what_came_back(undone: dict[str, Any], machine: Machine) -> None:
    assert undone["rows"] == _rows(moved=1, in_part=1, stayed=1, already_back=1, gone=1)
    assert str(machine.path("Library/Caches")) in undone["restored"]
    assert undone["already_back"] == [str(machine.path("Documents"))]
    in_downloads = [path for path in undone["restored"] if "/Downloads/" in path]
    assert len(in_downloads) > 2, "the rest of the loose files did not come back"


def _could_not_go_back(machine: Machine) -> list[str]:
    return [
        f"{machine.path(path)} stayed in the Trash, because something is in its place."
        for path in ("Downloads/notes.txt", NODE_MODULES)
    ]


@then('each reason is about its own thing, and "target" is not among what could not go back')
def reasons_apart(undone: dict[str, Any], machine: Machine) -> None:
    assert sorted(undone["refused"]) == _could_not_go_back(machine)
    (gone,) = undone["gone"]
    assert gone.startswith(f"{machine.path(TARGET)} is not in the Trash, ")


@then("the answer still says what could not go back, and no longer mentions the rest")
def only_what_could_not(undone: dict[str, Any], machine: Machine) -> None:
    assert sorted(undone["refused"]) == _could_not_go_back(machine)
    assert undone["restored"] == undone["already_back"] == undone["gone"] == []
    assert undone["rows"] == _rows(stayed=2)


@given('I emptied the loose files in Downloads and "node_modules"', target_fixture="held_at")
def emptied_two(page: OpenPage, machine: Machine, held: Quarantine) -> dict[Path, Path]:
    _pick(page, machine, NODE_MODULES)
    assert page.empty().refused == []
    return {line.original: line.held_at for line in held.held()}


@given(
    "one of the loose files was deleted from the Trash in Finder, and another was put back by hand"
)
def one_deleted_one_put_back(machine: Machine, held_at: dict[Path, Path]) -> None:
    held_at[machine.path("Downloads/notes.txt")].unlink()
    put_back = machine.path("Downloads/installer.dmg")
    held_at[put_back].rename(put_back)


@given('I emptied a new "node_modules" from the same place')
def emptied_a_new_one(page: OpenPage, machine: Machine) -> None:
    machine.path(NODE_MODULES).mkdir()
    (machine.path(NODE_MODULES) / "new.js").write_text("made since then")
    page.survey(judged=[])
    assert page.take(machine.path(NODE_MODULES), taking="folder").status_code == 200
    assert page.empty().refused == []


@then("the answer says that 1 thing came back, 1 only in part and 1 could not")
def counts_each_pick_once(undone: dict[str, Any], machine: Machine) -> None:
    assert undone["rows"] == _rows(moved=1, in_part=1, stayed=1)
    assert undone["already_back"] == [str(machine.path("Downloads/installer.dmg"))]
    (gone,) = undone["gone"]
    assert gone.startswith(f"{machine.path('Downloads/notes.txt')} is not in the Trash, ")


@then('the new "node_modules" is in its place, and the old one is still in the Trash')
def new_one_in_place(machine: Machine, held_at: dict[Path, Path], held: Quarantine) -> None:
    old = machine.path(NODE_MODULES)
    assert [path.name for path in old.iterdir()] == ["new.js"]
    assert [(line.original, line.held_at) for line in held.held()] == [(old, held_at[old])]
    assert held_at[old].exists()


@given("an older sift left a record file that cannot be read", target_fixture="older_record")
def older_record_cannot_be_read(held: Quarantine) -> Path:
    held.older_record_path.write_text('[{"original": "/Users/', encoding="utf-8")
    return held.older_record_path


@then(
    "the answer says that 1 thing moved and nothing stayed, "
    "and names the older record apart from that"
)
def moved_and_the_older_record(emptied: dict[str, Any], older_record: Path) -> None:
    _one_row_and_the_older_record(emptied, older_record)


@then(
    "the answer says that 1 thing came back and nothing stayed, "
    "and names the older record apart from that"
)
def came_back_and_the_older_record(undone: dict[str, Any], older_record: Path) -> None:
    _one_row_and_the_older_record(undone, older_record)


def _one_row_and_the_older_record(answer: dict[str, Any], older_record: Path) -> None:
    assert answer["rows"] == _rows(moved=1)
    assert answer["refused"] == []
    (about_it,) = answer["about_the_record"]
    assert str(older_record) in about_it and "nothing was taken over" in about_it
