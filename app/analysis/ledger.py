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
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import (
    ROUND_HALF_UP,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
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
# Contesto locale: i totali non dipendono dalla precisione impostata da chi chiama.
# Trap espliciti (niente Inexact): non eredita la configurazione globale di decimal.
_CONTEXT = Context(
    prec=100, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow]
)
# Oltre questo tetto l'importo e assurdo per un bilancio personale: riga invalida. Garantisce che
# le somme stiano sempre nella precisione del contesto.
MAX_AMOUNT = Decimal("1E+30")


def valid_amount(amount: Decimal | None) -> bool:
    """Importo utilizzabile: presente, finito, maggiore di zero e sotto ``MAX_AMOUNT``."""
    return amount is not None and amount.is_finite() and 0 < amount < MAX_AMOUNT


def cents(amount: Decimal) -> Decimal:
    """Importo della riga arrotondato al centesimo (ROUND_HALF_UP), con il contesto locale."""
    with localcontext(_CONTEXT):
        return amount.quantize(CENT, rounding=ROUND_HALF_UP)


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

    # 1. Dati invalidi: importo mancante, non positivo o non finito, oppure XOR violato.
    if not valid_amount(tx.amount) or (outcome and income):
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
        """
        Somma gli importi validi, datati e con direzione.

        Ogni riga e arrotondata al centesimo prima di sommare: il totale lordo non cambia se una
        riga cambia tipo, e la somma per tipo ricostruisce sempre il lordo.
        """
        zero = Decimal("0.00")
        out_by_type: dict[TxType, Decimal] = {t: zero for t in TX_TYPES}
        in_by_type: dict[TxType, Decimal] = {t: zero for t in TX_TYPES}

        with localcontext(_CONTEXT):
            for entry in self.entries:
                tx = entry.tx
                if tx.amount is None or not valid_amount(tx.amount):
                    continue
                if tx.date is None or entry.direction is None:
                    continue
                sums = out_by_type if entry.direction == "out" else in_by_type
                sums[entry.type] += cents(tx.amount)
            gross_out = sum(out_by_type.values(), zero)
            gross_in = sum(in_by_type.values(), zero)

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


def invalid_codes(tx: StoredTx) -> tuple[str, ...]:
    """
    Codici che rendono la riga non valida: importo mancante o non valido, XOR violato, nessuna
    categoria. Una riga ``legacy`` senza categoria ha ``no_category`` ma non e ``unclassified``:
    chi chiama controlla prima il tipo con ``classify``.
    """
    found: list[str] = []
    if tx.amount is None:
        found.append("missing_amount")
    elif not valid_amount(tx.amount):
        found.append("invalid_amount")
    if tx.outcome_categories and tx.income_categories:
        found.append("xor_violation")
    if not tx.outcome_categories and not tx.income_categories:
        found.append("no_category")
    return tuple(found)


def _base_anomalies(tx: StoredTx, tx_type: TxType) -> tuple[str, ...]:
    """Codici di anomalia locali alla riga, in ordine stabile."""
    found = list(invalid_codes(tx))
    if not tx.accounts and tx_type != "legacy":
        found.append("no_account")
    if any(tx.unresolved_relations.values()):
        found.append("unresolved_relations")
    if tx.date is None:
        found.append("missing_date")
    if not tx.name.strip():
        found.append("missing_name")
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


# Oltre questo numero di entrate (o di uscite) in una componente la ricerca esatta diventa lenta
# (circa 0,1 s a 10x10, 0,7 s a 12x12): si usa il migliore di due greedy deterministici.
_EXACT_LIMIT = 10

# Risultato della ricerca esatta di una componente: (-righe nel periodo, -righe abbinate,
# distanza totale, scelta di ogni uscita come indice di entrata oppure ``in_count``).
_ComponentResult = tuple[int, int, int, tuple[int, ...]]


def _in_period(tx: StoredTx, period: tuple[dt.date, dt.date] | None) -> bool:
    """Vero se la riga ha una data dentro il periodo di interesse (``None`` = tutte)."""
    if period is None:
        return True
    return tx.date is not None and period[0] <= tx.date <= period[1]


def _pair_distance(out_entry: LedgerEntry, in_entry: LedgerEntry) -> int:
    """Distanza in giorni fra le date delle due gambe (``_pairable`` garantisce che ci siano)."""
    out_date = out_entry.tx.date
    in_date = in_entry.tx.date
    assert out_date is not None and in_date is not None
    return abs((out_date - in_date).days)


def _exact_component(
    out_positions: list[int],
    in_positions: list[int],
    entries: list[LedgerEntry],
    config: LedgerConfig,
    period: tuple[dt.date, dt.date] | None,
) -> list[tuple[int, int]]:
    """
    Miglior abbinamento di una componente con ricerca esatta e memoizzazione.

    L'ordine delle priorita e quello di prodotto: prima il massimo numero di righe abbinate dentro
    ``period``, poi il massimo numero totale di righe abbinate, poi la minima distanza in giorni,
    infine l'ordine stabile (la prima uscita preferisce la prima entrata possibile; una uscita
    lasciata senza coppia vale come l'entrata successiva all'ultima).
    """
    out_count = len(out_positions)
    in_count = len(in_positions)
    memo: dict[tuple[int, int], _ComponentResult] = {}

    def solve(out_i: int, used: int) -> _ComponentResult:
        """Miglior risultato per le uscite da ``out_i`` in poi con la maschera ``used``."""
        if out_i == out_count:
            return (0, 0, 0, ())
        key = (out_i, used)
        cached = memo.get(key)
        if cached is not None:
            return cached

        # Uscita lasciata senza coppia: nessuna entrata scelta (indice sentinella ``in_count``).
        child = solve(out_i + 1, used)
        best: _ComponentResult = (child[0], child[1], child[2], (in_count, *child[3]))
        out_entry = entries[out_positions[out_i]]
        for in_i in range(in_count):
            bit = 1 << in_i
            if used & bit:
                continue
            in_entry = entries[in_positions[in_i]]
            if not _pairable(out_entry, in_entry, config):
                continue
            child = solve(out_i + 1, used | bit)
            in_period_count = int(_in_period(out_entry.tx, period)) + int(
                _in_period(in_entry.tx, period)
            )
            candidate: _ComponentResult = (
                child[0] - in_period_count,
                child[1] - 2,
                child[2] + _pair_distance(out_entry, in_entry),
                (in_i, *child[3]),
            )
            if candidate < best:
                best = candidate
        memo[key] = best
        return best

    best = solve(0, 0)
    return [
        (out_positions[out_i], in_positions[in_i])
        for out_i, in_i in enumerate(best[3])
        if in_i < in_count
    ]


def _ordered_greedy_component(
    out_positions: list[int],
    in_positions: list[int],
    entries: list[LedgerEntry],
    config: LedgerConfig,
) -> list[tuple[int, int]]:
    """Abbinamento in ordine (data, page_id): ogni uscita prende la prima entrata possibile."""
    used: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for out_pos in out_positions:
        for in_pos in in_positions:
            if in_pos not in used and _pairable(entries[out_pos], entries[in_pos], config):
                used.add(in_pos)
                pairs.append((out_pos, in_pos))
                break
    return pairs


def _pairs_score(
    pairs: list[tuple[int, int]],
    entries: list[LedgerEntry],
    period: tuple[dt.date, dt.date] | None,
) -> tuple[int, int, int]:
    """Priorita della ricerca esatta (piu piccolo e meglio): periodo, coppie, distanza."""
    in_period = sum(
        int(_in_period(entries[out_pos].tx, period)) + int(_in_period(entries[in_pos].tx, period))
        for out_pos, in_pos in pairs
    )
    distance = sum(_pair_distance(entries[out_pos], entries[in_pos]) for out_pos, in_pos in pairs)
    return (-in_period, -len(pairs), distance)


def _greedy_component(
    out_positions: list[int],
    in_positions: list[int],
    entries: list[LedgerEntry],
    config: LedgerConfig,
) -> list[tuple[int, int]]:
    """Abbinamento greedy (distanza crescente, poi ordine) per componenti troppo grandi."""
    edges: list[tuple[int, int, int]] = []
    for out_i, out_pos in enumerate(out_positions):
        for in_i, in_pos in enumerate(in_positions):
            if _pairable(entries[out_pos], entries[in_pos], config):
                edges.append((_pair_distance(entries[out_pos], entries[in_pos]), out_i, in_i))
    edges.sort()
    used_outs: set[int] = set()
    used_ins: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for _, out_i, in_i in edges:
        if out_i in used_outs or in_i in used_ins:
            continue
        used_outs.add(out_i)
        used_ins.add(in_i)
        pairs.append((out_positions[out_i], in_positions[in_i]))
    return pairs


def _transfer_pairs(
    entries: list[LedgerEntry],
    config: LedgerConfig,
    period: tuple[dt.date, dt.date] | None,
) -> set[int]:
    """
    Posizioni delle gambe di trasferimento abbinate, ottimizzando ogni componente connessa.

    Due righe sono nello stesso componente se esiste un percorso di coppie possibili
    (``_pairable``). Le componenti sono indipendenti: massimizzare il criterio in ognuna equivale a
    massimizzarlo sul totale.
    """
    out_positions = [
        i
        for i, entry in enumerate(entries)
        if entry.type == "transfer" and entry.direction == "out"
    ]
    in_positions = [
        i for i, entry in enumerate(entries) if entry.type == "transfer" and entry.direction == "in"
    ]
    adjacency: dict[int, list[int]] = {pos: [] for pos in (*out_positions, *in_positions)}
    for out_pos in out_positions:
        for in_pos in in_positions:
            if _pairable(entries[out_pos], entries[in_pos], config):
                adjacency[out_pos].append(in_pos)
                adjacency[in_pos].append(out_pos)

    matched: set[int] = set()
    visited: set[int] = set()
    for start in sorted((*out_positions, *in_positions)):
        if start in visited:
            continue
        stack = [start]
        visited.add(start)
        component: list[int] = []
        while stack:
            current = stack.pop()
            component.append(current)
            for neighbour in adjacency[current]:
                if neighbour not in visited:
                    visited.add(neighbour)
                    stack.append(neighbour)
        component.sort()
        component_outs = [pos for pos in component if entries[pos].direction == "out"]
        component_ins = [pos for pos in component if entries[pos].direction == "in"]
        if len(component_outs) <= _EXACT_LIMIT and len(component_ins) <= _EXACT_LIMIT:
            pairs = _exact_component(component_outs, component_ins, entries, config, period)
        else:
            # Componente enorme (non realistica): due greedy e si tiene il migliore con le stesse
            # priorita della ricerca esatta. Il primo e l'abbinamento usato prima di questo blocco,
            # quindi il risultato non e mai peggiore di allora.
            candidates = [
                _ordered_greedy_component(component_outs, component_ins, entries, config),
                _greedy_component(component_outs, component_ins, entries, config),
            ]
            pairs = min(candidates, key=lambda found: _pairs_score(found, entries, period))
        for out_pos, in_pos in pairs:
            matched.add(out_pos)
            matched.add(in_pos)
    return matched


# Tipi sotto il trasferimento nella tabella di precedenza: una categoria non risolta potrebbe
# ancora essere una categoria di trasferimento.
_JOLLY_TYPES: frozenset[TxType] = frozenset({"expense", "income", "unclassified"})


def _jolly_side(tx: StoredTx) -> Direction | None:
    """
    Lato che una riga "jolly" puo rappresentare, oppure ``None``.

    Jolly = riga con una relation di categoria non risolta e nessuna categoria (risolta o no)
    sull'altro lato: solo ``Income`` non risolto puo essere solo un'entrata, solo ``Outcome`` non
    risolto solo un'uscita.
    """
    unresolved_out = bool(tx.unresolved_relations.get("Outcome"))
    unresolved_in = bool(tx.unresolved_relations.get("Income"))
    if unresolved_in and not unresolved_out and not tx.outcome_categories:
        return "in"
    if unresolved_out and not unresolved_in and not tx.income_categories:
        return "out"
    return None


def _jolly_covered(
    entries: list[LedgerEntry],
    transfer_positions: list[int],
    matched: set[int],
    period: tuple[dt.date, dt.date] | None = None,
) -> set[int]:
    """
    Gambe senza coppia coperte da una riga "jolly" (categoria non risolta sul lato opposto).

    Il jolly ha stesso importo, data a distanza <= 1 giorno, lato opposto compatibile
    (``_jolly_side``) e non e una gamba di trasferimento: ogni riga e assegnata una volta sola, o
    come gamba o come jolly. Le gambe del periodo scelgono per prime (poi per data e ``page_id``);
    ogni jolly copre una sola gamba, il piu vicino per data, poi per data e ``page_id``.
    """
    unpaired = [pos for pos in transfer_positions if pos not in matched]
    unpaired.sort(key=lambda pos: (not _in_period(entries[pos].tx, period), pos))
    # Solo righe che la categoria mancante potrebbe ancora rendere un trasferimento: i tipi che
    # precedono il trasferimento (rettifica, poker, busta, legacy) restano tali comunque.
    jollies = [
        pos
        for pos, entry in enumerate(entries)
        if entry.type in _JOLLY_TYPES and _jolly_side(entry.tx) is not None
    ]
    used_jolly: set[int] = set()
    covered: set[int] = set()
    for leg_pos in unpaired:
        leg_entry = entries[leg_pos]
        leg = leg_entry.tx
        if leg.amount is None or leg.date is None:
            continue
        opposite: Direction = "in" if leg_entry.direction == "out" else "out"
        candidates: list[tuple[int, dt.date, str, int]] = []
        for pos in jollies:
            jolly = entries[pos].tx
            if pos in used_jolly or _jolly_side(jolly) != opposite:
                continue
            if jolly.amount is None or jolly.amount != leg.amount or jolly.date is None:
                continue
            distance = abs((jolly.date - leg.date).days)
            if distance > 1:
                continue
            candidates.append((distance, jolly.date, jolly.page_id, pos))
        if candidates:
            candidates.sort()
            used_jolly.add(candidates[0][3])
            covered.add(leg_pos)
    return covered


def _one_leg_positions(
    entries: list[LedgerEntry],
    config: LedgerConfig,
    period: tuple[dt.date, dt.date] | None = None,
) -> frozenset[int]:
    """Posizioni dei trasferimenti rimasti davvero senza coppia ne jolly."""
    transfer_positions = [
        i
        for i, entry in enumerate(entries)
        if entry.type == "transfer" and entry.direction in ("out", "in")
    ]
    matched = _transfer_pairs(entries, config, period)
    covered = _jolly_covered(entries, transfer_positions, matched, period)
    return frozenset(pos for pos in transfer_positions if pos not in matched and pos not in covered)


def _sort_key(entry: LedgerEntry) -> tuple[bool, dt.date, str]:
    """Ordina per data (righe senza data in fondo), poi ``page_id``."""
    return (entry.tx.date is None, entry.tx.date or dt.date.max, entry.tx.page_id)


def build_ledger(
    rows: Iterable[StoredTx],
    config: LedgerConfig,
    is_sinking: Callable[[StoredTx], bool] | None = None,
    *,
    period: tuple[dt.date, dt.date] | None = None,
) -> Ledger:
    """
    Costruisce il registro: stesso input in qualunque ordine da un ``Ledger`` uguale.

    ``period`` sono le righe "di interesse" per l'abbinamento dei trasferimenti: a parita di altre
    condizioni si preferisce chiudere le coppie dentro il periodo, cosi le righe dei giorni di
    margine non rubano la contropartita a una riga del mese. Con ``period`` a ``None`` tutte le
    righe contano allo stesso modo. Un ``page_id`` ripetuto e un errore dell'input
    (``ValueError``): conterebbe due volte la riga.
    """
    rows = list(rows)
    counts = Counter(tx.page_id for tx in rows)
    duplicates = sorted(page_id for page_id, n in counts.items() if n > 1)
    if duplicates:
        raise ValueError(f"page_id duplicati nel registro: {', '.join(duplicates)}")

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
    one_leg = _one_leg_positions(ordered, config, period)
    final_entries = tuple(
        replace(entry, anomalies=(*entry.anomalies, "one_leg_transfer")) if i in one_leg else entry
        for i, entry in enumerate(ordered)
    )
    return Ledger(entries=final_entries)
