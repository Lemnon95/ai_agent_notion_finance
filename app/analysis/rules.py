# app/analysis/rules.py
"""
Regole di budget, tag dalle parole chiave e stati di valutazione.

Logica pura e deterministica: legge il ``Ledger`` gia costruito, non fa I/O e non chiama LLM.
Le regole si valutano sulle spese effettive (tipo ``expense``) e sul flusso delle entrate meno le
spese per l'obiettivo di risparmio; il periodo lo decide chi costruisce il ledger. Niente float:
solo ``Decimal`` e l'arrotondamento per riga del ledger (``cents``).
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import (
    ROUND_HALF_UP,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import Literal

from .errors import InvalidDataError
from .ledger import Ledger, cents, valid_amount
from .records import StoredTx

RuleType = Literal["spending_limit", "count_limit", "minimum_savings"]
RuleState = Literal["OK", "WARNING", "LIMIT_REACHED", "VIOLATED", "PENDING", "UNKNOWN", "DISABLED"]
RulePeriod = Literal["month", "year"]
RuleSource = Literal["notion", "toml"]

# Stesso contesto del ledger: l'arrotondamento non dipende dalla configurazione di chi chiama.
_CONTEXT = Context(
    prec=100, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow]
)
ZERO = Decimal("0.00")


@dataclass(frozen=True)
class RuleFilter:
    """Condizioni di selezione delle righe: categoria Outcome e/o tag, tutte obbligatorie."""

    categories_any: frozenset[str] = frozenset()
    tags_any: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Rule:
    """Una regola di budget con limite, filtro e provenienza del limite."""

    id: str
    name: str
    type: RuleType
    limit: Decimal
    filter: RuleFilter = RuleFilter()
    enabled: bool = True
    source: RuleSource = "toml"
    period: RulePeriod = "month"
    warning_ratio: Decimal = Decimal("0.8")


@dataclass(frozen=True)
class BudgetExclusion:
    """Tag che tolgono alcune righe dal budget di una categoria."""

    category: str
    tags_any: frozenset[str]


@dataclass(frozen=True)
class RuleResult:
    """Esito della valutazione di una regola."""

    rule_id: str
    name: str
    type: RuleType
    state: RuleState
    value: Decimal | None
    limit: Decimal
    page_ids: tuple[str, ...]


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def contains_word(text: str, word: str) -> bool:
    """Vero se ``word`` compare in ``text`` come parola intera, ignorando maiuscole e spazi."""
    return _contains_word(text, word)


def _contains_word(text: str, word: str) -> bool:
    """Vero se ``word`` compare in ``text`` come parola intera, ignorando maiuscole e spazi."""
    normalized_word = _normalize(word)
    if not normalized_word:
        return False
    pattern = rf"(?<!\w){re.escape(normalized_word)}(?!\w)"
    return re.search(pattern, _normalize(text)) is not None


def tags_for(tx: StoredTx, tags: Mapping[str, Sequence[str]]) -> frozenset[str]:
    """
    Tag della riga: un tag se almeno una sua parola chiave compare nel ``name`` a parola intera.

    Anche le parole chiave di piu parole sono ammesse; il confronto e case-insensitive.
    """
    found = {
        tag
        for tag, keywords in tags.items()
        if any(_contains_word(tx.name, keyword) for keyword in keywords)
    }
    return frozenset(found)


def category_budget_rules(
    budgets: Mapping[str, Decimal],
    *,
    ignore: frozenset[str],
    legacy: frozenset[str],
) -> tuple[Rule, ...]:
    """
    Una regola ``spending_limit`` mensile per ogni categoria con ``Budget`` positivo.

    Esclude le categorie in ``ignore`` (es. macro-categorie) e in ``legacy`` (vecchio sistema);
    l'id e ``budget:<categoria>`` e le regole sono ordinate per id.
    """
    rules: list[Rule] = []
    for category, budget in budgets.items():
        if category in ignore or category in legacy:
            continue
        if not budget.is_finite() or budget < 0:
            # Solo il nome: il messaggio puo arrivare all'utente, mai l'importo.
            raise InvalidDataError(f"Budget negativo o non valido per la categoria '{category}'")
        rules.append(
            Rule(
                id=f"budget:{category}",
                name=category,
                type="spending_limit",
                limit=budget,
                filter=RuleFilter(categories_any=frozenset({category})),
                source="notion",
            )
        )
    return tuple(sorted(rules, key=lambda rule: rule.id))


def _state_for(value: Decimal, limit: Decimal, warning_ratio: Decimal) -> RuleState:
    """Stato di un limite di spesa o di conteggio: violato, raggiunto, warning oppure ok."""
    if value > limit:
        return "VIOLATED"
    if value == limit:
        return "LIMIT_REACHED"
    with localcontext(_CONTEXT):
        threshold = warning_ratio * limit
    if value >= threshold:
        return "WARNING"
    return "OK"


def _matches_filter(
    tx: StoredTx, rule_filter: RuleFilter, tags: Mapping[str, Sequence[str]]
) -> bool:
    """Tutte le condizioni non vuote del filtro devono essere soddisfatte."""
    if rule_filter.categories_any and not any(
        category in rule_filter.categories_any for category in tx.outcome_categories
    ):
        return False
    if rule_filter.tags_any and not (tags_for(tx, tags) & rule_filter.tags_any):
        return False
    return True


def _excluded(
    tx: StoredTx,
    rule: Rule,
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion],
) -> bool:
    """
    Vero se un'esclusione toglie la riga dal budget di una categoria.

    Le esclusioni valgono solo per i budget di categoria letti da Notion, e solo per le righe che
    hanno davvero la categoria esclusa (non per altre categorie della stessa regola).
    """
    if rule.source != "notion" or rule.type != "spending_limit":
        return False
    tx_tags = tags_for(tx, tags)
    return any(
        exclusion.category in rule.filter.categories_any
        and exclusion.category in tx.outcome_categories
        and bool(tx_tags & exclusion.tags_any)
        for exclusion in exclusions
    )


def depends_on_name(rule: Rule, tx: StoredTx, exclusions: Sequence[BudgetExclusion] = ()) -> bool:
    """
    Vero se il conteggio di ``tx`` in una regola attiva dipende dai tag, cioe dal ``Name``.

    Serve a capire se una spesa senza nome puo sfuggire alla regola: e cosi per un limite con
    filtro sui tag (se la riga ha la categoria richiesta dal filtro) e per un budget di categoria
    letto da Notion con un'esclusione a tag sulla stessa categoria della riga. Non guarda il tipo
    della riga: chi chiama passa solo le spese effettive.
    """
    if not rule.enabled or rule.type == "minimum_savings":
        return False
    categories = rule.filter.categories_any
    if categories and not any(category in categories for category in tx.outcome_categories):
        return False
    if rule.filter.tags_any:
        return True
    if rule.source != "notion" or rule.type != "spending_limit":
        return False
    return any(
        exclusion.category in categories and exclusion.category in tx.outcome_categories
        for exclusion in exclusions
    )


def _sum_flow(ledger: Ledger) -> Decimal:
    """Flusso del periodo: entrate effettive meno spese effettive, arrotondando per riga."""
    income = ZERO
    expense = ZERO
    with localcontext(_CONTEXT):
        for entry in ledger.entries:
            tx = entry.tx
            amount = tx.amount
            if tx.date is None or amount is None or not valid_amount(amount):
                continue
            if entry.type == "income":
                income += cents(amount)
            elif entry.type == "expense":
                expense += cents(amount)
        return income - expense


def evaluate(
    rule: Rule,
    ledger: Ledger | None,
    *,
    period_end: dt.date,
    today: dt.date,
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion] = (),
    sinking_quotas: Decimal = Decimal("0"),
) -> RuleResult:
    """
    Valuta una regola sul ledger di un periodo.

    Con ledger assente lo stato e ``UNKNOWN``; una regola disabilitata e ``DISABLED`` ma il valore
    viene comunque calcolato. Per ``spending_limit`` e ``count_limit`` contano solo le righe
    ``expense`` con data e importo validi che soddisfano tutte le condizioni del filtro, meno le
    righe tolte da una ``BudgetExclusion`` applicabile. ``minimum_savings`` e ``PENDING`` finche il
    periodo non e finito, poi confronta il flusso netto meno le quote delle buste col limite.
    """
    if ledger is None:
        return RuleResult(
            rule_id=rule.id,
            name=rule.name,
            type=rule.type,
            state="UNKNOWN",
            value=None,
            limit=rule.limit,
            page_ids=(),
        )

    page_ids: tuple[str, ...] = ()
    if rule.type == "minimum_savings":
        with localcontext(_CONTEXT):
            flow = _sum_flow(ledger) - sinking_quotas
            value = flow.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if today <= period_end:
            state: RuleState = "PENDING"
        elif value >= rule.limit:
            state = "OK"
        else:
            state = "VIOLATED"
    else:
        matched: list[StoredTx] = []
        for entry in ledger.entries:
            tx = entry.tx
            if entry.type != "expense":
                continue
            if tx.date is None or not valid_amount(tx.amount):
                continue
            if not _matches_filter(tx, rule.filter, tags):
                continue
            if _excluded(tx, rule, tags, exclusions):
                continue
            matched.append(tx)
        page_ids = tuple(tx.page_id for tx in matched)
        if rule.type == "count_limit":
            value = Decimal(len(matched))
        else:
            with localcontext(_CONTEXT):
                value = sum((cents(tx.amount) for tx in matched if tx.amount is not None), ZERO)
        state = _state_for(value, rule.limit, rule.warning_ratio)

    if not rule.enabled:
        state = "DISABLED"

    return RuleResult(
        rule_id=rule.id,
        name=rule.name,
        type=rule.type,
        state=state,
        value=value,
        limit=rule.limit,
        page_ids=page_ids,
    )
