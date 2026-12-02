"""Blocco report-integrity: mai OK con dati incompleti, motivi distinti per l'utente (inventati)."""

import dataclasses
import datetime as dt
import importlib
import json
from decimal import Decimal
from typing import Any

import pytest

from app.analysis.envelopes import Envelope, validate_envelopes
from app.analysis.errors import InvalidDataError
from app.analysis.ledger import LedgerConfig
from app.analysis.records import StoredTx
from app.analysis.report import (
    AnomalyRow,
    MonthReport,
    ReportProblem,
    build_month_report,
    unknown_month_report,
)
from app.analysis.rules import Rule, RuleFilter, category_budget_rules
from app.budget_text import render_budget_status
from app.finance_rules import FinanceRules
from app.models import NotionTx
from app.month_report_service import load_month_report
from app.report_text import render_month_report
from app.status_line_service import load_status_text

LEDGER = LedgerConfig(
    transfer_categories=frozenset({"Trasferimento"}),
    legacy_categories=frozenset({"Salvadanaio"}),
    legacy_accounts=frozenset({"Salvadanaio"}),
)
MONTH_RULES = (
    Rule(
        id="caffe",
        name="Caffè al bar",
        type="count_limit",
        limit=Decimal("3"),
        filter=RuleFilter(tags_any=frozenset({"caffe"})),
    ),
    Rule(
        id="savings:month",
        name="Risparmio minimo mensile",
        type="minimum_savings",
        limit=Decimal("100"),
    ),
)
YEAR_RULE = Rule(
    id="savings:year",
    name="Risparmio minimo annuale",
    type="minimum_savings",
    limit=Decimal("900"),
    period="year",
)
TAGS = {"caffe": ("caffetteria",)}
CFG = FinanceRules(
    ledger=LEDGER,
    ignore_budget_categories=frozenset(),
    tags=TAGS,
    poker_hints=(),
    review_exclude=(),
    rules=(*MONTH_RULES, YEAR_RULE),
    budget_exclusions=(),
)
BUDGETS = {"Casa": Decimal("400")}
TODAY = dt.date(2026, 3, 20)
UNRESOLVED_OUT: dict[str, tuple[str, ...]] = {"Outcome": ("id-sparito",)}


def tx(
    page_id: str,
    amount: str,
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
        amount=Decimal(amount),
        date=date,
        accounts=accounts,
        outcome_categories=outcome,
        income_categories=income,
        unresolved_relations={} if unresolved is None else unresolved,
    )


ROWS = [
    tx("y1", "1000", dt.date(2026, 1, 5), "stipendio gennaio", income=("Stipendio",)),
    tx("y2", "300", dt.date(2026, 2, 9), "affitto febbraio", outcome=("Casa",)),
    tx("m1", "1200", dt.date(2026, 3, 1), "stipendio marzo", income=("Stipendio",)),
    tx("m2", "350", dt.date(2026, 3, 2), "affitto marzo", outcome=("Casa",)),
    tx("m3", "2", dt.date(2026, 3, 3), "caffetteria centro", outcome=("Svago",)),
]
ALL_RULES = category_budget_rules(BUDGETS, ignore=frozenset(), legacy=frozenset()) + CFG.rules


def _report(
    rows: list[StoredTx],
    *,
    rules: tuple[Rule, ...] = ALL_RULES,
    envelopes: tuple[Envelope, ...] = (),
    envelope_rows: list[StoredTx] | None = None,
) -> MonthReport:
    month_rows = [r for r in rows if r.date is not None and r.date >= dt.date(2026, 2, 28)]
    return build_month_report(
        year=2026,
        month=3,
        rows=month_rows,
        ytd_rows=[r for r in rows if r.date is not None and r.date.year == 2026],
        undated_count=0,
        ledger_config=LEDGER,
        rules=rules,
        tags=TAGS,
        exclusions=(),
        poker_hints=(),
        review_exclude=(),
        ignore_categories=frozenset(),
        today=TODAY,
        envelopes=envelopes,
        envelope_rows=envelope_rows,
    )


# ---------- (a) relation non risolte: mai OK ----------


def test_complete_data_is_ok_without_problem() -> None:
    report = _report(ROWS)

    assert report.status == "OK"
    assert report.problem is None
    assert report.to_dict()["problem"] is None


@pytest.mark.parametrize(
    "bad",
    [
        # unica categoria non risolta: la riga uscirebbe dai totali in silenzio
        tx("m4", "80", dt.date(2026, 3, 9), "spesa misteriosa", unresolved=UNRESOLVED_OUT),
        # una categoria risolta e una no: la regola giusta potrebbe essere l'altra
        tx("m4", "80", dt.date(2026, 3, 9), "spesa doppia", ("Svago",), unresolved=UNRESOLVED_OUT),
        # entrata non risolta: tocca il risparmio
        tx("m4", "80", dt.date(2026, 3, 9), "entrata", unresolved={"Income": ("id-sparito",)}),
        # conto non risolto: potrebbe essere un conto legacy
        tx("m4", "80", dt.date(2026, 3, 9), "conto", ("Casa",), (), (), {"Account": ("id-x",)}),
    ],
    ids=["only-category", "second-category", "income", "account"],
)
def test_unresolved_relation_in_the_month_makes_the_report_unknown(bad: StoredTx) -> None:
    report = _report([*ROWS, bad])

    assert report.status == "UNKNOWN"
    assert report.problem is not None
    assert report.problem.kind == "incomplete_data"
    assert [row.page_id for row in report.problem.rows] == ["m4"]
    assert report.problem.rows[0].name == bad.name
    assert report.problem.rows[0].date == bad.date
    # nessuna regola puo dirsi OK: non si sa quali la riga tocchi
    assert {r.rule_id for r in report.rules} == {r.id for r in ALL_RULES}
    assert all(r.state == "UNKNOWN" and r.value is None for r in report.rules)
    assert report.totals is None
    assert report.effective_expense is None


def test_incomplete_rows_are_sorted_and_counted_once() -> None:
    rows = [
        *ROWS,
        tx("m9", "5", dt.date(2026, 3, 12), "seconda", unresolved=UNRESOLVED_OUT),
        tx("m8", "5", dt.date(2026, 3, 4), "prima", unresolved=UNRESOLVED_OUT),
    ]

    report = _report(rows)

    assert report.problem is not None
    assert [row.page_id for row in report.problem.rows] == ["m8", "m9"]


def test_unresolved_row_on_the_margin_day_does_not_block_the_month() -> None:
    # Il giorno prima del mese serve solo ad abbinare i trasferimenti, non ai conti.
    margin = tx("b1", "20", dt.date(2026, 2, 28), "bordo", unresolved=UNRESOLVED_OUT)
    month_rules = category_budget_rules(BUDGETS, ignore=frozenset(), legacy=frozenset()) + (
        MONTH_RULES
    )

    report = _report([*ROWS, margin], rules=month_rules)

    assert report.status == "OK"
    assert report.problem is None


def test_unresolved_row_earlier_in_the_year_blocks_only_with_an_active_annual_rule() -> None:
    earlier = tx("y9", "40", dt.date(2026, 2, 3), "febbraio", unresolved=UNRESOLVED_OUT)
    month_rules = category_budget_rules(BUDGETS, ignore=frozenset(), legacy=frozenset()) + (
        MONTH_RULES
    )
    disabled_year = dataclasses.replace(YEAR_RULE, enabled=False)

    with_year = _report([*ROWS, earlier])
    without_year = _report([*ROWS, earlier], rules=month_rules)
    disabled = _report([*ROWS, earlier], rules=(*month_rules, disabled_year))

    assert with_year.status == "UNKNOWN"
    assert with_year.problem is not None
    assert with_year.problem.kind == "incomplete_data"
    assert without_year.status == "OK"
    assert disabled.status == "OK"


CALDAIA = Envelope(
    page_id="env-caldaia",
    name="Revisione caldaia",
    kind="accantonamento",
    initial_balance=Decimal("40"),
    initial_date=dt.date(2025, 11, 30),
    target_amount=Decimal("240"),
    due_date=dt.date(2026, 4, 30),
    keywords=("caldaia",),
)


def test_unresolved_row_after_the_envelope_date_blocks_the_report() -> None:
    month_rules = category_budget_rules(BUDGETS, ignore=frozenset(), legacy=frozenset()) + (
        MONTH_RULES
    )
    after = tx("c1", "25", dt.date(2025, 12, 20), "acconto caldaia", unresolved=UNRESOLVED_OUT)
    before = tx("c0", "25", dt.date(2025, 11, 30), "caldaia vecchia", unresolved=UNRESOLVED_OUT)

    blocked = _report(ROWS, rules=month_rules, envelopes=(CALDAIA,), envelope_rows=[*ROWS, after])
    ok = _report(ROWS, rules=month_rules, envelopes=(CALDAIA,), envelope_rows=[*ROWS, before])

    assert blocked.status == "UNKNOWN"
    assert blocked.problem is not None
    assert [row.page_id for row in blocked.problem.rows] == ["c1"]
    assert ok.status == "OK"


def test_problem_is_serialized_without_amounts() -> None:
    bad = tx("m4", "80.55", dt.date(2026, 3, 9), "spesa misteriosa", unresolved=UNRESOLVED_OUT)

    data = _report([*ROWS, bad]).to_dict()

    assert data["status"] == "UNKNOWN"
    assert data["problem"] == {
        "kind": "incomplete_data",
        "detail": None,
        "rows": [{"page_id": "m4", "date": "2026-03-09", "name": "spesa misteriosa"}],
    }
    assert "80.55" not in json.dumps(data)


def test_unknown_month_report_keeps_rules_unknown_and_the_problem() -> None:
    problem = ReportProblem(kind="invalid_data", detail="busta 'Bollo auto'")

    report = unknown_month_report(
        year=2026,
        month=3,
        today=TODAY,
        rules=ALL_RULES,
        tags=TAGS,
        exclusions=(),
        problem=problem,
    )

    assert report.status == "UNKNOWN"
    assert report.problem == problem
    assert report.month == "2026-03"
    assert report.end == dt.date(2026, 3, 31)
    assert all(r.state == "UNKNOWN" for r in report.rules)
    assert report.to_dict()["problem"] == {
        "kind": "invalid_data",
        "detail": "busta 'Bollo auto'",
        "rows": [],
    }


# ---------- servizio: lettura, schema e motore ----------


class FakeGateway:
    def __init__(
        self,
        rows: list[StoredTx],
        *,
        budgets_error: Exception | None = None,
        envelopes_error: Exception | None = None,
        duplicate: bool = False,
    ) -> None:
        self.rows = rows
        self.budgets_error = budgets_error
        self.envelopes_error = envelopes_error
        self.duplicate = duplicate

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        if self.envelopes_error is not None:
            raise self.envelopes_error
        return []

    def read_category_budgets(self) -> dict[str, Decimal]:
        if self.budgets_error is not None:
            raise self.budgets_error
        return dict(BUDGETS)

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        if include_undated:
            return []
        found = [r for r in self.rows if r.date is not None and start <= r.date <= end]
        # Notion che restituisce due volte la stessa pagina (paginazione instabile).
        return found + found[-1:] if self.duplicate else found


CFG_ENV = dataclasses.replace(CFG, envelopes_database_id="0123456789abcdef0123456789abcdef")
ENVELOPE_ERROR = "Property 'Saldo iniziale' mancante o non numerica nella busta 'Bollo auto'"
SCHEMA_ERROR = "nel database delle categorie Outcome manca la colonna Budget di tipo numero"


def _load(gateway: FakeGateway, cfg: FinanceRules = CFG) -> tuple[MonthReport, list[Exception]]:
    errors: list[Exception] = []
    report = load_month_report(
        lambda: gateway, cfg, year=2026, month=3, today=TODAY, on_error=errors.append
    )
    return report, errors


def test_invalid_envelope_is_reported_as_invalid_data_naming_the_envelope() -> None:
    gateway = FakeGateway(ROWS, envelopes_error=InvalidDataError(ENVELOPE_ERROR))

    report, errors = _load(gateway, CFG_ENV)

    assert report.status == "UNKNOWN"
    assert report.problem == ReportProblem(kind="invalid_data", detail=ENVELOPE_ERROR)
    assert len(errors) == 1


def test_missing_budget_column_is_reported_as_invalid_data() -> None:
    gateway = FakeGateway(ROWS, budgets_error=InvalidDataError(SCHEMA_ERROR))

    report, _ = _load(gateway)

    assert report.status == "UNKNOWN"
    assert report.problem == ReportProblem(kind="invalid_data", detail=SCHEMA_ERROR)
    assert all(r.state == "UNKNOWN" for r in report.rules)


def test_other_read_errors_stay_unreachable_without_detail() -> None:
    gateway = FakeGateway(ROWS, budgets_error=ConnectionError("token=segreto-123"))

    report, errors = _load(gateway)

    assert report.status == "UNKNOWN"
    assert report.problem == ReportProblem(kind="unreachable")
    assert len(errors) == 1


def test_negative_budget_is_invalid_data_without_the_amount() -> None:
    class NegativeBudget(FakeGateway):
        def read_category_budgets(self) -> dict[str, Decimal]:
            return {"Casa": Decimal("-12.34")}

    report, _ = _load(NegativeBudget(ROWS))

    assert report.problem is not None
    assert report.problem.kind == "invalid_data"
    assert report.problem.detail is not None
    assert "Casa" in report.problem.detail
    assert "12" not in report.problem.detail


def test_engine_error_gives_unknown_instead_of_raising() -> None:
    gateway = FakeGateway(ROWS, duplicate=True)

    report, errors = _load(gateway)

    assert report.status == "UNKNOWN"
    assert report.problem == ReportProblem(kind="engine_error")
    assert all(r.state == "UNKNOWN" for r in report.rules)
    assert [type(e) for e in errors] == [ValueError]


def test_engine_error_without_on_error_does_not_raise() -> None:
    report = load_month_report(
        lambda: FakeGateway(ROWS, duplicate=True), CFG, year=2026, month=3, today=TODAY
    )

    assert report.status == "UNKNOWN"


def test_service_reports_unresolved_rows_as_incomplete() -> None:
    bad = tx("m4", "80", dt.date(2026, 3, 9), "spesa misteriosa", unresolved=UNRESOLVED_OUT)

    report, errors = _load(FakeGateway([*ROWS, bad]))

    assert report.status == "UNKNOWN"
    assert report.problem is not None
    assert report.problem.kind == "incomplete_data"
    assert errors == []


def test_service_with_complete_data_has_no_problem() -> None:
    report, errors = _load(FakeGateway(ROWS))

    assert report.status == "OK"
    assert report.problem is None
    assert errors == []


# ---------- testi: /report, month_check e /budget ----------


def _unknown(problem: ReportProblem | None) -> MonthReport:
    return unknown_month_report(
        year=2026,
        month=3,
        today=TODAY,
        rules=MONTH_RULES,
        tags=TAGS,
        exclusions=(),
        problem=problem,
    )


INCOMPLETE = ReportProblem(
    kind="incomplete_data",
    rows=(
        AnomalyRow("m8", dt.date(2026, 3, 4), "spesa misteriosa", ("unresolved_relations",)),
        AnomalyRow("m9", dt.date(2026, 3, 12), "altra spesa", ("unresolved_relations",)),
    ),
)


def test_report_text_names_the_envelope_and_the_field() -> None:
    text = render_month_report(_unknown(ReportProblem("invalid_data", ENVELOPE_ERROR)))

    assert (
        f"Dati in Notion non validi: {ENVELOPE_ERROR}. "
        "Lo stato del mese è sconosciuto finché non vengono corretti." in text
    )
    assert "raggiungibile" not in text
    assert "❔ Caffè al bar" in text


def test_report_text_lists_the_incomplete_rows() -> None:
    text = render_month_report(_unknown(INCOMPLETE))

    assert (
        "Dati incompleti: 2 movimenti con categoria o conto non riconosciuti in Notion. "
        "Lo stato del mese è sconosciuto finché non vengono corretti." in text
    )
    assert "Movimenti da correggere in Notion:" in text
    assert "04/03/2026 — spesa misteriosa" in text
    assert "12/03/2026 — altra spesa" in text
    assert "raggiungibile" not in text


def test_report_text_for_engine_errors() -> None:
    text = render_month_report(_unknown(ReportProblem("engine_error")))

    assert "Errore nel calcolo del report: lo stato del mese è sconosciuto." in text
    assert "raggiungibile" not in text


@pytest.mark.parametrize("problem", [None, ReportProblem("unreachable")])
def test_report_text_unreachable_is_unchanged(problem: ReportProblem | None) -> None:
    text = render_month_report(_unknown(problem))

    assert "Notion non è raggiungibile: lo stato del mese è sconosciuto." in text


def test_budget_text_names_the_envelope() -> None:
    text = render_budget_status(_unknown(ReportProblem("invalid_data", ENVELOPE_ERROR)))

    assert text == (
        "Marzo 2026 (al 20)\n"
        "\n"
        f"❔ Dati in Notion non validi: {ENVELOPE_ERROR}. "
        "Lo stato del mese è sconosciuto finché non vengono corretti."
    )


def test_budget_text_for_incomplete_data_points_to_report() -> None:
    one = ReportProblem(kind="incomplete_data", rows=INCOMPLETE.rows[:1])

    text = render_budget_status(_unknown(one))

    assert text.endswith(
        "❔ Dati incompleti: 1 movimento con categoria o conto non riconosciuti in Notion. "
        "Lo stato del mese è sconosciuto finché non vengono corretti. Dettagli con /report."
    )


def test_budget_text_for_engine_errors() -> None:
    text = render_budget_status(_unknown(ReportProblem("engine_error")))

    assert text.endswith("❔ Errore nel calcolo del report: lo stato del mese è sconosciuto.")


def _month_check(
    monkeypatch: pytest.MonkeyPatch, gateway: FakeGateway, cfg: FinanceRules, args: list[str]
) -> int:
    month_check = importlib.import_module("scripts.month_check")

    def fake_load(open_gateway: Any, cfg: FinanceRules, **kwargs: Any) -> MonthReport:
        return load_month_report(lambda: gateway, cfg, **kwargs)

    monkeypatch.setattr(month_check, "load_month_report", fake_load)
    monkeypatch.setattr(month_check, "load_finance_rules", lambda *a, **k: cfg)
    code: int = month_check.main(["--month", "2026-03", "--today", "2026-03-20", *args])
    return code


def test_month_check_names_the_envelope_on_invalid_data(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = FakeGateway(ROWS, envelopes_error=InvalidDataError(ENVELOPE_ERROR))

    code = _month_check(monkeypatch, gateway, CFG_ENV, [])

    captured = capsys.readouterr()
    assert code == 2
    assert f"Dati in Notion non validi: {ENVELOPE_ERROR}" in captured.err
    assert f"Dati in Notion non validi: {ENVELOPE_ERROR}" in captured.out
    assert "raggiungibile" not in captured.err + captured.out


def test_month_check_engine_error_prints_only_the_type(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _month_check(monkeypatch, FakeGateway(ROWS, duplicate=True), CFG, [])

    captured = capsys.readouterr()
    assert code == 2
    assert "Errore nel calcolo del report: ValueError" in captured.err
    assert "m3" not in captured.err
    assert "raggiungibile" not in captured.err + captured.out


def test_month_check_json_exposes_the_problem(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tx("m4", "80", dt.date(2026, 3, 9), "spesa misteriosa", unresolved=UNRESOLVED_OUT)

    code = _month_check(monkeypatch, FakeGateway([*ROWS, bad]), CFG, ["--json"])

    data = json.loads(capsys.readouterr().out)
    assert code == 2
    assert data["status"] == "UNKNOWN"
    assert data["problem"]["kind"] == "incomplete_data"


# ---------- errori di dati: tipo e messaggi senza importi ----------


def test_invalid_data_error_is_a_value_error() -> None:
    assert issubclass(InvalidDataError, ValueError)


def test_negative_budget_rule_error_has_no_amount() -> None:
    with pytest.raises(InvalidDataError, match="Casa") as info:
        category_budget_rules({"Casa": Decimal("-12.34")}, ignore=frozenset(), legacy=frozenset())

    assert "12" not in str(info.value)


def test_malformed_envelope_raises_invalid_data_naming_it() -> None:
    with pytest.raises(InvalidDataError, match="Bollo auto"):
        dataclasses.replace(CALDAIA, name="Bollo auto", target_amount=None)


def test_envelope_set_errors_are_invalid_data() -> None:
    twin = dataclasses.replace(CALDAIA, page_id="env-2", name="revisione CALDAIA")

    with pytest.raises(InvalidDataError, match="caldaia"):
        validate_envelopes([CALDAIA, twin])


# ---------- riga di stato: mai su dati incompleti ----------


def test_status_line_is_silent_when_a_month_row_is_unresolved() -> None:
    cfg = dataclasses.replace(CFG, rules=())
    bad = tx("m4", "80", dt.date(2026, 3, 9), "spesa misteriosa", unresolved=UNRESOLVED_OUT)
    saved = NotionTx(
        description="affitto extra",
        amount=Decimal("10"),
        date=dt.date(2026, 3, 10),
        account="Conto Prova",
        outcome_categories=["Casa"],
    )
    errors: list[Exception] = []
    url = "https://www.notion.so/affitto-0123456789abcdef0123456789abcdef"

    complete = load_status_text(lambda: FakeGateway(ROWS), lambda: cfg, saved, url)
    incomplete = load_status_text(
        lambda: FakeGateway([*ROWS, bad]), lambda: cfg, saved, url, on_error=errors.append
    )

    # la regola di categoria arriva dal budget Notion "Casa"
    assert complete is not None and "Casa" in complete
    assert incomplete is None
    assert [type(e) for e in errors] == [InvalidDataError]


# ---------- review Codex ----------


def test_disabled_annual_rule_has_no_partial_value_with_incomplete_year() -> None:
    earlier = tx("y9", "40", dt.date(2026, 2, 3), "febbraio", unresolved=UNRESOLVED_OUT)
    month_rules = category_budget_rules(BUDGETS, ignore=frozenset(), legacy=frozenset()) + (
        MONTH_RULES
    )
    disabled_year = dataclasses.replace(YEAR_RULE, enabled=False)

    report = _report([*ROWS, earlier], rules=(*month_rules, disabled_year))

    assert report.status == "OK"
    year = {r.rule_id: r for r in report.rules}["savings:year"]
    assert year.state == "DISABLED"
    assert year.value is None


def test_disabled_annual_rule_keeps_its_value_with_complete_year() -> None:
    disabled_year = dataclasses.replace(YEAR_RULE, enabled=False)

    report = _report(ROWS, rules=(*MONTH_RULES, disabled_year))

    year = {r.rule_id: r for r in report.rules}["savings:year"]
    assert year.state == "DISABLED"
    assert year.value is not None


@pytest.mark.parametrize(
    ("count", "line"),
    [
        (1, "⚠️ 1 riga senza data: dettagli con /report"),
        (3, "⚠️ 3 righe senza data: dettagli con /report"),
    ],
)
def test_budget_text_mentions_undated_rows(count: int, line: str) -> None:
    report = dataclasses.replace(_report(ROWS), undated_count=count)

    assert line in render_budget_status(report).splitlines()


def test_budget_text_without_undated_rows_has_no_undated_line() -> None:
    assert "senza data" not in render_budget_status(_report(ROWS))


@pytest.mark.parametrize(
    "broken",
    [
        StoredTx(
            page_id="m5",
            name="importo dimenticato",
            amount=None,
            date=dt.date(2026, 3, 8),
            accounts=("Conto Prova",),
            outcome_categories=("Casa",),
        ),
        tx("m5", "15", dt.date(2026, 3, 8), "uscita ed entrata", ("Casa",), ("Stipendio",)),
        tx("m5", "15", dt.date(2026, 3, 8), "senza categoria"),
    ],
    ids=["missing-amount", "xor", "no-category"],
)
def test_status_line_is_silent_when_a_month_row_is_invalid(broken: StoredTx) -> None:
    cfg = dataclasses.replace(CFG, rules=())
    saved = NotionTx(
        description="affitto extra",
        amount=Decimal("10"),
        date=dt.date(2026, 3, 10),
        account="Conto Prova",
        outcome_categories=["Casa"],
    )
    url = "https://www.notion.so/affitto-0123456789abcdef0123456789abcdef"
    errors: list[Exception] = []

    text = load_status_text(
        lambda: FakeGateway([*ROWS, broken]), lambda: cfg, saved, url, on_error=errors.append
    )

    assert text is None
    assert [type(e) for e in errors] == [InvalidDataError]


def test_status_line_uses_local_month_bounds_with_a_day_of_margin() -> None:
    cfg = dataclasses.replace(CFG, rules=())
    saved = NotionTx(
        description="affitto extra",
        amount=Decimal("10"),
        date=dt.date(2026, 3, 10),
        account="Conto Prova",
        outcome_categories=["Casa"],
    )
    url = "https://www.notion.so/affitto-0123456789abcdef0123456789abcdef"
    # Riga non valida del 1 aprile (locale) restituita da un filtro Notion in UTC: non e di marzo.
    april = tx("a1", "5", dt.date(2026, 4, 1), "senza categoria")

    class RecordingGateway(FakeGateway):
        queries: list[tuple[dt.date, dt.date]] = []

        def query_transactions(
            self, start: dt.date, end: dt.date, *, include_undated: bool = False
        ) -> list[StoredTx]:
            self.queries.append((start, end))
            return [*self.rows]  # ignora il filtro, come un confine UTC sfasato

    gateway = RecordingGateway([*ROWS, april])
    text = load_status_text(lambda: gateway, lambda: cfg, saved, url)

    assert gateway.queries == [(dt.date(2026, 2, 28), dt.date(2026, 4, 1))]
    assert text is not None and "Casa" in text
