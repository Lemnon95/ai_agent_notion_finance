"""Passo 7: lettura da Notion + report del mese condivisa da script e bot (dati inventati)."""

import datetime as dt
import importlib
from decimal import Decimal
from typing import Any

import pytest

from app.analysis.ledger import LedgerConfig
from app.analysis.records import StoredTx
from app.analysis.report import MonthReport, build_month_report
from app.analysis.rules import Rule, RuleFilter, category_budget_rules
from app.finance_rules import FinanceRules
from app.month_report_service import load_month_report

CFG = FinanceRules(
    ledger=LedgerConfig(
        transfer_categories=frozenset({"Trasferimento"}),
        legacy_categories=frozenset({"Salvadanaio"}),
        legacy_accounts=frozenset({"Salvadanaio"}),
    ),
    ignore_budget_categories=frozenset({"Svago"}),
    tags={"caffe": ("caffetteria",)},
    poker_hints=("tavolo verde",),
    review_exclude=("rimborso",),
    rules=(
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
        Rule(
            id="savings:year",
            name="Risparmio minimo annuale",
            type="minimum_savings",
            limit=Decimal("900"),
            period="year",
        ),
    ),
    budget_exclusions=(),
)

BUDGETS = {
    "Casa": Decimal("400"),
    "Svago": Decimal("999"),  # ignorata
    "Salvadanaio": Decimal("50"),  # legacy
}


def tx(
    page_id: str,
    amount: str,
    date: dt.date | None,
    name: str = "spesa",
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=Decimal(amount),
        date=date,
        accounts=("Conto Prova",),
        outcome_categories=outcome,
        income_categories=income,
    )


ROWS = [
    tx("y1", "1000", dt.date(2026, 1, 5), "stipendio gennaio", income=("Stipendio",)),
    tx("y2", "300", dt.date(2026, 1, 9), "affitto gennaio", outcome=("Casa",)),
    tx("y3", "99", dt.date(2026, 2, 10), "affitto febbraio", outcome=("Casa",)),
    tx("b1", "20", dt.date(2026, 2, 28), "trasferimento", outcome=("Trasferimento",)),
    tx("b2", "20", dt.date(2026, 3, 1), "trasferimento", income=("Trasferimento",)),
    tx("m1", "1200", dt.date(2026, 3, 1), "stipendio marzo", income=("Stipendio",)),
    tx("m2", "350", dt.date(2026, 3, 2), "affitto marzo", outcome=("Casa",)),
    tx("m3", "2", dt.date(2026, 3, 3), "caffetteria centro", outcome=("Svago",)),
    tx("e1", "30", dt.date(2026, 3, 31), "trasferimento", outcome=("Trasferimento",)),
    tx("e2", "30", dt.date(2026, 4, 1), "trasferimento", income=("Trasferimento",)),
    tx("a1", "15", dt.date(2026, 4, 2), "cinema", outcome=("Svago",)),
]
UNDATED = [
    tx("u1", "5", None, "senza data", outcome=("Svago",)),
    tx("u2", "6", None, "altra senza data", outcome=("Svago",)),
]


class FakeGateway:
    def __init__(
        self,
        rows: list[StoredTx],
        undated: list[StoredTx],
        budgets: dict[str, Decimal] | None = None,
        fail_on: str | None = None,
    ) -> None:
        self.rows = rows
        self.undated = undated
        self.budgets = dict(BUDGETS) if budgets is None else budgets
        self.fail_on = fail_on
        self.calls: list[tuple[Any, ...]] = []

    def read_category_budgets(self) -> dict[str, Decimal]:
        self.calls.append(("budgets",))
        if self.fail_on == "budgets":
            raise RuntimeError("token-segreto nel messaggio")
        return dict(self.budgets)

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        self.calls.append(("query", start, end, include_undated))
        if self.fail_on == ("undated" if include_undated else "query"):
            raise RuntimeError("token-segreto nel messaggio")
        if include_undated:
            # Come Notion: le righe nel filtro per data piu quelle senza data.
            dated = [r for r in self.rows if r.date is not None and start <= r.date <= end]
            return dated + list(self.undated)
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]


def _expected(
    gateway_rows: list[StoredTx], year: int, month: int, today: dt.date, undated: int
) -> MonthReport:
    start = dt.date(year, month, 1)
    first = min(dt.date(year, 1, 1), start - dt.timedelta(days=1))
    end = (
        dt.date(year, month + 1, 1) - dt.timedelta(days=1) if month < 12 else dt.date(year, 12, 31)
    )
    all_rows = [r for r in gateway_rows if r.date and first <= r.date <= end + dt.timedelta(days=1)]
    rows = [r for r in all_rows if r.date and start - dt.timedelta(days=1) <= r.date]
    ytd = [r for r in all_rows if r.date and r.date.year == year]
    rules = (
        category_budget_rules(
            BUDGETS, ignore=CFG.ignore_budget_categories, legacy=CFG.ledger.legacy_categories
        )
        + CFG.rules
    )
    return build_month_report(
        year=year,
        month=month,
        rows=rows,
        ytd_rows=ytd,
        undated_count=undated,
        ledger_config=CFG.ledger,
        rules=rules,
        tags=CFG.tags,
        exclusions=CFG.budget_exclusions,
        poker_hints=CFG.poker_hints,
        review_exclude=CFG.review_exclude,
        ignore_categories=CFG.ignore_budget_categories,
        today=today,
    )


def test_reads_budgets_once_one_year_query_and_the_undated_count() -> None:
    gateway = FakeGateway(ROWS, UNDATED)

    load_month_report(lambda: gateway, CFG, year=2026, month=3, today=dt.date(2026, 3, 20))

    assert gateway.calls == [
        ("budgets",),
        ("query", dt.date(2026, 1, 1), dt.date(2026, 4, 1), False),
        ("query", dt.date(1900, 1, 1), dt.date(1900, 1, 1), True),
    ]


def test_january_reads_from_the_last_day_of_the_previous_year() -> None:
    gateway = FakeGateway(ROWS, UNDATED)

    load_month_report(lambda: gateway, CFG, year=2026, month=1, today=dt.date(2026, 1, 20))

    assert gateway.calls[1] == ("query", dt.date(2025, 12, 31), dt.date(2026, 2, 1), False)


def test_report_matches_the_pure_engine_with_budget_rules_first() -> None:
    gateway = FakeGateway(ROWS, UNDATED)
    today = dt.date(2026, 3, 20)

    report = load_month_report(lambda: gateway, CFG, year=2026, month=3, today=today)

    assert report == _expected(ROWS, 2026, 3, today, undated=2)
    assert report.status == "OK"
    assert [r.rule_id for r in report.rules] == [
        "budget:Casa",
        "caffe",
        "savings:month",
        "savings:year",
    ]
    assert report.undated_count == 2
    assert report.effective_income == Decimal("1200.00")
    assert report.effective_expense == Decimal("352.00")
    # I trasferimenti a cavallo dei bordi (28/02 → 01/03, 31/03 → 01/04) trovano la contropartita
    # grazie al giorno di margine: nessuna anomalia.
    assert all("one_leg_transfer" not in a.codes for a in report.anomalies)


@pytest.mark.parametrize("fail_on", ["open", "budgets", "query", "undated", "negative_budget"])
def test_any_read_error_gives_unknown_with_toml_rules_only(fail_on: str) -> None:
    budgets = {"Casa": Decimal("-1")} if fail_on == "negative_budget" else None
    gateway = FakeGateway(
        ROWS, UNDATED, budgets=budgets, fail_on=None if fail_on == "open" else fail_on
    )
    errors: list[Exception] = []

    def open_gateway() -> FakeGateway:
        if fail_on == "open":
            raise RuntimeError("token-segreto nel messaggio")
        return gateway

    report = load_month_report(
        open_gateway,
        CFG,
        year=2026,
        month=3,
        today=dt.date(2026, 3, 20),
        on_error=errors.append,
    )

    assert report.status == "UNKNOWN"
    assert [r.rule_id for r in report.rules] == ["caffe", "savings:month", "savings:year"]
    assert all(r.state == "UNKNOWN" for r in report.rules)
    assert report.undated_count is None
    assert report.effective_expense is None
    assert len(errors) == 1


def test_read_error_without_on_error_does_not_raise() -> None:
    gateway = FakeGateway(ROWS, UNDATED, fail_on="query")

    report = load_month_report(lambda: gateway, CFG, year=2026, month=3, today=dt.date(2026, 3, 9))

    assert report.status == "UNKNOWN"


def test_month_check_script_uses_the_shared_loader(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    month_check = importlib.import_module("scripts.month_check")
    seen: list[tuple[int, int, dt.date]] = []
    gateway = FakeGateway(ROWS, UNDATED)

    def fake_load(
        open_gateway: Any,
        cfg: FinanceRules,
        *,
        year: int,
        month: int,
        today: dt.date,
        on_error: Any = None,
    ) -> MonthReport:
        seen.append((year, month, today))
        return load_month_report(
            lambda: gateway, cfg, year=year, month=month, today=today, on_error=on_error
        )

    monkeypatch.setattr(month_check, "load_month_report", fake_load)
    monkeypatch.setattr(month_check, "load_finance_rules", lambda *a, **k: CFG)

    code = month_check.main(["--month", "2026-03", "--today", "2026-03-20"])

    assert code == 0
    assert seen == [(2026, 3, dt.date(2026, 3, 20))]
    assert "Report del mese 2026-03" in capsys.readouterr().out


def test_month_check_prints_only_the_error_type(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    month_check = importlib.import_module("scripts.month_check")
    gateway = FakeGateway(ROWS, UNDATED, fail_on="query")

    def fake_load(
        open_gateway: Any,
        cfg: FinanceRules,
        *,
        year: int,
        month: int,
        today: dt.date,
        on_error: Any = None,
    ) -> MonthReport:
        return load_month_report(
            lambda: gateway, cfg, year=year, month=month, today=today, on_error=on_error
        )

    monkeypatch.setattr(month_check, "load_month_report", fake_load)
    monkeypatch.setattr(month_check, "load_finance_rules", lambda *a, **k: CFG)

    code = month_check.main(["--month", "2026-03", "--today", "2026-03-20"])

    captured = capsys.readouterr()
    assert code == 2
    assert "Notion non raggiungibile: RuntimeError" in captured.err
    assert "token-segreto" not in captured.err + captured.out
