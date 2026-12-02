# app/envelope_text.py
"""
Testo semplice del comando ``/accantonamenti`` e della riga di stato di un pagamento di busta.

Nessun Markdown, nessun I/O e nessuna chiamata a Notion o LLM: trasforma un ``EnvelopeOverview`` o
un ``EnvelopeReport`` gia calcolati in testo italiano. Gli importi passano da ``fmt_amount_eur`` e
le date da ``fmt_date``; il contesto decimale e ampio per formattare qualunque importo del motore.
"""
from __future__ import annotations

from decimal import Context, localcontext

from .analysis.envelopes import EnvelopeReport
from .budget_text import MONTHS_IT
from .envelope_service import EnvelopeItem, EnvelopeOverview
from .report_text import CODE_LABELS, ENVELOPE_FLAG_WORDS, REBASE_HINT
from .ux import fmt_amount_eur, fmt_date

ENVELOPES_NOT_CONFIGURED_TEXT = (
    "ℹ️ Le buste non sono configurate: aggiungi la sezione [envelopes] con database_id in "
    "config/finance_rules.toml."
)


def _icon(report: EnvelopeReport) -> str:
    if "uncovered" in report.flags:
        return "❌"
    if "to_rebase" in report.flags:
        return "⚠️"
    return "✅"


def _state(report: EnvelopeReport) -> str:
    words = ", ".join(ENVELOPE_FLAG_WORDS[flag] for flag in report.flags)
    return f" — {words}" if words else ""


def _sinking_lines(item: EnvelopeItem) -> list[str]:
    report = item.report
    assert report.quota is not None
    quota = (
        "quota ferma dopo la scadenza"
        if "to_rebase" in report.flags
        else f"quota {fmt_amount_eur(report.quota)} al mese"
    )
    if report.due_date is None or item.envelope.target_amount is None:
        due = "senza scadenza"
    else:
        due = (
            f"scadenza {fmt_date(report.due_date)}, "
            f"previsti {fmt_amount_eur(item.envelope.target_amount)}"
        )
    return [
        f"{_icon(report)} {report.name}: {fmt_amount_eur(report.balance)}{_state(report)}",
        f"   {quota} · {due}",
    ]


def _item_lines(item: EnvelopeItem) -> list[str]:
    report = item.report
    if report.kind == "bankroll":
        return [
            f"{_icon(report)} {report.name} (bankroll): "
            f"{fmt_amount_eur(report.balance)}{_state(report)}"
        ]
    return _sinking_lines(item)


def _problem_lines(overview: EnvelopeOverview) -> list[str]:
    problem = overview.problem
    assert problem is not None
    if problem.kind == "invalid_data":
        return [
            f"❔ Dati in Notion non validi: {problem.detail}. "
            "I saldi delle buste sono sconosciuti finché non vengono corretti."
        ]
    if problem.kind == "incomplete_data":
        count = len(problem.rows)
        one = count == 1
        noun = "movimento" if one else "movimenti"
        if all(row.codes == ("unresolved_relations",) for row in problem.rows):
            what = "con categoria o conto non riconosciuti in Notion"
        elif one:
            what = "non valido o non riconosciuto in Notion che può toccare una busta"
        else:
            what = "non validi o non riconosciuti in Notion che possono toccare una busta"
        lines = [
            f"❔ Dati incompleti: {count} {noun} {what}. "
            "I saldi delle buste sono sconosciuti finché non vengono corretti.",
            "Movimenti da correggere in Notion:",
        ]
        for row in problem.rows:
            date_text = "senza data" if row.date is None else fmt_date(row.date)
            reasons = ", ".join(CODE_LABELS.get(code, code) for code in row.codes)
            lines.append(f"{date_text} — {row.name}" + (f" — {reasons}" if reasons else ""))
        return lines
    if problem.kind == "engine_error":
        return ["❔ Errore nel calcolo delle buste: i saldi sono sconosciuti."]
    return [
        "❔ Notion non è raggiungibile: i saldi delle buste sono sconosciuti. Riprova più tardi."
    ]


def render_envelope_overview(overview: EnvelopeOverview) -> str:
    """Testo semplice del comando: saldo di ogni busta in corso, oppure il motivo del problema."""
    if not overview.configured:
        return ENVELOPES_NOT_CONFIGURED_TEXT
    with localcontext(Context(prec=100)):
        lines = [f"✉️ Accantonamenti al {fmt_date(overview.today)}", ""]
        if overview.problem is not None:
            lines.extend(_problem_lines(overview))
            return "\n".join(lines)
        if not overview.items:
            lines.append("Nessuna busta in corso.")
            return "\n".join(lines)
        for item in overview.items:
            lines.extend(_item_lines(item))
        lines.extend(
            [
                "",
                f"Saldi con la quota di {MONTHS_IT[overview.today.month - 1].lower()} "
                "e i movimenti fino a oggi.",
            ]
        )
        if any("to_rebase" in item.report.flags for item in overview.items):
            lines.append(REBASE_HINT)
        return "\n".join(lines)


def render_envelope_payment(report: EnvelopeReport) -> str:
    """Riga di stato di un pagamento collegato a una busta: saldo dopo il pagamento."""
    with localcontext(Context(prec=100)):
        lines = [f"✉️ {report.name}: saldo {fmt_amount_eur(report.balance)} dopo questo pagamento"]
        if "uncovered" in report.flags:
            lines.append("❌ Busta scoperta: il saldo è sotto zero.")
        return "\n".join(lines)
