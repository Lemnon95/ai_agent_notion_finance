"""Passo 6b: testo del report mensile (dati inventati)."""

import datetime as dt
from decimal import Decimal

import pytest

from app.analysis.envelopes import EnvelopeReport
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


# ---------- buste virtuali (passo 9) ----------


def _envelope(**kw: object) -> EnvelopeReport:
    params: dict[str, object] = dict(
        page_id="env-1",
        name="Revisione caldaia",
        kind="accantonamento",
        initial_balance=Decimal("50.00"),
        initial_date=dt.date(2026, 1, 31),
        due_date=dt.date(2026, 5, 31),
        quota=Decimal("50.00"),
        month_quota=Decimal("50.00"),
        accrued=Decimal("100.00"),
        paid_out=Decimal("80.00"),
        paid_in=Decimal("0.00"),
        month_out=Decimal("60.00"),
        month_in=Decimal("5.00"),
        balance=Decimal("1070.00"),
        flags=(),
        page_ids=("p1",),
    )
    params.update(kw)
    return EnvelopeReport(**params)  # type: ignore[arg-type]


def _with_envelopes(*envelopes: EnvelopeReport) -> MonthReport:
    import dataclasses

    return dataclasses.replace(_report(), envelopes=envelopes, envelope_quotas=Decimal("1050.00"))


def test_envelopes_section_shows_quota_month_movements_and_balance() -> None:
    gioco = _envelope(
        page_id="env-2",
        name="Gioco Online",
        kind="bankroll",
        due_date=None,
        quota=None,
        month_quota=Decimal("0.00"),
        accrued=Decimal("0.00"),
        month_out=Decimal("10.00"),
        month_in=Decimal("50.00"),
        balance=Decimal("120.00"),
    )
    text = render_month_report(_with_envelopes(gioco, _envelope()))
    lines = text.splitlines()

    assert "Quote buste del mese: 1.050,00€" in lines
    assert "Buste:" in lines
    assert (
        "✅ Revisione caldaia: saldo 1.070,00€ — quota 50,00€ al mese; nel mese: quota "
        "50,00€, pagamenti 60,00€, rimborsi 5,00€ — ok"
    ) in lines
    assert (
        "✅ Gioco Online (bankroll): saldo 120,00€ — nel mese: uscite 10,00€, entrate 50,00€ — ok"
    ) in lines
    assert lines.index("Buste:") < lines.index("Spese per categoria:")


@pytest.mark.parametrize(
    ("flags", "icon", "words"),
    [
        (("uncovered",), "❌", "scoperta"),
        (("to_rebase",), "⚠️", "da ribasare"),
        (("uncovered", "to_rebase"), "❌", "scoperta, da ribasare"),
    ],
)
def test_envelope_flags_are_shown_in_italian(flags: tuple[str, ...], icon: str, words: str) -> None:
    text = render_month_report(_with_envelopes(_envelope(flags=flags, balance=Decimal("-3.00"))))
    line = next(line for line in text.splitlines() if "Revisione caldaia" in line)

    assert line.startswith(icon + " ")
    assert line.endswith(" — " + words)
    assert "saldo -3,00€" in line


def test_report_without_envelopes_has_no_envelope_lines() -> None:
    text = render_month_report(_report())

    assert "Buste" not in text
    assert "Quote buste" not in text


def test_ambiguous_envelope_anomaly_has_an_italian_label() -> None:
    import dataclasses

    report = dataclasses.replace(
        _report(),
        anomalies=(
            AnomalyRow(
                page_id="p9",
                date=dt.date(2026, 3, 5),
                name="tassa rifiuti",
                codes=("ambiguous_envelope",),
            ),
        ),
    )

    assert "05/03/2026 — tassa rifiuti — collegata a più buste" in render_month_report(report)
