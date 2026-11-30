# app/analysis/ledger.py
"""
Registro delle transazioni: un tipo per riga, anomalie e totali lordi.

Logica pura e deterministica: legge ``StoredTx`` gia estratte, non fa I/O e non chiama LLM.
Segue la tabella di precedenza di ``docs/financeguardian-design.md`` (Tipi Del Ledger E
Precedenza): ogni riga riceve esattamente un tipo e i totali per tipo ricostruiscono i totali
lordi. Niente float: solo ``Decimal``.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from types import MappingProxyType
from typing import Literal

from .records import StoredTx

TxType = Literal[
    "unclassified",
    "adjustment",
    "poker",
    "sinking",
    "legacy",
    "transfer",
    "expense",
    "income",
]

TX_TYPES: tuple[TxType, ...] = (
    "unclassified",
    "adjustment",
    "poker",
    "sinking",
    "legacy",
    "transfer",
    "expense",
    "income",
)

Direction = Literal["out", "in"]
CENT = Decimal("0.01")


@dataclass(frozen=True)
class LedgerConfig:
    """Categorie e account che il motore deve riconoscere come casi speciali."""

    transfer_categories: frozenset[str]
    legacy_categories: frozenset[str]
    legacy_accounts: frozenset[str]
    adjustment_category: str = "Apparamento"
    poker_category: str = "Poker"


def classify(
    tx: StoredTx,
    config: LedgerConfig,
    is_sinking: Callable[[StoredTx], bool] | None = None,
) -> TxType:
    """Assegna a ``tx`` un solo tipo applicando la prima regola che corrisponde."""
    outcome = tx.outcome_categories
    income = tx.income_categories
    categories = outcome + income

    # 1. Dati invalidi: importo mancante o XOR violato.
    if tx.amount is None or (outcome and income):
        return "unclassified"
    # 2. Rettifica (anche sopra Poker e legacy).
    if config.adjustment_category in categories:
        return "adjustment"
    # 3. Poker (anche sopra legacy e trasferimenti).
    if config.poker_category in categories:
        return "poker"
    # 4. Busta di accantonamento, solo quando un matcher lo dice.
    if is_sinking is not None and is_sinking(tx):
        return "sinking"
    # 5. Legacy: categoria o account, anche se la riga ha un account valorizzato.
    if any(c in config.legacy_categories for c in categories) or any(
        a in config.legacy_accounts for a in tx.accounts
    ):
        return "legacy"
    # 6. Trasferimenti.
    if any(c in config.transfer_categories for c in categories):
        return "transfer"
    # 7-8. Spese ed entrate effettive.
    if outcome:
        return "expense"
    if income:
        return "income"
    # 9. Nessuna categoria.
    return "unclassified"


@dataclass(frozen=True)
class LedgerEntry:
    """Una riga del registro con tipo, direzione e codici di anomalia."""

    tx: StoredTx
    type: TxType
    direction: Direction | None
    anomalies: tuple[str, ...]


@dataclass(frozen=True)
class LedgerTotals:
    """Totali lordi del registro, per direzione e per tipo (tutte le chiavi di ``TX_TYPES``)."""

    gross_out: Decimal
    gross_in: Decimal
    out_by_type: Mapping[TxType, Decimal]
    in_by_type: Mapping[TxType, Decimal]


@dataclass(frozen=True)
class Ledger:
    """Registro ordinato delle transazioni di un periodo."""

    entries: tuple[LedgerEntry, ...]

    def totals(self) -> LedgerTotals:
        """Somma importi datati e con direzione; ogni somma e arrotondata al centesimo."""
        out_sums: dict[TxType, Decimal] = {t: Decimal("0") for t in TX_TYPES}
        in_sums: dict[TxType, Decimal] = {t: Decimal("0") for t in TX_TYPES}

        for entry in self.entries:
            tx = entry.tx
            if tx.amount is None or tx.date is None or entry.direction is None:
                continue
            sums = out_sums if entry.direction == "out" else in_sums
            sums[entry.type] += tx.amount

        out_by_type = {t: out_sums[t].quantize(CENT, rounding=ROUND_HALF_UP) for t in TX_TYPES}
        in_by_type = {t: in_sums[t].quantize(CENT, rounding=ROUND_HALF_UP) for t in TX_TYPES}
        gross_out = sum(out_by_type.values(), Decimal("0")).quantize(CENT, rounding=ROUND_HALF_UP)
        gross_in = sum(in_by_type.values(), Decimal("0")).quantize(CENT, rounding=ROUND_HALF_UP)

        return LedgerTotals(
            gross_out=gross_out,
            gross_in=gross_in,
            out_by_type=MappingProxyType(out_by_type),
            in_by_type=MappingProxyType(in_by_type),
        )


def _direction(tx: StoredTx) -> Direction | None:
    """Direzione dalla sola presenza delle categorie: ``out`` o ``in``, mai entrambe."""
    has_out = bool(tx.outcome_categories)
    has_in = bool(tx.income_categories)
    if has_out and not has_in:
        return "out"
    if has_in and not has_out:
        return "in"
    return None


def _base_anomalies(tx: StoredTx, tx_type: TxType) -> tuple[str, ...]:
    """Codici di anomalia locali alla riga, in ordine stabile."""
    found: list[str] = []
    if tx.amount is None:
        found.append("missing_amount")
    if tx.outcome_categories and tx.income_categories:
        found.append("xor_violation")
    if not tx.outcome_categories and not tx.income_categories:
        found.append("no_category")
    if not tx.accounts and tx_type != "legacy":
        found.append("no_account")
    if any(tx.unresolved_relations.values()):
        found.append("unresolved_relations")
    if tx.date is None:
        found.append("missing_date")
    return tuple(found)


def _transfer_categories(tx: StoredTx, config: LedgerConfig) -> frozenset[str]:
    """Categorie di trasferimento presenti sulla riga (su entrambi i lati)."""
    categories = set(tx.outcome_categories) | set(tx.income_categories)
    return frozenset(c for c in categories if c in config.transfer_categories)


def _pairable(out_entry: LedgerEntry, in_entry: LedgerEntry, config: LedgerConfig) -> bool:
    """Due gambe fanno coppia con stesso importo, categoria comune e data a distanza <= 1 giorno."""
    out_tx = out_entry.tx
    in_tx = in_entry.tx
    if out_tx.amount is None or in_tx.amount is None or out_tx.amount != in_tx.amount:
        return False
    if out_tx.date is None or in_tx.date is None:
        return False
    if abs((out_tx.date - in_tx.date).days) > 1:
        return False
    return bool(_transfer_categories(out_tx, config) & _transfer_categories(in_tx, config))


def _one_leg_positions(entries: list[LedgerEntry], config: LedgerConfig) -> frozenset[int]:
    """Posizioni dei trasferimenti rimasti senza coppia, con abbinamento uno a uno in ordine."""
    outs = [
        i
        for i, entry in enumerate(entries)
        if entry.type == "transfer" and entry.direction == "out"
    ]
    ins = [
        i for i, entry in enumerate(entries) if entry.type == "transfer" and entry.direction == "in"
    ]
    used: set[int] = set()
    for i in outs:
        for j in ins:
            if j in used:
                continue
            if _pairable(entries[i], entries[j], config):
                used.add(i)
                used.add(j)
                break
    return frozenset(i for i in (*outs, *ins) if i not in used)


def _sort_key(entry: LedgerEntry) -> tuple[bool, dt.date, str]:
    """Ordina per data (righe senza data in fondo), poi ``page_id``."""
    return (entry.tx.date is None, entry.tx.date or dt.date.max, entry.tx.page_id)


def build_ledger(
    rows: Iterable[StoredTx],
    config: LedgerConfig,
    is_sinking: Callable[[StoredTx], bool] | None = None,
) -> Ledger:
    """Costruisce il registro: stesso input in qualunque ordine da un ``Ledger`` uguale."""
    entries: list[LedgerEntry] = []
    for tx in rows:
        tx_type = classify(tx, config, is_sinking)
        entries.append(
            LedgerEntry(
                tx=tx,
                type=tx_type,
                direction=_direction(tx),
                anomalies=_base_anomalies(tx, tx_type),
            )
        )

    ordered = sorted(entries, key=_sort_key)
    one_leg = _one_leg_positions(ordered, config)
    final_entries = tuple(
        replace(entry, anomalies=(*entry.anomalies, "one_leg_transfer")) if i in one_leg else entry
        for i, entry in enumerate(ordered)
    )
    return Ledger(entries=final_entries)
