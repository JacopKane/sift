"""Verdicts given by hand, because these scenarios ask no model.

They go through the code that reads a real reply and the function that stores a real one.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sift.classify.classifier import _Judgement, answers_from
from sift.models import Verdict
from sift.survey import candidates_for_model


def judge_by_hand(surveys: Any, root: str, judged: Sequence[str]) -> dict[str, Any]:
    """Say that what carries these labels rebuilds itself. *surveys* is what the app keeps."""
    tree = surveys.trees[root]
    candidates = [c for c in candidates_for_model(tree) if c.label in judged]
    assert sorted(c.label for c in candidates) == sorted(judged), (
        f"the survey did not ask about exactly {judged}"
    )
    reply = [
        _Judgement(
            path=str(candidate.path),
            verdict=Verdict.REGENERABLE,
            reason="judged by hand",
            restore="download it again",
        )
        for candidate in candidates
    ]
    plan = surveys.keep(root, tree, answers_from(reply, candidates))
    return {"plan": plan.model_dump(mode="json"), "map": tree.size_bytes}
