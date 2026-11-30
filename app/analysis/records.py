# app/analysis/records.py
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class StoredTx:
    """
    Riga del DB transazioni letta da Notion (sola lettura, per l'analisi).

    Nessuna validazione: i campi mancanti restano ``None`` e le relation non risolte finiscono in
    ``unresolved_relations`` (proprieta -> id), cosi chi analizza puo segnalarle invece di perderle.
    """

    page_id: str
    name: str
    amount: Decimal | None
    date: dt.date | None
    accounts: tuple[str, ...] = ()
    outcome_categories: tuple[str, ...] = ()
    income_categories: tuple[str, ...] = ()
    unresolved_relations: dict[str, tuple[str, ...]] = field(default_factory=dict)
    url: str | None = None
    last_edited_time: str | None = None
