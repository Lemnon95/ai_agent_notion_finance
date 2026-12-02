# app/envelope_service.py
"""
Lettura da Notion e saldo a oggi delle buste virtuali in corso.

Logica di servizio, senza formattazione: apre un gateway, legge le buste e le righe che possono
muoverle, poi lascia il calcolo al motore puro ``app.analysis.envelopes``. Come il report del mese,
non propaga mai un errore: un problema diventa un ``ReportProblem`` con il motivo (Notion
irraggiungibile, dati non validi, relation non risolte o errore del motore), senza esporre il
messaggio delle eccezioni generiche.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass

from .analysis.envelopes import (
    Envelope,
    EnvelopeReport,
    current_cycles,
    envelope_report,
    sinking_matcher,
)
from .analysis.errors import InvalidDataError
from .analysis.ledger import build_ledger, classify, invalid_codes
from .analysis.records import StoredTx
from .analysis.report import AnomalyRow, ReportProblem
from .finance_rules import FinanceRules
from .month_report_service import ReportGateway, close_gateway


@dataclass(frozen=True)
class EnvelopeItem:
    """Un ciclo in corso con il suo saldo a oggi."""

    envelope: Envelope
    report: EnvelopeReport


@dataclass(frozen=True)
class EnvelopeOverview:
    """Saldo delle buste in corso a ``today``, oppure il problema che lo rende sconosciuto."""

    today: dt.date
    configured: bool
    items: tuple[EnvelopeItem, ...] = ()
    problem: ReportProblem | None = None


def _problem_codes(
    row: StoredTx, cfg: FinanceRules, matcher: Callable[[StoredTx], bool]
) -> tuple[str, ...]:
    """Perche la riga rende i saldi sconosciuti: relation non risolte o riga non valida."""
    if any(row.unresolved_relations.values()):
        return ("unresolved_relations",)
    if classify(row, cfg.ledger, matcher) != "unclassified":
        return ()
    return invalid_codes(row)


def load_envelope_overview(
    open_gateway: Callable[[], ReportGateway],
    cfg: FinanceRules,
    *,
    today: dt.date,
    on_error: Callable[[Exception], None] | None = None,
) -> EnvelopeOverview:
    """
    Legge da Notion le buste in corso e ne calcola il saldo fino a oggi.

    Se la sezione ``[envelopes]`` non ha un ``database_id`` non si apre nemmeno il gateway. Si legge
    una volta sola: le buste, poi una query dalla data saldo piu vecchia fra i cicli in corso (il
    giorno della data saldo incluso) fino a domani, cosi ogni saldo ha tutte le righe che lo muovono
    e i trasferimenti a cavallo non si perdono. Niente budget e nessuna riga senza data. Una riga
    del periodo con relation non risolte o non valida (importo, XOR, nessuna categoria) rende i
    saldi sconosciuti (``incomplete_data`` con le righe da correggere e il motivo);
    ``InvalidDataError`` durante le letture o il calcolo da ``invalid_data`` con il suo messaggio,
    le altre eccezioni delle letture ``unreachable`` senza dettaglio e gli altri errori del motore
    ``engine_error``, mai con il messaggio. In ogni caso ``on_error`` riceve
    l'eccezione, se fornito, e il gateway si chiude sempre, anche in errore.
    """
    if cfg.envelopes_database_id is None:
        return EnvelopeOverview(today, configured=False)

    gateway: ReportGateway | None = None
    try:
        gateway = open_gateway()
        envelopes = gateway.read_envelopes(cfg.envelopes_database_id)
        cycles = current_cycles(envelopes, today)
        if not cycles:
            close_gateway(gateway)
            return EnvelopeOverview(today, configured=True)
        first = min(cycle.initial_date for cycle in cycles)
        read = gateway.query_transactions(first, today + dt.timedelta(days=1))
    except InvalidDataError as exc:
        close_gateway(gateway)
        if on_error is not None:
            on_error(exc)
        return EnvelopeOverview(
            today, configured=True, problem=ReportProblem(kind="invalid_data", detail=str(exc))
        )
    except Exception as exc:  # noqa: BLE001 - il messaggio potrebbe contenere dati
        close_gateway(gateway)
        if on_error is not None:
            on_error(exc)
        return EnvelopeOverview(today, configured=True, problem=ReportProblem(kind="unreachable"))
    close_gateway(gateway)

    # Righe della finestra con relation non risolte o non valide (importo, XOR, nessuna categoria):
    # potrebbero muovere una busta, quindi i saldi sono sconosciuti finche non si correggono.
    window = [row for row in read if row.date is not None and first < row.date <= today]
    try:
        matcher = sinking_matcher(envelopes)
        incomplete = [
            AnomalyRow(page_id=row.page_id, date=row.date, name=row.name, codes=codes)
            for row in window
            if (codes := _problem_codes(row, cfg, matcher))
        ]
    except InvalidDataError as exc:
        if on_error is not None:
            on_error(exc)
        return EnvelopeOverview(
            today, configured=True, problem=ReportProblem(kind="invalid_data", detail=str(exc))
        )
    except Exception as exc:  # noqa: BLE001 - il motore non deve mai rompere il comando
        if on_error is not None:
            on_error(exc)
        return EnvelopeOverview(today, configured=True, problem=ReportProblem(kind="engine_error"))
    if incomplete:
        incomplete.sort(key=lambda item: (item.date or dt.date.min, item.page_id))
        return EnvelopeOverview(
            today,
            configured=True,
            problem=ReportProblem(kind="incomplete_data", rows=tuple(incomplete)),
        )

    try:
        ledger = build_ledger(
            [row for row in read if row.date is not None and row.date <= today],
            cfg.ledger,
            matcher,
        )
        month_start = today.replace(day=1)
        items = tuple(
            EnvelopeItem(
                cycle,
                envelope_report(cycle, envelopes, ledger, start=month_start, end=today),
            )
            for cycle in cycles
        )
    except InvalidDataError as exc:
        if on_error is not None:
            on_error(exc)
        return EnvelopeOverview(
            today, configured=True, problem=ReportProblem(kind="invalid_data", detail=str(exc))
        )
    except Exception as exc:  # noqa: BLE001 - il motore non deve mai rompere il comando
        if on_error is not None:
            on_error(exc)
        return EnvelopeOverview(today, configured=True, problem=ReportProblem(kind="engine_error"))
    return EnvelopeOverview(today, configured=True, items=items)
