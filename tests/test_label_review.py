import csv
import datetime as dt
from collections.abc import Callable, Sequence, Set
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


def _edit_csv(path: Path, edit: Callable[[dict[str, str]], dict[str, str] | None]) -> None:
    """Modifica il CSV come farebbe l'utente; ``edit`` restituisce None per togliere la riga."""
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = list(reader.fieldnames or [])
        rows = [r for r in (edit(dict(row)) for row in reader) if r is not None]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _approve(*page_ids: str) -> Callable[[dict[str, str]], dict[str, str]]:
    def edit(row: dict[str, str]) -> dict[str, str]:
        if row["page_id"] in page_ids:
            row["approva"] = "s"
        return row

    return edit


def test_fresh_preview_approves_nothing(tmp_path: Path) -> None:
    path = tmp_path / "review.csv"
    write_preview(_review_rows(), path)

    assert read_approved(path) == []
    with path.open(encoding="utf-8", newline="") as fh:
        assert all(row["approva"] == "" for row in csv.DictReader(fh))


def test_preview_round_trip_of_an_approved_proposal(tmp_path: Path) -> None:
    path = tmp_path / "review.csv"
    write_preview(_review_rows(), path)
    _edit_csv(path, _approve("p1"))

    approved = read_approved(path)

    assert approved == [_by_id(_review_rows())["p1"]]


def test_round_trip_keeps_names_with_commas_quotes_and_newlines(tmp_path: Path) -> None:
    name = 'Deposito "PokerStars", bonus\nè ok'
    rows = find_candidates([_tx("q1", name, outcome=("Wants", "Fun"))], _tax())
    path = tmp_path / "review.csv"
    write_preview(rows, path)
    _edit_csv(path, _approve("q1"))

    assert read_approved(path) == rows


@pytest.mark.parametrize(
    ("field", "value"),
    [("lato", "entrata"), ("dopo", "Poker | Fun"), ("dopo", "Wants"), ("page_id", "p1")],
)
def test_edited_csv_with_invalid_values_is_refused_before_any_write(
    tmp_path: Path, field: str, value: str
) -> None:
    path = tmp_path / "review.csv"
    write_preview(_review_rows(), path)

    def edit(row: dict[str, str]) -> dict[str, str]:
        row["approva"] = "s" if row["dopo"] else ""
        if row["page_id"] == "x1":
            row[field] = value  # page_id = "p1" crea un duplicato
        return row

    _edit_csv(path, edit)

    with pytest.raises(ValueError):
        read_approved(path)


def test_user_can_approve_uncertain_row_with_proposal_but_not_one_without(
    tmp_path: Path,
) -> None:
    path = tmp_path / "review.csv"
    write_preview(_review_rows(), path)
    _edit_csv(path, _approve("x1", "u1"))

    approved = read_approved(path)

    assert [r.page_id for r in approved] == ["x1"]


# ---------- applicazione ----------


class FakeUpdater:
    def __init__(
        self,
        stale: Set[str] = frozenset(),
        failing: Set[str] = frozenset(),
        crashing: Set[str] = frozenset(),
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.stale = stale
        self.failing = failing
        self.crashing = crashing

    def update_categories(
        self,
        page_id: str,
        *,
        outcome: Sequence[str] | None,
        income: Sequence[str] | None,
        expected_last_edited_time: str,
        expected_outcome: Sequence[str],
        expected_income: Sequence[str],
    ) -> None:
        self.calls.append(
            {
                "page_id": page_id,
                "outcome": outcome,
                "income": income,
                "expected": expected_last_edited_time,
                "expected_outcome": list(expected_outcome),
                "expected_income": list(expected_income),
            }
        )
        if page_id in self.stale:
            raise StalePageError(page_id)
        if page_id in self.failing:
            raise ValueError("Missing related pages")
        if page_id in self.crashing:
            raise RuntimeError("APIResponseError: rate limited")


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
        "expected_outcome": ["Wants", "Fun"],
        "expected_income": [],
    }
    assert updater.calls[1]["income"] == ["Poker"] and updater.calls[1]["outcome"] is None
    assert updater.calls[1]["expected_outcome"] == []
    assert updater.calls[1]["expected_income"] == ["Other Income"]
    assert report.updated == ["p1"]
    assert report.stale == ["p2"]
    assert [page_id for page_id, _ in report.failed] == ["p3"]


def test_apply_skips_rows_without_proposal() -> None:
    rows = find_candidates([_tx("u1", "Pizza")], _tax())
    updater = FakeUpdater()

    report = apply_approved(rows, updater, confirm=True)

    assert updater.calls == []
    assert report.updated == []


def test_unexpected_api_error_is_reported_and_the_batch_continues() -> None:
    updater = FakeUpdater(crashing={"p1"})

    report = apply_approved(_approved(), updater, confirm=True)

    assert [page_id for page_id, _ in report.failed] == ["p1"]
    assert "rate limited" in report.failed[0][1]
    assert report.updated == ["p2", "p3"]


# ---------- direzione nel nome ----------


@pytest.mark.parametrize(
    ("name", "outcome", "income"),
    [
        ("Vincita torneo poker", ("Wants", "Fun"), ()),
        ("prelievo pokerstars", ("Wants",), ()),
        ("mi sono entrati 5 per apparamento", ("Needs", "Casa"), ()),
        ("Deposito Snai poker", (), ("Other Income",)),
        ("ricarica pokerstars", (), ("Other Income",)),
        ("ho speso 5 per apparamento conti", (), ("Other Income",)),
        ("apparamento usciti", (), ("Other Income",)),
        ("apparamento hype +5", ("Needs", "Casa"), ()),
        ("apparamento hype -5", (), ("Other Income",)),
    ],
)
def test_name_pointing_to_the_opposite_side_is_uncertain(
    name: str, outcome: tuple[str, ...], income: tuple[str, ...]
) -> None:
    rows = find_candidates([_tx("d1", name, outcome=outcome, income=income)], _tax())

    assert len(rows) == 1
    assert rows[0].verdict == "incerto"
    assert rows[0].reason


def test_name_with_both_directions_is_uncertain() -> None:
    rows = find_candidates(
        [_tx("d2", "deposito e prelievo pokerstars", outcome=("Wants",))], _tax()
    )

    assert rows[0].verdict == "incerto"


def test_iso_date_dash_is_not_an_outgoing_sign() -> None:
    rows = find_candidates(
        [_tx("d3", "apparamento 2026-11-30 +5", income=("Other Income",))], _tax()
    )

    assert rows[0].verdict == "proposta"
