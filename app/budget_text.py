# app/budget_text.py
"""
Testi dei comandi Telegram ``/budget`` e ``/report`` e divisione dei messaggi.

Logica pura, senza I/O: formatta un ``MonthReport`` gia costruito, divide un testo nelle parti
accettate da Telegram (misurate in unita UTF-16) e legge il mese richiesto da ``/report``. Nessun
Markdown: i nomi di regole e categorie restano tali e quali.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from decimal import Context, Decimal, localcontext

from .analysis.report import MonthReport
from .analysis.rules import RuleResult
from .report_text import STATE_ICONS, problem_text, rule_line
from .ux import fmt_amount_eur

TELEGRAM_MAX_CHARS = 4096

TRUNCATION_NOTE = "… testo troncato: le righe successive non sono mostrate."

MONTHS_IT = (
    "Gennaio",
    "Febbraio",
    "Marzo",
    "Aprile",
    "Maggio",
    "Giugno",
    "Luglio",
    "Agosto",
    "Settembre",
    "Ottobre",
    "Novembre",
    "Dicembre",
)

_UNKNOWN_TEXT = (
    "❔ Non riesco a leggere i dati da Notion: lo stato del mese è sconosciuto. Riprova più tardi."
)

REPORT_USAGE_TEXT = (
    "⚠️ Mese non valido. Usa /report AAAA-MM, per esempio /report 2026-11, "
    "oppure /report da solo per il mese corrente."
)

_MONTH_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}$")


def telegram_length(text: str) -> int:
    """Lunghezza del testo in unita UTF-16, come la conta Telegram."""
    return len(text.encode("utf-16-le")) // 2


def _chunk_line(line: str, limit: int) -> list[str]:
    """Taglia una riga troppo lunga in pezzi consecutivi, mai a meta di una coppia surrogata."""
    chunks: list[str] = []
    current = ""
    current_len = 0
    for char in line:
        char_len = telegram_length(char)
        if current and current_len + char_len > limit:
            chunks.append(current)
            current = char
            current_len = char_len
        else:
            current += char
            current_len += char_len
    if current:
        chunks.append(current)
    return chunks


def split_message(text: str, limit: int = TELEGRAM_MAX_CHARS, max_parts: int = 5) -> list[str]:
    """
    Divide un testo in parti che Telegram accetta, senza mai superare ``limit`` unita UTF-16.

    Le righe intere vengono impacchettate in ordine; una riga piu lunga del limite viene tagliata in
    pezzi consecutivi, ognuno una parte. Se servirebbero piu di ``max_parts`` parti, restituisce
    esattamente ``max_parts`` parti e l'ultima termina con ``TRUNCATION_NOTE``. Le parti fatte solo
    di righe vuote vengono scartate: Telegram rifiuta i messaggi vuoti.
    """
    # Spazio minimo: la nota di troncamento piu almeno un carattere largo (coppia surrogata).
    if max_parts < 1 or limit < telegram_length(TRUNCATION_NOTE) + 3:
        raise ValueError("split_message: limit o max_parts troppo piccoli")
    parts = [part for part in _split_parts(text, limit, max_parts) if part.strip()]
    return parts


def _split_parts(text: str, limit: int, max_parts: int) -> list[str]:
    """Divisione vera e propria di ``split_message``; puo contenere parti di sole righe vuote."""
    stripped = text.rstrip("\n")
    if not stripped:
        return []
    lines = stripped.split("\n")

    parts: list[str] = []
    # Numero di righe completamente contenute dopo ogni parte (per il troncamento).
    consumed_after: list[int] = []
    current_lines: list[str] = []
    current_len = 0

    for index, line in enumerate(lines):
        line_len = telegram_length(line)
        if line_len > limit:
            if current_lines:
                parts.append("\n".join(current_lines))
                consumed_after.append(index)
                current_lines = []
                current_len = 0
            chunks = _chunk_line(line, limit)
            for chunk_index, chunk in enumerate(chunks):
                parts.append(chunk)
                consumed_after.append(index + 1 if chunk_index == len(chunks) - 1 else index)
            continue
        if not current_lines:
            current_lines = [line]
            current_len = line_len
        elif current_len + 1 + line_len <= limit:
            current_lines.append(line)
            current_len += 1 + line_len
        else:
            parts.append("\n".join(current_lines))
            consumed_after.append(index)
            current_lines = [line]
            current_len = line_len

    if current_lines:
        parts.append("\n".join(current_lines))
        consumed_after.append(len(lines))

    # Le parti di sole righe vuote non si inviano: non contano per il limite di messaggi.
    kept = [(part, consumed) for part, consumed in zip(parts, consumed_after, strict=True)]
    kept = [(part, consumed) for part, consumed in kept if part.strip()]
    parts = [part for part, _ in kept]
    consumed_after = [consumed for _, consumed in kept]

    if len(parts) <= max_parts:
        return parts

    head = parts[: max_parts - 1]
    consumed = consumed_after[max_parts - 2] if max_parts >= 2 else 0
    remaining_lines = lines[consumed:]
    last_budget = limit - telegram_length(TRUNCATION_NOTE) - 1
    last_lines: list[str] = []
    last_len = 0
    for line in remaining_lines:
        line_len = telegram_length(line)
        if line_len > last_budget:
            break
        if not last_lines:
            last_lines = [line]
            last_len = line_len
        elif last_len + 1 + line_len <= last_budget:
            last_lines.append(line)
            last_len += 1 + line_len
        else:
            break

    if last_lines:
        last_part = "\n".join(last_lines) + "\n" + TRUNCATION_NOTE
    else:
        last_part = TRUNCATION_NOTE
    return head + [last_part]


def _money(value: Decimal | None) -> str:
    """Importo in euro, oppure un trattino quando il valore manca."""
    return "—" if value is None else fmt_amount_eur(value)


def _count(value: Decimal | None) -> str:
    """Conteggio intero senza euro, oppure un trattino quando il valore manca."""
    return "—" if value is None else str(int(value))


def _rule_line(result: RuleResult) -> str:
    """Una riga compatta per una regola, con icona di stato e senza note di stato in parole."""
    icon = STATE_ICONS.get(result.state, "❔")
    if result.type == "count_limit":
        detail = f"{_count(result.value)} / {_count(result.limit)}"
    elif result.type == "minimum_savings":
        detail = f"{_money(result.value)} / almeno {fmt_amount_eur(result.limit)}"
    else:
        detail = f"{_money(result.value)} / {fmt_amount_eur(result.limit)}"
    line = f"{icon} {result.name}: {detail}"
    if result.state == "PENDING":
        if result.rule_id == "savings:year":
            line += " (si valuta a fine anno)"
        else:
            line += " (si valuta a fine mese)"
    return line


def render_budget_status(report: MonthReport) -> str:
    """Stato compatto del mese: una riga per regola e il risparmio libero, senza newline finale."""
    # Precisione ampia come in render_month_report: gli importi al tetto del ledger restano
    # formattabili qualunque sia il contesto Decimal di chi chiama.
    with localcontext(Context(prec=100)):
        return _budget_lines(report)


def render_status_line(results: Sequence[RuleResult]) -> str | None:
    """
    Riga di stato delle regole toccate, una per riga e senza newline finale.

    Vuota quando non c'e nessuna regola; il testo segue quello del report (icona, nome, valore /
    limite e stato in parole), in precisione ampia come gli altri testi di budget.
    """
    if not results:
        return None
    with localcontext(Context(prec=100)):
        return "\n".join(rule_line(result) for result in results)


def _budget_lines(report: MonthReport) -> str:
    month_name = MONTHS_IT[report.start.month - 1]
    header = f"{month_name} {report.start.year}"
    if report.start <= report.today <= report.end:
        header += f" (al {report.today.day})"

    lines = [header, ""]
    if report.status == "UNKNOWN":
        if report.problem is None or report.problem.kind == "unreachable":
            lines.append(_UNKNOWN_TEXT)
        else:
            text = "❔ " + problem_text(report.problem)
            if report.problem.kind == "incomplete_data":
                text += " Dettagli con /report."
            lines.append(text)
        lines.extend(_undated_lines(report))
        return "\n".join(lines)

    if report.rules:
        lines.extend(_rule_line(result) for result in report.rules)
    else:
        lines.append("(nessuna regola configurata)")

    lines.extend(["", f"Risparmio libero: {_money(report.free_savings)}"])

    if report.anomalies:
        count = len(report.anomalies)
        noun = "anomalia" if count == 1 else "anomalie"
        lines.append(f"⚠️ {count} {noun}: dettagli con /report")

    lines.extend(_undated_lines(report))
    return "\n".join(lines)


def _undated_lines(report: MonthReport) -> list[str]:
    """Righe senza data (anche con stato sconosciuto, se il conteggio e disponibile)."""
    if not report.undated_count:
        return []
    rows = "riga" if report.undated_count == 1 else "righe"
    return [f"⚠️ {report.undated_count} {rows} senza data: dettagli con /report"]


def parse_report_month(args: Sequence[str], today: dt.date) -> tuple[int, int] | None:
    """Legge il mese di ``/report``: senza argomenti il mese corrente, altrimenti ``AAAA-MM``."""
    if not args:
        return today.year, today.month
    if len(args) != 1:
        return None
    value = args[0].strip()
    if not _MONTH_PATTERN.match(value):
        return None
    year, month = int(value[:4]), int(value[5:])
    if not 2000 <= year <= 2100:
        return None
    if not 1 <= month <= 12:
        return None
    return year, month
