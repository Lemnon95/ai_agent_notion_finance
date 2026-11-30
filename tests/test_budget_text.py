"""Passo 7: testo di /budget, divisione dei messaggi e mese di /report (dati inventati)."""

import datetime as dt
import re
from decimal import Decimal

import pytest

from app.analysis.report import AnomalyRow, MonthReport
from app.analysis.rules import RuleResult
from app.budget_text import (
    REPORT_USAGE_TEXT,
    TELEGRAM_MAX_CHARS,
    TRUNCATION_NOTE,
    parse_report_month,
    render_budget_status,
    split_message,
    telegram_length,
)


def rule(
    rule_id: str,
    name: str,
    rule_type: str,
    state: str,
    value: str | None,
    limit: str,
) -> RuleResult:
    return RuleResult(
        rule_id=rule_id,
        name=name,
        type=rule_type,  # type: ignore[arg-type]
        state=state,  # type: ignore[arg-type]
        value=None if value is None else Decimal(value),
        limit=Decimal(limit),
        page_ids=(),
    )


def report(
    *,
    status: str = "OK",
    today: dt.date = dt.date(2026, 11, 20),
    rules: tuple[RuleResult, ...] = (),
    free_savings: str | None = "249.66",
    anomalies: int = 0,
) -> MonthReport:
    ok = status == "OK"
    return MonthReport(
        month="2026-11",
        start=dt.date(2026, 11, 1),
        end=dt.date(2026, 11, 30),
        today=today,
        status=status,  # type: ignore[arg-type]
        totals=None,
        effective_income=Decimal("1000.00") if ok else None,
        effective_expense=Decimal("750.34") if ok else None,
        free_savings=Decimal(free_savings) if ok and free_savings is not None else None,
        adjustments_out=None,
        adjustments_in=None,
        poker_out=None,
        poker_in=None,
        expense_by_category=(),
        rules=rules,
        anomalies=tuple(
            AnomalyRow(page_id=f"p{i}", date=dt.date(2026, 11, 3), name="riga", codes=("x",))
            for i in range(anomalies)
        ),
        undated_count=0 if ok else None,
    )


RULES = (
    rule("budget:Cibo fuori casa", "Cibo fuori casa", "spending_limit", "WARNING", "134", "150"),
    rule("delivery", "Delivery", "count_limit", "VIOLATED", "3", "2"),
    rule("barbiere", "Barbiere", "count_limit", "DISABLED", None, "2"),
    rule("savings:month", "Risparmio minimo mensile", "minimum_savings", "PENDING", "250", "300"),
    rule("savings:year", "Risparmio minimo annuale", "minimum_savings", "PENDING", "1200", "3000"),
)


def test_budget_status_is_compact_with_one_line_per_rule() -> None:
    text = render_budget_status(report(rules=RULES, anomalies=2))

    assert text == (
        "Novembre 2026 (al 20)\n"
        "\n"
        "⚠️ Cibo fuori casa: 134,00€ / 150,00€\n"
        "❌ Delivery: 3 / 2\n"
        "⏸️ Barbiere: — / 2\n"
        "⏳ Risparmio minimo mensile: 250,00€ / almeno 300,00€ (si valuta a fine mese)\n"
        "⏳ Risparmio minimo annuale: 1.200,00€ / almeno 3.000,00€ (si valuta a fine anno)\n"
        "\n"
        "Risparmio libero: 249,66€\n"
        "⚠️ 2 anomalie: dettagli con /report"
    )


def test_budget_status_single_anomaly_and_no_rules() -> None:
    text = render_budget_status(report(anomalies=1, free_savings="0"))

    assert text == (
        "Novembre 2026 (al 20)\n"
        "\n"
        "(nessuna regola configurata)\n"
        "\n"
        "Risparmio libero: 0,00€\n"
        "⚠️ 1 anomalia: dettagli con /report"
    )


def test_budget_status_header_without_day_when_today_is_outside_the_month() -> None:
    text = render_budget_status(report(today=dt.date(2026, 12, 1)))

    assert text.splitlines()[0] == "Novembre 2026"
    assert "anomali" not in text


def test_budget_status_unknown_says_state_is_unknown_without_numbers() -> None:
    unknown_rules = (rule("delivery", "Delivery", "count_limit", "UNKNOWN", None, "2"),)

    text = render_budget_status(report(status="UNKNOWN", rules=unknown_rules))

    assert text == (
        "Novembre 2026 (al 20)\n"
        "\n"
        "❔ Non riesco a leggere i dati da Notion: lo stato del mese è sconosciuto. "
        "Riprova più tardi."
    )


def test_budget_status_keeps_markdown_characters_verbatim() -> None:
    odd = (rule("budget:x", "Cibo_fuori *casa* [1]", "spending_limit", "OK", "1", "2"),)

    text = render_budget_status(report(rules=odd))

    assert "✅ Cibo_fuori *casa* [1]: 1,00€ / 2,00€" in text


def test_telegram_length_counts_utf16_code_units() -> None:
    assert telegram_length("a⚠️🟡") == 5
    assert telegram_length("") == 0


def test_short_text_is_one_message_without_trailing_newline() -> None:
    assert split_message("ciao\nmondo\n") == ["ciao\nmondo"]


def test_long_text_is_split_on_line_boundaries_within_the_limit() -> None:
    lines = [f"riga {i:04d} ⚠️ " + "x" * 50 for i in range(300)]
    text = "\n".join(lines) + "\n"

    parts = split_message(text)

    assert len(parts) > 1
    assert all(0 < telegram_length(part) <= TELEGRAM_MAX_CHARS for part in parts)
    assert "\n".join(parts) == text.rstrip("\n")
    assert all(TRUNCATION_NOTE not in part for part in parts)


def test_a_single_line_longer_than_the_limit_is_cut_on_code_points() -> None:
    line = "🟡" * 3000  # 6000 unita UTF-16

    parts = split_message(line)

    assert len(parts) == 2
    assert all(telegram_length(part) <= TELEGRAM_MAX_CHARS for part in parts)
    assert "".join(parts) == line


def test_too_many_parts_are_truncated_with_an_explicit_note() -> None:
    lines = [f"anomalia {i:03d} " + "y" * 20 for i in range(50)]

    parts = split_message("\n".join(lines), limit=100, max_parts=2)

    assert len(parts) == 2
    assert all(telegram_length(part) <= 100 for part in parts)
    assert parts[-1].endswith(TRUNCATION_NOTE)
    assert "troncato" in TRUNCATION_NOTE
    shown = "\n".join(parts)[: -len(TRUNCATION_NOTE)].rstrip("\n").split("\n")
    assert shown == lines[: len(shown)]
    assert len(shown) < len(lines)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], (2026, 11)),
        (["2026-02"], (2026, 2)),
        (["2025-12"], (2025, 12)),
        ([" 2026-03 "], (2026, 3)),
        (["2026-13"], None),
        (["2026-00"], None),
        (["2026-1"], None),
        (["novembre"], None),
        (["2026-11", "extra"], None),
        (["0000-01"], None),
        (["２０２６-１１"], None),
    ],
)
def test_parse_report_month(args: list[str], expected: tuple[int, int] | None) -> None:
    assert parse_report_month(args, dt.date(2026, 11, 20)) == expected


def test_report_usage_text_shows_an_example() -> None:
    assert "AAAA-MM" in REPORT_USAGE_TEXT
    assert re.search(r"/report \d{4}-\d{2}", REPORT_USAGE_TEXT)


def test_blank_lines_between_long_lines_never_make_an_empty_part() -> None:
    long_line = "z" * TELEGRAM_MAX_CHARS
    text = "intestazione\n" + long_line + "\n\n" + long_line + "\nfine"

    parts = split_message(text)

    assert parts
    assert all(part.strip() for part in parts)
    assert all(telegram_length(part) <= TELEGRAM_MAX_CHARS for part in parts)


def test_only_blank_lines_in_the_middle_are_kept_inside_a_part() -> None:
    assert split_message("a\n\nb") == ["a\n\nb"]


@pytest.mark.parametrize(("limit", "max_parts"), [(10, 5), (4096, 0)])
def test_split_message_rejects_unusable_parameters(limit: int, max_parts: int) -> None:
    with pytest.raises(ValueError):
        split_message("testo", limit=limit, max_parts=max_parts)


def test_budget_status_formats_huge_amounts_accepted_by_the_engine() -> None:
    huge = (
        rule(
            "savings:month",
            "Risparmio minimo mensile",
            "minimum_savings",
            "PENDING",
            "1E+27",
            "1E+27",
        ),
    )

    text = render_budget_status(report(rules=huge))

    assert "Risparmio minimo mensile" in text


def test_blank_only_parts_do_not_count_towards_the_message_cap() -> None:
    long_line = "z" * TELEGRAM_MAX_CHARS
    text = "\n\n".join([long_line] * 4)

    parts = split_message(text)

    assert parts == [long_line] * 4
