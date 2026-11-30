# app/finance_rules.py
"""
Configurazione personale delle regole FinanceGuardian (``config/finance_rules.toml``).

Il file reale e ignorato da git; per ora si legge solo ``[checks] poker_hints``. Le altre sezioni
(classificazione, tag, risparmio, regole) arrivano con il motore di analisi.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "config" / "finance_rules.toml"


def load_poker_hints(path: Path = DEFAULT_RULES_PATH) -> tuple[str, ...]:
    """Parole che indicano un probabile movimento di poker; vuoto se il file non esiste."""
    if not path.exists():
        return ()
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    checks = data.get("checks", {})
    hints = checks.get("poker_hints", []) if isinstance(checks, dict) else []
    if not isinstance(hints, list) or not all(isinstance(h, str) for h in hints):
        raise ValueError(f"{path}: [checks] poker_hints deve essere una lista di stringhe")
    return tuple(hints)
