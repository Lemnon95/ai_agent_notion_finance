# app/report_text.py
"""
Testo semplice del report mensile, in italiano.

Trasforma un ``MonthReport`` gia costruito in un testo leggibile da terminale o da Telegram: nessun
Markdown, nessun I/O e nessuna chiamata a Notion o LLM. Gli importi passano da ``fmt_amount_eur``
e le date da ``fmt_date``; i conteggi restano interi senza euro.
"""
from __future__ import annotations

from decimal import Context, Decimal, localcontext

from .analysis.envelopes import EnvelopeFlag, EnvelopeReport
from .analysis.report import AnomalyRow, MonthReport, ReportProblem
from .analysis.rules import RuleResult
from .ux import fmt_amount_eur, fmt_date

STATE_ICONS = {
    "OK": "✅",
    "WARNING": "⚠️",
    "LIMIT_REACHED": "🟡",
    "VIOLATED": "❌",
    "PENDING": "⏳",
    "UNKNOWN": "❔",
    "DISABLED": "⏸️",
}

STATE_WORDS = {
    "OK": "ok",
    "WARNING": "attenzione",
    "LIMIT_REACHED": "limite raggiunto",
    "VIOLATED": "superato",
    "PENDING": "in attesa, periodo in corso",
    "UNKNOWN": "sconosciuto",
    "DISABLED": "disattivata",
}

CODE_LABELS = {
    "missing_amount": "importo mancante",
    "invalid_amount": "importo non valido",
    "xor_violation": "entrata e uscita insieme",
    "no_category": "senza categoria",
    "no_account": "senza conto",
    "unresolved_relations": "relation non risolte",
    "missing_date": "senza data",
    "one_leg_transfer": "trasferimento senza contropartita",
    "probable_unlabeled_poker": "probabile poker non etichettato",
    "ambiguous_envelope": "collegata a più buste",
    "multiple_accounts": "collegata a più conti",
    "missing_name": "nome mancante",
}

# Motivo di una riga da correggere quando il report e sconosciuto: per le relation non risolte una
# frase per l'utente al posto del codice tecnico.
PROBLEM_LABELS = {**CODE_LABELS, "unresolved_relations": "categoria o conto non riconosciuti"}
_UNRESOLVED_ONLY = ("unresolved_relations",)
NO_NAME = "(senza nome)"

ENVELOPE_FLAG_WORDS: dict[EnvelopeFlag, str] = {
    "uncovered": "scoperta",
    "to_rebase": "da ribasare",
    "closed": "ciclo chiuso",
}

# Procedura di ribasamento (blocco envelope-cycles): mostrata quando una busta e da ribasare.
REBASE_HINT = (
    "Per ribasare una busta: in Notion scrivi la data del ribasamento in «Chiusa il» sulla riga "
    "attuale e crea una nuova riga con lo stesso nome, quella data in «Data saldo iniziale» e il "
    "saldo di quel giorno in «Saldo iniziale» (più nuova scadenza e importo previsto)."
)


def _money(value: Decimal | None) -> str:
    """Importo in formato italiano; il valore assente diventa un trattino."""
    return "—" if value is None else fmt_amount_eur(value)


def _count(value: Decimal | None) -> str:
    """Conteggio intero senza euro; il valore assente diventa un trattino."""
    return "—" if value is None else str(int(value))


def rule_line(result: RuleResult) -> str:
    """Una regola con icona, nome, valore / limite e stato in parole."""
    icon = STATE_ICONS.get(result.state, "❔")
    state_word = STATE_WORDS.get(result.state, result.state.casefold())
    if result.type == "count_limit":
        detail = f"{_count(result.value)} / {_count(result.limit)}"
    elif result.type == "minimum_savings":
        detail = f"{_money(result.value)} / almeno {fmt_amount_eur(result.limit)}"
    else:
        detail = f"{_money(result.value)} / {fmt_amount_eur(result.limit)}"
    return f"{icon} {result.name}: {detail} — {state_word}"


def _envelope_line(envelope: EnvelopeReport) -> str:
    """Una busta con icona di stato, saldo, movimenti del mese e stato in parole."""
    if "uncovered" in envelope.flags:
        icon = "❌"
    elif "to_rebase" in envelope.flags:
        icon = "⚠️"
    elif "closed" in envelope.flags:
        icon = "🔒"
    else:
        icon = "✅"
    state = ", ".join(ENVELOPE_FLAG_WORDS[flag] for flag in envelope.flags) or "ok"
    notes = ["bankroll"] if envelope.kind == "bankroll" else []
    if envelope.closed_on is not None:
        notes.append(f"chiusa il {fmt_date(envelope.closed_on)}")
    label = f"{envelope.name} ({', '.join(notes)})" if notes else envelope.name
    if envelope.kind == "bankroll":
        movements = (
            f"uscite {fmt_amount_eur(envelope.month_out)}, "
            f"entrate {fmt_amount_eur(envelope.month_in)}"
        )
        return (
            f"{icon} {label}: saldo {fmt_amount_eur(envelope.balance)} "
            f"— nel mese: {movements} — {state}"
        )
    movements = (
        f"quota {fmt_amount_eur(envelope.month_quota)}, "
        f"pagamenti {fmt_amount_eur(envelope.month_out)}, "
        f"rimborsi {fmt_amount_eur(envelope.month_in)}"
    )
    return (
        f"{icon} {label}: saldo {fmt_amount_eur(envelope.balance)} "
        f"— quota {_money(envelope.quota)} al mese; nel mese: {movements} — {state}"
    )


def _header(report: MonthReport) -> list[str]:
    return [
        f"Report del mese {report.month}",
        f"Aggiornato al {fmt_date(report.today)}",
    ]


def row_name(name: str) -> str:
    """Nome della riga da mostrare: un segnaposto se in Notion e vuoto."""
    return name if name.strip() else NO_NAME


def incomplete_summary(rows: tuple[AnomalyRow, ...]) -> str:
    """
    Quanti movimenti vanno corretti: con sole relation non risolte la frase di sempre, altrimenti
    una frase generica (il motivo di ogni riga compare nell'elenco).
    """
    count = len(rows)
    noun = "movimento" if count == 1 else "movimenti"
    if all(row.codes == _UNRESOLVED_ONLY for row in rows):
        return f"{count} {noun} con categoria o conto non riconosciuti in Notion"
    return f"{count} {noun} da correggere in Notion"


def problem_row_lines(rows: tuple[AnomalyRow, ...]) -> list[str]:
    """Una riga per movimento da correggere: data, nome e (se non solo relation) il motivo."""
    with_reasons = any(row.codes != _UNRESOLVED_ONLY for row in rows)
    lines: list[str] = []
    for row in rows:
        date_text = "senza data" if row.date is None else fmt_date(row.date)
        line = f"{date_text} — {row_name(row.name)}"
        if with_reasons:
            line += " — " + ", ".join(PROBLEM_LABELS.get(code, code) for code in row.codes)
        lines.append(line)
    return lines


def undated_line(count: int | None) -> str | None:
    """Righe senza data, mai attribuite al mese; ``None`` se non ce ne sono o non si sa."""
    if not count:
        return None
    if count == 1:
        return "1 riga senza data (non attribuita al mese)"
    return f"{count} righe senza data (non attribuite al mese)"


def problem_text(problem: ReportProblem | None) -> str:
    """Una frase che spiega perche il report e ``UNKNOWN``, senza icona."""
    if problem is None or problem.kind == "unreachable":
        return "Notion non è raggiungibile: lo stato del mese è sconosciuto."
    if problem.kind == "invalid_data":
        return (
            f"Dati in Notion non validi: {problem.detail}. "
            "Lo stato del mese è sconosciuto finché non vengono corretti."
        )
    if problem.kind == "incomplete_data":
        return (
            f"Dati incompleti: {incomplete_summary(problem.rows)}. "
            "Lo stato del mese è sconosciuto finché non vengono corretti."
        )
    return "Errore nel calcolo del report: lo stato del mese è sconosciuto."


def _unknown_lines(report: MonthReport) -> list[str]:
    """Stato sconosciuto con il motivo, le eventuali righe da correggere e le sole regole."""
    lines = _header(report)
    lines.extend(["", problem_text(report.problem)])
    if report.problem is not None and report.problem.kind == "incomplete_data":
        lines.append("Movimenti da correggere in Notion:")
        lines.extend(problem_row_lines(report.problem.rows))
    lines.append("Regole:")
    if report.rules:
        lines.extend(rule_line(result) for result in report.rules)
    else:
        lines.append("(nessuna regola)")
    undated = undated_line(report.undated_count)
    if undated is not None:
        lines.extend(["", undated])
    return lines


def _ok_lines(report: MonthReport) -> list[str]:
    lines = _header(report)
    lines.extend(
        [
            "",
            f"Entrate effettive: {_money(report.effective_income)}",
            f"Spese effettive: {_money(report.effective_expense)}",
            f"Risparmio libero: {_money(report.free_savings)}",
        ]
    )
    if report.envelopes:
        lines.append(f"Quote buste del mese: {_money(report.envelope_quotas)}")
    lines.extend(
        [
            f"Rettifiche (uscite): {_money(report.adjustments_out)}",
            f"Rettifiche (entrate): {_money(report.adjustments_in)}",
            f"Poker (uscite): {_money(report.poker_out)}",
            f"Poker (entrate): {_money(report.poker_in)}",
            "",
            "Regole:",
        ]
    )
    if report.rules:
        lines.extend(rule_line(result) for result in report.rules)
    else:
        lines.append("(nessuna regola)")

    if report.envelopes:
        lines.extend(["", "Buste:"])
        lines.extend(_envelope_line(envelope) for envelope in report.envelopes)
        if any("to_rebase" in envelope.flags for envelope in report.envelopes):
            lines.append(REBASE_HINT)

    lines.extend(["", "Spese per categoria:"])
    if report.expense_by_category:
        lines.extend(
            f"{category}: {fmt_amount_eur(amount)}"
            for category, amount in report.expense_by_category
        )
    else:
        lines.append("(nessuna spesa)")

    lines.extend(["", f"Anomalie ({len(report.anomalies)}):"])
    for anomaly in report.anomalies:
        date_text = "senza data" if anomaly.date is None else fmt_date(anomaly.date)
        codes_text = ", ".join(CODE_LABELS.get(code, code) for code in anomaly.codes)
        lines.append(f"{date_text} — {row_name(anomaly.name)} — {codes_text}")

    undated = undated_line(report.undated_count)
    if undated is not None:
        lines.extend(["", undated])
    return lines


def render_month_report(report: MonthReport) -> str:
    """Testo semplice del report: mese, aggiornamento, conti, regole, categorie e anomalie."""
    # Precisione ampia per formattare anche gli importi al tetto del ledger senza InvalidOperation,
    # qualunque sia il contesto Decimal impostato da chi chiama.
    with localcontext(Context(prec=100)):
        if report.status == "UNKNOWN":
            lines = _unknown_lines(report)
        else:
            lines = _ok_lines(report)
        return "\n".join(lines) + "\n"
