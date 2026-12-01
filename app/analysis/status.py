# app/analysis/status.py
"""
Regole mensili toccate da una riga salvata e stato delle stesse nel mese.

Logica pura e deterministica: nessun I/O, nessuna chiamata a Notion o LLM e nessun import dai
modelli Pydantic, dal gateway o dalla configurazione. Riusa lo stesso motore delle regole
(``build_ledger`` e ``evaluate``) cosi il conteggio coincide esattamente con quello del report.
"""
from __future__ import annotations

import calendar
import datetime as dt
from collections.abc import Callable, Mapping, Sequence

from .ledger import LedgerConfig, build_ledger
from .records import StoredTx
from .rules import BudgetExclusion, Rule, RuleResult, evaluate

# Solo i limiti di spesa e di conteggio possono essere "toccati" da una riga.
_TOUCHED_TYPES = frozenset({"spending_limit", "count_limit"})


def _norm_id(page_id: str) -> str:
    """Id di pagina senza trattini e in minuscolo, per confrontare le righe lette da Notion."""
    return page_id.replace("-", "").lower()


def touched_rules(
    row: StoredTx,
    rules: Sequence[Rule],
    *,
    ledger_config: LedgerConfig,
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion],
    is_sinking: Callable[[StoredTx], bool] | None = None,
) -> tuple[Rule, ...]:
    """
    Regole mensili abilitate che contano ``row``, nell'ordine ricevuto.

    Sono considerate solo ``spending_limit`` e ``count_limit`` con ``period == "month"``: le righe
    che non sono spese effettive, senza data o con importo invalido non toccano nessuna regola,
    perche ``evaluate`` non le conta. Il filtro, il tipo ``expense`` e le esclusioni dei budget sono
    quelli del motore, non una reimplementazione. ``is_sinking`` e il matcher delle buste: una riga
    collegata a un accantonamento non e una spesa e non tocca nessuna regola.
    """
    if row.date is None:
        return ()
    ledger = build_ledger([row], ledger_config, is_sinking)
    touched: list[Rule] = []
    for rule in rules:
        if rule.type not in _TOUCHED_TYPES or rule.period != "month" or not rule.enabled:
            continue
        result = evaluate(
            rule,
            ledger,
            period_end=row.date,
            today=row.date,
            tags=tags,
            exclusions=exclusions,
        )
        if row.page_id in result.page_ids:
            touched.append(rule)
    return tuple(touched)


def status_results(
    row: StoredTx,
    rows: Sequence[StoredTx],
    rules: Sequence[Rule],
    *,
    ledger_config: LedgerConfig,
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion],
    is_sinking: Callable[[StoredTx], bool] | None = None,
) -> tuple[RuleResult, ...]:
    """
    Stato delle sole regole toccate da ``row``, calcolato sul mese della sua data.

    ``rows`` sono le righe lette da Notion: se non contengono gia la pagina salvata, ``row`` viene
    aggiunta al calcolo; se invece c'e gia (id confrontati senza trattini e in minuscolo) si usa la
    riga letta, sia per scegliere le regole sia per i valori, e non si conta due volte. Restano
    solo le righe datate nel mese. Il periodo si chiude all'ultimo giorno del mese e ``today``
    coincide con esso: i limiti mensili riguardano comunque il mese della spesa, anche se la spesa
    e avvenuta prima. Riga senza data (o letta fuori dal mese) o nessuna regola toccata danno una
    tupla vuota. ``is_sinking`` e il matcher delle buste, applicato a ogni riga come nel report.
    """
    if row.date is None:
        return ()
    year, month = row.date.year, row.date.month
    start = dt.date(year, month, 1)
    end = dt.date(year, month, calendar.monthrange(year, month)[1])

    # Se Notion restituisce gia la pagina, quella letta vale sia per scegliere le regole sia per i
    # valori: una sola versione della riga.
    saved_id = _norm_id(row.page_id)
    read_copy = next((tx for tx in rows if _norm_id(tx.page_id) == saved_id), None)
    merged = list(rows)
    if read_copy is None:
        merged.append(row)
    else:
        row = read_copy
    if row.date is None or not start <= row.date <= end:
        return ()

    touched = touched_rules(
        row,
        rules,
        ledger_config=ledger_config,
        tags=tags,
        exclusions=exclusions,
        is_sinking=is_sinking,
    )
    if not touched:
        return ()

    month_rows = [tx for tx in merged if tx.date is not None and start <= tx.date <= end]
    ledger = build_ledger(month_rows, ledger_config, is_sinking)
    return tuple(
        evaluate(
            rule,
            ledger,
            period_end=end,
            today=end,
            tags=tags,
            exclusions=exclusions,
        )
        for rule in touched
    )
