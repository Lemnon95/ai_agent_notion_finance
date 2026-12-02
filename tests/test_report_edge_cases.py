"""Blocco report-edge-cases: casi rari del report (punto aperto 6). Dati inventati."""

import dataclasses
import datetime as dt
import itertools
from decimal import Decimal

import pytest

from app.analysis.envelopes import Envelope
from app.analysis.errors import InvalidDataError
from app.analysis.ledger import LedgerConfig, build_ledger
from app.analysis.records import StoredTx
from app.analysis.report import (
    AnomalyRow,
    MonthReport,
    ReportProblem,
    build_month_report,
    unknown_month_report,
)
from app.analysis.rules import BudgetExclusion, Rule, RuleFilter
from app.budget_text import render_budget_status
from app.envelope_service import load_envelope_overview
from app.envelope_text import render_envelope_overview
from app.finance_rules import FinanceRules
from app.models import NotionTx
from app.report_text import render_month_report
from app.status_line_service import load_status_text

LEDGER = LedgerConfig(
    transfer_categories=frozenset({"Prelievo", "Giroconto"}),
    legacy_categories=frozenset({"Salvadanaio"}),
    legacy_accounts=frozenset({"Salvadanaio"}),
)
TAGS = {"caffe": ("caffetteria",), "rimborsabile": ("rimborsabile",)}
TAG_RULE = Rule(
    id="caffe",
    name="Caffè al bar",
    type="count_limit",
    limit=Decimal("3"),
    filter=RuleFilter(tags_any=frozenset({"caffe"})),
)
YEAR_TAG_RULE = dataclasses.replace(TAG_RULE, id="caffe:year", period="year")
YEAR_RULE = Rule(
    id="savings:year",
    name="Risparmio minimo annuale",
    type="minimum_savings",
    limit=Decimal("900"),
    period="year",
)
MONTH_SAVINGS = Rule(
    id="savings:month",
    name="Risparmio minimo mensile",
    type="minimum_savings",
    limit=Decimal("100"),
)
CASA_BUDGET = Rule(
    id="budget:Casa",
    name="Casa",
    type="spending_limit",
    limit=Decimal("400"),
    filter=RuleFilter(categories_any=frozenset({"Casa"})),
    source="notion",
)
CASA_EXCLUSION = BudgetExclusion(category="Casa", tags_any=frozenset({"rimborsabile"}))
TODAY = dt.date(2026, 12, 2)
UNRESOLVED_IN: dict[str, tuple[str, ...]] = {"Income": ("id-sparito",)}


def tx(
    page_id: str,
    amount: str | None,
    date: dt.date | None,
    name: str = "spesa",
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    accounts: tuple[str, ...] = ("Conto Prova",),
    unresolved: dict[str, tuple[str, ...]] | None = None,
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=None if amount is None else Decimal(amount),
        date=date,
        accounts=accounts,
        outcome_categories=outcome,
        income_categories=income,
        unresolved_relations={} if unresolved is None else unresolved,
    )


def out_leg(page_id: str, date: dt.date, *categories: str, amount: str = "50") -> StoredTx:
    return tx(page_id, amount, date, "prelievo", outcome=categories or ("Prelievo",))


def in_leg(page_id: str, date: dt.date, *categories: str, amount: str = "50") -> StoredTx:
    return tx(
        page_id,
        amount,
        date,
        "prelievo",
        income=categories or ("Prelievo",),
        accounts=("Contanti",),
    )


def one_leg_ids(rows: list[StoredTx]) -> set[str]:
    return {
        entry.tx.page_id
        for entry in build_ledger(rows, LEDGER).entries
        if "one_leg_transfer" in entry.anomalies
    }


def month_report(
    rows: list[StoredTx],
    *,
    year: int = 2026,
    month: int = 11,
    rules: tuple[Rule, ...] = (),
    exclusions: tuple[BudgetExclusion, ...] = (),
    envelopes: tuple[Envelope, ...] = (),
    undated_count: int = 0,
) -> MonthReport:
    """Report del mese con le righe tagliate come fa il servizio (un giorno di margine)."""
    start = dt.date(year, month, 1)
    end = (dt.date(year + month // 12, month % 12 + 1, 1)) - dt.timedelta(days=1)
    day = dt.timedelta(days=1)
    return build_month_report(
        year=year,
        month=month,
        rows=[r for r in rows if r.date is not None and start - day <= r.date <= end + day],
        ytd_rows=[r for r in rows if r.date is not None and r.date.year == year],
        undated_count=undated_count,
        ledger_config=LEDGER,
        rules=rules,
        tags=TAGS,
        exclusions=exclusions,
        poker_hints=(),
        review_exclude=(),
        ignore_categories=frozenset(),
        today=TODAY,
        envelopes=envelopes,
        envelope_rows=[r for r in rows if r.date is not None and r.date <= end],
    )


def anomaly_codes(report: MonthReport) -> dict[str, tuple[str, ...]]:
    return {row.page_id: row.codes for row in report.anomalies}


# ---------- 1. abbinamento dei trasferimenti ----------


def test_rows_with_two_transfer_categories_pair_with_both_kinds_of_leg() -> None:
    day = dt.date(2026, 3, 10)
    rows = [
        out_leg("a-out", day, "Prelievo", "Giroconto"),
        out_leg("b-out", day, "Giroconto"),
        in_leg("x-in", day, "Giroconto"),
        in_leg("y-in", day, "Prelievo"),
    ]

    assert one_leg_ids(rows) == set()


def test_pairing_prefers_the_closest_date() -> None:
    rows = [
        out_leg("a-out", dt.date(2026, 3, 10)),
        in_leg("x-in", dt.date(2026, 3, 9)),
        in_leg("y-in", dt.date(2026, 3, 10)),
    ]

    assert one_leg_ids(rows) == {"x-in"}


def test_tie_on_the_distance_prefers_the_earlier_leg() -> None:
    rows = [
        out_leg("a-out", dt.date(2026, 3, 10)),
        in_leg("y-in", dt.date(2026, 3, 11)),
        in_leg("x-in", dt.date(2026, 3, 9)),
    ]

    assert one_leg_ids(rows) == {"y-in"}


def test_pairing_does_not_depend_on_the_reading_order() -> None:
    rows = [
        out_leg("a-out", dt.date(2026, 3, 10), "Prelievo", "Giroconto"),
        out_leg("b-out", dt.date(2026, 3, 10), "Giroconto"),
        out_leg("c-out", dt.date(2026, 3, 11)),
        in_leg("x-in", dt.date(2026, 3, 10), "Giroconto"),
        in_leg("y-in", dt.date(2026, 3, 11), "Prelievo"),
        in_leg("z-in", dt.date(2026, 3, 9)),
        in_leg("w-in", dt.date(2026, 3, 12)),
    ]
    expected = one_leg_ids(rows)

    for permutation in itertools.islice(itertools.permutations(rows), 0, 5040, 97):
        assert one_leg_ids(list(permutation)) == expected


def test_unambiguous_pairs_keep_the_previous_result() -> None:
    day = dt.date(2026, 3, 10)
    rows = [
        out_leg("a-out", day, amount="100"),
        in_leg("a-in", day + dt.timedelta(days=1), amount="100"),
        out_leg("b-out", day, amount="30"),
        in_leg("b-in", day, amount="31"),
    ]

    assert one_leg_ids(rows) == {"b-out", "b-in"}


def test_margin_row_does_not_steal_the_partner_of_a_month_row() -> None:
    rows = [
        # La vera contropartita della riga del 31/10 e del 30/10, fuori dal margine di novembre.
        in_leg("w-in", dt.date(2026, 10, 30)),
        out_leg("a-out", dt.date(2026, 10, 31)),
        in_leg("y-in", dt.date(2026, 11, 1)),
        out_leg("b-out", dt.date(2026, 11, 2)),
    ]

    november = month_report(rows, month=11)
    october = month_report(rows, month=10)

    assert november.status == "OK"
    assert anomaly_codes(november) == {}
    assert october.status == "OK"
    assert anomaly_codes(october) == {}


def test_equal_pairs_on_both_sides_of_the_month_boundary() -> None:
    rows = [
        out_leg("a-out", dt.date(2026, 10, 31)),
        in_leg("a-in", dt.date(2026, 10, 31)),
        out_leg("b-out", dt.date(2026, 11, 1)),
        in_leg("b-in", dt.date(2026, 11, 1)),
    ]

    assert anomaly_codes(month_report(rows, month=10)) == {}
    assert anomaly_codes(month_report(rows, month=11)) == {}


def test_real_one_leg_transfer_in_the_month_is_still_flagged() -> None:
    rows = [
        out_leg("a-out", dt.date(2026, 10, 31)),
        in_leg("a-in", dt.date(2026, 10, 31)),
        out_leg("b-out", dt.date(2026, 11, 2)),
    ]

    assert anomaly_codes(month_report(rows, month=11)) == {"b-out": ("one_leg_transfer",)}


# ---------- 2. relation non risolta nel giorno di margine ----------


def test_unresolved_margin_row_is_not_a_missing_partner() -> None:
    rows = [
        tx(
            "m-in",
            "50",
            dt.date(2026, 10, 31),
            "prelievo",
            accounts=("Contanti",),
            unresolved=UNRESOLVED_IN,
        ),
        out_leg("a-out", dt.date(2026, 11, 1)),
    ]

    report = month_report(rows, month=11)

    assert report.status == "OK"
    assert anomaly_codes(report) == {}


def test_jolly_on_the_same_side_does_not_hide_the_anomaly() -> None:
    # Review report-edge-cases: una riga con solo Outcome non risolto puo essere solo un'uscita.
    rows = [
        tx(
            "m-out",
            "50",
            dt.date(2026, 10, 31),
            "prelievo",
            unresolved={"Outcome": ("id-sparito",)},
        ),
        out_leg("a-out", dt.date(2026, 11, 1)),
    ]

    report = month_report(rows, month=11)

    assert anomaly_codes(report) == {"a-out": ("one_leg_transfer",)}


def test_jolly_covers_the_month_leg_before_a_margin_leg() -> None:
    rows = [
        out_leg("a-out", dt.date(2026, 10, 31)),
        tx(
            "j-in",
            "50",
            dt.date(2026, 11, 1),
            "prelievo",
            accounts=("Contanti",),
            unresolved=UNRESOLVED_IN,
        ),
        out_leg("b-out", dt.date(2026, 11, 1)),
    ]

    report = month_report(rows, month=11)

    assert report.status == "UNKNOWN"  # la riga non risolta e del mese
    october = month_report(rows, month=10)
    november_ledger = {
        entry.tx.page_id: entry.anomalies
        for entry in build_ledger(
            [r for r in rows if r.date is not None and r.date >= dt.date(2026, 10, 31)],
            LEDGER,
            period=(dt.date(2026, 11, 1), dt.date(2026, 11, 30)),
        ).entries
    }
    assert "one_leg_transfer" not in november_ledger["b-out"]
    assert "one_leg_transfer" in november_ledger["a-out"]
    assert october.status == "OK"


@pytest.mark.parametrize(
    ("income", "accounts"),
    [
        (("Poker",), ("Contanti",)),
        (("Apparamento",), ("Contanti",)),
        (("Salvadanaio",), ("Contanti",)),
        ((), ("Salvadanaio",)),
    ],
    ids=["poker", "adjustment", "legacy-category", "legacy-account"],
)
def test_row_of_a_type_above_transfer_is_never_a_jolly(
    income: tuple[str, ...], accounts: tuple[str, ...]
) -> None:
    # Ricontrollo Codex: la categoria mancante non puo cambiare un tipo che precede il
    # trasferimento (poker, rettifica, legacy), quindi la riga non e una contropartita possibile.
    rows = [
        tx(
            "m-in",
            "50",
            dt.date(2026, 10, 31),
            "riga",
            income=income,
            accounts=accounts,
            unresolved=UNRESOLVED_IN,
        ),
        out_leg("a-out", dt.date(2026, 11, 1)),
    ]

    report = month_report(rows, month=11)

    assert anomaly_codes(report) == {"a-out": ("one_leg_transfer",)}


def test_a_transfer_leg_is_never_a_jolly_for_another_leg() -> None:
    day = dt.date(2026, 3, 10)
    half_resolved = tx(
        "j-out",
        "50",
        day,
        "prelievo",
        outcome=("Prelievo",),
        unresolved={"Income": ("id-sparito",)},
    )

    assert one_leg_ids([half_resolved, out_leg("a-out", day)]) == {"j-out", "a-out"}


def test_large_component_is_never_worse_than_the_previous_pairing() -> None:
    # Review report-edge-cases (P2): oltre il limite della ricerca esatta.
    rows = [in_leg(f"i{n:02d}", dt.date(2026, 10, 31)) for n in range(12)]
    rows += [out_leg(f"o{n:02d}", dt.date(2026, 11, 1)) for n in range(12)]
    rows += [in_leg("i-nov", dt.date(2026, 11, 1)), out_leg("o-nov", dt.date(2026, 11, 2))]

    assert anomaly_codes(month_report(rows, month=11)) == {}


def test_unresolved_margin_row_with_another_amount_does_not_hide_the_anomaly() -> None:
    rows = [
        tx(
            "m-in",
            "70",
            dt.date(2026, 10, 31),
            "prelievo",
            accounts=("Contanti",),
            unresolved=UNRESOLVED_IN,
        ),
        out_leg("a-out", dt.date(2026, 11, 1)),
    ]

    report = month_report(rows, month=11)

    assert report.status == "OK"
    assert anomaly_codes(report) == {"a-out": ("one_leg_transfer",)}


# ---------- 3. righe non valide fuori dal mese usate dal calcolo ----------

MARCH_ROWS = [
    tx("y1", "1000", dt.date(2026, 1, 5), "stipendio gennaio", income=("Stipendio",)),
    tx("m1", "1200", dt.date(2026, 3, 1), "stipendio marzo", income=("Stipendio",)),
    tx("m2", "350", dt.date(2026, 3, 2), "affitto marzo", outcome=("Casa",)),
]
BROKEN = [
    pytest.param(
        tx("bad", None, dt.date(2026, 2, 10), "importo dimenticato", outcome=("Casa",)),
        "missing_amount",
        "importo mancante",
        id="missing-amount",
    ),
    pytest.param(
        tx(
            "bad",
            "15",
            dt.date(2026, 2, 10),
            "uscita ed entrata",
            outcome=("Casa",),
            income=("Stipendio",),
        ),
        "xor_violation",
        "entrata e uscita insieme",
        id="xor",
    ),
    pytest.param(
        tx("bad", "15", dt.date(2026, 2, 10), "senza categoria"),
        "no_category",
        "senza categoria",
        id="no-category",
    ),
]


@pytest.mark.parametrize(("broken", "code", "label"), BROKEN)
def test_invalid_row_earlier_in_the_year_blocks_an_active_annual_rule(
    broken: StoredTx, code: str, label: str
) -> None:
    report = month_report([*MARCH_ROWS, broken], month=3, rules=(MONTH_SAVINGS, YEAR_RULE))

    assert report.status == "UNKNOWN"
    assert report.problem is not None
    assert report.problem.kind == "incomplete_data"
    assert [(row.page_id, row.codes) for row in report.problem.rows] == [("bad", (code,))]
    assert all(result.state == "UNKNOWN" for result in report.rules)
    text = render_month_report(report)
    assert (
        "Dati incompleti: 1 movimento da correggere in Notion. "
        "Lo stato del mese è sconosciuto finché non vengono corretti." in text
    )
    assert f"10/02/2026 — {broken.name} — {label}" in text
    budget = render_budget_status(report)
    assert "❔ Dati incompleti: 1 movimento da correggere in Notion." in budget
    assert "Dettagli con /report." in budget


@pytest.mark.parametrize(("broken", "code", "label"), BROKEN)
def test_invalid_row_earlier_in_the_year_without_annual_rules_is_ignored(
    broken: StoredTx, code: str, label: str
) -> None:
    report = month_report([*MARCH_ROWS, broken], month=3, rules=(MONTH_SAVINGS,))

    assert report.status == "OK"
    assert report.problem is None
    assert "bad" not in anomaly_codes(report)


def test_invalid_row_earlier_in_the_year_hides_the_value_of_a_disabled_annual_rule() -> None:
    broken = tx("bad", None, dt.date(2026, 2, 10), "importo dimenticato", outcome=("Casa",))
    disabled = dataclasses.replace(YEAR_RULE, enabled=False)

    report = month_report([*MARCH_ROWS, broken], month=3, rules=(MONTH_SAVINGS, disabled))

    assert report.status == "OK"
    year = {result.rule_id: result for result in report.rules}["savings:year"]
    assert year.state == "DISABLED"
    assert year.value is None


def test_invalid_row_in_the_month_stays_a_visible_anomaly() -> None:
    broken = tx("bad", None, dt.date(2026, 3, 10), "importo dimenticato", outcome=("Casa",))

    report = month_report([*MARCH_ROWS, broken], month=3, rules=(MONTH_SAVINGS, YEAR_RULE))

    assert report.status == "OK"
    assert anomaly_codes(report)["bad"] == ("missing_amount",)


ENVELOPE = Envelope(
    page_id="env-1",
    name="Bollo auto",
    kind="accantonamento",
    initial_balance=Decimal("40"),
    initial_date=dt.date(2026, 1, 31),
    manual_quota=Decimal("10"),
    keywords=("bollo auto",),
)


def test_invalid_row_in_the_envelope_period_blocks_the_report() -> None:
    broken = tx("bad", None, dt.date(2026, 2, 10), "bollo auto", outcome=("Auto",))

    report = month_report([*MARCH_ROWS, broken], month=3, envelopes=(ENVELOPE,))

    assert report.status == "UNKNOWN"
    assert report.problem is not None
    assert [(row.page_id, row.codes) for row in report.problem.rows] == [
        ("bad", ("missing_amount",))
    ]


def test_invalid_row_before_the_envelope_period_does_not_block_the_report() -> None:
    broken = tx("bad", None, dt.date(2026, 1, 20), "bollo auto", outcome=("Auto",))

    report = month_report([*MARCH_ROWS, broken], month=3, envelopes=(ENVELOPE,))

    assert report.status == "OK"


class EnvelopeGateway:
    def __init__(self, rows: list[StoredTx], envelopes: list[Envelope]) -> None:
        self.rows = rows
        self.envelopes = envelopes

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        return list(self.envelopes)

    def read_category_budgets(self) -> dict[str, Decimal]:
        return {}

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]


CFG = FinanceRules(
    ledger=LEDGER,
    ignore_budget_categories=frozenset(),
    tags=TAGS,
    poker_hints=(),
    review_exclude=(),
    rules=(),
    budget_exclusions=(),
    envelopes_database_id="0123456789abcdef0123456789abcdef",
)


def test_invalid_row_in_the_window_makes_the_envelope_balances_unknown() -> None:
    # Dopo il merge della review envelope-command: conta solo una riga non valida che puo toccare
    # una busta in corso (parola chiave), e il testo e quello di /accantonamenti di main.
    broken = tx("bad", "12", dt.date(2026, 11, 3), "bollo auto senza categoria")
    old = tx("old", "9", dt.date(2026, 1, 20), "bollo auto vecchio senza categoria")
    gateway = EnvelopeGateway([*MARCH_ROWS, broken, old], [ENVELOPE])

    overview = load_envelope_overview(lambda: gateway, CFG, today=TODAY)

    assert overview.problem is not None
    assert overview.problem.kind == "incomplete_data"
    assert [(row.page_id, row.codes) for row in overview.problem.rows] == [
        ("bad", ("no_category",))
    ]
    text = render_envelope_overview(overview)
    assert "Dati incompleti: 1 movimento non valido o non riconosciuto" in text
    assert "03/11/2026 — bollo auto senza categoria — senza categoria" in text


def test_unresolved_rows_keep_the_previous_text() -> None:
    problem = ReportProblem(
        kind="incomplete_data",
        rows=(
            AnomalyRow("m8", dt.date(2026, 3, 4), "spesa misteriosa", ("unresolved_relations",)),
        ),
    )
    report = unknown_month_report(
        year=2026, month=3, today=TODAY, rules=(), tags=TAGS, exclusions=(), problem=problem
    )

    text = render_month_report(report)

    assert "Dati incompleti: 1 movimento con categoria o conto non riconosciuti in Notion." in text
    assert "04/03/2026 — spesa misteriosa\n" in text


def test_mixed_problem_rows_show_the_reason_of_each_row() -> None:
    problem = ReportProblem(
        kind="incomplete_data",
        rows=(
            AnomalyRow("m7", dt.date(2026, 2, 4), "", ("missing_name",)),
            AnomalyRow("m8", dt.date(2026, 3, 4), "spesa misteriosa", ("unresolved_relations",)),
        ),
    )
    report = unknown_month_report(
        year=2026, month=3, today=TODAY, rules=(), tags=TAGS, exclusions=(), problem=problem
    )

    text = render_month_report(report)

    assert "Dati incompleti: 2 movimenti da correggere in Notion." in text
    assert "04/02/2026 — (senza nome) — nome mancante" in text
    assert "04/03/2026 — spesa misteriosa — categoria o conto non riconosciuti" in text


# ---------- 4. riga con Name vuoto ----------


@pytest.mark.parametrize("empty", ["", "   "])
def test_row_without_name_is_a_visible_anomaly(empty: str) -> None:
    nameless = tx("nn", "8", dt.date(2026, 3, 5), empty, outcome=("Svago",))

    report = month_report([*MARCH_ROWS, nameless], month=3, rules=(MONTH_SAVINGS,))

    assert report.status == "OK"
    assert anomaly_codes(report)["nn"] == ("missing_name",)
    assert "05/03/2026 — (senza nome) — nome mancante" in render_month_report(report)


def test_row_without_name_blocks_an_active_tag_rule() -> None:
    nameless = tx("nn", "8", dt.date(2026, 3, 5), "", outcome=("Svago",))

    report = month_report([*MARCH_ROWS, nameless], month=3, rules=(TAG_RULE,))

    assert report.status == "UNKNOWN"
    assert report.problem is not None
    assert report.problem.kind == "incomplete_data"
    assert [(row.page_id, row.codes) for row in report.problem.rows] == [("nn", ("missing_name",))]
    assert "05/03/2026 — (senza nome) — nome mancante" in render_month_report(report)


def test_row_without_name_and_a_disabled_tag_rule_is_only_an_anomaly() -> None:
    nameless = tx("nn", "8", dt.date(2026, 3, 5), "", outcome=("Svago",))
    disabled = dataclasses.replace(TAG_RULE, enabled=False)

    report = month_report([*MARCH_ROWS, nameless], month=3, rules=(disabled,))

    assert report.status == "OK"
    assert anomaly_codes(report)["nn"] == ("missing_name",)


def test_income_without_name_does_not_block_a_tag_rule() -> None:
    nameless = tx("nn", "8", dt.date(2026, 3, 5), "", income=("Stipendio",))

    report = month_report([*MARCH_ROWS, nameless], month=3, rules=(TAG_RULE,))

    assert report.status == "OK"
    assert anomaly_codes(report)["nn"] == ("missing_name",)


def test_row_without_name_earlier_in_the_year_blocks_only_an_annual_tag_rule() -> None:
    nameless = tx("nn", "8", dt.date(2026, 2, 5), "", outcome=("Svago",))

    annual = month_report([*MARCH_ROWS, nameless], month=3, rules=(YEAR_TAG_RULE,))
    monthly = month_report([*MARCH_ROWS, nameless], month=3, rules=(TAG_RULE,))

    assert annual.status == "UNKNOWN"
    assert annual.problem is not None
    assert [row.page_id for row in annual.problem.rows] == ["nn"]
    assert monthly.status == "OK"


def test_row_without_name_blocks_a_category_budget_with_a_tag_exclusion() -> None:
    nameless = tx("nn", "80", dt.date(2026, 3, 5), "", outcome=("Casa",))

    with_exclusion = month_report(
        [*MARCH_ROWS, nameless], month=3, rules=(CASA_BUDGET,), exclusions=(CASA_EXCLUSION,)
    )
    without_exclusion = month_report([*MARCH_ROWS, nameless], month=3, rules=(CASA_BUDGET,))

    assert with_exclusion.status == "UNKNOWN"
    assert without_exclusion.status == "OK"
    assert anomaly_codes(without_exclusion)["nn"] == ("missing_name",)


def test_status_line_is_silent_when_a_month_row_without_name_can_touch_its_tag_rule() -> None:
    nameless = tx("nn", "8", dt.date(2026, 3, 5), "", outcome=("Svago",))
    cfg = dataclasses.replace(CFG, rules=(TAG_RULE,), envelopes_database_id=None)
    saved = NotionTx(
        description="caffetteria centro",
        amount=Decimal("2"),
        date=dt.date(2026, 3, 10),
        account="Conto Prova",
        outcome_categories=["Svago"],
    )
    url = "https://www.notion.so/caffe-0123456789abcdef0123456789abcdef"
    errors: list[Exception] = []

    silent = load_status_text(
        lambda: EnvelopeGateway([*MARCH_ROWS, nameless], []),
        lambda: cfg,
        saved,
        url,
        on_error=errors.append,
        today=dt.date(2026, 3, 10),
    )
    shown = load_status_text(
        lambda: EnvelopeGateway(MARCH_ROWS, []),
        lambda: cfg,
        saved,
        url,
        today=dt.date(2026, 3, 10),
    )

    assert silent is None
    assert [type(e) for e in errors] == [InvalidDataError]
    assert shown is not None and "Caffè al bar" in shown


def test_status_line_uses_the_notion_version_for_the_nameless_check() -> None:
    # Review report-edge-cases: salvata in Casa, in Notion gia spostata in Svago; una spesa Svago
    # senza nome rende sconosciuta la regola a tag di Svago, quindi niente stato.
    svago_tag = Rule(
        id="svago-caffe",
        name="Caffè in Svago",
        type="count_limit",
        limit=Decimal("5"),
        filter=RuleFilter(categories_any=frozenset({"Svago"}), tags_any=frozenset({"caffe"})),
    )
    casa = dataclasses.replace(CASA_BUDGET, source="toml")
    cfg = dataclasses.replace(CFG, rules=(casa, svago_tag), envelopes_database_id=None)
    page_id = "0123456789abcdef0123456789abcdef"
    saved = NotionTx(
        description="caffetteria centro",
        amount=Decimal("2"),
        date=dt.date(2026, 3, 10),
        account="Conto Prova",
        outcome_categories=["Casa"],
    )
    in_notion = tx(page_id, "2", dt.date(2026, 3, 10), "caffetteria centro", outcome=("Svago",))
    nameless = tx("nn", "8", dt.date(2026, 3, 5), "", outcome=("Svago",))
    errors: list[Exception] = []

    text = load_status_text(
        lambda: EnvelopeGateway([*MARCH_ROWS, in_notion, nameless], []),
        lambda: cfg,
        saved,
        f"https://www.notion.so/caffe-{page_id}",
        on_error=errors.append,
        today=dt.date(2026, 3, 10),
    )

    assert text is None
    assert [type(e) for e in errors] == [InvalidDataError]


# ---------- 6. righe senza data anche con report UNKNOWN ----------


def _unknown_with_undated(undated: int | None) -> MonthReport:
    return unknown_month_report(
        year=2026,
        month=3,
        today=TODAY,
        rules=(),
        tags=TAGS,
        exclusions=(),
        problem=ReportProblem(
            kind="incomplete_data",
            rows=(AnomalyRow("m8", dt.date(2026, 3, 4), "spesa", ("unresolved_relations",)),),
        ),
        undated_count=undated,
    )


def test_one_undated_row_is_singular() -> None:
    assert "1 riga senza data (non attribuita al mese)" in render_month_report(
        _unknown_with_undated(1)
    )


def test_unknown_report_text_counts_the_undated_rows() -> None:
    text = render_month_report(_unknown_with_undated(3))

    assert "3 righe senza data (non attribuite al mese)" in text


@pytest.mark.parametrize("undated", [0, None])
def test_unknown_report_text_without_undated_rows(undated: int | None) -> None:
    assert "senza data (non attribuite" not in render_month_report(_unknown_with_undated(undated))


def test_unknown_budget_text_counts_the_undated_rows() -> None:
    text = render_budget_status(_unknown_with_undated(3))

    assert "⚠️ 3 righe senza data: dettagli con /report" in text


def test_engine_report_keeps_the_undated_count_when_incomplete() -> None:
    broken = tx("bad", None, dt.date(2026, 2, 10), "importo dimenticato", outcome=("Casa",))

    report = month_report([*MARCH_ROWS, broken], month=3, rules=(YEAR_RULE,), undated_count=2)

    assert report.status == "UNKNOWN"
    assert report.undated_count == 2
    assert "2 righe senza data (non attribuite al mese)" in render_month_report(report)


# ---------- 7. relation troncata su una riga del giorno di margine (review envelope-command) ----


TRUNCATED: dict[str, tuple[str, ...]] = {"Outcome": ("(relation troncata)",)}


def test_truncated_row_tomorrow_does_not_block_the_envelope_balances() -> None:
    tomorrow = tx("tm", "5", TODAY + dt.timedelta(days=1), "spesa di domani", unresolved=TRUNCATED)
    gateway = EnvelopeGateway([*MARCH_ROWS, tomorrow], [ENVELOPE])

    overview = load_envelope_overview(lambda: gateway, CFG, today=TODAY)

    assert overview.problem is None
    assert len(overview.items) == 1


def test_truncated_row_in_the_window_makes_the_envelope_balances_incomplete() -> None:
    today_row = tx("td", "5", TODAY, "spesa di oggi", outcome=("Casa",), unresolved=TRUNCATED)
    gateway = EnvelopeGateway([*MARCH_ROWS, today_row], [ENVELOPE])

    overview = load_envelope_overview(lambda: gateway, CFG, today=TODAY)

    assert overview.problem is not None
    assert overview.problem.kind == "incomplete_data"
    assert [row.page_id for row in overview.problem.rows] == ["td"]


def test_truncated_row_on_the_margin_day_does_not_block_the_month() -> None:
    margin = tx("mg", "5", dt.date(2026, 4, 1), "spesa di aprile", unresolved=TRUNCATED)

    report = month_report([*MARCH_ROWS, margin], month=3, rules=(MONTH_SAVINGS,))

    assert report.status == "OK"
