import datetime as dt
from collections.abc import Sequence, Set
from pathlib import Path
from typing import Any

import pytest

from app.label_review import (
    ReviewRow,
    apply_approved,
    find_candidates,
    read_approved,
    write_preview,
)
from app.models import StoredTx
from app.notion_gateway import StalePageError
from app.taxonomy import Taxonomy

EDITED = "2026-11-02T10:15:00.000Z"


def _tax() -> Taxonomy:
    return Taxonomy(
        accounts=["Hype", "Contanti"],
        outcome_categories=["Wants", "Needs", "Fun", "Casa", "Travel", "Poker", "Apparamento"],
        income_categories=["Other Income", "Poker", "Apparamento"],
    )


def _tx(
    page_id: str,
    name: str,
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    date: dt.date | None = dt.date(2026, 10, 1),
    **kw: Any,
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=None,
        date=date,
        accounts=("Hype",),
        outcome_categories=outcome,
        income_categories=income,
        last_edited_time=EDITED,
        **kw,
    )


def _by_id(rows: list[ReviewRow]) -> dict[str, ReviewRow]:
    return {r.page_id: r for r in rows}


# ---------- find_candidates ----------


def test_poker_rows_get_poker_on_their_own_side() -> None:
    rows = _by_id(
        find_candidates(
            [
                _tx("p1", "Deposito PokerStars", outcome=("Wants", "Fun")),
                _tx("p2", "vincita torneo poker", income=("Other Income",)),
                _tx("p3", "ricarica pokerstara", outcome=("Wants", "Poker")),
            ],
            _tax(),
        )
    )

    assert (rows["p1"].side, rows["p1"].before, rows["p1"].after) == (
        "outcome",
        ("Wants", "Fun"),
        ("Poker",),
    )
    assert rows["p1"].verdict == "proposta"
    assert (rows["p2"].side, rows["p2"].after, rows["p2"].verdict) == (
        "income",
        ("Poker",),
        "proposta",
    )
    # Poker gia presente ma insieme ad altre categorie: resta solo Poker.
    assert rows["p3"].after == ("Poker",)


def test_apparamento_rows_get_apparamento_and_never_casa() -> None:
    rows = _by_id(
        find_candidates(
            [
                _tx("a1", "Apparamento conti", outcome=("Needs", "Casa")),
                _tx("a2", "apparamento hype", income=("Other Income",)),
            ],
            _tax(),
        )
    )

    assert (rows["a1"].side, rows["a1"].after, rows["a1"].verdict) == (
        "outcome",
        ("Apparamento",),
        "proposta",
    )
    assert (rows["a2"].side, rows["a2"].after) == ("income", ("Apparamento",))


def test_rows_already_labelled_or_unrelated_are_not_candidates() -> None:
    rows = find_candidates(
        [
            _tx("ok1", "deposito poker", outcome=("Poker",)),
            _tx("ok2", "apparamento", income=("Apparamento",)),
            _tx("ok3", "spesa supermercato", outcome=("Needs", "Supermarket")),
        ],
        _tax(),
    )

    assert rows == []


def test_poker_hints_match_whole_words_case_insensitive() -> None:
    rows = _by_id(
        find_candidates(
            [
                _tx("h1", "Prelievo SNAI", income=("Other Income",)),
                _tx("h2", "snaigrafo", outcome=("Wants",)),
            ],
            _tax(),
            poker_hints=("snai",),
        )
    )

    assert rows["h1"].after == ("Poker",)
    assert "h2" not in rows


def test_review_excludes_make_the_row_uncertain_but_keep_the_proposal() -> None:
    rows = find_candidates(
        [_tx("x1", "Apparamento spese vacanza", outcome=("Wants", "Travel"))],
        _tax(),
        review_excludes=("vacanza",),
    )

    assert len(rows) == 1
    assert rows[0].verdict == "incerto"
    assert rows[0].after == ("Apparamento",)


@pytest.mark.parametrize(
    ("tx", "has_after"),
    [
        # Nessuna categoria e nessuna parola chiave: da rivedere a mano.
        (_tx("u1", "Pizza"), False),
        # Parola chiave ma nessun lato: non si sa se e entrata o uscita.
        (_tx("u2", "poker da Mario"), False),
        # Entrambe le parole chiave.
        (_tx("u3", "apparamento poker", outcome=("Wants",)), False),
        # Relation non risolte.
        (_tx("u4", "poker", outcome=("Wants",), unresolved_relations={"Outcome": ("x",)}), False),
    ],
)
def test_uncertain_rows_have_no_proposal(tx: StoredTx, has_after: bool) -> None:
    rows = find_candidates([tx], _tax())

    assert len(rows) == 1
    assert rows[0].verdict == "incerto"
    assert bool(rows[0].after) is has_after
    assert rows[0].reason


def test_label_missing_from_taxonomy_side_is_uncertain() -> None:
    tax = Taxonomy(accounts=["Hype"], outcome_categories=["Wants", "Fun"], income_categories=[])

    rows = find_candidates([_tx("m1", "deposito poker", outcome=("Wants", "Fun"))], tax)

    assert rows[0].verdict == "incerto"
    assert rows[0].after == ()


def test_candidates_are_sorted_by_date_with_undated_last() -> None:
    rows = find_candidates(
        [
            _tx("c", "poker", outcome=("Fun",), date=None),
            _tx("b", "poker", outcome=("Fun",), date=dt.date(2026, 2, 1)),
            _tx("a", "poker", outcome=("Fun",), date=dt.date(2025, 1, 1)),
        ],
        _tax(),
    )

    assert [r.page_id for r in rows] == ["a", "b", "c"]


# ---------- anteprima CSV ----------


def _review_rows() -> list[ReviewRow]:
    return find_candidates(
        [
            _tx("p1", "Deposito PokerStars", outcome=("Wants", "Fun")),
            _tx("x1", "Apparamento spese vacanza", outcome=("Wants", "Travel")),
            _tx("u1", "Pizza"),
        ],
        _tax(),
        review_excludes=("vacanza",),
    )


def test_preview_round_trip_approves_only_proposals_by_default(tmp_path: Path) -> None:
    path = tmp_path / "review.csv"
    write_preview(_review_rows(), path)

    approved = read_approved(path)

    assert [r.page_id for r in approved] == ["p1"]
    assert approved[0] == _by_id(_review_rows())["p1"]


def test_user_can_approve_uncertain_row_with_proposal_but_not_one_without(
    tmp_path: Path,
) -> None:
    path = tmp_path / "review.csv"
    write_preview(_review_rows(), path)
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split(",")
    assert header[0] == "approva"
    # L'utente segna "si" su tutte le righe e toglie l'ok alla proposta.
    edited = [lines[0]]
    for line in lines[1:]:
        value = "" if ",p1," in line else "Sì"
        edited.append(value + line[line.index(",") :])
    path.write_text("\n".join(edited) + "\n", encoding="utf-8")

    approved = read_approved(path)

    assert [r.page_id for r in approved] == ["x1"]


# ---------- applicazione ----------


class FakeUpdater:
    def __init__(self, stale: Set[str] = frozenset(), failing: Set[str] = frozenset()) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stale = stale
        self.failing = failing

    def update_categories(
        self,
        page_id: str,
        *,
        outcome: Sequence[str] | None,
        income: Sequence[str] | None,
        expected_last_edited_time: str,
    ) -> None:
        self.calls.append(
            {
                "page_id": page_id,
                "outcome": outcome,
                "income": income,
                "expected": expected_last_edited_time,
            }
        )
        if page_id in self.stale:
            raise StalePageError(page_id)
        if page_id in self.failing:
            raise ValueError("Missing related pages")


def _approved() -> list[ReviewRow]:
    return find_candidates(
        [
            _tx("p1", "Deposito PokerStars", outcome=("Wants", "Fun")),
            _tx("p2", "prelievo poker", income=("Other Income",)),
            _tx("p3", "apparamento", outcome=("Needs", "Casa")),
        ],
        _tax(),
    )


def test_apply_without_confirm_writes_nothing() -> None:
    updater = FakeUpdater()

    report = apply_approved(_approved(), updater, confirm=False)

    assert updater.calls == []
    assert report.planned == ["p1", "p2", "p3"]
    assert report.updated == []


def test_apply_with_confirm_writes_each_side_and_reports_problems() -> None:
    updater = FakeUpdater(stale={"p2"}, failing={"p3"})

    report = apply_approved(_approved(), updater, confirm=True)

    assert updater.calls[0] == {
        "page_id": "p1",
        "outcome": ["Poker"],
        "income": None,
        "expected": EDITED,
    }
    assert updater.calls[1]["income"] == ["Poker"] and updater.calls[1]["outcome"] is None
    assert report.updated == ["p1"]
    assert report.stale == ["p2"]
    assert [page_id for page_id, _ in report.failed] == ["p3"]


def test_apply_skips_rows_without_proposal() -> None:
    rows = find_candidates([_tx("u1", "Pizza")], _tax())
    updater = FakeUpdater()

    report = apply_approved(rows, updater, confirm=True)

    assert updater.calls == []
    assert report.updated == []
