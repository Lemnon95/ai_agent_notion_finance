# app/analysis/report.py
"""
Report mensile strutturato e serializzabile.

Logica pura e deterministica: legge il ``Ledger`` gia costruito e non fa I/O ne chiama LLM. Il
report e l'unico contratto verso Telegram, l'LLM e la futura Mini App: nessun testo gia formattato,
solo dati (``to_dict`` e serializzabile con ``json.dumps``). Niente float: solo ``Decimal``.
"""
from __future__ import annotations

import calendar
import datetime as dt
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
from typing import Any, Literal

from .ledger import Ledger, LedgerConfig, LedgerTotals, build_ledger, cents, valid_amount
from .records import StoredTx
from .rules import BudgetExclusion, Rule, RuleResult, contains_word, evaluate

# Stesso contesto del ledger: i conti non dipendono dalla configurazione di chi chiama.
_CONTEXT = Context(
    prec=100, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow]
)
ZERO = Decimal("0.00")
POKER_ANOMALY = "probable_unlabeled_poker"


@dataclass(frozen=True)
class AnomalyRow:
    """Una riga del mese con almeno un codice di anomalia."""

    page_id: str
    date: dt.date | None
    name: str
    codes: tuple[str, ...]


@dataclass(frozen=True)
class MonthReport:
    """Conti e controlli di un mese, pronti per essere serializzati."""

    month: str
    start: dt.date
    end: dt.date
    today: dt.date
    status: Literal["OK", "UNKNOWN"]
    totals: LedgerTotals | None
    effective_income: Decimal | None
    effective_expense: Decimal | None
    free_savings: Decimal | None
    adjustments_out: Decimal | None
    adjustments_in: Decimal | None
    poker_out: Decimal | None
    poker_in: Decimal | None
    expense_by_category: tuple[tuple[str, Decimal], ...]
    rules: tuple[RuleResult, ...]
    anomalies: tuple[AnomalyRow, ...]
    undated_count: int | None

    def to_dict(self) -> dict[str, Any]:
        """Rappresentazione JSON-friendly: date ISO, ``Decimal`` come stringhe, tuple come liste."""
        return {
            "month": self.month,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "today": self.today.isoformat(),
            "status": self.status,
            "totals": _totals_dict(self.totals),
            "effective_income": _decimal_text(self.effective_income),
            "effective_expense": _decimal_text(self.effective_expense),
            "free_savings": _decimal_text(self.free_savings),
            "adjustments_out": _decimal_text(self.adjustments_out),
            "adjustments_in": _decimal_text(self.adjustments_in),
            "poker_out": _decimal_text(self.poker_out),
            "poker_in": _decimal_text(self.poker_in),
            "expense_by_category": [
                [category, str(amount)] for category, amount in self.expense_by_category
            ],
            "rules": [_rule_dict(result) for result in self.rules],
            "anomalies": [
                {
                    "page_id": anomaly.page_id,
                    "date": None if anomaly.date is None else anomaly.date.isoformat(),
                    "name": anomaly.name,
                    "codes": list(anomaly.codes),
                }
                for anomaly in self.anomalies
            ],
            "undated_count": self.undated_count,
        }


def _decimal_text(value: Decimal | None) -> str | None:
    """``Decimal`` come stringa, ``None`` invariato."""
    return None if value is None else str(value)


def _totals_dict(totals: LedgerTotals | None) -> dict[str, Any] | None:
    """Totali lordi con le mappe per tipo, oppure ``None`` quando Notion non e disponibile."""
    if totals is None:
        return None
    return {
        "gross_out": str(totals.gross_out),
        "gross_in": str(totals.gross_in),
        "out_by_type": {tx_type: str(amount) for tx_type, amount in totals.out_by_type.items()},
        "in_by_type": {tx_type: str(amount) for tx_type, amount in totals.in_by_type.items()},
    }


def _rule_dict(result: RuleResult) -> dict[str, Any]:
    """Tutti i campi di ``RuleResult`` in forma serializzabile."""
    return {
        "rule_id": result.rule_id,
        "name": result.name,
        "type": result.type,
        "state": result.state,
        "value": _decimal_text(result.value),
        "limit": str(result.limit),
        "page_ids": list(result.page_ids),
    }


def _expense_by_category(
    ledger: Ledger, ignore_categories: frozenset[str]
) -> tuple[tuple[str, Decimal], ...]:
    """
    Spese effettive per categoria Outcome, in ordine decrescente di importo e poi per nome.

    Per ogni riga conta la prima categoria Outcome non ignorata; se sono tutte ignorate vale la
    prima. Ogni riga e arrotondata al centesimo e le righe senza data o con importo invalido sono
    escluse, cosi la somma coincide con ``effective_expense``.
    """
    sums: dict[str, Decimal] = {}
    with localcontext(_CONTEXT):
        for entry in ledger.entries:
            tx = entry.tx
            if entry.type != "expense" or tx.date is None or not tx.outcome_categories:
                continue
            amount = tx.amount
            if amount is None or not valid_amount(amount):
                continue
            category = next(
                (name for name in tx.outcome_categories if name not in ignore_categories),
                tx.outcome_categories[0],
            )
            sums[category] = sums.get(category, ZERO) + cents(amount)
    return tuple(sorted(sums.items(), key=lambda item: (-item[1], item[0])))


def _likely_poker(tx: StoredTx, poker_hints: Sequence[str], review_exclude: Sequence[str]) -> bool:
    """Vero se il nome suggerisce poker e nessuna parola di esclusione lo toglie."""
    if any(contains_word(tx.name, word) for word in review_exclude):
        return False
    if "poker" in tx.name.casefold():
        return True
    return any(contains_word(tx.name, hint) for hint in poker_hints)


def build_month_report(
    *,
    year: int,
    month: int,
    rows: Sequence[StoredTx] | None,
    ytd_rows: Sequence[StoredTx] | None,
    undated_count: int | None,
    ledger_config: LedgerConfig,
    rules: Sequence[Rule],
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion],
    poker_hints: Sequence[str],
    review_exclude: Sequence[str],
    ignore_categories: frozenset[str],
    today: dt.date,
    sinking_quotas: Decimal = Decimal("0"),
) -> MonthReport:
    """
    Costruisce il report del mese richiesto.

    Con ``rows`` a ``None`` o ``undated_count`` a ``None`` (Notion non disponibile) il report e
    ``UNKNOWN``: nessun valore, nessuna anomalia e ogni regola in stato ``UNKNOWN``. Altrimenti i
    totali vengono dal ledger del mese, le regole di periodo ``year`` dal ledger da inizio anno e
    il risparmio libero sottrae anche le quote delle buste. Stesso input in qualunque ordine
    produce un report uguale.
    """
    start = dt.date(year, month, 1)
    end = dt.date(year, month, calendar.monthrange(year, month)[1])
    month_text = f"{year:04d}-{month:02d}"

    # Notion e considerato non disponibile se mancano le righe del mese o il conteggio delle righe
    # senza data: senza entrambi il report non e completo e non puo dirsi ``OK``.
    if rows is None or undated_count is None:
        unknown_rules = tuple(
            evaluate(
                rule,
                None,
                period_end=end,
                today=today,
                tags=tags,
                exclusions=exclusions,
                sinking_quotas=sinking_quotas,
            )
            for rule in rules
        )
        return MonthReport(
            month=month_text,
            start=start,
            end=end,
            today=today,
            status="UNKNOWN",
            totals=None,
            effective_income=None,
            effective_expense=None,
            free_savings=None,
            adjustments_out=None,
            adjustments_in=None,
            poker_out=None,
            poker_in=None,
            expense_by_category=(),
            rules=unknown_rules,
            anomalies=(),
            undated_count=undated_count,
        )

    ledger = build_ledger(rows, ledger_config)
    totals = ledger.totals()
    effective_income = totals.in_by_type["income"]
    effective_expense = totals.out_by_type["expense"]
    with localcontext(_CONTEXT):
        free_savings = cents(effective_income - effective_expense - sinking_quotas)

    year_ledger: Ledger | None = None if ytd_rows is None else build_ledger(ytd_rows, ledger_config)
    year_end = dt.date(year, 12, 31)
    results: list[RuleResult] = []
    for rule in rules:
        rule_ledger = year_ledger if rule.period == "year" else ledger
        period_end = year_end if rule.period == "year" else end
        results.append(
            evaluate(
                rule,
                rule_ledger,
                period_end=period_end,
                today=today,
                tags=tags,
                exclusions=exclusions,
                sinking_quotas=sinking_quotas,
            )
        )

    anomalies: list[AnomalyRow] = []
    for entry in ledger.entries:
        codes = entry.anomalies
        if entry.type != "poker" and _likely_poker(entry.tx, poker_hints, review_exclude):
            codes = (*codes, POKER_ANOMALY)
        if codes:
            anomalies.append(
                AnomalyRow(
                    page_id=entry.tx.page_id,
                    date=entry.tx.date,
                    name=entry.tx.name,
                    codes=codes,
                )
            )

    return MonthReport(
        month=month_text,
        start=start,
        end=end,
        today=today,
        status="OK",
        totals=totals,
        effective_income=effective_income,
        effective_expense=effective_expense,
        free_savings=free_savings,
        adjustments_out=totals.out_by_type["adjustment"],
        adjustments_in=totals.in_by_type["adjustment"],
        poker_out=totals.out_by_type["poker"],
        poker_in=totals.in_by_type["poker"],
        expense_by_category=_expense_by_category(ledger, ignore_categories),
        rules=tuple(results),
        anomalies=tuple(anomalies),
        undated_count=undated_count,
    )
