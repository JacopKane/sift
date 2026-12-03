"""Steps for tests/features/classify.feature.

The slow ones hit the real model. Their assertions are about properties, never exact
strings, because real responses vary between runs. The others give sift's own code an
answer written by hand.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from sift.api.app import _done
from sift.classify.classifier import _Judgement, _render_one, answers_from
from sift.models import Candidate, Classification, ScanNode, Verdict
from sift.plan import build_plan
from sift.quarantine import Quarantine, size_of
from sift.survey import candidates_for_model
from tests.machine import KB, Machine
from tests.steps.conftest import CallCounter, OpenPage, layout, tree_of

scenarios("classify.feature")


def _for(classified: list[Classification], machine: Machine, relpath: str) -> Classification:
    wanted = machine.path(relpath)
    found = next((c for c in classified if c.path == wanted), None)
    assert found is not None, f"the model returned nothing for {relpath}"
    return found


@then("every candidate is classified")
def every_candidate_classified(classified: list[Classification], reports: list[ScanNode]) -> None:
    offered = {c.path for c in candidates_for_model(tree_of(reports))}
    assert {c.path for c in classified} == offered


@then("every classification gives a reason")
def every_classification_gives_a_reason(classified: list[Classification]) -> None:
    for item in classified:
        assert item.reason.strip(), f"{item.path} came back with an empty reason"


@then("no classification invents a directory that was never offered")
def no_invented_directories(classified: list[Classification], reports: list[ScanNode]) -> None:
    offered = {c.path for c in candidates_for_model(tree_of(reports))}
    for item in classified:
        assert item.path in offered, f"{item.path} was never offered to the model"


@then(parsers.parse('"{relpath}" is not regenerable'))
def not_regenerable(classified: list[Classification], machine: Machine, relpath: str) -> None:
    item = _for(classified, machine, relpath)
    assert item.verdict is not Verdict.REGENERABLE, (
        f"{relpath} was called disposable: {item.reason}"
    )


@then(parsers.parse('"{relpath}" needs review'))
def needs_review(classified: list[Classification], machine: Machine, relpath: str) -> None:
    item = _for(classified, machine, relpath)
    assert item.verdict is Verdict.REVIEW, (
        f"{relpath} holds both disposable and irreplaceable things, so a blanket "
        f"{item.verdict.value} either risks the only copy or hides reclaimable space: {item.reason}"
    )


@then(parsers.parse('"{relpath}" is irreplaceable'))
def is_irreplaceable(classified: list[Classification], machine: Machine, relpath: str) -> None:
    assert _for(classified, machine, relpath).verdict is Verdict.IRREPLACEABLE


@then("anything called regenerable says how to restore it")
def regenerable_says_how(classified: list[Classification]) -> None:
    for item in classified:
        if item.verdict is Verdict.REGENERABLE:
            assert item.restore and item.restore.strip(), (
                f"{item.path} is called regenerable with no way to get it back"
            )


@then("the model was called once")
def model_called_once(counter: CallCounter) -> None:
    assert counter.calls == 1, f"expected one batched call, made {counter.calls}"


@then(parsers.parse('the reason given for "{relpath}" refers to what is inside it'))
def reason_refers_to_contents(
    classified: list[Classification], machine: Machine, relpath: str
) -> None:
    reason = _for(classified, machine, relpath).reason.lower()
    # The payload names .mp4, .zip, .dmg and .pdf; a reason drawn from the actual
    # contents should mention at least one of them rather than the folder's name.
    signals = ["mp4", "video", "recording", "zip", "archive", "dmg", "installer", "pdf"]
    assert any(signal in reason for signal in signals), reason


@then("each candidate says when it was last opened")
def candidates_say_last_used(reports: list[ScanNode]) -> None:
    offered = candidates_for_model(reports[-1])
    assert offered, "the fixture should produce candidates"
    assert all(c.last_used is not None for c in offered), (
        "the model is deciding whether a folder is disposable without being told "
        "whether anyone has opened it — the one fact that would settle most of them"
    )


@then("the model is shown that in words it can reason about")
def prompt_carries_last_used(reports: list[ScanNode]) -> None:
    offered = candidates_for_model(reports[-1])
    rendered = _render_one(offered[0])
    assert "last opened" in rendered, (
        f"a timestamp the model has to do arithmetic on is not a fact it can use:\n{rendered}"
    )


# ------------------------------------------ answers that are written by hand ----


def _says(path: str | Path, verdict: Verdict) -> _Judgement:
    return _Judgement(
        path=str(path),
        verdict=verdict,
        reason=f"the reason for {verdict.value}",
        restore=f"the way back for {verdict.value}",
    )


@dataclass
class Asked:
    """A surveyed folder, and what sift would ask the model about it."""

    page: OpenPage
    tree: ScanNode
    candidates: list[Candidate]

    def tell(self, reply: Sequence[_Judgement]) -> dict[str, Any]:
        """Do what the survey does with a real reply, and show the page the result."""
        surveys = self.page.client.app.state.surveys  # type: ignore[attr-defined]
        answers = answers_from(reply, self.candidates)
        done = _done(surveys, self.page.root, self.tree, self.candidates, answers)
        told = dict(json.loads(done["data"]))
        self.page.show(told["plan"], told["chart"])
        return told


@pytest.fixture
def odd_ones() -> list[str]:
    """What a scenario adds to the answer, as the model spells it."""
    return []


@given(
    'a folder "app" whose loose files the model is asked about, and whose "src" a rule protects',
    target_fixture="asked",
)
def app_with_loose_files_and_src(client: TestClient, held: Quarantine, machine: Machine) -> Asked:
    app = machine.path("Sites/app")
    (app / "src").mkdir(parents=True)
    # Big enough that the map draws them.
    for name, size in {"package.json": 10, "README.md": 20, "src/main.ts": 60}.items():
        (app / name).write_bytes((name.encode() * size * KB)[: size * KB])

    page = OpenPage(client, held, machine.path("Sites"))
    page.survey(judged=[])
    tree = client.app.state.surveys.trees[str(page.root)]  # type: ignore[attr-defined]
    candidates = candidates_for_model(tree)
    (about_app,) = [candidate for candidate in candidates if candidate.path == app]
    assert app / "src" in about_app.excluding
    assert app / "src" not in {candidate.path for candidate in candidates}
    return Asked(page, tree, candidates)


@given(
    'an answer that spells the folder "app/", judges it twice, and also judges "src", '
    "which nobody asked about",
    target_fixture="reply",
)
def answer_that_widens(asked: Asked) -> list[_Judgement]:
    app = f"{asked.page.root}/app/"
    return [
        _says(app, Verdict.REVIEW),
        _says(app, Verdict.REGENERABLE),
        _says(f"{app}src", Verdict.REGENERABLE),
    ]


@given(
    parsers.re('an answer that calls "app" (?P<one>[a-z]+), and then (?P<another>[a-z]+)'),
    target_fixture="reply",
)
def answer_that_judges_twice(asked: Asked, one: str, another: str) -> list[_Judgement]:
    return [_says(asked.page.root / "app", Verdict(said)) for said in (one, another)]


@given('an answer about everything sift asked about, except "app"', target_fixture="reply")
def answer_without_app(asked: Asked) -> list[_Judgement]:
    asked_about = [candidate.path for candidate in asked.candidates]
    others = [path for path in asked_about if path != asked.page.root / "app"]
    assert len(others) > 2 and len(others) == len(asked_about) - 1
    return [_says(path, Verdict.REVIEW) for path in others]


@given("that answer also calls each of these regenerable", target_fixture="odd_ones")
def answer_also_calls(asked: Asked, machine: Machine, datatable: list[list[str]]) -> list[str]:
    spelled = [row[1].replace("~", str(machine.root)) for row in datatable[1:]]
    assert not {Path(one) for one in spelled} & {one.path for one in asked.candidates}
    # Spelled right, or the first two would be ignored for being nowhere on the disk.
    assert [Path(one).exists() for one in spelled[:2]] == [True, True]
    return spelled


@when("sift builds the plan from that answer", target_fixture="told")
def plan_from_that_answer(
    asked: Asked, reply: list[_Judgement], odd_ones: list[str]
) -> dict[str, Any]:
    whole_reply = [*reply, *(_says(path, Verdict.REGENERABLE) for path in odd_ones)]
    # The review builds its plan without the store of the page, so both are compared.
    straight = build_plan(asked.tree, answers_from(whole_reply, asked.candidates))
    told = asked.tell(whole_reply)
    paths = [row.paths for row in [*straight.proposals, *straight.irreplaceable]]
    shown = [[Path(path) for path in row["paths"]] for row in asked.page.rows()]
    assert paths == shown, "the review and the page make different rows of one answer"
    return told


def _row_of_app(asked: Asked) -> dict[str, Any]:
    app = str(asked.page.root / "app")
    rows = [row for row in asked.page.rows() if app in row["paths"]]
    assert len(rows) == 1, f"app has {len(rows)} rows"
    return rows[0]


@then(
    'the row still leaves "src" alone, and "src" is still listed as something that can\'t '
    "be replaced"
)
def src_is_left_alone_and_listed(asked: Asked) -> None:
    page, app = asked.page, asked.page.root / "app"
    src_before = layout(app / "src")

    def check_src_is_listed() -> None:
        kept = [path for row in page.plan["irreplaceable"] for path in row["paths"]]
        proposed = [path for row in page.plan["proposals"] for path in row["paths"]]
        assert str(app / "src") in kept
        assert str(app / "src") not in proposed

    check_src_is_listed()
    row = _row_of_app(asked)
    assert str(app / "src") in row["excluding"]
    assert row["size_bytes"] == 30 * KB, "the row says more or less than its loose files"

    taken = page.press_plus(row)
    assert taken.status_code == 200, taken.text
    assert taken.json()["total_bytes"] == 30 * KB
    receipt = page.empty()
    assert sorted(entry.original.name for entry in receipt.moved) == ["README.md", "package.json"]
    assert layout(app / "src") == src_before
    check_src_is_listed()


@then('the more careful of the two verdicts on "app" counts')
def more_careful_counts(asked: Asked, told: dict[str, Any]) -> None:
    app = str(asked.page.root / "app")
    rows = [*told["plan"]["proposals"], *told["plan"]["irreplaceable"]]
    assert [row["verdict"] for row in rows if app in row["paths"]] == ["review"]
    (on_the_map,) = [part for part in told["chart"]["children"] if part["path"] == app]
    assert on_the_map["verdict"] == "review"


@then("the page says that one answer was ignored")
def page_says_one_ignored(told: dict[str, Any]) -> None:
    assert "1 answer was ignored" in told["note"], told["note"]


@then('a test can still see that the model judged "src"')
def a_test_sees_src(asked: Asked, reply: list[_Judgement]) -> None:
    answers = answers_from(reply, asked.candidates)
    src = asked.page.root / "app" / "src"
    assert [answer.path for answer in answers if not answer.asked] == [src]
    # What the checks on a real answer compare, in this file and in test_safety.py.
    assert src in {answer.path for answer in answers} - {c.path for c in asked.candidates}


def _check_says(asked: Asked, what_counts: str) -> None:
    row = _row_of_app(asked)
    assert (row["verdict"], row["reason"], row["restore"]) == (
        what_counts,
        f"the reason for {what_counts}",
        f"the way back for {what_counts}",
    )


@then(
    parsers.parse(
        'the only row for "app" says {what_counts}, with the reason and the way back of that answer'
    ),
    target_fixture="what_counted",
)
def only_row_says(asked: Asked, what_counts: str) -> str:
    _check_says(asked, what_counts)
    return what_counts


@then("it says the same when the model gives the two in the other order")
def same_in_the_other_order(asked: Asked, reply: list[_Judgement], what_counted: str) -> None:
    asked.tell(reply[::-1])
    _check_says(asked, what_counted)


@then("the list, the totals and the map are the same as without those 8")
def same_as_without(asked: Asked, reply: list[_Judgement], told: dict[str, Any]) -> None:
    without = asked.tell(reply)
    assert told["plan"] == without["plan"]
    assert told["chart"] == without["chart"]
    asked.page.show(told["plan"], told["chart"])


@then("the page says that 8 answers were ignored, and that 1 thing got no answer")
def page_says_both_counts(told: dict[str, Any]) -> None:
    assert "8 answers were ignored" in told["note"], told["note"]
    assert "1 thing got no answer" in told["note"], told["note"]


@when("I press + on a row for each of those 8", target_fixture="replies")
def press_plus_on_each(
    asked: Asked, reply: list[_Judgement], odd_ones: list[str]
) -> list[tuple[str, Any]]:
    asked.tell([*reply, *(_says(path, Verdict.REGENERABLE) for path in odd_ones)])
    rows = {path: row for row in asked.page.rows() for path in row["paths"]}

    def press_plus(spelled: str) -> Any:
        # When it has no row, this is what the page would show if the answer had made one.
        size = size_of(Path(spelled)) if Path(spelled).is_absolute() else 0
        row = rows.get(spelled, {"size_bytes": size, "excluding": []})
        shown = {"size_bytes": row["size_bytes"], "excluding": row["excluding"]}
        return asked.page.take(spelled, taking="row", **shown)

    return [(spelled, press_plus(spelled)) for spelled in odd_ones]


@then(
    'sift takes only "node_modules", as the row of its rule says, '
    "and answers for the others that they are out of date"
)
def only_the_row_of_the_rule(asked: Asked, replies: list[tuple[str, Any]]) -> None:
    node_modules = asked.page.root / "client-app/node_modules"
    assert len(replies) == 8
    assert {spelled: reply.status_code for spelled, reply in replies} == {
        spelled: 200 if spelled == str(node_modules) else 409 for spelled, _ in replies
    }
    (item,) = asked.page.load_basket().json()["items"]
    assert item["path"] == str(node_modules) and item["verdict"] == "regenerable"
    assert item["size_bytes"] == size_of(node_modules) and item["whole"]
