# app/finance_rules.py
"""
Configurazione personale delle regole FinanceGuardian (``config/finance_rules.toml``).

Il file reale e ignorato da git; nel repository c'e solo
``config/finance_rules.example.toml`` con valori inventati. La configurazione raccoglie la
classificazione del ledger, i tag dalle parole chiave, i controlli, gli obiettivi di risparmio, le
regole esplicite e le esclusioni dal budget. I limiti delle categorie non stanno qui: arrivano
solo dalla property ``Budget`` del database ``Outcome`` in Notion.
"""
from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast, get_args

from .analysis.ledger import LedgerConfig, valid_amount
from .analysis.rules import BudgetExclusion, Rule, RuleFilter, RulePeriod, RuleType

DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "config" / "finance_rules.toml"

_VALID_RULE_TYPES: frozenset[str] = frozenset(get_args(RuleType))

# Obiettivi di risparmio dalla sezione ``[savings]``: chiave, periodo, nome della regola.
_SAVINGS_GOALS: tuple[tuple[str, RulePeriod, str], ...] = (
    ("monthly_goal", "month", "Risparmio minimo mensile"),
    ("annual_goal", "year", "Risparmio minimo annuale"),
)


@dataclass(frozen=True)
class FinanceRules:
    """Configurazione completa delle regole lette dal TOML personale."""

    ledger: LedgerConfig
    ignore_budget_categories: frozenset[str]
    tags: Mapping[str, tuple[str, ...]]
    poker_hints: tuple[str, ...]
    review_exclude: tuple[str, ...]
    rules: tuple[Rule, ...]
    budget_exclusions: tuple[BudgetExclusion, ...]
    envelopes_database_id: str | None = None
    free_savings_account: str | None = None


def _string_list(path: Path, value: object, label: str) -> tuple[str, ...]:
    """Valida una lista di stringhe, come ``[checks]``: altrimenti ``ValueError``."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{path}: {label} deve essere una lista di stringhe")
    if any(not v.strip() for v in cast(list[str], value)):
        raise ValueError(f"{path}: {label} contiene nomi vuoti")
    return tuple(cast(list[str], value))


_RULE_KEYS = frozenset({"id", "name", "type", "limit", "filter", "enabled"})
_FILTER_KEYS = frozenset({"categories_any", "tags_any"})
_RESERVED_PREFIXES = ("savings:", "budget:")
_EXCLUSION_KEYS = frozenset({"category", "tags_any"})
_ENVELOPES_KEYS = frozenset({"database_id"})
_FREE_SAVINGS_KEYS = frozenset({"account"})
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _section(data: Mapping[str, object], name: str, path: Path) -> Mapping[str, object]:
    """Legge una tabella TOML; una sezione mancante vale come tabella vuota."""
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"{path}: [{name}] deve essere una tabella TOML")
    return cast(Mapping[str, object], value)


def _table_list(path: Path, value: object, label: str) -> list[Mapping[str, object]]:
    """Valida una lista di tabelle TOML (``[[...]]``)."""
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"{path}: {label} deve essere una lista di tabelle TOML")
    return cast(list[Mapping[str, object]], value)


def _positive_amount(value: object, field: str) -> Decimal:
    """Importo da stringa decimale o intero TOML: positivo, finito, ``Decimal``.

    I float TOML sono rifiutati per non introdurre errori di rappresentazione; il messaggio nomina
    sempre il campo (``limit``, ``monthly_goal``, ``annual_goal``) e mai il valore respinto, che
    potrebbe finire nei log o su stderr.
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(f"{field} deve essere un numero decimale positivo")
    if isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, str):
        try:
            amount = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"{field} deve essere un numero decimale positivo") from exc
    else:
        raise ValueError(f"{field} deve essere un numero decimale positivo")
    if not valid_amount(amount):
        raise ValueError(f"{field} deve essere un numero decimale positivo")
    return amount


def _known_tags(path: Path, value: object, label: str, tags: frozenset[str]) -> frozenset[str]:
    """Valida una lista di tag e controlla che siano definiti in ``[tags]``.

    Il messaggio nomina la lista, mai i tag respinti (potrebbero essere valori scritti per errore).
    """
    names = _string_list(path, value, label)
    if any(name not in tags for name in names):
        raise ValueError(f"{path}: {label} usa tag non definiti in [tags]")
    return frozenset(names)


def _rule_filter(path: Path, value: object, rule_id: str, tags: frozenset[str]) -> RuleFilter:
    """Legge il filtro opzionale di una regola (categorie e/o tag)."""
    if value is None:
        return RuleFilter()
    if not isinstance(value, dict):
        raise ValueError(f"{path}: il filtro della regola '{rule_id}' deve essere una tabella")
    raw = cast(Mapping[str, object], value)
    unknown = sorted(set(raw) - _FILTER_KEYS)
    if unknown:
        raise ValueError(
            f"{path}: il filtro della regola '{rule_id}' ha campi sconosciuti: {', '.join(unknown)}"
        )
    categories_any = frozenset(
        _string_list(
            path,
            raw.get("categories_any", []),
            f"filtro categorie della regola '{rule_id}'",
        )
    )
    tags_any = _known_tags(
        path,
        raw.get("tags_any", []),
        f"filtro tag della regola '{rule_id}'",
        tags,
    )
    return RuleFilter(categories_any=categories_any, tags_any=tags_any)


def _load_rules(path: Path, data: Mapping[str, object], tags: frozenset[str]) -> tuple[Rule, ...]:
    """Regole esplicite ``[[rules]]`` e obiettivi ``[savings]``."""
    rules: list[Rule] = []
    seen_ids: set[str] = set()

    for raw_rule in _table_list(path, data.get("rules", []), "[[rules]]"):
        rule_id = raw_rule.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise ValueError(f"{path}: ogni [[rules]] deve avere un 'id' non vuoto")
        if rule_id.startswith(_RESERVED_PREFIXES):
            raise ValueError(
                f"{path}: id '{rule_id}' riservato: i prefissi 'savings:' e 'budget:' sono usati "
                "da [savings] e dai Budget di Notion"
            )
        unknown_keys = sorted(set(raw_rule) - _RULE_KEYS)
        if unknown_keys:
            raise ValueError(
                f"{path}: la regola '{rule_id}' ha campi sconosciuti: {', '.join(unknown_keys)}"
            )
        if rule_id in seen_ids:
            raise ValueError(f"{path}: id regola duplicato: '{rule_id}'")
        seen_ids.add(rule_id)

        name = raw_rule.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{path}: la regola '{rule_id}' deve avere un 'name' non vuoto")

        raw_type = raw_rule.get("type")
        if not isinstance(raw_type, str) or raw_type not in _VALID_RULE_TYPES:
            raise ValueError(f"{path}: la regola '{rule_id}' ha un 'type' non valido")
        rule_type = cast(RuleType, raw_type)

        limit = _positive_amount(raw_rule.get("limit"), f"limit (regola '{rule_id}')")
        if rule_type == "count_limit" and limit != limit.to_integral_value():
            raise ValueError(
                f"{path}: limit (regola '{rule_id}') di un conteggio deve essere intero"
            )
        rule_filter = _rule_filter(path, raw_rule.get("filter"), rule_id, tags)
        if rule_type != "minimum_savings" and not (
            rule_filter.categories_any or rule_filter.tags_any
        ):
            raise ValueError(
                f"{path}: la regola '{rule_id}' deve avere un filter con categorie o tag "
                "(un filtro vuoto conterebbe tutte le spese)"
            )
        if rule_type == "spending_limit" and not rule_filter.tags_any:
            raise ValueError(
                f"{path}: la regola '{rule_id}' deve filtrare almeno un tag (tags_any): i limiti "
                "di categoria si impostano solo con la property Budget in Notion"
            )

        enabled = raw_rule.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"{path}: 'enabled' della regola '{rule_id}' deve essere booleano")

        rules.append(
            Rule(
                id=rule_id,
                name=name,
                type=rule_type,
                limit=limit,
                filter=rule_filter,
                enabled=enabled,
                source="toml",
            )
        )

    savings = _section(data, "savings", path)
    for key, period, name in _SAVINGS_GOALS:
        if key in savings:
            rules.append(
                Rule(
                    id=f"savings:{period}",
                    name=name,
                    type="minimum_savings",
                    limit=_positive_amount(savings[key], key),
                    period=period,
                    source="toml",
                )
            )

    return tuple(rules)


def _load_budget_exclusions(
    path: Path, data: Mapping[str, object], tags: frozenset[str]
) -> tuple[BudgetExclusion, ...]:
    """Esclusioni ``[[budget_exclusions]]``: tag che tolgono righe dal budget di una categoria."""
    exclusions: list[BudgetExclusion] = []
    for raw in _table_list(path, data.get("budget_exclusions", []), "[[budget_exclusions]]"):
        category = raw.get("category")
        if not isinstance(category, str) or not category.strip():
            raise ValueError(
                f"{path}: ogni [[budget_exclusions]] deve avere una 'category' non vuota"
            )
        unknown = sorted(set(raw) - _EXCLUSION_KEYS)
        if unknown:
            raise ValueError(
                f"{path}: l'esclusione '{category}' ha campi sconosciuti: {', '.join(unknown)}"
            )
        tags_any = _known_tags(
            path,
            raw.get("tags_any", []),
            f"tags_any dell'esclusione '{category}'",
            tags,
        )
        if not tags_any:
            raise ValueError(f"{path}: l'esclusione '{category}' deve avere almeno un tag")
        exclusions.append(BudgetExclusion(category=category, tags_any=tags_any))
    return tuple(exclusions)


def _load_envelopes_database_id(path: Path, data: Mapping[str, object]) -> str | None:
    """Id del database Notion delle buste dalla sezione opzionale ``[envelopes]``.

    Sezione assente: buste disattivate (``None``). Se presente, ``database_id`` e obbligatorio e
    deve essere un id Notion di 32 caratteri esadecimali (trattini ammessi, maiuscole ammesse); il
    valore viene salvato cosi com'e, senza normalizzarlo.
    """
    if "envelopes" not in data:
        return None
    section = _section(data, "envelopes", path)
    unknown = sorted(set(section) - _ENVELOPES_KEYS)
    if unknown:
        raise ValueError(f"{path}: [envelopes] ha campi sconosciuti: {', '.join(unknown)}")
    value = section.get("database_id")
    if not isinstance(value, str):
        raise ValueError(f"{path}: [envelopes] database_id deve essere una stringa")
    compact = value.replace("-", "")
    if len(compact) != 32 or any(ch not in _HEX_DIGITS for ch in compact):
        raise ValueError(
            f"{path}: [envelopes] database_id deve essere un id Notion di 32 caratteri esadecimali"
        )
    return value


def _load_free_savings_account(path: Path, data: Mapping[str, object]) -> str | None:
    """Nome del conto centrale dalla sezione opzionale ``[free_savings]``.

    Sezione assente: calcolo disattivato (``None``). Se presente, ``account`` e obbligatorio e
    deve essere una stringa non vuota dopo ``strip()``; il valore viene salvato senza spazi ai
    bordi. Chiavi sconosciute o valori non validi sollevano ``ValueError``.
    """
    if "free_savings" not in data:
        return None
    section = _section(data, "free_savings", path)
    unknown = sorted(set(section) - _FREE_SAVINGS_KEYS)
    if unknown:
        raise ValueError(f"{path}: [free_savings] ha campi sconosciuti: {', '.join(unknown)}")
    value = section.get("account")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path}: [free_savings] account deve essere una stringa non vuota")
    return value.strip()


def load_finance_rules(path: Path = DEFAULT_RULES_PATH) -> FinanceRules:
    """Legge la configurazione completa delle regole dal TOML.

    Se il file manca solleva ``FileNotFoundError`` indicando l'esempio committato
    ``config/finance_rules.example.toml``. Le sezioni mancanti valgono come vuote; i valori
    incoerenti sollevano ``ValueError`` con un messaggio in italiano che nomina l'elemento.
    """
    if not path.exists():
        raise FileNotFoundError(
            f"File delle regole non trovato: {path}. "
            f"Copia config/finance_rules.example.toml in config/finance_rules.toml e adattalo."
        )

    with path.open("rb") as fh:
        data: dict[str, Any] = tomllib.load(fh)

    classification = _section(data, "classification", path)
    ledger = LedgerConfig(
        transfer_categories=frozenset(
            _string_list(
                path,
                classification.get("transfer_categories", []),
                "[classification] transfer_categories",
            )
        ),
        legacy_categories=frozenset(
            _string_list(
                path,
                classification.get("legacy_categories", []),
                "[classification] legacy_categories",
            )
        ),
        legacy_accounts=frozenset(
            _string_list(
                path,
                classification.get("legacy_accounts", []),
                "[classification] legacy_accounts",
            )
        ),
    )
    if not ledger.transfer_categories:
        raise ValueError(
            f"{path}: [classification] transfer_categories e obbligatorio: senza, i trasferimenti "
            "tra conti verrebbero contati come spese ed entrate"
        )
    ignore_budget_categories = frozenset(
        _string_list(
            path,
            classification.get("ignore_budget_categories", []),
            "[classification] ignore_budget_categories",
        )
    )

    raw_tags = _section(data, "tags", path)
    tags: dict[str, tuple[str, ...]] = {
        tag: _string_list(path, keywords, f"[tags] {tag}") for tag, keywords in raw_tags.items()
    }
    known_tags = frozenset(tags)

    checks = _section(data, "checks", path)
    poker_hints = _string_list(path, checks.get("poker_hints", []), "[checks] poker_hints")
    review_exclude = _string_list(path, checks.get("review_exclude", []), "[checks] review_exclude")

    return FinanceRules(
        ledger=ledger,
        ignore_budget_categories=ignore_budget_categories,
        tags=tags,
        poker_hints=poker_hints,
        review_exclude=review_exclude,
        rules=_load_rules(path, data, known_tags),
        budget_exclusions=_load_budget_exclusions(path, data, known_tags),
        envelopes_database_id=_load_envelopes_database_id(path, data),
        free_savings_account=_load_free_savings_account(path, data),
    )


def _load_checks_list(path: Path, key: str) -> tuple[str, ...]:
    """Legge una lista di stringhe da ``[checks] <key>``; vuota se il file non esiste."""
    if not path.exists():
        return ()
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    checks = data.get("checks", {})
    values = checks.get(key, []) if isinstance(checks, dict) else []
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError(f"{path}: [checks] {key} deve essere una lista di stringhe")
    return tuple(values)


def load_poker_hints(path: Path = DEFAULT_RULES_PATH) -> tuple[str, ...]:
    """Parole che indicano un probabile movimento di poker; vuoto se il file non esiste."""
    return _load_checks_list(path, "poker_hints")


def load_review_excludes(path: Path = DEFAULT_RULES_PATH) -> tuple[str, ...]:
    """Parole che rendono incerta una proposta di revisione; vuoto se il file non esiste."""
    return _load_checks_list(path, "review_exclude")
