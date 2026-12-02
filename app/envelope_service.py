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
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .analysis.envelopes import (
    Envelope,
    EnvelopeReport,
    current_cycles,
    envelope_report,
    sinking_matcher,
)
from .analysis.errors import InvalidDataError
from .analysis.ledger import build_ledger, classify
from .analysis.records import StoredTx
from .analysis.report import AnomalyRow, ReportProblem
from .analysis.rules import contains_word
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
    del periodo con relation non risolte, o non valida e tale da poter toccare una busta in corso,
    rende i saldi sconosciuti (``incomplete_data`` con le righe da correggere);
    ``InvalidDataError`` durante le letture o il calcolo da ``invalid_data`` con il suo messaggio,
    le altre eccezioni delle letture ``unreachable`` senza dettaglio e gli altri errori del motore
    ``engine_error``, mai con il messaggio. In ogni caso ``on_error`` riceve l'eccezione, se
    fornito, e il gateway si chiude sempre, anche in errore.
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

    incomplete = _problem_rows(read, cycles, envelopes, cfg, first=first, today=today)
    if incomplete:
        return EnvelopeOverview(
            today,
            configured=True,
            problem=ReportProblem(kind="incomplete_data", rows=tuple(incomplete)),
        )

    try:
        matcher = sinking_matcher(envelopes)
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


# Codici che spiegano perche una riga non entra nei conti (etichette in ``report_text``).
_PROBLEM_CODES = (
    "missing_amount",
    "invalid_amount",
    "xor_violation",
    "no_category",
    "unresolved_relations",
)


def _may_touch(row: StoredTx, cycles: Sequence[Envelope], poker_category: str) -> bool:
    """Vero se una riga non classificabile potrebbe muovere uno dei cicli in corso."""
    for cycle in cycles:
        if row.date is None or row.date <= cycle.initial_date:
            continue
        if cycle.kind == "bankroll":
            if poker_category in (row.outcome_categories + row.income_categories):
                return True
        elif any(contains_word(row.name, keyword) for keyword in cycle.keywords):
            return True
    return False


def _problem_rows(
    read: Sequence[StoredTx],
    cycles: Sequence[Envelope],
    envelopes: Sequence[Envelope],
    cfg: FinanceRules,
    *,
    first: dt.date,
    today: dt.date,
) -> list[AnomalyRow]:
    """
    Righe che rendono i saldi sconosciuti, ordinate per data e ``page_id``.

    Ogni riga del periodo con relation non risolte (potrebbe essere di qualunque busta) e ogni riga
    non classificabile (importo mancante o non valido, XOR, nessuna categoria) che potrebbe toccare
    un ciclo in corso: parola chiave di un accantonamento o categoria Poker per il bankroll, con
    data dopo la data saldo del ciclo. Le altre righe non valide non muovono nessuna busta.
    """
    matcher = sinking_matcher(envelopes)
    found: list[AnomalyRow] = []
    for row in read:
        if row.date is None or not first < row.date <= today:
            continue
        unresolved = any(row.unresolved_relations.values())
        invalid = classify(row, cfg.ledger, matcher) == "unclassified" and _may_touch(
            row, cycles, cfg.ledger.poker_category
        )
        if not unresolved and not invalid:
            continue
        anomalies = build_ledger([row], cfg.ledger, matcher).entries[0].anomalies
        codes = tuple(code for code in anomalies if code in _PROBLEM_CODES)
        found.append(AnomalyRow(page_id=row.page_id, date=row.date, name=row.name, codes=codes))
    return sorted(found, key=lambda item: (item.date or dt.date.min, item.page_id))
