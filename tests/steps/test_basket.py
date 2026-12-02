"""Steps for tests/features/basket.feature."""

from __future__ import annotations

import stat
from collections.abc import Iterator
from pathlib import Path
from threading import Thread

from pytest_bdd import given, parsers, scenarios, then, when

from sift.basket import Basket, Item
from sift.models import Verdict
from sift.quarantine import Quarantine, Receipt
from tests.machine import Machine
from tests.steps.conftest import (
    OpenPage,
    layout,
    only_on_a_mac,
    run,
    small_enough_to_be_loose,
)

scenarios("basket.feature")


@when("something in the basket disappears before it is emptied")
def something_disappears(basket: Basket, machine: Machine) -> None:
    # A file moved or deleted by something else between choosing it and acting on
    # it. Rare, and exactly when a half-finished job hurts most.
    import shutil

    shutil.rmtree(machine.path("Library/Caches"))


@then("everything that could move did")
def everything_that_could_moved(receipt: Receipt, machine: Machine) -> None:
    assert receipt.moved, "one failure stopped the whole basket"
    assert not machine.path("Sites/client-app/node_modules").exists()


@then("the receipt says what could not")
def receipt_says_what_could_not(receipt: Receipt) -> None:
    assert receipt.refused, "a silent partial success is worse than a reported failure"


@then(parsers.parse('the basket says "{name}" cannot be replaced'))
def basket_says_cannot_be_replaced(basket: Basket, name: str) -> None:
    chosen = [item for item in basket.items if item.path.name == name]
    assert chosen, f"{name} never made it into the basket"
    assert all(item.verdict is Verdict.IRREPLACEABLE for item in chosen), (
        f"{name} went in unlabelled — the verdict is the only thing telling you what you picked"
    )


@then(parsers.parse('the receipt records "{name}" as irreplaceable'))
def receipt_records_verdict(receipt: Receipt, name: str) -> None:
    entries = [entry for entry in receipt.moved if entry.original.name == name]
    assert entries, f"{name} is not on the receipt"
    assert all(entry.verdict is Verdict.IRREPLACEABLE for entry in entries), (
        "what a thing was judged to be has to survive onto the receipt, or an undo "
        "later is a list of paths with no way to tell which mattered"
    )


@then("it reports freeing what the basket held")
def reports_freeing_the_basket(receipt: Receipt) -> None:
    assert receipt.freed_bytes == sum(entry.size_bytes for entry in receipt.moved)
    assert receipt.freed_bytes > 0


# ------------------------------------------------ one file locked in Finder ----


@when(
    "another tab puts 20,000 things in the basket, and I keep asking how much it holds",
    target_fixture="answers",
)
def read_while_it_fills(basket: Basket, machine: Machine) -> list[int]:
    things = [Item(path=machine.path(str(number)), size_bytes=1) for number in range(20_000)]
    other_tab = Thread(target=list, args=[map(basket.add, things)])
    other_tab.start()
    answers = []
    while other_tab.is_alive():
        answers.append(basket.total_bytes)
    return [*answers, basket.total_bytes]


@then("every question had an answer, and the last one counts them all")
def every_question_had_an_answer(answers: list[int]) -> None:
    assert answers == sorted(answers) and answers[-1] == 20_000


@given(
    'ten invoices in Downloads, with "invoice-2023.pdf" in the middle, locked in Finder',
    target_fixture="locked",
)
def ten_invoices_one_locked(machine: Machine, held: Quarantine) -> Iterator[Path]:
    only_on_a_mac("only macOS has the lock that Finder sets")
    downloads = machine.path("Downloads")
    small_enough_to_be_loose(downloads)
    for year in range(2019, 2029):
        (downloads / f"invoice-{year}.pdf").write_bytes(f"invoice {year} ".encode() * 300)
    locked = downloads / "invoice-2023.pdf"
    run("chflags", "uchg", locked)
    yield locked
    # Wherever it ended up, or pytest could never clear its old temp folders.
    places = [place for place in (downloads, held.root) if place.exists()]
    run("chflags", "-R", "nouchg", *places)


def _loose_files(page: OpenPage) -> set[Path]:
    """Every file that lay directly in the folder before anything moved."""
    return {
        page.root / name
        for name, (kind, _, _) in page.before.items()
        if "/" not in name and stat.S_ISREG(kind)
    }


@then("every other loose file is in the Trash with its line")
def every_other_loose_file_is_held(open_page: OpenPage, held: Quarantine, locked: Path) -> None:
    lines = {entry.original: entry.held_at for entry in held.held()}
    others = _loose_files(open_page) - {locked}
    assert len(others) > 10
    assert len(held.held()) == len(lines)
    assert set(lines) == others
    for original, held_at in lines.items():
        assert not original.exists()
        assert held_at.lstat().st_ino == open_page.before[original.name][1]


@then('"invoice-2023.pdf" is still in Downloads, still locked, and has no line')
def locked_file_stayed(open_page: OpenPage, held: Quarantine, locked: Path) -> None:
    assert layout(open_page.root)[locked.name] == open_page.before[locked.name]
    assert locked.stat().st_flags & stat.UF_IMMUTABLE
    assert locked not in {entry.original for entry in held.held()}


@then("the receipt says that it is locked, and the row stays with that one file")
def receipt_says_locked(receipt: Receipt, open_page: OpenPage, locked: Path) -> None:
    assert len(receipt.refused) == 1, receipt.refused
    assert f"{locked} is locked" in receipt.refused[0]
    row = open_page.row("loose files in Downloads")
    assert row["size_bytes"] == locked.stat().st_size
    # A tab that still shows the row with every invoice would get something else than
    # it shows, so it is told to survey again.
    as_it_was = sum(len(open_page.before[path.name][2]) for path in _loose_files(open_page))
    old_tab = open_page.press_plus({**row, "size_bytes": as_it_was})
    assert old_tab.status_code == 409 and "out of date" in old_tab.text
    # Pressing + again takes that one file, and emptying names only it.
    basket = open_page.put_row_in_basket("loose files in Downloads")
    assert basket["total_bytes"] == locked.stat().st_size
    again = open_page.empty()
    assert not open_page.payload["moved"]
    assert again.refused == receipt.refused


@then("every invoice is back in Downloads")
def every_invoice_is_back(open_page: OpenPage, held: Quarantine) -> None:
    assert layout(open_page.root) == open_page.before
    assert held.held() == []
