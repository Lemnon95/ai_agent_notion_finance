"""Passo 4 di FinanceGuardian: tipi del ledger, anomalie e totali (dati inventati)."""

import datetime as dt
import random
from decimal import Decimal

import pytest

from app.analysis.ledger import (
    TX_TYPES,
    LedgerConfig,
    build_ledger,
    classify,
)
from app.analysis.records import StoredTx

CONFIG = LedgerConfig(
    transfer_categories=frozenset({"Prelievo"}),
    legacy_categories=frozenset({"Risparmio"}),
    legacy_accounts=frozenset({"Risparmio"}),
)
DAY = dt.date(2026, 3, 10)
_ids = iter(range(10_000))


def tx(
    amount: str | None = "10",
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    accounts: tuple[str, ...] = ("Hype",),
    date: dt.date | None = DAY,
    page_id: str | None = None,
    **kw: object,
) -> StoredTx:
    return StoredTx(
        page_id=page_id or f"p{next(_ids):04d}",
        name="riga inventata",
        amount=None if amount is None else Decimal(amount),
        date=date,
        accounts=accounts,
        outcome_categories=outcome,
        income_categories=income,
        **kw,  # type: ignore[arg-type]
    )


# ---------- records ----------


def test_stored_tx_lives_in_analysis_and_is_reexported_by_models() -> None:
    from app import models

    assert models.StoredTx is StoredTx


# ---------- tabella di precedenza ----------


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        # 1. dati invalidi
        (tx(amount=None, outcome=("Needs", "Supermarket")), "unclassified"),
        (tx(outcome=("Wants",), income=("Other Income",)), "unclassified"),
        (tx(amount=None, outcome=("Apparamento",)), "unclassified"),
        # 2. rettifica, anche sopra Poker e legacy
        (tx(outcome=("Apparamento",)), "adjustment"),
        (tx(income=("Apparamento",)), "adjustment"),
        (tx(outcome=("Apparamento", "Poker")), "adjustment"),
        (tx(income=("Apparamento",), accounts=("Risparmio",)), "adjustment"),
        # 3. poker, anche sopra legacy e trasferimenti
        (tx(outcome=("Poker",)), "poker"),
        (tx(income=("Poker",)), "poker"),
        (tx(outcome=("Poker", "Risparmio")), "poker"),
        # 5. legacy: categoria o account, anche con account valorizzato
        (tx(outcome=("Risparmio",)), "legacy"),
        (tx(income=("Risparmio",), accounts=()), "legacy"),
        (tx(outcome=("Needs", "Casa"), accounts=("Risparmio",)), "legacy"),
        (tx(outcome=("Risparmio", "Prelievo")), "legacy"),
        # 6. trasferimenti
        (tx(outcome=("Prelievo",)), "transfer"),
        (tx(income=("Prelievo",)), "transfer"),
        # 7-8. effettivi
        (tx(outcome=("Needs", "Supermarket")), "expense"),
        (tx(income=("Salary",)), "income"),
        (tx(income=("Other Income",)), "income"),
        # 9. nessuna categoria
        (tx(), "unclassified"),
    ],
)
def test_classify_follows_the_precedence_table(row: StoredTx, expected: str) -> None:
    assert classify(row, CONFIG) == expected


def test_sinking_only_with_a_matcher_and_below_poker_and_adjustment() -> None:
    always = lambda row: True  # noqa: E731

    assert classify(tx(outcome=("Needs", "Car")), CONFIG) == "expense"
    assert classify(tx(outcome=("Needs", "Car")), CONFIG, is_sinking=always) == "sinking"
    assert classify(tx(income=("Other Income",)), CONFIG, is_sinking=always) == "sinking"
    assert classify(tx(outcome=("Poker",)), CONFIG, is_sinking=always) == "poker"
    assert classify(tx(outcome=("Apparamento",)), CONFIG, is_sinking=always) == "adjustment"
    # Sopra legacy e trasferimenti.
    assert classify(tx(outcome=("Risparmio",)), CONFIG, is_sinking=always) == "sinking"
    # Dati invalidi restano invalidi.
    assert classify(tx(amount=None, outcome=("Car",)), CONFIG, is_sinking=always) == (
        "unclassified"
    )


def test_custom_category_names_come_from_config() -> None:
    config = LedgerConfig(
        transfer_categories=frozenset({"Giroconto"}),
        legacy_categories=frozenset(),
        legacy_accounts=frozenset(),
    )

    assert classify(tx(outcome=("Giroconto",)), config) == "transfer"
    assert classify(tx(outcome=("Prelievo",)), config) == "expense"
    assert classify(tx(outcome=("Risparmio",)), config) == "expense"


# ---------- mese inventato e riconciliazione ----------


def _month() -> list[StoredTx]:
    d = dt.date(2026, 3, 1)
    return [
        # trasferimento a due righe
        tx("1800", outcome=("Prelievo",), accounts=("Hype",), date=d),
        tx("1800", income=("Prelievo",), accounts=("Contanti",), date=d + dt.timedelta(days=1)),
        # spese effettive: 1650,00 (anche righe con piu categorie)
        tx("300", outcome=("Needs", "Supermarket")),
        tx("1000", outcome=("Needs", "Casa")),
        tx("180", outcome=("Wants", "Eating Out and Takeway")),
        tx("55", outcome=("Wants", "Subscriptions")),
        tx("45", outcome=("Wants", "Vestiario")),
        tx("20", outcome=("Needs", "Barbiere")),
        tx("12", outcome=("Wants", "Subscriptions")),
        tx("38", outcome=("Wants", "Fun")),
        # poker e rettifica
        tx("50", outcome=("Poker",)),
        tx("40", outcome=("Apparamento",)),
        # entrate effettive: 1900,00
        tx("1880", income=("Salary",)),
        tx("20", income=("Other Income",)),
    ]


def test_month_reconciles_with_gross_totals() -> None:
    totals = build_ledger(_month(), CONFIG).totals()

    assert totals.gross_out == Decimal("3540.00")
    assert totals.gross_in == Decimal("3700.00")
    assert totals.out_by_type["transfer"] == Decimal("1800.00")
    assert totals.out_by_type["expense"] == Decimal("1650.00")
    assert totals.out_by_type["poker"] == Decimal("50.00")
    assert totals.out_by_type["adjustment"] == Decimal("40.00")
    assert totals.in_by_type["transfer"] == Decimal("1800.00")
    assert totals.in_by_type["income"] == Decimal("1900.00")


def test_every_row_has_one_type_and_types_partition_the_gross_totals() -> None:
    rows = _month() + [
        tx("25", outcome=("Risparmio",), accounts=()),
        tx("25", income=("Risparmio",), accounts=()),
        tx("7", outcome=("Wants",), income=("Other Income",)),  # XOR violato
        tx(None, outcome=("Needs",)),  # importo mancante
        tx("9"),  # nessuna categoria
    ]
    ledger = build_ledger(rows, CONFIG)
    totals = ledger.totals()

    assert len(ledger.entries) == len(rows)
    assert all(entry.type in TX_TYPES for entry in ledger.entries)
    assert set(totals.out_by_type) == set(TX_TYPES)
    assert set(totals.in_by_type) == set(TX_TYPES)
    assert sum(totals.out_by_type.values()) == totals.gross_out
    assert sum(totals.in_by_type.values()) == totals.gross_in
    # Le righe non classificate non entrano nei totali lordi, ma restano nel ledger.
    assert totals.out_by_type["unclassified"] == Decimal("0")
    assert totals.in_by_type["unclassified"] == Decimal("0")
    assert totals.out_by_type["legacy"] == Decimal("25.00")
    assert totals.in_by_type["legacy"] == Decimal("25.00")


def test_totals_are_decimals_rounded_half_up_to_the_cent() -> None:
    rows = [tx("0.105", outcome=("Wants", "Fun")), tx("0.1", outcome=("Wants", "Fun"))]

    totals = build_ledger(rows, CONFIG).totals()

    assert totals.out_by_type["expense"] == Decimal("0.21")
    assert isinstance(totals.gross_out, Decimal)
    assert totals.gross_out.as_tuple().exponent == -2


def test_same_input_in_any_order_gives_the_same_ledger() -> None:
    rows = _month()
    shuffled = rows[:]
    random.Random(7).shuffle(shuffled)

    assert build_ledger(rows, CONFIG) == build_ledger(shuffled, CONFIG)
    entries = build_ledger(shuffled, CONFIG).entries
    keys = [(e.tx.date or dt.date.max, e.tx.page_id) for e in entries]
    assert keys == sorted(keys)


# ---------- anomalie ----------


def _anomalies(rows: list[StoredTx]) -> dict[str, tuple[str, ...]]:
    return {e.tx.page_id: e.anomalies for e in build_ledger(rows, CONFIG).entries}


def test_invalid_rows_are_flagged_not_dropped() -> None:
    found = _anomalies(
        [
            tx(None, outcome=("Needs",), page_id="no-amount"),
            tx(outcome=("Wants",), income=("Gifts",), page_id="xor"),
            tx(page_id="no-cat"),
            tx(outcome=("Needs",), page_id="unresolved", unresolved_relations={"Outcome": ("x",)}),
            tx(outcome=("Needs", "Supermarket"), page_id="ok"),
        ]
    )

    assert "missing_amount" in found["no-amount"]
    assert "xor_violation" in found["xor"]
    assert "no_category" in found["no-cat"]
    assert "unresolved_relations" in found["unresolved"]
    assert found["ok"] == ()


def test_missing_account_is_an_anomaly_except_for_legacy_rows() -> None:
    found = _anomalies(
        [
            tx(outcome=("Needs",), accounts=(), page_id="expense"),
            tx(income=("Risparmio",), accounts=(), page_id="legacy"),
        ]
    )

    assert "no_account" in found["expense"]
    assert "no_account" not in found["legacy"]


def test_undated_rows_are_flagged_and_kept_out_of_totals() -> None:
    rows = [tx("10", outcome=("Wants", "Fun"), date=None, page_id="undated")]
    ledger = build_ledger(rows, CONFIG)

    assert "missing_date" in ledger.entries[0].anomalies
    assert ledger.entries[0].type == "expense"
    assert ledger.totals().gross_out == Decimal("0")


def test_one_leg_transfers_are_flagged_with_one_to_one_pairing() -> None:
    d = dt.date(2026, 3, 1)
    found = _anomalies(
        [
            # coppia valida (data +1 giorno)
            tx("100", outcome=("Prelievo",), date=d, page_id="a-out"),
            tx(
                "100",
                income=("Prelievo",),
                accounts=("Contanti",),
                date=d + dt.timedelta(1),
                page_id="a-in",
            ),
            # due uscite e una sola entrata: una uscita resta a una gamba
            tx("50", outcome=("Prelievo",), date=d, page_id="b-out1"),
            tx("50", outcome=("Prelievo",), date=d, page_id="b-out2"),
            tx("50", income=("Prelievo",), date=d, page_id="b-in"),
            # importo diverso: entrambe a una gamba
            tx("30", outcome=("Prelievo",), date=d, page_id="c-out"),
            tx("31", income=("Prelievo",), date=d, page_id="c-in"),
            # data troppo lontana
            tx("20", outcome=("Prelievo",), date=d, page_id="d-out"),
            tx("20", income=("Prelievo",), date=d + dt.timedelta(3), page_id="d-in"),
        ]
    )

    assert "one_leg_transfer" not in found["a-out"]
    assert "one_leg_transfer" not in found["a-in"]
    assert "one_leg_transfer" not in found["b-in"]
    assert [found["b-out1"], found["b-out2"]].count(("one_leg_transfer",)) == 1
    for page_id in ("c-out", "c-in", "d-out", "d-in"):
        assert "one_leg_transfer" in found[page_id], page_id


def test_entry_direction_follows_the_filled_side() -> None:
    entries = {
        e.tx.page_id: e
        for e in build_ledger(
            [
                tx(outcome=("Needs",), page_id="out"),
                tx(income=("Salary",), page_id="in"),
                tx(page_id="none"),
                tx(outcome=("Wants",), income=("Gifts",), page_id="both"),
            ],
            CONFIG,
        ).entries
    }

    assert entries["out"].direction == "out"
    assert entries["in"].direction == "in"
    assert entries["none"].direction is None
    assert entries["both"].direction is None


# ---------- correzioni della review (passo 4) ----------


@pytest.mark.parametrize("amount", ["-10", "0", "NaN", "Infinity", "-Infinity"])
def test_invalid_amounts_are_unclassified_and_kept_out_of_totals(amount: str) -> None:
    rows = [
        tx(amount, outcome=("Wants", "Fun"), page_id="bad"),
        tx("10", outcome=("Wants", "Fun"), page_id="ok"),
    ]
    ledger = build_ledger(rows, CONFIG)
    entries = {e.tx.page_id: e for e in ledger.entries}

    assert entries["bad"].type == "unclassified"
    assert "invalid_amount" in entries["bad"].anomalies
    assert ledger.totals().gross_out == Decimal("10.00")


def test_invalid_amount_transfer_does_not_pair() -> None:
    d = dt.date(2026, 3, 1)
    found = _anomalies(
        [
            tx("-50", outcome=("Prelievo",), date=d, page_id="neg-out"),
            tx("-50", income=("Prelievo",), date=d, page_id="neg-in"),
        ]
    )

    assert "invalid_amount" in found["neg-out"]
    assert "one_leg_transfer" not in found["neg-out"]
    assert "one_leg_transfer" not in found["neg-in"]


def test_gross_total_does_not_depend_on_how_rows_are_typed() -> None:
    as_expense = [tx("10.005", outcome=("Wants", "Fun")), tx("10.005", outcome=("Wants", "Fun"))]
    one_poker = [tx("10.005", outcome=("Wants", "Fun")), tx("10.005", outcome=("Poker",))]

    gross_a = build_ledger(as_expense, CONFIG).totals().gross_out
    gross_b = build_ledger(one_poker, CONFIG).totals().gross_out

    # Ogni riga e arrotondata al centesimo (10,01), poi si somma.
    assert gross_a == gross_b == Decimal("20.02")


def test_totals_ignore_the_callers_decimal_context() -> None:
    import decimal

    rows = [
        tx("1.234", outcome=("Wants",)),
        tx("1.001", outcome=("Wants",)),
        tx("1E+20", outcome=("Wants",)),
    ]
    expected = build_ledger(rows, CONFIG).totals()

    with decimal.localcontext() as ctx:
        ctx.prec = 3
        assert build_ledger(rows, CONFIG).totals() == expected

    assert expected.out_by_type["expense"] == Decimal("100000000000000000002.23")


def test_duplicate_page_ids_are_refused() -> None:
    row = tx("10", outcome=("Wants",), page_id="same")

    with pytest.raises(ValueError, match="same"):
        build_ledger([row, row], CONFIG)


def test_absurd_amounts_are_invalid_and_cannot_break_the_totals() -> None:
    rows = [tx("1E+98", outcome=("Wants",), page_id="huge"), tx("0.04", outcome=("Poker",))]
    ledger = build_ledger(rows, CONFIG)

    assert "invalid_amount" in {e.tx.page_id: e for e in ledger.entries}["huge"].anomalies
    assert ledger.totals().gross_out == Decimal("0.04")


def test_totals_ignore_a_global_inexact_trap() -> None:
    import decimal

    rows = [tx("10.005", outcome=("Wants",))]
    with decimal.localcontext() as ctx:
        ctx.traps[decimal.Inexact] = True
        assert build_ledger(rows, CONFIG).totals().gross_out == Decimal("10.01")
