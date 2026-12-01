# app/month_report_service.py
"""
Lettura da Notion e costruzione del report mensile, condivisa da bot e script.

Un'unica implementazione del flusso di ``scripts/month_check.py``: legge i budget delle categorie,
le righe del mese con un giorno di margine ai bordi (cosi i trasferimenti a cavallo trovano la
contropartita) e il conteggio delle righe senza data, poi chiama il motore puro
``build_month_report``. Se una qualunque lettura fallisce il report e ``UNKNOWN`` con le sole
regole del TOML, senza esporre il messaggio dell'eccezione.
"""
from __future__ import annotations

import calendar
import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from .analysis.envelopes import Envelope
from .analysis.records import StoredTx
from .analysis.report import MonthReport, build_month_report
from .analysis.rules import Rule, category_budget_rules
from .finance_rules import FinanceRules


class ReportGateway(Protocol):
    """Le letture da Notion necessarie al report del mese."""

    def read_category_budgets(self) -> dict[str, Decimal]:
        """Budget positivi delle categorie Outcome, per titolo."""
        ...

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        """Buste virtuali del database ``Accantonamenti`` (accantonamenti e bankroll)."""
        ...

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        """Righe con data tra ``start`` e ``end`` inclusi, piu quelle senza data se richiesto."""
        ...


def load_month_report(
    open_gateway: Callable[[], ReportGateway],
    cfg: FinanceRules,
    *,
    year: int,
    month: int,
    today: dt.date,
    on_error: Callable[[Exception], None] | None = None,
) -> MonthReport:
    """
    Legge da Notion i dati del mese e restituisce il ``MonthReport`` costruito dal motore puro.

    Le letture seguono lo stesso ordine dello script: budget, eventuali buste virtuali, una sola
    query del periodo con un giorno di margine ai bordi e una query delle righe senza data. Se le
    buste sono configurate la query parte dalla data saldo piu vecchia (compresa) cosi ogni
    saldo ha tutte le righe che lo muovono; la lettura delle buste avviene una volta sola. Qualunque
    eccezione durante le letture (o durante la costruzione delle regole dai budget) produce un
    report ``UNKNOWN`` con le sole regole del TOML, senza propagare il messaggio; ``on_error``
    riceve l'eccezione se fornito.
    """
    start = dt.date(year, month, 1)
    end = dt.date(year, month, calendar.monthrange(year, month)[1])
    margin_start = start - dt.timedelta(days=1)
    tomorrow = dt.timedelta(days=1)

    rows: list[StoredTx] | None = None
    ytd_rows: list[StoredTx] | None = None
    envelope_rows: list[StoredTx] | None = None
    envelopes: list[Envelope] = []
    undated_count: int | None = None
    rules: tuple[Rule, ...] = cfg.rules
    try:
        gateway = open_gateway()
        budgets = gateway.read_category_budgets()
        if cfg.envelopes_database_id is not None:
            envelopes = gateway.read_envelopes(cfg.envelopes_database_id)
        # Una sola lettura per mese, anno e buste, cosi gli insiemi sono coerenti fra loro.
        first = min(
            dt.date(year, 1, 1),
            start - tomorrow,
            # Dal giorno della data saldo (non dal successivo): una riga con orario a cavallo della
            # mezzanotte non si perde nel filtro di Notion; il motore conta solo le date locali
            # strettamente successive.
            *(envelope.initial_date for envelope in envelopes),
        )
        all_rows = gateway.query_transactions(first, end + tomorrow)
        rows = [r for r in all_rows if r.date is not None and margin_start <= r.date]
        ytd_rows = [r for r in all_rows if r.date is not None and r.date.year == year]
        envelope_rows = [r for r in all_rows if r.date is not None and r.date <= end]
        undated_rows = gateway.query_transactions(
            dt.date(1900, 1, 1), dt.date(1900, 1, 1), include_undated=True
        )
        undated_count = sum(1 for row in undated_rows if row.date is None)
        rules = (
            category_budget_rules(
                budgets,
                ignore=cfg.ignore_budget_categories,
                legacy=cfg.ledger.legacy_categories,
            )
            + cfg.rules
        )
    except Exception as exc:  # noqa: BLE001 - il messaggio potrebbe contenere dati
        if on_error is not None:
            on_error(exc)
        rows = None
        ytd_rows = None
        envelope_rows = None
        envelopes = []
        undated_count = None
        rules = cfg.rules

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
        envelopes=envelopes,
        envelope_rows=envelope_rows,
    )
