"""Blocco envelope-cycles: cicli delle buste con ``Chiusa il`` (dati inventati)."""

import dataclasses
import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from pytest import MonkeyPatch

from app import notion_gateway
from app.analysis.envelopes import (
    Envelope,
    EnvelopeReport,
    cycles_in_period,
    envelope_reports,
    matching_envelopes,
    quota_in_month,
    quotas_in_months,
    sinking_matcher,
    validate_envelopes,
)
from app.analysis.errors import InvalidDataError
from app.analysis.ledger import LedgerConfig, build_ledger, classify
from app.analysis.records import StoredTx
from app.analysis.report import MonthReport, build_month_report
from app.analysis.rules import Rule
from app.finance_rules import FinanceRules
from app.models import NotionTx
from app.month_report_service import load_month_report
from app.notion_gateway import NotionGateway
from app.report_text import render_month_report
from app.status_line_service import load_status_text

LEDGER = LedgerConfig(
    transfer_categories=frozenset({"Trasferimento"}),
    legacy_categories=frozenset({"Salvadanaio"}),
    legacy_accounts=frozenset({"Salvadanaio"}),
)
ENV_DB = "0123456789abcdef0123456789abcdef"
CFG = FinanceRules(
    ledger=LEDGER,
    ignore_budget_categories=frozenset(),
    tags={},
    poker_hints=(),
    review_exclude=(),
    rules=(
        Rule(
            id="savings:month",
            name="Risparmio minimo mensile",
            type="minimum_savings",
            limit=Decimal("50"),
        ),
        Rule(
            id="savings:year",
            name="Risparmio minimo annuale",
            type="minimum_savings",
            limit=Decimal("100"),
            period="year",
        ),
    ),
    budget_exclusions=(),
    envelopes_database_id=ENV_DB,
)
BUDGETS = {"Casa": Decimal("500")}
TODAY = dt.date(2026, 12, 2)

# Ciclo vecchio chiuso a meta settembre e ciclo nuovo che parte dalla stessa data.
OLD = Envelope(
    page_id="sc-1",
    name="Spese comuni",
    kind="accantonamento",
    initial_balance=Decimal("40"),
    initial_date=dt.date(2026, 5, 31),
    manual_quota=Decimal("10"),
    keywords=("spese comuni",),
    closed_on=dt.date(2026, 9, 15),
)
NEW = Envelope(
    page_id="sc-2",
    name="Spese comuni",
    kind="accantonamento",
    initial_balance=Decimal("15"),
    initial_date=dt.date(2026, 9, 15),
    manual_quota=Decimal("12"),
    keywords=("spese comuni",),
)
OLD_OPEN = dataclasses.replace(OLD, closed_on=None)

# Busta con scadenza a luglio, ribasata (chiusa) a meta settembre.
CALDAIA = Envelope(
    page_id="cal-1",
    name="Revisione caldaia",
    kind="accantonamento",
    initial_balance=Decimal("20"),
    initial_date=dt.date(2026, 1, 31),
    target_amount=Decimal("260"),
    due_date=dt.date(2026, 7, 31),
    keywords=("caldaia",),
    closed_on=dt.date(2026, 9, 15),
)


def tx(
    page_id: str,
    amount: str,
    date: dt.date | None,
    name: str,
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    unresolved: bool = False,
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=Decimal(amount),
        date=date,
        accounts=("Conto Prova",),
        outcome_categories=outcome,
        income_categories=income,
        unresolved_relations={"Outcome": ("id-sconosciuto",)} if unresolved else {},
    )


ROWS = [
    tx("i1", "1000", dt.date(2026, 6, 1), "stipendio giugno", income=("Stipendio",)),
    tx("i2", "1000", dt.date(2026, 8, 1), "stipendio agosto", income=("Stipendio",)),
    tx("i3", "1000", dt.date(2026, 9, 1), "stipendio settembre", income=("Stipendio",)),
    tx("i4", "1000", dt.date(2026, 10, 1), "stipendio ottobre", income=("Stipendio",)),
    tx("x0", "100", dt.date(2026, 8, 10), "spesa supermercato", outcome=("Casa",)),
    tx("x1", "40", dt.date(2026, 9, 12), "cena fuori", outcome=("Casa",)),
    tx("p0", "30", dt.date(2026, 7, 1), "spese comuni luglio", outcome=("Casa",)),
    tx("p1", "15", dt.date(2026, 8, 20), "spese comuni agosto", outcome=("Casa",)),
    tx("p2", "25", dt.date(2026, 9, 10), "spese comuni settembre", outcome=("Casa",)),
    tx("p3", "5", dt.date(2026, 9, 15), "spese comuni rata", outcome=("Casa",)),
    tx("p4", "7", dt.date(2026, 9, 20), "spese comuni conguaglio", outcome=("Casa",)),
    tx("p5", "9", dt.date(2026, 10, 5), "spese comuni ottobre", outcome=("Casa",)),
]


def _month(year: int, month: int) -> tuple[dt.date, dt.date]:
    start = dt.date(year, month, 1)
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    return start, nxt - dt.timedelta(days=1)


def _reports(envelopes: list[Envelope], rows: list[StoredTx], year: int, month: int) -> list[Any]:
    start, end = _month(year, month)
    ledger = build_ledger(rows, LEDGER, sinking_matcher(envelopes))
    return list(envelope_reports(envelopes, ledger, start=start, end=end))


# ---------- validazione del ciclo ----------


def test_closing_date_before_the_rebase_date_is_invalid_naming_the_envelope() -> None:
    with pytest.raises(InvalidDataError, match="Chiusa il") as exc:
        dataclasses.replace(OLD, closed_on=dt.date(2026, 5, 30))
    assert "Spese comuni" in str(exc.value)


def test_closing_date_out_of_range_is_invalid() -> None:
    with pytest.raises(InvalidDataError, match="Chiusa il"):
        dataclasses.replace(OLD, closed_on=dt.date(2101, 1, 1))


def test_a_cycle_closed_on_its_rebase_day_is_allowed_and_empty() -> None:
    empty = dataclasses.replace(OLD, closed_on=OLD.initial_date)

    assert quota_in_month(empty, 2026, 6) == Decimal("0")
    row = tx("r", "5", dt.date(2026, 6, 1), "spese comuni", outcome=("Casa",))
    assert matching_envelopes(row, [empty]) == ()


# ---------- quote ----------


def test_a_closed_cycle_accrues_until_its_closing_month_included() -> None:
    assert [quota_in_month(OLD, 2026, m) for m in (5, 6, 9, 10, 11)] == [
        Decimal("0"),
        Decimal("10.00"),
        Decimal("10.00"),
        Decimal("0"),
        Decimal("0"),
    ]


def test_the_closing_month_quota_is_counted_once_between_old_and_new_cycle() -> None:
    assert quota_in_month(NEW, 2026, 9) == Decimal("0")
    assert quota_in_month(NEW, 2026, 10) == Decimal("12.00")
    assert quotas_in_months([OLD, NEW], 2026, 9, 9) == Decimal("10.00")
    assert quotas_in_months([OLD, NEW], 2026, 10, 10) == Decimal("12.00")
    # giugno-settembre dal ciclo vecchio, ottobre-dicembre dal nuovo
    assert quotas_in_months([OLD, NEW], 2026, 1, 12) == Decimal("76.00")


def test_a_due_date_before_the_closing_still_stops_the_quotas() -> None:
    assert quota_in_month(CALDAIA, 2026, 7) == Decimal("40.00")
    assert quota_in_month(CALDAIA, 2026, 8) == Decimal("0")


# ---------- collegamento delle righe ----------


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (dt.date(2026, 5, 31), ()),
        (dt.date(2026, 9, 10), ("sc-1",)),
        (dt.date(2026, 9, 15), ("sc-1",)),  # giorno di chiusura: ciclo vecchio
        (dt.date(2026, 9, 16), ("sc-2",)),
    ],
)
def test_each_row_links_to_the_cycle_valid_on_its_date(
    day: dt.date, expected: tuple[str, ...]
) -> None:
    row = tx("r", "5", day, "spese comuni", outcome=("Casa",))

    assert tuple(e.page_id for e in matching_envelopes(row, [NEW, OLD])) == expected


def test_after_the_closing_without_a_new_cycle_rows_are_expenses_again() -> None:
    row = tx("r", "5", dt.date(2026, 10, 1), "spese comuni", outcome=("Casa",))

    assert matching_envelopes(row, [OLD]) == ()
    assert classify(row, LEDGER, sinking_matcher([OLD])) == "expense"
    before = tx("r0", "5", dt.date(2026, 9, 15), "spese comuni", outcome=("Casa",))
    assert classify(before, LEDGER, sinking_matcher([OLD])) == "sinking"


def test_a_gap_between_cycles_links_nothing() -> None:
    later = dataclasses.replace(NEW, initial_date=dt.date(2026, 10, 31))
    row = tx("r", "5", dt.date(2026, 10, 5), "spese comuni", outcome=("Casa",))

    validate_envelopes([OLD, later])
    assert matching_envelopes(row, [OLD, later]) == ()


# ---------- insieme dei cicli ----------


def test_cycles_with_the_same_name_that_do_not_overlap_are_valid() -> None:
    validate_envelopes([NEW, OLD])
    validate_envelopes([OLD, dataclasses.replace(NEW, name="SPESE COMUNI")])


def test_two_open_cycles_with_the_same_name_are_invalid() -> None:
    other = dataclasses.replace(NEW, page_id="sc-3", initial_date=dt.date(2026, 10, 31))

    with pytest.raises(InvalidDataError, match="Spese comuni"):
        validate_envelopes([NEW, other])


@pytest.mark.parametrize(
    "second",
    [
        # parte prima della chiusura del ciclo vecchio
        dataclasses.replace(NEW, initial_date=dt.date(2026, 9, 14)),
        # ciclo chiuso dentro il periodo del ciclo vecchio
        dataclasses.replace(NEW, initial_date=dt.date(2026, 7, 31), closed_on=dt.date(2026, 8, 31)),
        # ciclo chiuso che inizia dopo un ciclo aperto piu vecchio
        dataclasses.replace(OLD_OPEN, page_id="sc-0", initial_date=dt.date(2026, 1, 31)),
    ],
)
def test_overlapping_cycles_with_the_same_name_are_invalid(second: Envelope) -> None:
    with pytest.raises(InvalidDataError, match="Spese comuni"):
        validate_envelopes([OLD, second])


def test_the_same_name_with_two_kinds_is_invalid() -> None:
    bankroll = Envelope(
        page_id="sc-9",
        name="Spese comuni",
        kind="bankroll",
        initial_balance=Decimal("10"),
        initial_date=dt.date(2026, 9, 15),
    )

    with pytest.raises(InvalidDataError, match="Spese comuni"):
        validate_envelopes([OLD, bankroll])


def _bankroll(name: str, page_id: str, start: dt.date, closed: dt.date | None) -> Envelope:
    return Envelope(
        page_id=page_id,
        name=name,
        kind="bankroll",
        initial_balance=Decimal("100"),
        initial_date=start,
        closed_on=closed,
    )


def test_bankroll_cycles_must_not_overlap_even_with_different_names() -> None:
    first = _bankroll("Gioco Online", "b1", dt.date(2026, 1, 31), dt.date(2026, 6, 30))
    validate_envelopes([first, _bankroll("Gioco Web", "b2", dt.date(2026, 6, 30), None)])

    with pytest.raises(InvalidDataError, match="bankroll"):
        validate_envelopes([first, _bankroll("Gioco Web", "b2", dt.date(2026, 6, 29), None)])
    with pytest.raises(InvalidDataError, match="bankroll"):
        validate_envelopes(
            [
                _bankroll("Gioco Online", "b1", dt.date(2026, 1, 31), None),
                _bankroll("Gioco Web", "b2", dt.date(2026, 6, 30), None),
            ]
        )


def test_bankroll_rows_move_only_the_cycle_valid_on_their_date() -> None:
    first = _bankroll("Gioco Online", "b1", dt.date(2026, 1, 31), dt.date(2026, 6, 30))
    second = _bankroll("Gioco Online", "b2", dt.date(2026, 6, 30), None)
    rows = [
        tx("k1", "20", dt.date(2026, 6, 30), "deposito sito", outcome=("Poker",)),
        tx("k2", "50", dt.date(2026, 7, 2), "prelievo sito", income=("Poker",)),
    ]
    ledger = build_ledger(rows, LEDGER, sinking_matcher([first, second]))

    june_start, june_end = _month(2026, 6)
    july_start, july_end = _month(2026, 7)
    june = envelope_reports([first, second], ledger, start=june_start, end=june_end)
    july = envelope_reports([first, second], ledger, start=july_start, end=july_end)

    assert [(r.page_id, r.balance) for r in june] == [
        ("b1", Decimal("80.00")),
        ("b2", Decimal("100.00")),
    ]
    assert [(r.page_id, r.balance) for r in july] == [("b2", Decimal("150.00"))]


# ---------- cicli mostrati nel mese ----------


@pytest.mark.parametrize(
    ("month", "expected"),
    [(5, ("sc-1",)), (8, ("sc-1",)), (9, ("sc-1", "sc-2")), (10, ("sc-2",))],
)
def test_cycles_in_period_are_those_valid_during_the_month(
    month: int, expected: tuple[str, ...]
) -> None:
    start, end = _month(2026, month)

    assert tuple(e.page_id for e in cycles_in_period([NEW, OLD], start, end)) == expected


def test_the_closing_month_shows_both_cycles_old_first_and_closed() -> None:
    old, new = _reports([NEW, OLD], ROWS, 2026, 9)

    assert (old.page_id, new.page_id) == ("sc-1", "sc-2")
    assert old.closed_on == dt.date(2026, 9, 15)
    assert old.flags == ("closed",)
    assert old.month_quota == Decimal("10.00")
    assert old.accrued == Decimal("40.00")  # giugno-settembre
    assert old.paid_out == Decimal("75.00")  # 30 + 15 + 25 + 5
    assert old.month_out == Decimal("30.00")
    assert old.balance == Decimal("5.00")  # 40 + 40 - 75
    assert sorted(old.page_ids) == ["p0", "p1", "p2", "p3"]
    assert new.closed_on is None
    assert new.flags == ()
    assert (new.month_quota, new.accrued) == (Decimal("0"), Decimal("0"))
    assert new.month_out == Decimal("7.00")
    assert new.balance == Decimal("8.00")  # 15 - 7
    assert new.page_ids == ("p4",)


def test_after_the_closing_month_only_the_new_cycle_is_shown() -> None:
    (new,) = _reports([NEW, OLD], ROWS, 2026, 10)

    assert new.page_id == "sc-2"
    assert new.accrued == Decimal("12.00")
    assert new.paid_out == Decimal("16.00")
    assert new.balance == Decimal("11.00")


def test_before_the_closing_a_cycle_is_shown_as_it_was_then() -> None:
    (august,) = _reports([NEW, OLD], ROWS, 2026, 8)
    (open_august,) = _reports([OLD_OPEN], ROWS, 2026, 8)

    assert august.closed_on is None
    assert august.flags == ()
    assert august == open_august


def test_a_past_due_cycle_needs_a_rebase_until_it_is_closed() -> None:
    (august,) = _reports([CALDAIA], [], 2026, 8)
    (september,) = _reports([CALDAIA], [], 2026, 9)

    assert august.flags == ("to_rebase",)
    assert september.flags == ("closed",)
    assert _reports([CALDAIA], [], 2026, 10) == []


def test_a_closed_cycle_keeps_the_json_keys_of_an_open_one() -> None:
    old, new = _reports([NEW, OLD], ROWS, 2026, 9)

    assert set(old.to_dict()) == set(new.to_dict())
    assert old.to_dict()["flags"] == ["closed"]


# ---------- report del mese: la storia resta ferma ----------


class FakeGateway:
    def __init__(self, rows: list[StoredTx], envelopes: list[Envelope]) -> None:
        self.rows = rows
        self.envelopes = envelopes
        self.calls: list[tuple[Any, ...]] = []

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        self.calls.append(("envelopes", database_id))
        return list(self.envelopes)

    def read_category_budgets(self) -> dict[str, Decimal]:
        self.calls.append(("budgets",))
        return dict(BUDGETS)

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        self.calls.append(("query", start, end, include_undated))
        if include_undated:
            return []
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]


def _load(
    envelopes: list[Envelope], year: int, month: int, rows: list[StoredTx] | None = None
) -> tuple[MonthReport, FakeGateway]:
    gateway = FakeGateway(ROWS if rows is None else rows, envelopes)
    report = load_month_report(lambda: gateway, CFG, year=year, month=month, today=TODAY)
    return report, gateway


@pytest.mark.parametrize("month", [6, 7, 8])
def test_closing_a_cycle_and_opening_a_new_one_does_not_change_past_months(month: int) -> None:
    before, _ = _load([OLD_OPEN], 2026, month)
    after, _ = _load([OLD, NEW], 2026, month)

    assert before.status == "OK"
    assert after == before


@pytest.mark.parametrize("month", [6, 7, 8])
def test_closing_a_cycle_without_a_new_one_does_not_change_past_months(month: int) -> None:
    before, _ = _load([OLD_OPEN], 2026, month)
    after, _ = _load([OLD], 2026, month)

    assert [r.page_id for r in after.envelopes] == ["sc-1"]
    assert after == before


def test_in_the_closing_month_only_rows_after_the_closing_become_expenses() -> None:
    before, _ = _load([OLD_OPEN], 2026, 9)
    after, _ = _load([OLD], 2026, 9)

    # p4 (20/09) dopo la chiusura torna una spesa; p2 e p3 restano pagamenti della busta
    assert before.effective_expense is not None
    assert after.effective_expense == before.effective_expense + Decimal("7")
    assert after.envelope_quotas == before.envelope_quotas == Decimal("10.00")


def test_the_closing_month_counts_quota_and_payments_once() -> None:
    report, _ = _load([OLD, NEW], 2026, 9)

    assert report.status == "OK"
    assert report.envelope_quotas == Decimal("10.00")
    # p2, p3 (ciclo vecchio) e p4 (ciclo nuovo) non sono spese
    assert report.effective_expense == Decimal("40.00")
    assert report.free_savings == Decimal("950.00")  # 1000 - 40 - 10
    assert [(e.page_id, e.flags) for e in report.envelopes] == [
        ("sc-1", ("closed",)),
        ("sc-2", ()),
    ]


def test_the_year_rule_sums_the_quotas_of_every_cycle_of_the_year() -> None:
    report, _ = _load([OLD, NEW], 2026, 12)

    year = {r.rule_id: r for r in report.rules}["savings:year"]
    # entrate 4000, spese 100 + 40, quote 40 (vecchio) + 36 (nuovo, ottobre-dicembre)
    assert year.value == Decimal("3784.00")
    assert [e.page_id for e in report.envelopes] == ["sc-2"]


def test_a_row_after_a_closing_without_new_cycle_is_an_expense_of_its_month() -> None:
    report, _ = _load([OLD], 2026, 10)

    assert report.envelopes == ()
    assert report.envelope_quotas == Decimal("0")
    assert report.effective_expense == Decimal("9.00")  # p5 torna una spesa


# ---------- letture: niente anni inutili ----------

OLD_2024 = Envelope(
    page_id="tv-1",
    name="Bollo auto",
    kind="accantonamento",
    initial_balance=Decimal("10"),
    initial_date=dt.date(2024, 1, 31),
    manual_quota=Decimal("5"),
    keywords=("bollo",),
    closed_on=dt.date(2025, 3, 31),
)
NEW_2025 = Envelope(
    page_id="tv-2",
    name="Bollo auto",
    kind="accantonamento",
    initial_balance=Decimal("10"),
    initial_date=dt.date(2025, 3, 31),
    manual_quota=Decimal("6"),
    keywords=("bollo",),
)


@pytest.mark.parametrize(
    ("year", "month", "first"),
    [
        (2026, 12, dt.date(2025, 3, 31)),
        (2025, 2, dt.date(2024, 1, 31)),
        (2025, 3, dt.date(2024, 1, 31)),
        (2025, 4, dt.date(2025, 1, 1)),
    ],
)
def test_the_query_starts_from_the_oldest_cycle_shown_in_the_month(
    year: int, month: int, first: dt.date
) -> None:
    _, gateway = _load([OLD_2024, NEW_2025], year, month, rows=[])
    _, end = _month(year, month)

    assert gateway.calls[2] == ("query", first, end + dt.timedelta(days=1), False)
    assert [call[0] for call in gateway.calls].count("envelopes") == 1


def test_incomplete_rows_of_a_cycle_not_shown_do_not_block_the_month() -> None:
    old_row = tx("o1", "5", dt.date(2024, 6, 1), "bollo", outcome=("Casa",), unresolved=True)

    report = build_month_report(
        year=2026,
        month=12,
        rows=[],
        ytd_rows=[],
        undated_count=0,
        ledger_config=LEDGER,
        rules=(),
        tags={},
        exclusions=(),
        poker_hints=(),
        review_exclude=(),
        ignore_categories=frozenset(),
        today=TODAY,
        envelopes=[OLD_2024, NEW_2025],
        envelope_rows=[old_row],
    )

    assert report.status == "OK"
    assert [e.page_id for e in report.envelopes] == ["tv-2"]


# ---------- gateway: property opzionale "Chiusa il" ----------

ENV_SCHEMA = {
    "Name": "title",
    "Tipo": "select",
    "Saldo iniziale": "number",
    "Data saldo iniziale": "date",
    "Importo previsto": "number",
    "Scadenza": "date",
    "Periodicita (mesi)": "number",
    "Quota manuale": "number",
    "Quota mensile": "formula",
    "Parole chiave": "rich_text",
    "Attivo": "checkbox",
}
TX_SCHEMA: dict[str, Any] = {
    "Name": {"type": "title"},
    "Amount": {"type": "number"},
    "Date": {"type": "date"},
    "Account": {"type": "relation", "relation": {"database_id": "db-acc"}},
    "Outcome": {"type": "relation", "relation": {"database_id": "db-out"}},
    "Income": {"type": "relation", "relation": {"database_id": "db-inc"}},
}


class FakeDatabases:
    def __init__(self, env_schema: dict[str, Any], pages: list[dict[str, Any]]) -> None:
        self.env_schema = env_schema
        self.pages = pages

    def retrieve(self, db_id: str) -> dict[str, Any]:
        return {"properties": self.env_schema if db_id == ENV_DB else TX_SCHEMA}

    def query(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["database_id"] == ENV_DB
        return {"results": self.pages, "has_more": False, "next_cursor": None}


class FakeClient:
    def __init__(self, env_schema: dict[str, Any], pages: list[dict[str, Any]]) -> None:
        self.databases = FakeDatabases(env_schema, pages)

    def close(self) -> None:
        pass


def _env_page(
    page_id: str,
    title: str,
    *,
    data_saldo: str = "2026-05-31",
    chiusa: Any = "absent",
    attivo: bool = True,
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "Name": {"type": "title", "title": [{"plain_text": title}]},
        "Tipo": {"type": "select", "select": {"name": "accantonamento"}},
        "Saldo iniziale": {"type": "number", "number": 40},
        "Data saldo iniziale": {"type": "date", "date": {"start": data_saldo}},
        "Importo previsto": {"type": "number", "number": None},
        "Scadenza": {"type": "date", "date": None},
        "Periodicita (mesi)": {"type": "number", "number": None},
        "Quota manuale": {"type": "number", "number": 10},
        "Quota mensile": {"type": "formula", "formula": {"type": "number", "number": 999}},
        "Parole chiave": {"type": "rich_text", "rich_text": [{"plain_text": "spese comuni"}]},
        "Attivo": {"type": "checkbox", "checkbox": attivo},
    }
    if chiusa != "absent":
        props["Chiusa il"] = {"type": "date", "date": chiusa}
    return {"id": page_id, "properties": props}


def _read(
    monkeypatch: MonkeyPatch, pages: list[dict[str, Any]], closed_type: str | None
) -> list[Envelope]:
    schema = {name: {"type": kind} for name, kind in ENV_SCHEMA.items()}
    if closed_type is not None:
        schema["Chiusa il"] = {"type": closed_type}
    client = FakeClient(schema, pages)
    monkeypatch.setattr(notion_gateway, "Client", lambda auth: client)
    return NotionGateway().read_envelopes(ENV_DB)


def test_without_the_closing_property_every_row_is_an_open_cycle(
    monkeypatch: MonkeyPatch,
) -> None:
    (envelope,) = _read(monkeypatch, [_env_page("e1", "Spese comuni")], None)

    assert envelope.closed_on is None


def test_the_closing_date_is_read_when_the_property_exists(monkeypatch: MonkeyPatch) -> None:
    pages = [
        _env_page("e1", "Spese comuni", chiusa={"start": "2026-09-15"}),
        _env_page("e2", "Spese comuni", data_saldo="2026-09-15", chiusa=None),
        # riga disattivata (creata per errore): ignorata anche se si sovrappone
        _env_page("e3", "Spese comuni", data_saldo="2026-07-31", chiusa=None, attivo=False),
    ]

    envelopes = {e.page_id: e for e in _read(monkeypatch, pages, "date")}

    assert set(envelopes) == {"e1", "e2"}
    assert envelopes["e1"].closed_on == dt.date(2026, 9, 15)
    assert envelopes["e2"].closed_on is None


def test_the_closing_date_with_a_time_is_converted_to_the_local_day(
    monkeypatch: MonkeyPatch,
) -> None:
    page = _env_page("e1", "Spese comuni", chiusa={"start": "2026-09-15T23:30:00.000+00:00"})

    (envelope,) = _read(monkeypatch, [page], "date")

    assert envelope.closed_on == dt.date(2026, 9, 16)


@pytest.mark.parametrize("closed_type", ["rich_text", "checkbox", "formula"])
def test_a_closing_property_of_another_type_is_invalid_even_when_empty(
    monkeypatch: MonkeyPatch, closed_type: str
) -> None:
    with pytest.raises(InvalidDataError, match="Chiusa il"):
        _read(monkeypatch, [], closed_type)


@pytest.mark.parametrize("chiusa", [{"start": ""}, {"start": "15/09/2026"}, {}, "absent"])
def test_a_malformed_closing_date_names_the_envelope(monkeypatch: MonkeyPatch, chiusa: Any) -> None:
    with pytest.raises(InvalidDataError, match="Chiusa il") as exc:
        _read(monkeypatch, [_env_page("e1", "Spese comuni", chiusa=chiusa)], "date")
    assert "Spese comuni" in str(exc.value)


def test_two_open_rows_with_the_same_name_are_still_invalid(monkeypatch: MonkeyPatch) -> None:
    pages = [
        _env_page("e1", "Spese comuni", chiusa=None),
        _env_page("e2", "Spese comuni", data_saldo="2026-09-15", chiusa=None),
    ]

    with pytest.raises(InvalidDataError, match="Spese comuni"):
        _read(monkeypatch, pages, "date")


# ---------- testo del report ----------


def _envelope_report(**kw: Any) -> EnvelopeReport:
    params: dict[str, Any] = dict(
        page_id="env-1",
        name="Revisione caldaia",
        kind="accantonamento",
        initial_balance=Decimal("50.00"),
        initial_date=dt.date(2026, 1, 31),
        due_date=dt.date(2026, 5, 31),
        quota=Decimal("50.00"),
        month_quota=Decimal("0.00"),
        accrued=Decimal("200.00"),
        paid_out=Decimal("240.00"),
        paid_in=Decimal("0.00"),
        month_out=Decimal("0.00"),
        month_in=Decimal("0.00"),
        balance=Decimal("10.00"),
        flags=(),
        page_ids=(),
    )
    params.update(kw)
    return EnvelopeReport(**params)


def _text(*envelopes: EnvelopeReport) -> list[str]:
    report, _ = _load([], 2026, 6)
    report = dataclasses.replace(report, envelopes=envelopes, envelope_quotas=Decimal("0.00"))
    return render_month_report(report).splitlines()


def test_a_closed_cycle_is_shown_with_its_closing_date() -> None:
    lines = _text(_envelope_report(flags=("closed",), closed_on=dt.date(2026, 6, 15)))
    line = next(line for line in lines if "Revisione caldaia" in line)

    assert line.startswith("🔒 Revisione caldaia (chiusa il 15/06/2026): saldo 10,00€")
    assert line.endswith(" — ciclo chiuso")


def test_a_closed_uncovered_cycle_keeps_the_warning_icon() -> None:
    lines = _text(
        _envelope_report(
            flags=("uncovered", "closed"), closed_on=dt.date(2026, 6, 15), balance=Decimal("-1")
        )
    )
    line = next(line for line in lines if "Revisione caldaia" in line)

    assert line.startswith("❌ Revisione caldaia (chiusa il 15/06/2026)")
    assert line.endswith(" — scoperta, ciclo chiuso")


def test_the_rebase_procedure_is_explained_only_when_a_rebase_is_due() -> None:
    hint = [line for line in _text(_envelope_report(flags=("to_rebase",))) if "Chiusa il" in line]
    assert len(hint) == 1
    assert "Data saldo iniziale" in hint[0]
    assert "Saldo iniziale" in hint[0]
    assert "nuova riga" in hint[0]

    assert not [line for line in _text(_envelope_report()) if "Chiusa il" in line]


# ---------- review Codex ----------


def test_a_cycle_closed_on_the_day_its_successor_starts_is_listed_first() -> None:
    empty = dataclasses.replace(
        OLD, page_id="sc-9", initial_date=dt.date(2026, 9, 15), closed_on=dt.date(2026, 9, 15)
    )
    start, end = _month(2026, 9)

    validate_envelopes([NEW, empty])
    assert [e.page_id for e in cycles_in_period([NEW, empty], start, end)] == ["sc-9", "sc-2"]


@pytest.mark.parametrize("prop", ["Chiusa il", "Scadenza"])
@pytest.mark.parametrize("raw", ["2026-09-15", ["2026-09-15"]])
def test_a_date_property_that_is_not_an_object_names_the_envelope(
    monkeypatch: MonkeyPatch, prop: str, raw: Any
) -> None:
    page = _env_page("e1", "Spese comuni", chiusa=None)
    page["properties"][prop] = raw

    with pytest.raises(InvalidDataError, match=prop) as exc:
        _read(monkeypatch, [page], "date")
    assert "Spese comuni" in str(exc.value)
    assert "2026-09-15" not in str(exc.value)


SCALE = Envelope(
    page_id="ps-1",
    name="Pulizie scale",
    kind="accantonamento",
    initial_balance=Decimal("0"),
    initial_date=dt.date(2026, 5, 31),
    manual_quota=Decimal("3"),
    keywords=("spese comuni",),
    closed_on=dt.date(2026, 8, 31),
)


def test_past_ambiguous_rows_keep_their_attribution_and_anomaly_after_a_closing() -> None:
    before, _ = _load([OLD_OPEN, dataclasses.replace(SCALE, closed_on=None)], 2026, 7)
    after, _ = _load([OLD, NEW, SCALE], 2026, 7)

    assert after == before
    (p0,) = [a for a in after.anomalies if a.page_id == "p0"]
    assert "ambiguous_envelope" in p0.codes
    scale = next(e for e in after.envelopes if e.page_id == "ps-1")
    assert scale.page_ids == ("p0",)  # prima busta per nome
    september, _ = _load([OLD, NEW, SCALE], 2026, 9)
    assert not [a for a in september.anomalies if "ambiguous_envelope" in a.codes]


STATUS_URL = "https://www.notion.so/Spese-0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    ("day", "has_status"), [(dt.date(2026, 9, 15), False), (dt.date(2026, 9, 16), True)]
)
def test_status_line_after_a_closing_without_a_new_cycle(day: dt.date, has_status: bool) -> None:
    saved = NotionTx(
        description="spese comuni",
        amount=Decimal("5"),
        date=day,
        account="Conto Prova",
        outcome_categories=["Casa"],
    )
    gateway = FakeGateway(ROWS, [OLD])

    text = load_status_text(lambda: gateway, lambda: CFG, saved, STATUS_URL)

    if has_status:
        assert text is not None and "Casa" in text
    else:
        assert text is None
