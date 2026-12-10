"""HTTP surface.

The scanner reports every file; this layer forwards only directories. Deciding
what is worth sending over a wire is an interface concern and has no business in
a filesystem library.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Annotated, Any, cast

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from sift.ask import ask
from sift.basket import Basket, NotShown, Shown, item_for, items_for_row
from sift.catalog import load_catalog
from sift.classify import classify
from sift.config import settings
from sift.duplicates import find_duplicates
from sift.models import Candidate, Classification, Plan, ScanNode, Verdict
from sift.places import places
from sift.plan import answers_left, build_plan, nodes_by_path
from sift.quarantine import Quarantine, Receipt, seen_at, size_of
from sift.scanner import boot_volume_exclusions
from sift.survey import candidates_for_model, survey

STATIC = Path(__file__).parent / "static"
PAGE = STATIC / "index.html"
"""The built SvelteKit app.

Committed rather than built on demand, so `uv run uvicorn` works in a fresh clone
with no npm step. Rebuild with `npm run build` in web/ after changing the
frontend."""

MAX_DEPTH = 4
"""How deep the chart is drawn. Past this, arcs are thinner than a pixel."""

MIN_SHARE = 0.004
"""Children smaller than this fraction of the whole are folded into their parent
rather than drawn as slivers nobody can click."""

THIS_COMPUTER = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:\d+)?")
"""The Host header of a request that was addressed to this computer by name."""

NEVER_KEPT = {"Cache-Control": "no-store"}
"""Makes the browser ask sift for the page on every visit.

A copy it kept from a typed visit would otherwise be shown to a visit that another
website sent, and survey the folder in its address."""


class Question(BaseModel):
    root: str
    prompt: str


class Basketed(BaseModel):
    root: str
    path: str

    taking: str | None = None
    """"row" for exactly what the plan's row says, "folder" for all of what is there.

    Not a Literal, because a page that was open before sift was updated sends nothing
    here, and it gets told to survey again like any other page that is out of date."""

    size_bytes: int | None = None
    """What the page shows next to the row, to tell the row from an older one."""

    excluding: list[Path] | None = None
    """What the row on the page leaves alone, for the same reason."""

    folders: int | None = None
    """How many folders the row on the page stands for, for the same reason."""


class Dropped(BaseModel):
    """A folder the browser walked itself.

    Names and sizes only — the bytes never leave the machine, and the server never
    touches its own disk to answer.
    """

    name: str
    files: list[DroppedFile]


class DroppedFile(BaseModel):
    path: str
    size_bytes: int


async def only_our_own_page(request: Request) -> None:
    """Refuse an API request that another website made the browser send.

    Listening on 127.0.0.1 keeps other computers out, but not the other tabs of
    this one. Only the API is guarded, so a link to the page still opens it. The
    page's own route takes the folder out of a link that another website sent.
    """
    # Not request.url, which is built from the Host header we are about to check.
    if not request.scope["path"].startswith("/api/"):
        return

    # A website can point its own name at 127.0.0.1, and then the browser calls it
    # the same origin as us. The Host still carries that name.
    host = request.headers.get("host", "")
    if not THIS_COMPUTER.fullmatch(host):
        raise HTTPException(400, "Sift only answers to this computer's own address.")

    origin = request.headers.get("origin")
    foreign_origin = origin is not None and origin.partition("://")[2] != host
    # An image or a link sends no Origin, and a survey is a GET that can start a
    # paid model call. Sec-Fetch-Site still says where that request came from.
    if foreign_origin or sent_by_another_website(request):
        raise HTTPException(403, "Only Sift's own page can ask for this.")


def sent_by_another_website(request: Request) -> bool:
    """Whether the browser says that another website made it send this request.

    A typed address, a bookmark and the tab that `sift <folder>` opens all say "none".
    So does a browser too old to say anything, which counts as nobody here.
    """
    return request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none")


class NeverInAFrame:
    """Tell the browser that no page may show sift in a frame.

    A click in such a frame comes from our own page, so the guard above lets it
    through. This wraps the whole app because FastAPI adds /docs and /redoc itself.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_header(message: Message) -> None:
            # Only the start of an answer changes, so the survey still streams.
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = "frame-ancestors 'none'"
            await send(message)

        await self.app(scope, receive, send_with_header)


class Surveys:
    """The last survey of each folder, and what the model said about it.

    Kept so a question can be answered without walking the disk again, and the plan
    rebuilt after something moves without asking the model the same question twice.
    A local single-user tool; nothing here needs a session store.
    """

    def __init__(self) -> None:
        self.trees: dict[str, ScanNode] = {}
        self.answers: dict[str, list[Classification]] = {}
        self.plans: dict[str, Plan] = {}

    def keep(self, root: str, tree: ScanNode, answers: list[Classification]) -> Plan:
        """Store one survey with its answers, and say what they add up to."""
        # Built before the verdicts are written back, and the order is load-bearing.
        # _apply makes a model verdict indistinguishable from a catalog one, so a tree
        # coloured first would have every judged item counted twice: once by
        # _from_catalog walking settled nodes, once by _from_model. After something
        # moved it is coloured already, and a verdict whose answer is gone would come
        # back as a row for the whole folder.
        _clear_answers(tree)
        # The map and the basket must never see an answer nobody asked for.
        answers = [answer for answer in answers if answer.asked]
        plan = build_plan(tree, answers)

        # Now colour the tree, so the map shows what the model decided. Without this
        # a folder the catalog knows nothing about — a Downloads folder — draws
        # entirely grey.
        _apply(tree, answers)
        self.trees[root] = tree
        self.answers[root] = answers
        self.plans[root] = plan
        return plan


def create_app(home: Path | None = None, quarantine: Path | None = None) -> FastAPI:
    app = FastAPI(title="Sift", dependencies=[Depends(only_our_own_page)])
    app.add_middleware(NeverInAFrame)
    held = Quarantine(quarantine) if quarantine else Quarantine.native()

    surveys = Surveys()
    app.state.surveys = surveys
    basket = Basket()

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> Response:
        # The page surveys the folder in its address as soon as it loads, and a website
        # can send a tab to any address. Such a visit gets the plain first screen. The
        # Host is not checked here: a website that points its own name at this computer
        # gets the page, and the guard on the API then refuses the survey.
        if "root" in request.query_params and sent_by_another_website(request):
            return RedirectResponse("/", status_code=303, headers=NEVER_KEPT)
        return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers=NEVER_KEPT)

    # Mounted last in create_app so the API routes above always win.
    app.mount("/_app", StaticFiles(directory=STATIC / "_app"), name="assets")

    # Everything below is `def`, not `async def`, and deliberately so. These
    # handlers walk disks, hash gigabytes and wait on a model; a coroutine doing
    # that holds the event loop, and one duplicate scan is enough to freeze the
    # page, the survey stream and every other request until it finishes. Declared
    # synchronous, Starlette runs them in its worker pool and the interface stays
    # answerable while they work.
    @app.get("/api/places")
    def places_endpoint() -> dict[str, Any]:
        return {
            "places": [
                {"label": place.label, "path": str(place.path), "icon": place.icon}
                for place in places(home)
            ]
        }

    @app.get("/api/survey")
    async def survey_endpoint(root: str, judge: bool = False) -> EventSourceResponse:
        return EventSourceResponse(_stream(Path(root).expanduser(), home, judge, surveys))

    @app.post("/api/ask")
    def ask_endpoint(question: Question) -> dict[str, Any]:
        tree = surveys.trees.get(str(Path(question.root).expanduser()))
        if tree is None:
            raise HTTPException(409, "Survey that folder first, then ask about it.")

        try:
            selection = ask(tree, question.prompt)
        except Exception as failure:
            detail = str(failure)
            if "RESOURCE_EXHAUSTED" in detail or "429" in detail:
                raise HTTPException(
                    429,
                    "The model is rate limited right now. Wait a minute and ask again.",
                ) from failure
            raise HTTPException(502, f"The model could not answer: {detail[:200]}") from failure
        sizes = _sizes(tree)
        chosen = [
            {"path": str(path), "name": path.name, "size_bytes": sizes.get(path, 0)}
            for path in selection.paths
        ]
        chosen.sort(key=lambda item: cast(int, item["size_bytes"]), reverse=True)

        return {
            "reason": selection.reason,
            "selected": chosen,
            "irreplaceable": [str(path) for path in selection.irreplaceable],
            "total_bytes": sum(cast(int, item["size_bytes"]) for item in chosen),
        }

    @app.post("/api/basket")
    def basket_add(request: Basketed) -> dict[str, Any]:
        tree = _surveyed_or_409(surveys, request.root)
        # Nothing is refused. The verdict comes back with the item so the browser
        # can say what it is; deciding is the person's, and emptying is a separate
        # act with a countdown behind it. What does get an error is a page that shows
        # something else than the last survey, or it would take what it does not show.
        path = Path(request.path)
        try:
            if request.taking == "row":
                plan = surveys.plans.get(str(Path(request.root).expanduser()))
                # All of them are built first, so a folder that left the survey adds none.
                shown = (request.size_bytes, request.excluding, request.folders)
                items = items_for_row(tree, plan, path, *shown)
                for item in items:
                    basket.add(item)
            elif request.taking == "folder":
                basket.add(item_for(tree, path))
            else:
                raise KeyError("the page says neither")
        except KeyError as gone:
            raise HTTPException(
                409, f"{path.name} is out of date on this page. Survey again, then pick it."
            ) from gone
        return _basket_state(basket)

    @app.get("/api/basket")
    def basket_now() -> dict[str, Any]:
        """What the basket holds, for a page that was just loaded."""
        return _basket_state(basket)

    @app.delete("/api/basket")
    def basket_clear() -> dict[str, Any]:
        basket.clear()
        return _basket_state(basket)

    @app.post("/api/basket/empty", response_model=None)
    def basket_empty(
        root: str, shown: Annotated[list[Shown] | None, Body(embed=True)] = None
    ) -> dict[str, Any] | JSONResponse:
        """Empty the basket when it holds nothing but what the page has *shown*."""
        tree = _surveyed_or_409(surveys, root)
        try:
            receipt = basket.empty_into(held, shown or [])
        except NotShown:
            # A page that was open before sift was updated sends no list, and would not show
            # the basket in this answer either. Pressing again cannot help there.
            detail = (
                "The Trash panel changed in another tab, so nothing moved. "
                "Look at what is in it now, then press Empty again."
                if shown is not None
                else "This page is out of date, so nothing moved. Load the page again."
            )
            return JSONResponse({"detail": detail, "basket": _basket_state(basket)}, 409)

        # The bytes moved, so the picture has to move with them. Leaving the plan
        # as it was is how a delete that worked perfectly reads as one that did
        # nothing: the row is still listed, the map still draws it, the total
        # still counts it. Rebuilt from the tree we already have and the answers
        # the model already gave, so nothing is asked twice.
        _forget(tree, [entry.original for entry in receipt.moved])
        key = str(Path(root).expanduser())
        plan = surveys.keep(key, tree, answers_left(tree, surveys.answers.get(key, [])))

        return {
            "freed_bytes": receipt.freed_bytes,
            "moved": [str(entry.original) for entry in receipt.moved],
            "irreplaceable": [
                str(e.original) for e in receipt.moved if e.verdict is Verdict.IRREPLACEABLE
            ],
            **_outcome(receipt),
            # Another tab can have put something in meanwhile.
            "basket": _basket_state(basket),
            "plan": _for_page(plan),
            "chart": _chart(tree, tree.size_bytes),
        }

    @app.post("/api/undo")
    def undo() -> dict[str, Any]:
        receipt = held.undo()
        return {
            "restored": [str(entry.original) for entry in receipt.moved],
            "already_back": [str(path) for path in receipt.already_back],
            "gone": receipt.gone,
            **_outcome(receipt),
        }

    @app.get("/api/duplicates")
    def duplicates(root: str) -> dict[str, Any]:
        tree = _surveyed_or_409(surveys, root)
        report = find_duplicates(tree)
        return {
            "reclaimable_bytes": report.reclaimable_bytes,
            "files_read": report.files_read,
            "sets": [
                {
                    "keep": str(found.keep),
                    "copies": [str(copy) for copy in found.copies],
                    "size_bytes": found.size_bytes,
                    "reclaimable_bytes": found.reclaimable_bytes,
                }
                for found in report.duplicates
            ],
        }

    @app.post("/api/dropped")
    def dropped(folder: Dropped) -> dict[str, Any]:
        """Plan a folder the browser walked itself, without touching this disk."""
        tree = _tree_from(folder)
        _name_what_we_can(tree)
        plan = build_plan(tree)
        return {
            "plan": _for_page(plan),
            "chart": _chart(tree, tree.size_bytes),
        }

    return app


def _for_page(plan: Plan) -> dict[str, Any]:
    """The plan without the file lists, which can be long and which no page reads."""
    unread = {"__all__": {"covered_files"}}
    return plan.model_dump(mode="json", exclude={"proposals": unread, "irreplaceable": unread})


def _outcome(receipt: Receipt) -> dict[str, Any]:
    """The part of the answer that an emptying and an undo share."""
    return {
        "refused": receipt.refused,
        "about_the_record": receipt.about_the_record,
        "rows": receipt.rows.model_dump(),
    }


def _basket_state(basket: Basket) -> dict[str, Any]:
    return {
        "items": [
            {
                # The page sends this part back when it empties the basket.
                **item.shown.model_dump(mode="json"),
                "verdict": item.verdict.value if item.verdict else None,
            }
            for item in basket.items
        ],
        "total_bytes": basket.total_bytes,
    }


def _surveyed_or_409(surveys: Surveys, root: str) -> ScanNode:
    tree = surveys.trees.get(str(Path(root).expanduser()))
    if tree is None:
        raise HTTPException(409, "Survey that folder first.")
    return tree


def _name_what_we_can(tree: ScanNode) -> None:
    """Apply the catalog to a tree with no filesystem behind it.

    The rules work on names, so they work here — but `requires_sibling` normally
    asks the disk, and a dropped folder is not on this disk. The neighbours come
    from the tree instead.
    """
    catalog = load_catalog(Path("/"))
    stack = [tree]
    while stack:
        node = stack.pop()
        siblings = {child.name for child in node.children}
        for child in node.children:
            rule = catalog.recognise(
                child.path, is_dir=child.is_dir, siblings=siblings - {child.name}
            )
            if rule is not None:
                child.rule_id, child.label = rule.id, rule.label
                child.verdict, child.restore = rule.verdict, rule.restore
                child.restore_time = rule.restore_time
            stack.append(child)


def _tree_from(folder: Dropped) -> ScanNode:
    """Rebuild a tree from what the browser reported, with no filesystem access."""
    root = ScanNode(
        path=Path(folder.name), name=folder.name, is_dir=True, size_bytes=0, allocated_bytes=0
    )
    directories: dict[Path, ScanNode] = {root.path: root}

    def directory(path: Path) -> ScanNode:
        if path not in directories:
            parent = directory(path.parent)
            node = ScanNode(path=path, name=path.name, is_dir=True, size_bytes=0, allocated_bytes=0)
            parent.children.append(node)
            directories[path] = node
        return directories[path]

    for entry in folder.files:
        path = Path(folder.name) / entry.path
        node = ScanNode(
            path=path,
            name=path.name,
            is_dir=False,
            size_bytes=entry.size_bytes,
            allocated_bytes=entry.size_bytes,
        )
        directory(path.parent).children.append(node)
        for ancestor in [path.parent, *path.parent.parents]:
            if ancestor in directories:
                directories[ancestor].size_bytes += entry.size_bytes
                directories[ancestor].allocated_bytes += entry.size_bytes

    return root


def _sizes(tree: ScanNode) -> dict[Path, int]:
    found: dict[Path, int] = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        found[node.path] = node.size_bytes
        stack.extend(node.children)
    return found


def _stream(
    root: Path,
    home: Path | None,
    judge: bool,
    surveys: Surveys,
) -> Iterator[dict[str, str]]:
    # A whole-volume survey needs the exclusions; a project folder needs none, and
    # applying them anyway costs nothing.
    exclude = boot_volume_exclusions() if root == Path("/") else ()

    try:
        yield from _walk_and_judge(root, home, judge, surveys, exclude)
    except Exception as failure:
        # Said out loud, in the stream, rather than letting the connection drop.
        # A dead stream leaves the browser to guess why, and the guess it had was
        # "macOS is blocking this folder" — which sent people to System Settings
        # over a model that had timed out.
        yield {"event": "failed", "data": json.dumps({"reason": _why(root, failure)})}


def _short(failure: Exception) -> str:
    # Asked only after the model has failed. A missing key is no proof beforehand
    # that it will, because the model library can find one on its own. For the same
    # reason this speaks of sift's key, and does not say there is none at all.
    if settings().key_is_missing:
        return f"sift has no key for {settings().provider}"
    detail = str(failure).strip().splitlines()
    return (detail[0] if detail else failure.__class__.__name__)[:120]


def _why(root: Path, failure: Exception) -> str:
    """What to tell someone, in their words, about why the survey stopped."""
    if isinstance(failure, PermissionError):
        return (
            f"macOS would not let Sift read {root}. Grant Full Disk Access to the "
            "terminal you started it from, in System Settings > Privacy & Security."
        )
    if isinstance(failure, FileNotFoundError):
        return f"There is no folder at {root}."
    detail = str(failure).strip() or failure.__class__.__name__
    if "connection" in detail.lower() or "timeout" in detail.lower():
        return (
            f"The survey finished, but the model could not be reached to judge it: "
            f"{detail[:160]}. Check the network and your key in .env, then try again."
        )
    return f"The survey stopped: {detail[:200]}"


def _walk_and_judge(
    root: Path,
    home: Path | None,
    judge: bool,
    surveys: Surveys,
    exclude: tuple[Path, ...] | Sequence[Path],
) -> Iterator[dict[str, str]]:
    tree: ScanNode | None = None
    for node in survey(root, exclude=exclude, home=home):
        tree = node
        if node.is_dir:
            yield {"event": "directory", "data": json.dumps(_report(node))}

    assert tree is not None  # survey always reports the root last
    # The old plan and answers are about the old tree, and the new ones can take a minute.
    surveys.plans.pop(str(root), None)
    surveys.answers[str(root)] = []
    surveys.trees[str(root)] = tree

    candidates: list[Candidate] = []
    judgements: list[Classification] = []
    note = ""
    if judge:
        candidates = candidates_for_model(tree)
        if candidates:
            yield {
                "event": "judging",
                "data": json.dumps({"count": len(candidates)}),
            }
            try:
                judgements = classify(candidates)
            except Exception as failure:
                # The disk has already been read. Throwing that away because a key
                # expired or the wifi dropped loses everything the rules knew —
                # which is most of a disk — for a reason that has nothing to do
                # with the disk. The model is the part that is optional here.
                things = "thing" if len(candidates) == 1 else "things"
                note = (
                    f"{len(candidates)} {things} went unjudged: the model could not "
                    f"be reached ({_short(failure)}). Everything the rules recognise "
                    "is below; check your key in .env and survey again for the rest."
                )

    yield _done(surveys, root, tree, candidates, judgements, note)


def _done(
    surveys: Surveys,
    root: Path,
    tree: ScanNode,
    candidates: Sequence[Candidate],
    judgements: list[Classification],
    note: str = "",
) -> dict[str, str]:
    """Store the survey with what the model said, and tell the page."""
    plan = surveys.keep(str(root), tree, judgements)
    return {
        "event": "done",
        "data": json.dumps(
            {
                "plan": _for_page(plan),
                "chart": _chart(tree, tree.size_bytes),
                "note": note or _about_the_answers(candidates, judgements),
            }
        ),
    }


def _about_the_answers(
    candidates: Sequence[Candidate], judgements: Sequence[Classification]
) -> str:
    """What the page says when the model did not answer exactly what it was asked."""
    ignored = sum(not judgement.asked for judgement in judgements)
    unanswered = len(candidates) - (len(judgements) - ignored)
    said = []
    if ignored:
        was, it = ("answer was", "it") if ignored == 1 else ("answers were", "them")
        said.append(f"{ignored} {was} ignored, because sift had not asked for {it}.")
    if unanswered:
        got = "thing got no answer and is" if unanswered == 1 else "things got no answer and are"
        said.append(f"{unanswered} {got} not in the list. Survey again to ask the model once more.")
    return " ".join(said)


def _forget(tree: ScanNode, moved: list[Path]) -> None:
    """Take what is no longer on disk out of the tree, sizes and all.

    Something new can already be where a thing was: a program that is still running
    writes its cache again. So reality decides — gone means dropped, anything else
    means re-measured — and every ancestor is corrected afterwards.
    """
    if not moved:
        return

    # What each directory holds in loose files of its own, taken before anything
    # is removed. Derived afterwards instead, a pruned child's bytes reappear as
    # its parent's loose weight and the total never moves.
    loose: dict[Path, int] = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        loose[node.path] = node.size_bytes - sum(child.size_bytes for child in node.children)
        stack.extend(node.children)

    gone = {path for path in moved if _is_gone(path)}
    stack = [tree]
    while stack:
        node = stack.pop()
        node.children = [child for child in node.children if child.path not in gone]
        stack.extend(node.children)

    for path in set(moved) - gone:
        _remeasure(tree, path, loose)
    _resize(tree, loose)


def _is_gone(path: Path) -> bool:
    try:
        return seen_at(path) is None
    except OSError:
        return False  # Cannot tell, so the page goes on showing it.


def _remeasure(tree: ScanNode, path: Path, loose: dict[Path, int]) -> None:
    """Re-read one place where something new is, after what was there moved."""
    try:
        size_bytes = size_of(path)
    except OSError:
        return  # Cannot tell. The survey's answer is the best one there is.
    stack = [tree]
    while stack:
        node = stack.pop()
        if node.path == path:
            node.children = []
            node.size_bytes = size_bytes
            loose[path] = node.size_bytes
            return
        stack.extend(node.children)


def _resize(node: ScanNode, loose: dict[Path, int]) -> int:
    """Sum the tree bottom-up, keeping each directory's own loose files."""
    node.size_bytes = max(loose.get(node.path, node.size_bytes), 0) + sum(
        _resize(child, loose) for child in node.children
    )
    return node.size_bytes


def _clear_answers(tree: ScanNode) -> None:
    """Take back what _apply wrote. Only the catalog gives a node a rule_id."""
    for node in nodes_by_path(tree).values():
        if node.rule_id is None:
            node.verdict = node.label = node.restore = None


def _apply(tree: ScanNode, judgements: list[Classification]) -> None:
    by_path = {judgement.path: judgement for judgement in judgements}
    stack = [tree]
    while stack:
        node = stack.pop()
        judgement = by_path.get(node.path)
        if judgement is not None and node.verdict is None:
            node.verdict = judgement.verdict
            node.label = judgement.label or node.name
            node.restore = judgement.restore
        stack.extend(node.children)


def _report(node: ScanNode) -> dict[str, Any]:
    return {
        "path": str(node.path),
        "name": node.name,
        "size_bytes": node.size_bytes,
        "label": node.label,
        "verdict": node.verdict.value if node.verdict else None,
        "restore": node.restore,
        "unreadable": node.unreadable,
    }


def _chart(node: ScanNode, total: int, depth: int = 0) -> dict[str, Any]:
    """The tree, pruned to what can actually be drawn.

    Files are included, not just directories. The largest single thing on a real
    Downloads folder is usually one video, and a map that omitted it would show
    nine gigabytes as empty space.
    """
    children: list[dict[str, Any]] = []
    if depth < MAX_DEPTH and total > 0:
        children = [
            _chart(child, total, depth + 1)
            for child in sorted(node.children, key=lambda c: c.size_bytes, reverse=True)
            if child.size_bytes / total >= MIN_SHARE
        ]

    return {
        "name": node.name,
        "path": str(node.path),
        "size_bytes": node.size_bytes,
        "verdict": node.verdict.value if node.verdict else None,
        "label": node.label,
        "last_used": node.last_used,
        "unreadable": node.unreadable,
        "children": children,
    }


__all__ = ["Plan", "create_app"]
