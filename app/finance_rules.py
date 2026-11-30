# app/finance_rules.py
"""
Configurazione personale delle regole FinanceGuardian (``config/finance_rules.toml``).

Il file reale e ignorato da git; per ora si leggono ``[checks] poker_hints`` e
``[checks] review_exclude``. Le altre sezioni (classificazione, tag, risparmio, regole) arrivano
con il motore di analisi.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "config" / "finance_rules.toml"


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
