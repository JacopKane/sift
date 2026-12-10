"""What the person has chosen to get rid of.

The plan proposes; the basket is where the decision is recorded. It exists as its
own thing because putting something in and emptying it are separate acts — that
gap is the confirmation, and where a countdown can be cancelled.

Nothing is refused entry. Each item carries the verdict the survey gave it, so
what is about to happen is legible right up to the moment it does.
"""

from __future__ import annotations

import stat
from collections.abc import Sequence
from pathlib import Path
from threading import Lock

from pydantic import BaseModel

from sift.models import Plan, PlanItem, ScanNode, Verdict
from sift.plan import nodes_by_path, opened_and_pieces
from sift.quarantine import Part, Quarantine, Receipt, Wanted


class Shown(BaseModel):
    """One thing in the basket, as far as a page shows it."""

    path: Path
    whole: bool
    """All of what is there. False for a row that takes only a part of it."""

    size_bytes: int
    excluding: list[Path]


class NotShown(Exception):
    """The basket holds something that the page does not show, or shows as it used to be."""


class Item(Wanted):
    size_bytes: int

    @property
    def shown(self) -> Shown:
        excluding = self.part.excluding if self.part else []
        return Shown(
            path=self.path,
            whole=self.part is None,
            size_bytes=self.size_bytes,
            excluding=excluding,
        )


class Basket:
    def __init__(self) -> None:
        self._items: dict[Path, Item] = {}
        self._emptying = Lock()

    @property
    def items(self) -> list[Item]:
        # Copied in one step, because another tab can add one meanwhile.
        return sorted(list(self._items.values()), key=lambda item: item.size_bytes, reverse=True)

    @property
    def total_bytes(self) -> int:
        return sum(item.size_bytes for item in self.items)

    def add(self, item: Item) -> None:
        """Take one in. Anything the survey judged can go in, whatever it judged."""
        self._items[item.path] = item

    def remove(self, path: Path) -> None:
        self._items.pop(path, None)

    def clear(self) -> None:
        """Take everything out. An emptying that has begun comes first, because it still
        moves what it holds."""
        with self._emptying:
            self._items.clear()

    def empty_into(self, quarantine: Quarantine, shown: Sequence[Shown]) -> Receipt:
        """Move everything in the basket aside, and forget it.

        Raises NotShown and moves nothing when the basket holds something that is not in
        *shown*, or when *shown* names one path twice. What is shown but no longer held
        is fine. Another tab has emptied it.

        One item failing must not strand the rest. A basket of sixty screenshots
        that stops at the eleventh because one had already been moved leaves the
        person with a half-done job and no idea which half — so whatever refused is
        reported, and the others go.
        """
        by_path = {thing.path: thing for thing in shown}
        # From reading the basket to forgetting it, or two tabs would both take it.
        with self._emptying:
            items = self.items
            # Compared in here, because another tab can add something while this one waits.
            if len(by_path) < len(shown) or any(
                by_path.get(item.path) != item.shown for item in items
            ):
                raise NotShown
            receipt = quarantine.reclaim_all(items)
            # Only these. What another tab picked meanwhile was not part of it.
            for item in items:
                if self._items.get(item.path) is item:
                    self.remove(item.path)
            return receipt


def items_for_row(
    tree: ScanNode,
    plan: Plan | None,
    path: Path,
    size_bytes: int | None,
    excluding: list[Path] | None,
    folders: int | None,
) -> list[Item]:
    """Build the basket items that take exactly what the plan's row for *path* says.

    Raises KeyError when the last plan has no such row of *size_bytes* and *folders*
    that leaves *excluding* alone, which is what the page shows. Path and size are not
    enough. When something the row leaves alone was away during a newer survey, the
    newer row can have the same path and size, and would take it. A newer row can also
    hold one more folder at the same size, and a press takes every folder of it.
    """
    shown = (size_bytes, excluding, folders)
    row = next(
        (
            row
            for row in ([*plan.proposals, *plan.irreplaceable] if plan else [])
            if path in row.paths and (row.size_bytes, row.excluding, len(row.paths)) == shown
        ),
        None,
    )
    if row is None:
        raise KeyError(f"there is no such row for {path}")

    nodes = nodes_by_path(tree)
    node = nodes[path]
    part = _part_of(node, row)
    if part:
        return [_item(tree, node, row.size_bytes, row.verdict, part)]
    # Only a row that rebuilds itself goes whole. Every project's own source can share one
    # row, and one press must not put all of it in the Trash panel. There it takes one.
    taken = row.paths if row.verdict is Verdict.REGENERABLE else [path]
    return [_item(tree, nodes[each], nodes[each].size_bytes, row.verdict) for each in taken]


def _part_of(node: ScanNode, row: PlanItem) -> Part | None:
    if row.covered_files:
        # No opened folders, so no link goes along with loose files.
        return Part(covered_files=row.covered_files, excluding=row.excluding)
    if row.excluding:
        opened, pieces = opened_and_pieces(node, row.excluding)
        return Part(
            covered_files=[piece.path for piece in pieces if not piece.is_dir],
            covered_folders=[piece.path for piece in pieces if piece.is_dir],
            opened_folders=[folder.path for folder in opened],
            excluding=row.excluding,
        )
    return None


def _item(
    tree: ScanNode,
    node: ScanNode,
    size_bytes: int,
    verdict: Verdict | None,
    part: Part | None = None,
) -> Item:
    """Put together an item, with what the survey saw there to compare with later."""
    path = node.path
    folders = [*([path] if node.is_dir else []), *path.parents]
    return Item(
        path=path,
        size_bytes=size_bytes,
        verdict=verdict,
        part=part,
        was_type=None if node.is_dir else node.special_type or stat.S_IFREG,
        surveyed_folders=[folder for folder in folders if folder.is_relative_to(tree.path)],
        survey_top=(tree.path, tree.led_to) if tree.led_to else None,
    )


def item_for(tree: ScanNode, path: Path) -> Item:
    """Build a basket item from what the survey already knows about *path*.

    The verdict is inherited. A key inside ~/.ssh carries no verdict of its own —
    the catalog names directories, not files — so reading only the node's own
    verdict put every file inside an irreplaceable folder into the basket
    unlabelled, looking exactly like a build cache.
    """
    stack: list[tuple[ScanNode, Verdict | None]] = [(tree, tree.verdict)]

    while stack:
        node, above = stack.pop()
        if node.path == path:
            return _item(tree, node, node.size_bytes, node.verdict or above)
        # Only irreplaceable is inherited: "this cache rebuilds itself" says
        # nothing about a particular file inside it, but "this cannot be replaced"
        # does.
        carried = node.verdict if node.verdict is Verdict.IRREPLACEABLE else above
        stack.extend((child, carried) for child in node.children)

    raise KeyError(f"{path} was not in the survey")
