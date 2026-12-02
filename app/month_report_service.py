# app/month_report_service.py
"""
Lettura da Notion e costruzione del report mensile, condivisa da bot e script.

Un'unica implementazione del flusso di ``scripts/month_check.py``: legge i budget delle categorie,
le righe del mese con un giorno di margine ai bordi (cosi i trasferimenti a cavallo trovano la
contropartita) e il conteggio delle righe senza data, poi chiama il motore puro
``build_month_report``. Mai un errore propagato: il report e ``UNKNOWN`` con il motivo. Le letture
fallite danno ``unreachable`` (o ``invalid_data`` se Notion ha risposto con dati non validi), gli
errori del motore danno ``engine_error``; il messaggio delle eccezioni generiche non viene esposto.
"""
from __future__ import annotations

import calendar
import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from .analysis.envelopes import Envelope, cycles_in_period
from .analysis.errors import InvalidDataError
from .analysis.records import StoredTx
from .analysis.report import MonthReport, ReportProblem, build_month_report, unknown_month_report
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


def close_gateway(gateway: object) -> None:
    """
    Chiude il client HTTP di un gateway aperto per un report, se ha un ``close``.

    Un gateway finto nei test puo non avere ``close``: in quel caso non si fa nulla. Un errore di
    chiusura viene ignorato: la chiusura non deve mai rompere il report ne chiamare ``on_error``.
    """
    close = getattr(gateway, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - chiudere non deve mai propagare
            pass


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
    buste sono configurate la query parte dalla data saldo piu vecchia fra i cicli mostrati nel
    mese (compresa) cosi ogni saldo ha tutte le righe che lo muovono; un ciclo chiuso prima del
    mese non allarga la query. La lettura delle buste avviene una volta sola. Qualunque
    eccezione durante le letture (o durante la costruzione delle regole dai budget) produce un
    report ``UNKNOWN`` con le sole regole del TOML; ``InvalidDataError`` da ``invalid_data`` con il
    suo messaggio, le altre da ``unreachable`` senza dettaglio. Anche ``build_month_report`` e
    protetto: un errore del motore produce ``engine_error``, mai un'eccezione propagata. In ogni
    caso ``on_error`` riceve l'eccezione, se fornito.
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
    gateway: ReportGateway | None = None
    try:
        gateway = open_gateway()
        budgets = gateway.read_category_budgets()
        if cfg.envelopes_database_id is not None:
            envelopes = gateway.read_envelopes(cfg.envelopes_database_id)
        # Una sola lettura per mese, anno e buste, cosi gli insiemi sono coerenti fra loro.
        shown_cycles = cycles_in_period(envelopes, start, end)
        first = min(
            dt.date(year, 1, 1),
            start - tomorrow,
            # Dal giorno della data saldo (non dal successivo): una riga con orario a cavallo della
            # mezzanotte non si perde nel filtro di Notion; il motore conta solo le date locali
            # strettamente successive. Solo i cicli mostrati nel mese allargano la query.
            *(cycle.initial_date for cycle in shown_cycles),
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
    except InvalidDataError as exc:
        close_gateway(gateway)
        if on_error is not None:
            on_error(exc)
        return unknown_month_report(
            year=year,
            month=month,
            today=today,
            rules=cfg.rules,
            tags=cfg.tags,
            exclusions=cfg.budget_exclusions,
            problem=ReportProblem(kind="invalid_data", detail=str(exc)),
        )
    except Exception as exc:  # noqa: BLE001 - il messaggio potrebbe contenere dati
        close_gateway(gateway)
        if on_error is not None:
            on_error(exc)
        return unknown_month_report(
            year=year,
            month=month,
            today=today,
            rules=cfg.rules,
            tags=cfg.tags,
            exclusions=cfg.budget_exclusions,
            problem=ReportProblem(kind="unreachable"),
        )

    # Il client del gateway aperto per questo report non serve piu: si chiude prima di costruire.
    close_gateway(gateway)

    problem: ReportProblem | None = None
    try:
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
    except InvalidDataError as exc:  # dati non validi scoperti solo dal motore
        if on_error is not None:
            on_error(exc)
        problem = ReportProblem(kind="invalid_data", detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - il motore non deve mai rompere il report
        if on_error is not None:
            on_error(exc)
        problem = ReportProblem(kind="engine_error")

    return unknown_month_report(
        year=year,
        month=month,
        today=today,
        rules=rules,
        tags=cfg.tags,
        exclusions=cfg.budget_exclusions,
        problem=problem,
        undated_count=None,
    )
