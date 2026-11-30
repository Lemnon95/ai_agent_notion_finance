#!/usr/bin/env python3
"""
Stato del mese secondo FinanceGuardian (sola lettura).

Legge Notion reale, costruisce il ``MonthReport`` con lo stesso motore puro usato dal bot e ne
stampa il testo (o il JSON con ``--json``). Non scrive nulla su Notion: serve a confrontare a mano
il report con l'analisi reale dell'utente. Se Notion non risponde il report e ``UNKNOWN``, mai OK.
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import sys
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.analysis.records import StoredTx
from app.analysis.report import MonthReport, build_month_report
from app.analysis.rules import Rule, category_budget_rules
from app.finance_rules import DEFAULT_RULES_PATH, FinanceRules, load_finance_rules
from app.report_text import render_month_report

_MONTH_FORMAT = "%Y-%m"
_ROME = ZoneInfo("Europe/Rome")


def _parse_month(value: str) -> tuple[int, int]:
    """Legge ``YYYY-MM`` e restituisce anno e mese."""
    try:
        parsed = dt.datetime.strptime(value, _MONTH_FORMAT)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"mese non valido: {value!r} (atteso YYYY-MM)") from exc
    return parsed.year, parsed.month


def _parse_date(value: str) -> dt.date:
    """Legge una data ISO ``YYYY-MM-DD``."""
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"data non valida: {value!r} (attesa YYYY-MM-DD)") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stato del mese da Notion (sola lettura, non scrive)."
    )
    parser.add_argument(
        "--month",
        type=_parse_month,
        default=None,
        metavar="YYYY-MM",
        help="Mese da analizzare (default: mese corrente).",
    )
    parser.add_argument(
        "--today",
        type=_parse_date,
        default=None,
        metavar="YYYY-MM-DD",
        help="Data di riferimento per gli stati (default: oggi).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Stampa il report come JSON invece che come testo.",
    )
    return parser


def _month_bounds(year: int, month: int) -> tuple[dt.date, dt.date]:
    start = dt.date(year, month, 1)
    end = dt.date(year, month, calendar.monthrange(year, month)[1])
    return start, end


def _rules_from_budgets(budgets: dict[str, Decimal], cfg: FinanceRules) -> tuple[Rule, ...]:
    return category_budget_rules(
        budgets,
        ignore=cfg.ignore_budget_categories,
        legacy=cfg.ledger.legacy_categories,
    )


def _load_lines(
    start: dt.date, end: dt.date
) -> tuple[dict[str, Decimal], list[StoredTx], list[StoredTx], int]:
    """
    Legge da Notion le righe del mese, quelle da inizio anno e il conteggio senza data.

    Le righe del mese vengono lette con un giorno di margine ai bordi, cosi un trasferimento a
    cavallo del mese trova la sua contropartita; il report conta solo le righe del mese. L'import
    del gateway (che carica ``.env``) sta qui dentro, nel ``try`` del chiamante.
    """
    from app.notion_gateway import NotionGateway

    gateway = NotionGateway()
    budgets = gateway.read_category_budgets()
    # Una sola lettura per mese e anno, cosi i due insiemi sono coerenti fra loro.
    first = min(dt.date(start.year, 1, 1), start - dt.timedelta(days=1))
    all_rows = gateway.query_transactions(first, end + dt.timedelta(days=1))
    margin_start = start - dt.timedelta(days=1)
    rows = [r for r in all_rows if r.date is not None and margin_start <= r.date]
    ytd_rows = [r for r in all_rows if r.date is not None and r.date.year == start.year]
    undated_rows = gateway.query_transactions(
        dt.date(1900, 1, 1), dt.date(1900, 1, 1), include_undated=True
    )
    undated_count = sum(1 for row in undated_rows if row.date is None)
    return budgets, rows, ytd_rows, undated_count


def _build(
    *,
    year: int,
    month: int,
    rows: list[StoredTx] | None,
    ytd_rows: list[StoredTx] | None,
    undated_count: int | None,
    rules: tuple[Rule, ...],
    cfg: FinanceRules,
    today: dt.date,
) -> MonthReport:
    return build_month_report(
        year=year,
        month=month,
        rows=rows,
        ytd_rows=ytd_rows,
        undated_count=undated_count,
        ledger_config=cfg.ledger,
        rules=rules,
        tags=cfg.tags,
        exclusions=cfg.budget_exclusions,
        poker_hints=cfg.poker_hints,
        review_exclude=cfg.review_exclude,
        ignore_categories=cfg.ignore_budget_categories,
        today=today,
    )


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    today: dt.date = args.today or dt.datetime.now(_ROME).date()
    if args.month is None:
        year, month = today.year, today.month
    else:
        year, month = args.month
    start, end = _month_bounds(year, month)

    try:
        cfg = load_finance_rules()
    except (FileNotFoundError, ValueError) as exc:
        # Mai il percorso assoluto ne i valori respinti: solo il messaggio, con il nome del file.
        message = str(exc).replace(str(DEFAULT_RULES_PATH), DEFAULT_RULES_PATH.name)
        print(f"Configurazione delle regole non valida: {message}", file=sys.stderr)
        return 1

    rows: list[StoredTx] | None = None
    ytd_rows: list[StoredTx] | None = None
    undated_count: int | None = None
    rules: tuple[Rule, ...] = cfg.rules
    try:
        budgets, rows, ytd_rows, undated_count = _load_lines(start, end)
        rules = _rules_from_budgets(budgets, cfg) + cfg.rules
    except ValidationError as exc:
        # Solo i nomi dei campi: il messaggio Pydantic potrebbe contenere valori di .env.
        print("Configurazione .env non valida:", file=sys.stderr)
        for error in exc.errors():
            print(" - " + ".".join(str(part) for part in error["loc"]), file=sys.stderr)
        rows = None
        ytd_rows = None
        undated_count = None
        rules = cfg.rules
    except Exception as exc:  # noqa: BLE001 - il messaggio potrebbe contenere dati: solo il tipo
        print(f"Notion non raggiungibile: {type(exc).__name__}", file=sys.stderr)
        rows = None
        ytd_rows = None
        undated_count = None
        rules = cfg.rules

    report = _build(
        year=year,
        month=month,
        rows=rows,
        ytd_rows=ytd_rows,
        undated_count=undated_count,
        rules=rules,
        cfg=cfg,
        today=today,
    )

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_month_report(report), end="")

    return 0 if report.status == "OK" else 2


if __name__ == "__main__":
    sys.exit(main())
