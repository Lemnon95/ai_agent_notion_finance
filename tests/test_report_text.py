"""Passo 6b: testo del report mensile (dati inventati)."""

import datetime as dt
from decimal import Decimal

from app.analysis.report import AnomalyRow, MonthReport
from app.analysis.rules import RuleResult
from app.report_text import render_month_report


def _report(status: str = "OK") -> MonthReport:
    ok = status == "OK"
    return MonthReport(
        month="2026-03",
        start=dt.date(2026, 3, 1),
        end=dt.date(2026, 3, 31),
        today=dt.date(2026, 4, 2),
        status=status,  # type: ignore[arg-type]
        totals=None,
        effective_income=Decimal("2020.00") if ok else None,
        effective_expense=Decimal("1005.00") if ok else None,
        free_savings=Decimal("1015.00") if ok else None,
        adjustments_out=Decimal("15.00") if ok else None,
        adjustments_in=Decimal("5.00") if ok else None,
        poker_out=Decimal("50.00") if ok else None,
        poker_in=Decimal("80.00") if ok else None,
        expense_by_category=(("Casa", Decimal("1600.50")),) if ok else (),
        rules=(
            RuleResult(
                rule_id="budget:Casa",
                name="Casa",
                type="spending_limit",
                state="VIOLATED" if ok else "UNKNOWN",
                value=Decimal("1600.50") if ok else None,
                limit=Decimal("550"),
                page_ids=(),
            ),
            RuleResult(
                rule_id="delivery",
                name="Delivery",
                type="count_limit",
                state="OK" if ok else "UNKNOWN",
                value=Decimal("1") if ok else None,
                limit=Decimal("2"),
                page_ids=(),
            ),
        ),
        anomalies=(
            (
                AnomalyRow(
                    page_id="p1",
                    date=dt.date(2026, 3, 5),
                    name="ricarica sisal",
                    codes=("probable_unlabeled_poker",),
                ),
            )
            if ok
            else ()
        ),
        undated_count=2 if ok else None,
    )


def test_text_report_shows_totals_rules_and_anomalies_in_italian() -> None:
    text = render_month_report(_report())

    assert "2026-03" in text
    assert "1.005,00" in text  # spese effettive, formato italiano
    assert "Risparmio libero" in text and "1.015,00" in text
    assert "Casa" in text and "1.600,50" in text and "550,00" in text
    assert "Delivery" in text and "1 / 2" in text  # i conteggi senza euro
    assert "superato" in text.casefold()
    assert "ricarica sisal" in text and "poker" in text.casefold()
    assert "2 righe senza data" in text


def test_unknown_report_says_notion_was_unreachable() -> None:
    text = render_month_report(_report("UNKNOWN"))

    assert "Notion" in text
    assert "sconosciut" in text.casefold()


def test_huge_amounts_render_with_the_default_decimal_context() -> None:
    import dataclasses

    report = dataclasses.replace(_report(), effective_expense=Decimal("1E+27"))

    assert "Spese" in render_month_report(report)
