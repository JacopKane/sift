"""What the person has chosen to get rid of.

The plan proposes; the basket is where the decision is recorded. It exists as its
own thing because putting something in and emptying it are separate acts — that
gap is the confirmation, and where a countdown can be cancelled.

Nothing is refused entry. Each item carries the verdict the survey gave it, so
what is about to happen is legible right up to the moment it does.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from sift.models import Plan, PlanItem, ScanNode, Verdict
from sift.plan import nodes_by_path, opened_and_pieces
from sift.quarantine import Part, Quarantine, Receipt


class Item(BaseModel):
    path: Path
    size_bytes: int
    verdict: Verdict | None = None
    part: Part | None = None
    """What goes when the folder at *path* itself stays. None takes it whole."""

    surveyed_folders: list[Path] = Field(default_factory=list)
    """The folders the survey walked through to get to *path*, all of them real then."""


class Basket:
    def __init__(self) -> None:
        self._items: dict[Path, Item] = {}

    @property
    def items(self) -> list[Item]:
        return sorted(self._items.values(), key=lambda item: item.size_bytes, reverse=True)

    @property
    def total_bytes(self) -> int:
        return sum(item.size_bytes for item in self._items.values())

    def add(self, item: Item) -> None:
        """Take one in. Anything the survey judged can go in, whatever it judged."""
        self._items[item.path] = item

    def remove(self, path: Path) -> None:
        self._items.pop(path, None)

    def clear(self) -> None:
        self._items.clear()

    def empty_into(self, quarantine: Quarantine) -> Receipt:
        """Move everything in the basket aside, and forget it.

        One item failing must not strand the rest. A basket of sixty screenshots
        that stops at the eleventh because one had already been moved leaves the
        person with a half-done job and no idea which half — so each is attempted
        on its own and whatever refused is reported.
        """
        moved, freed, refused = [], 0, []
        for item in self.items:
            try:
                outcome = quarantine.reclaim(
                    item.path,
                    verdict=item.verdict,
                    part=item.part,
                    surveyed_folders=item.surveyed_folders,
                )
            except OSError as failure:
                refused.append(f"{item.path}: {failure}")
                continue
            moved.extend(outcome.moved)
            freed += outcome.freed_bytes
            refused.extend(outcome.refused)

        self.clear()
        return Receipt(moved=moved, freed_bytes=freed, refused=refused)


def item_for_row(tree: ScanNode, plan: Plan | None, path: Path, size_bytes: int | None) -> Item:
    """Build a basket item that takes exactly what the plan's row for *path* says.

    Raises KeyError when the last plan has no such row of *size_bytes*, which is what
    the page shows next to it. The path alone cannot tell a row from an older one: the
    row for the rest of a folder can have become the row for all of it.
    """
    row = next(
        (
            row
            for row in ([*plan.proposals, *plan.irreplaceable] if plan else [])
            if path in row.paths and row.size_bytes == size_bytes
        ),
        None,
    )
    if row is None:
        raise KeyError(f"there is no such row for {path}")

    node = nodes_by_path(tree)[path]
    part = _part_of(node, row)
    return Item(
        path=path,
        # A row from a rule can hold several folders, and this takes one of them.
        size_bytes=row.size_bytes if part else node.size_bytes,
        verdict=row.verdict,
        part=part,
        surveyed_folders=_surveyed_folders(tree, path),
    )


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


def _surveyed_folders(tree: ScanNode, path: Path) -> list[Path]:
    # Not the surveyed folder itself. A person can name a link there, and means it.
    return [folder for folder in path.parents if tree.path in folder.parents]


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
            return Item(
                path=path,
                size_bytes=node.size_bytes,
                verdict=node.verdict or above,
                surveyed_folders=_surveyed_folders(tree, path),
            )
        # Only irreplaceable is inherited: "this cache rebuilds itself" says
        # nothing about a particular file inside it, but "this cannot be replaced"
        # does.
        carried = node.verdict if node.verdict is Verdict.IRREPLACEABLE else above
        stack.extend((child, carried) for child in node.children)

    raise KeyError(f"{path} was not in the survey")
