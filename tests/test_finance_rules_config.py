"""Passo 5b: configurazione delle regole dal TOML (valori inventati)."""

from decimal import Decimal
from pathlib import Path

import pytest

from app.finance_rules import load_finance_rules

EXAMPLE = Path(__file__).resolve().parent.parent / "config" / "finance_rules.example.toml"

FULL = """
[classification]
transfer_categories      = ["Prelievo"]
legacy_categories        = ["Risparmio"]
legacy_accounts          = ["Risparmio"]
ignore_budget_categories = ["Wants", "Needs", "Savings"]

[tags]
delivery       = ["glovo", "just eat"]
deepseek       = ["deepseek"]
piano_telefono = ["operatore telefonico"]

[checks]
poker_hints    = ["sito poker"]
review_exclude = ["corso"]

[savings]
monthly_goal = "300.00"
annual_goal  = "3600.00"

[[rules]]
id = "delivery"
name = "Delivery"
type = "count_limit"
filter = { tags_any = ["delivery"] }
limit = 3

[[rules]]
id = "deepseek"
name = "Crediti DeepSeek"
type = "spending_limit"
filter = { tags_any = ["deepseek"] }
limit = "15.00"

[[rules]]
id = "barbiere-visite"
name = "Barbiere (visite)"
type = "count_limit"
filter = { categories_any = ["Barbiere"] }
limit = 2
enabled = false

[[budget_exclusions]]
category = "Subscriptions"
tags_any = ["piano_telefono"]
"""


CLASSIFICATION = '[classification]\ntransfer_categories = ["Prelievo"]\n'


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "rules.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_full_config_is_parsed(tmp_path: Path) -> None:
    rules = load_finance_rules(_write(tmp_path, FULL))

    assert rules.ledger.transfer_categories == frozenset({"Prelievo"})
    assert rules.ledger.legacy_categories == frozenset({"Risparmio"})
    assert rules.ledger.legacy_accounts == frozenset({"Risparmio"})
    assert rules.ignore_budget_categories == frozenset({"Wants", "Needs", "Savings"})
    assert rules.tags["delivery"] == ("glovo", "just eat")
    assert rules.poker_hints == ("sito poker",)
    assert rules.review_exclude == ("corso",)
    assert rules.budget_exclusions[0].category == "Subscriptions"
    assert rules.budget_exclusions[0].tags_any == frozenset({"piano_telefono"})

    by_id = {r.id: r for r in rules.rules}
    assert by_id["delivery"].type == "count_limit"
    assert by_id["delivery"].limit == Decimal("3")
    assert by_id["delivery"].filter.tags_any == frozenset({"delivery"})
    assert by_id["deepseek"].limit == Decimal("15.00")
    assert by_id["barbiere-visite"].filter.categories_any == frozenset({"Barbiere"})
    assert not by_id["barbiere-visite"].enabled
    assert all(r.source == "toml" for r in rules.rules)


def test_savings_goals_become_minimum_savings_rules(tmp_path: Path) -> None:
    rules = load_finance_rules(_write(tmp_path, FULL))
    by_id = {r.id: r for r in rules.rules}

    month = by_id["savings:month"]
    year = by_id["savings:year"]
    assert (month.type, month.limit, month.period) == (
        "minimum_savings",
        Decimal("300.00"),
        "month",
    )
    assert (year.type, year.limit, year.period) == ("minimum_savings", Decimal("3600.00"), "year")


def test_minimal_config_uses_empty_defaults(tmp_path: Path) -> None:
    rules = load_finance_rules(
        _write(tmp_path, '[classification]\ntransfer_categories = ["Prelievo"]\n')
    )

    assert rules.ledger.transfer_categories == frozenset({"Prelievo"})
    assert rules.ledger.legacy_categories == frozenset()
    assert rules.tags == {}
    assert rules.rules == ()
    assert rules.budget_exclusions == ()


def test_missing_file_points_to_the_example(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="finance_rules.example.toml"):
        load_finance_rules(tmp_path / "missing.toml")


@pytest.mark.parametrize(
    ("snippet", "message"),
    [
        ('[[rules]]\nid = "x"\nname = "X"\ntype = "boh"\nlimit = 1\n', "type"),
        # limiti di categoria solo da Notion: uno spending_limit del TOML richiede un tag
        (
            '[[rules]]\nid = "x"\nname = "X"\ntype = "spending_limit"\nlimit = "5"\n'
            'filter = { categories_any = ["Casa"] }\n',
            "tag",
        ),
        # filtro vuoto: conterebbe tutte le spese
        ('[[rules]]\nid = "x"\nname = "X"\ntype = "count_limit"\nlimit = 1\n', "filter"),
        # refusi: campi sconosciuti
        (
            '[[rules]]\nid = "x"\nname = "X"\ntype = "count_limit"\nlimit = 1\n'
            'filter = { category_any = ["Casa"] }\n',
            "category_any",
        ),
        (
            '[[rules]]\nid = "x"\nname = "X"\ntype = "count_limit"\nlimit = 1\n'
            'warning_ratio = "0.5"\nfilter = { categories_any = ["Casa"] }\n',
            "warning_ratio",
        ),
        # conteggi interi
        (
            '[[rules]]\nid = "x"\nname = "X"\ntype = "count_limit"\nlimit = "1.5"\n'
            'filter = { categories_any = ["Casa"] }\n',
            "limit",
        ),
        # prefisso riservato ai budget Notion
        (
            '[[rules]]\nid = "budget:Casa"\nname = "X"\ntype = "count_limit"\nlimit = 1\n'
            'filter = { categories_any = ["Casa"] }\n',
            "budget:",
        ),
        ('[[rules]]\nid = "x"\nname = "X"\ntype = "count_limit"\nlimit = 1.5\n', "limit"),
        ('[[rules]]\nid = "x"\nname = "X"\ntype = "spending_limit"\nlimit = "-3"\n', "limit"),
        ('[[rules]]\nid = "x"\nname = "X"\ntype = "spending_limit"\nlimit = "abc"\n', "limit"),
        (
            '[[rules]]\nid = "x"\nname = "X"\ntype = "count_limit"\nlimit = 1\n'
            'filter = { tags_any = ["inesistente"] }\n',
            "filtro tag della regola 'x'",
        ),
        (
            '[[rules]]\nid = "x"\nname = "X"\ntype = "count_limit"\nlimit = 1\n'
            'filter = { categories_any = ["Casa"] }\n'
            '[[rules]]\nid = "x"\nname = "Y"\ntype = "count_limit"\nlimit = 2\n'
            'filter = { categories_any = ["Casa"] }\n',
            "x",
        ),
        (
            '[[rules]]\nid = "savings:month"\nname = "X"\ntype = "count_limit"\nlimit = 1\n',
            "savings",
        ),
        ("[savings]\nmonthly_goal = 300.5\n", "monthly_goal"),
        (
            '[[budget_exclusions]]\ncategory = "Subscriptions"\ntags_any = ["nessuno"]\n',
            "Subscriptions",
        ),
    ],
)
def test_invalid_config_is_rejected_with_a_clear_message(
    tmp_path: Path, snippet: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        load_finance_rules(_write(tmp_path, CLASSIFICATION + snippet))


def test_committed_example_is_valid_and_uses_invented_values() -> None:
    rules = load_finance_rules(EXAMPLE)

    assert rules.ledger.transfer_categories
    assert {r.type for r in rules.rules} >= {"count_limit", "spending_limit", "minimum_savings"}
    text = EXAMPLE.read_text(encoding="utf-8")
    assert "inventat" in text.casefold()


def test_classification_transfer_categories_are_required(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="transfer_categories"):
        load_finance_rules(_write(tmp_path, '[checks]\npoker_hints = ["x"]\n'))


@pytest.mark.parametrize("names", ['[""]', '["   "]', '["Prelievo", ""]'])
def test_blank_category_names_are_rejected(tmp_path: Path, names: str) -> None:
    with pytest.raises(ValueError, match="transfer_categories"):
        load_finance_rules(_write(tmp_path, f"[classification]\ntransfer_categories = {names}\n"))


@pytest.mark.parametrize(
    "snippet",
    [
        '[[budget_exclusions]]\ncategory = "Subscriptions"\ntag_any = ["piano_telefono"]\n',
        '[[budget_exclusions]]\ncategory = "Subscriptions"\ntags_any = []\n',
    ],
)
def test_budget_exclusion_typos_and_empty_tags_are_rejected(tmp_path: Path, snippet: str) -> None:
    text = CLASSIFICATION + '[tags]\npiano_telefono = ["iliad"]\n' + snippet
    with pytest.raises(ValueError, match="Subscriptions"):
        load_finance_rules(_write(tmp_path, text))


def test_absurd_limits_are_rejected(tmp_path: Path) -> None:
    text = (
        CLASSIFICATION
        + '[tags]\nx = ["x"]\n[[rules]]\nid = "x"\nname = "X"\ntype = "spending_limit"\n'
        + 'limit = "1E+1000001"\nfilter = { tags_any = ["x"] }\n'
    )
    with pytest.raises(ValueError, match="limit"):
        load_finance_rules(_write(tmp_path, text))


# ---------- buste virtuali (passo 9) ----------

ENV_ID = "0123456789abcdef0123456789abcdef"
ENV_ID_DASHED = "01234567-89ab-cdef-0123-456789abcdef"


def test_envelopes_are_disabled_without_the_section(tmp_path: Path) -> None:
    rules = load_finance_rules(_write(tmp_path, CLASSIFICATION))

    assert rules.envelopes_database_id is None


@pytest.mark.parametrize("db_id", [ENV_ID, ENV_ID_DASHED, ENV_ID.upper()])
def test_envelopes_database_id_is_read(tmp_path: Path, db_id: str) -> None:
    text = CLASSIFICATION + f'[envelopes]\ndatabase_id = "{db_id}"\n'

    rules = load_finance_rules(_write(tmp_path, text))

    assert rules.envelopes_database_id == db_id


@pytest.mark.parametrize(
    "snippet",
    [
        "[envelopes]\n",
        '[envelopes]\ndatabase_id = ""\n',
        '[envelopes]\ndatabase_id = "non-un-id"\n',
        f'[envelopes]\ndatabase_id = "{ENV_ID}0"\n',
        "[envelopes]\ndatabase_id = 123\n",
        f'[envelopes]\ndatabase_id = "{ENV_ID}"\ndatabse = "x"\n',
        f'envelopes = "{ENV_ID}"\n',
    ],
)
def test_invalid_envelopes_config_is_rejected(tmp_path: Path, snippet: str) -> None:
    with pytest.raises(ValueError, match="envelopes"):
        load_finance_rules(_write(tmp_path, snippet + CLASSIFICATION))


def test_committed_example_documents_envelopes_with_a_placeholder() -> None:
    rules = load_finance_rules(EXAMPLE)
    text = EXAMPLE.read_text(encoding="utf-8")

    assert rules.envelopes_database_id is None
    assert "[envelopes]" in text
    assert "database_id" in text
