"""Turning verdicts into a plan.

Grouping is the whole job. Forty-seven node_modules directories scattered across
three projects are one decision, not forty-seven, and the rule that recognised
them is what says so.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from pathlib import Path

from sift.models import Classification, Plan, PlanItem, ScanNode, Verdict

CANNOT_RESTORE = "cannot be restored"


def build_plan(
    tree: ScanNode,
    classifications: Sequence[Classification] = (),
) -> Plan:
    """Assemble what the catalog settled and what the model judged into one plan."""
    # The catalog pass is told what the model already covers. Without that, a tree
    # whose model verdicts have been written back — which is every tree after the
    # survey finishes — has each judged item counted twice: once by the catalog
    # walk, which can no longer tell a model verdict from a rule, and once here.
    # It only bit when a plan was rebuilt, and then it promised twice the disk.
    nodes = nodes_by_path(tree)
    judged = [
        (nodes[classification.path], classification)
        for classification in classifications
        # Left out is what nobody asked about, and what is not in this tree.
        if classification.asked and classification.path in nodes
    ]
    items = [*_from_catalog(tree, judged), *_from_model(judged)]

    proposals = sorted(
        (item for item in items if item.verdict is not Verdict.IRREPLACEABLE),
        key=lambda item: item.size_bytes,
        reverse=True,
    )
    unrecoverable = sorted(
        (item for item in items if item.verdict is Verdict.IRREPLACEABLE),
        key=lambda item: item.size_bytes,
        reverse=True,
    )

    return Plan(
        proposals=proposals,
        irreplaceable=unrecoverable,
        reclaimable_bytes=_total(proposals, Verdict.REGENERABLE),
        needs_review_bytes=_total(proposals, Verdict.REVIEW),
        surveyed_bytes=tree.size_bytes,
    )


def _total(items: Sequence[PlanItem], verdict: Verdict) -> int:
    return sum(item.size_bytes for item in items if item.verdict is verdict)


def what_moves(node: ScanNode, answer: Classification) -> list[ScanNode]:
    """Exactly the entries that taking *answer*'s row moves, *node* being its folder.

    The row for loose files moves those files. The row for the rest of a folder moves
    every piece that holds nothing it leaves alone. Any other row moves whole.
    """
    if answer.covered_files:
        covered = set(answer.covered_files)
        return [child for child in node.children if child.path in covered]
    if answer.excluding:
        _, pieces = opened_and_pieces(node, answer.excluding)
        return pieces
    return [node]


def opened_and_pieces(
    folder: ScanNode, kept: Collection[Path]
) -> tuple[list[ScanNode], list[ScanNode]]:
    """Split *folder* into the folders that must stay and the pieces that can go.

    A folder above something kept stays, and is opened instead. *folder* is always
    one of them, so what is asked for as a part can never turn into the whole. A kept
    path counts after it has left the tree too, because its folders were promised to
    stay. One that lies outside *folder* changes nothing.
    """
    kept_paths = set(kept)
    above_kept = {parent for path in kept_paths for parent in path.parents}

    opened: list[ScanNode] = []
    pieces: list[ScanNode] = []
    stack = [folder]
    while stack:
        node = stack.pop()
        opened.append(node)
        for child in node.children:
            if child.path in kept_paths:
                continue
            (stack if child.path in above_kept else pieces).append(child)
    return opened, pieces


def answers_left(tree: ScanNode, answers: Sequence[Classification]) -> list[Classification]:
    """The same answers, about what is still there.

    Asked after something moved. A row shrinks to what is left of it, and one with
    nothing left is dropped.
    """
    nodes = nodes_by_path(tree)
    shrunk = (
        _shrunk(answer, what_moves(nodes[answer.path], answer))
        for answer in answers
        if answer.path in nodes
    )
    return [answer for answer in shrunk if answer is not None]


def _shrunk(answer: Classification, left: list[ScanNode]) -> Classification | None:
    size_bytes = sum(piece.size_bytes for piece in left)
    in_part = answer.covered_files or answer.excluding
    # A folder stays in the tree after the last thing in it was taken by itself. Files
    # of no size at all are still files, so they keep a row for loose files alive.
    if not left or (size_bytes == 0 and not in_part):
        return None
    return answer.model_copy(
        update={
            "size_bytes": size_bytes,
            "covered_files": [piece.path for piece in left] if answer.covered_files else [],
        }
    )


def _from_catalog(
    tree: ScanNode, judged: Sequence[tuple[ScanNode, Classification]]
) -> Iterator[PlanItem]:
    grouped: dict[str, list[ScanNode]] = {}
    for node in _topmost_settled(tree, judged):
        # Falling back to the path keeps a rule-less node its own group rather than
        # silently merging every unlabelled node into one.
        grouped.setdefault(node.rule_id or str(node.path), []).append(node)

    for nodes in grouped.values():
        first = nodes[0]
        assert first.verdict is not None  # _topmost_settled only yields settled nodes
        yield PlanItem(
            label=first.label or first.name,
            verdict=first.verdict,
            size_bytes=sum(node.size_bytes for node in nodes),
            paths=[node.path for node in nodes],
            restore=first.restore or CANNOT_RESTORE,
            restore_time=first.restore_time,
            rule_id=first.rule_id,
            last_used=_newest(nodes),
        )


def _from_model(judged: Sequence[tuple[ScanNode, Classification]]) -> Iterator[PlanItem]:
    for node, classification in judged:
        yield PlanItem(
            label=classification.label or classification.path.name,
            verdict=classification.verdict,
            # The candidate's size, not the node's: a remainder covers less than the
            # directory it is named after.
            size_bytes=classification.size_bytes,
            paths=[classification.path],
            excluding=classification.excluding,
            covered_files=classification.covered_files,
            restore=classification.restore,
            reason=classification.reason,
            last_used=node.last_used,
        )


def _newest(nodes: Sequence[ScanNode]) -> float | None:
    used = [node.last_used for node in nodes if node.last_used is not None]
    return max(used) if used else None


def _topmost_settled(
    tree: ScanNode, judged: Sequence[tuple[ScanNode, Classification]]
) -> Iterator[ScanNode]:
    """Every settled node whose ancestors are all unsettled.

    Descending past a settled node would count the same bytes twice — once for the
    cache directory, once for everything inside it. What the rows in *judged* move
    is being reported by the model pass instead, so it is skipped with everything in
    it. The folder of a row that moves only a part is never a line of its own, but it
    is looked into: the node_modules inside it stays there, and keeps its line.
    """
    moving = {piece.path for node, answer in judged for piece in what_moves(node, answer)}
    answered = {answer.path for _, answer in judged}

    stack = list(tree.children)
    while stack:
        node = stack.pop()
        if node.path in moving:
            continue
        if node.verdict is not None and node.path not in answered:
            yield node
        else:
            stack.extend(node.children)


def nodes_by_path(tree: ScanNode) -> dict[Path, ScanNode]:
    found: dict[Path, ScanNode] = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        found[node.path] = node
        stack.extend(node.children)
    return found
