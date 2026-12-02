"""Macro di `Eating Out and Takeway`: `Needs` solo per la mensa, altrimenti `Wants`."""

import datetime as dt
import os
from typing import Any

import pytest

from app.taxonomy import Taxonomy, set_taxonomy

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test")
os.environ.setdefault("NOTION_TOKEN", "test")
os.environ.setdefault("NOTION_DB_ID", "test")
os.environ.setdefault("OPENAI_API_KEY", "test")

from app.finance_service import notion_tx_from_llm  # noqa: E402
from app.llm import _build_system_prompt  # noqa: E402

EATING = "Eating Out and Takeway"


def _taxonomy(outcome: list[str] | None = None) -> Taxonomy:
    return Taxonomy(
        accounts=["Hype", "Poste Italiane"],
        outcome_categories=outcome or ["Wants", "Needs", "Savings", EATING, "Supermarket", "Casa"],
        income_categories=["Salary", "Other Income"],
    )


def _payload(description: str, outcome: list[str] | None) -> dict[str, Any]:
    return {
        "description": description,
        "amount": 1.5,
        "currency": "EUR",
        "account": "Poste Italiane",
        "date": dt.date.today().isoformat(),
        "outcome_categories": outcome,
        "income_categories": None,
        "notes": None,
    }


@pytest.mark.parametrize(
    ("description", "outcome"),
    [
        ("Ho speso 0.37 per acqua a lavoro con poste italiane", ["Needs", EATING]),
        ("Ho speso 0.80 per twix a lavoro", [EATING, "Needs"]),
        ("caffè al bar 1.20", [EATING]),
        ("pranzo fuori 12€", ["Wants", EATING]),
        ("macchinette a lavoro 1.10", ["Needs", "Wants", EATING]),
    ],
)
def test_eating_out_outside_canteen_is_wants(description: str, outcome: list[str]) -> None:
    set_taxonomy(_taxonomy())
    tx = notion_tx_from_llm(_payload(description, outcome))
    assert tx.outcome_categories == ["Wants", EATING]


@pytest.mark.parametrize(
    ("description", "outcome"),
    [
        ("Ho speso 8.52 in mensa a lavoro", ["Wants", EATING]),
        ("Ho speso 8.52 per la Mensa", [EATING]),
        ("mensa aziendale 7€", ["Needs", EATING]),
    ],
)
def test_canteen_is_needs(description: str, outcome: list[str]) -> None:
    set_taxonomy(_taxonomy())
    tx = notion_tx_from_llm(_payload(description, outcome))
    assert tx.outcome_categories == ["Needs", EATING]


def test_mensa_only_as_whole_word() -> None:
    set_taxonomy(_taxonomy())
    tx = notion_tx_from_llm(_payload("pranzo con mensalità 10€", ["Needs", EATING]))
    assert tx.outcome_categories == ["Wants", EATING]


def test_other_categories_unchanged() -> None:
    set_taxonomy(_taxonomy())
    tx = notion_tx_from_llm(_payload("spesa al supermercato a lavoro", ["Wants", "Supermarket"]))
    assert tx.outcome_categories == ["Wants", "Supermarket"]
    tx = notion_tx_from_llm(_payload("mensa: bolletta", ["Needs", "Casa"]))
    assert tx.outcome_categories == ["Needs", "Casa"]


def test_savings_macro_is_kept() -> None:
    set_taxonomy(_taxonomy())
    tx = notion_tx_from_llm(_payload("pranzo 10€", ["Savings", EATING]))
    assert tx.outcome_categories == ["Savings", EATING]


def test_macro_missing_from_taxonomy_leaves_categories() -> None:
    set_taxonomy(_taxonomy(["Needs", EATING]))
    tx = notion_tx_from_llm(_payload("caffè al bar", ["Needs", EATING]))
    assert tx.outcome_categories == ["Needs", EATING]


def test_prompt_states_eating_out_rule() -> None:
    set_taxonomy(_taxonomy())
    prompt = _build_system_prompt()
    assert "mensa" in prompt
    assert "macchinette" in prompt
