#!/usr/bin/env python3
"""
Stato del mese secondo FinanceGuardian (sola lettura).

Legge Notion reale, costruisce il ``MonthReport`` con lo stesso motore puro usato dal bot e ne
stampa il testo (o il JSON con ``--json``). Non scrive nulla su Notion: serve a confrontare a mano
il report con l'analisi reale dell'utente. Se Notion non risponde il report e ``UNKNOWN``, mai OK.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Sequence
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.analysis.report import MonthReport
from app.finance_rules import DEFAULT_RULES_PATH, load_finance_rules
from app.month_report_service import ReportGateway, load_month_report
from app.report_text import render_month_report

_MONTH_FORMAT = "%Y-%m"
_ROME = ZoneInfo("Europe/Rome")


def _parse_month(value: str) -> tuple[int, int]:
    """Legge ``YYYY-MM`` e restituisce anno e mese."""
    try:
        parsed = dt.datetime.strptime(value, _MONTH_FORMAT)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"mese non valido: {value!r} (atteso YYYY-MM)") from exc
    # Stesso intervallo di /report: evita date non rappresentabili ai margini della lettura.
    if not 2000 <= parsed.year <= 2100:
        raise argparse.ArgumentTypeError(f"anno fuori intervallo 2000-2100: {value!r}")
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


def _open_gateway() -> ReportGateway:
    """Apre il gateway Notion reale (l'import carica ``.env``), solo quando serve."""
    from app.notion_gateway import NotionGateway

    return NotionGateway()


def _print_problem(report: MonthReport, errors: Sequence[Exception]) -> None:
    """Scrive su stderr il motivo del report senza percorsi, valori o messaggi sensibili."""
    validation_errors = [exc for exc in errors if isinstance(exc, ValidationError)]
    if validation_errors:
        # Solo i nomi dei campi: il messaggio Pydantic potrebbe contenere valori di .env.
        for exc in validation_errors:
            print("Configurazione .env non valida:", file=sys.stderr)
            for error in exc.errors():
                print(" - " + ".".join(str(part) for part in error["loc"]), file=sys.stderr)
        return

    problem = report.problem
    if problem is None:
        return
    if problem.kind == "invalid_data":
        print(f"Dati in Notion non validi: {problem.detail}", file=sys.stderr)
    elif problem.kind == "engine_error":
        name = type(errors[-1]).__name__ if errors else "Exception"
        print(f"Errore nel calcolo del report: {name}", file=sys.stderr)
    elif problem.kind == "unreachable" and errors:
        # Solo il tipo: il messaggio potrebbe contenere valori sensibili.
        print(f"Notion non raggiungibile: {type(errors[-1]).__name__}", file=sys.stderr)
    # incomplete_data: nessuna riga, il testo su stdout spiega quali movimenti correggere.


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    today: dt.date = args.today or dt.datetime.now(_ROME).date()
    if args.month is None:
        year, month = today.year, today.month
    else:
        year, month = args.month
    # Anche il mese ricavato da --today deve stare nell'intervallo di --month.
    if not 2000 <= year <= 2100:
        parser.error(f"anno fuori intervallo 2000-2100: {year}")

    try:
        cfg = load_finance_rules()
    except (FileNotFoundError, ValueError) as exc:
        # Mai il percorso assoluto ne i valori respinti: solo il messaggio, con il nome del file.
        message = str(exc).replace(str(DEFAULT_RULES_PATH), DEFAULT_RULES_PATH.name)
        print(f"Configurazione delle regole non valida: {message}", file=sys.stderr)
        return 1

    errors: list[Exception] = []
    report = load_month_report(
        _open_gateway, cfg, year=year, month=month, today=today, on_error=errors.append
    )
    _print_problem(report, errors)

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_month_report(report), end="")

    return 0 if report.status == "OK" else 2


if __name__ == "__main__":
    sys.exit(main())
