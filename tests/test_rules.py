"""Passo 5a: regole di budget, tag e stati (dati inventati)."""

import datetime as dt
from decimal import Decimal

import pytest

from app.analysis.ledger import LedgerConfig, build_ledger
from app.analysis.records import StoredTx
from app.analysis.rules import (
    BudgetExclusion,
    Rule,
    RuleFilter,
    category_budget_rules,
    evaluate,
    tags_for,
)

CONFIG = LedgerConfig(
    transfer_categories=frozenset({"Prelievo"}),
    legacy_categories=frozenset({"Risparmio"}),
    legacy_accounts=frozenset({"Risparmio"}),
)
TAGS = {
    "delivery": ("glovo", "just eat"),
    "deepseek": ("deepseek",),
    "piano_telefono": ("operatore telefonico",),
}
MARCH_END = dt.date(2026, 3, 31)
AFTER_MARCH = dt.date(2026, 4, 2)
_ids = iter(range(10_000))


def tx(
    amount: str,
    name: str = "spesa",
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    date: dt.date = dt.date(2026, 3, 10),
) -> StoredTx:
    return StoredTx(
        page_id=f"p{next(_ids):04d}",
        name=name,
        amount=Decimal(amount),
        date=date,
        accounts=("Hype",),
        outcome_categories=outcome,
        income_categories=income,
    )


def limit_rule(
    rule_id: str,
    limit: str,
    categories: tuple[str, ...] = (),
    tags: tuple[str, ...] = (),
    rule_type: str = "spending_limit",
    **kw: object,
) -> Rule:
    return Rule(
        id=rule_id,
        name=rule_id,
        type=rule_type,  # type: ignore[arg-type]
        limit=Decimal(limit),
        filter=RuleFilter(categories_any=frozenset(categories), tags_any=frozenset(tags)),
        **kw,  # type: ignore[arg-type]
    )


def run(rule: Rule, rows: list[StoredTx], today: dt.date = AFTER_MARCH, **kw: object):  # type: ignore[no-untyped-def]
    ledger = build_ledger(rows, CONFIG)
    return evaluate(rule, ledger, period_end=MARCH_END, today=today, tags=TAGS, **kw)  # type: ignore[arg-type]


# ---------- tag ----------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Cena Glovo", {"delivery"}),
        ("ordine su JUST EAT ieri", {"delivery"}),
        ("glovoapp", set()),  # parola intera
        ("ricarica DeepSeek e glovo", {"delivery", "deepseek"}),
        ("bolletta operatore telefonico", {"piano_telefono"}),
        ("pane", set()),
    ],
)
def test_tags_come_from_whole_word_keywords_in_the_name(name: str, expected: set[str]) -> None:
    assert tags_for(tx("1", name=name), TAGS) == frozenset(expected)


# ---------- spending_limit ----------


def test_category_budget_sums_only_effective_expenses_of_that_category() -> None:
    rule = limit_rule(
        "budget:Eating Out and Takeway", "150", categories=("Eating Out and Takeway",)
    )
    rows = [
        tx("100", outcome=("Wants", "Eating Out and Takeway")),
        tx("30.50", outcome=("Wants", "Eating Out and Takeway")),
        tx("80", outcome=("Needs", "Supermarket")),
        tx("40", outcome=("Apparamento",)),  # rettifica: non e spesa
    ]

    result = run(rule, rows)

    assert result.value == Decimal("130.50")
    assert result.limit == Decimal("150")
    assert result.state == "WARNING"  # >= 80%
    assert len(result.page_ids) == 2


@pytest.mark.parametrize(
    ("spent", "state"),
    [
        ("100", "OK"),
        ("119.99", "OK"),
        ("120", "WARNING"),
        ("150", "LIMIT_REACHED"),
        ("150.01", "VIOLATED"),
    ],
)
def test_spending_limit_states(spent: str, state: str) -> None:
    rule = limit_rule("budget:Fun", "150", categories=("Fun",))

    assert run(rule, [tx(spent, outcome=("Wants", "Fun"))]).state == state


def test_tag_rule_and_category_plus_tag_filters_must_all_match() -> None:
    deepseek = limit_rule("deepseek", "10", tags=("deepseek",))
    ai_deepseek = limit_rule("ai-deepseek", "10", categories=("Subscriptions",), tags=("deepseek",))
    rows = [
        tx("5", name="credito DeepSeek", outcome=("Wants", "Subscriptions")),
        tx("7", name="credito deepseek", outcome=("Wants", "Fun")),
        tx("9", name="ChatGPT", outcome=("Wants", "Subscriptions")),
    ]

    assert run(deepseek, rows).value == Decimal("12.00")
    assert run(deepseek, rows).state == "VIOLATED"
    assert run(ai_deepseek, rows).value == Decimal("5.00")


def test_budget_exclusions_remove_tagged_rows_from_the_category_budget() -> None:
    rule = limit_rule("budget:Subscriptions", "70", categories=("Subscriptions",), source="notion")
    exclusions = (
        BudgetExclusion(category="Subscriptions", tags_any=frozenset({"piano_telefono"})),
    )
    rows = [
        tx("60", name="ChatGPT", outcome=("Wants", "Subscriptions")),
        tx("10", name="ricarica operatore telefonico", outcome=("Needs", "Subscriptions")),
    ]

    assert run(rule, rows).value == Decimal("70.00")
    assert run(rule, rows, exclusions=exclusions).value == Decimal("60.00")


# ---------- count_limit ----------


@pytest.mark.parametrize(("orders", "state"), [(1, "OK"), (2, "LIMIT_REACHED"), (3, "VIOLATED")])
def test_count_limit_counts_matching_expenses(orders: int, state: str) -> None:
    rule = limit_rule("delivery", "2", tags=("delivery",), rule_type="count_limit")
    rows = [
        tx("15", name=f"glovo {i}", outcome=("Wants", "Eating Out and Takeway"))
        for i in range(orders)
    ] + [tx("15", name="pizzeria", outcome=("Wants", "Eating Out and Takeway"))]

    result = run(rule, rows)

    assert result.value == Decimal(orders)
    assert result.state == state


# ---------- minimum_savings ----------


def _savings_rows() -> list[StoredTx]:
    return [
        tx("2000", income=("Salary",)),
        tx("20", income=("Other Income",)),
        tx("1500", outcome=("Needs", "Casa")),
        tx("100", outcome=("Poker",)),  # fuori dal flusso
        tx("500", outcome=("Prelievo",)),  # trasferimento: fuori
        tx("300", outcome=("Risparmio",)),  # legacy: fuori
    ]


def test_minimum_savings_uses_effective_income_minus_effective_expenses() -> None:
    rule = limit_rule("savings:month", "420", rule_type="minimum_savings")

    result = run(rule, _savings_rows())

    assert result.value == Decimal("520.00")
    assert result.state == "OK"


def test_minimum_savings_is_pending_until_the_period_ends_then_violated() -> None:
    rule = limit_rule("savings:month", "600", rule_type="minimum_savings")

    assert run(rule, _savings_rows(), today=MARCH_END).state == "PENDING"
    assert run(rule, _savings_rows(), today=AFTER_MARCH).state == "VIOLATED"


def test_minimum_savings_subtracts_sinking_quotas() -> None:
    rule = limit_rule("savings:month", "420", rule_type="minimum_savings")

    result = run(rule, _savings_rows(), sinking_quotas=Decimal("150"))

    assert result.value == Decimal("370.00")
    assert result.state == "VIOLATED"


# ---------- stati speciali ----------


def test_disabled_rule_and_unknown_ledger() -> None:
    disabled = limit_rule("budget:Fun", "10", categories=("Fun",), enabled=False)
    rule = limit_rule("budget:Fun", "10", categories=("Fun",))

    assert run(disabled, [tx("50", outcome=("Fun",))]).state == "DISABLED"
    unknown = evaluate(rule, None, period_end=MARCH_END, today=AFTER_MARCH, tags=TAGS)
    assert unknown.state == "UNKNOWN"
    assert unknown.value is None


def test_values_are_decimals_rounded_per_row() -> None:
    rule = limit_rule("budget:Fun", "100", categories=("Fun",))

    result = run(rule, [tx("10.005", outcome=("Fun",)), tx("10.005", outcome=("Fun",))])

    assert result.value == Decimal("20.02")


# ---------- regole dai Budget di Notion ----------


def test_category_budget_rules_skip_ignored_and_legacy_but_keep_zero() -> None:
    budgets = {
        "Eating Out and Takeway": Decimal("150"),
        "Casa": Decimal("550"),
        "Wants": Decimal("544.5"),
        "Needs": Decimal("907.5"),
        "Risparmio": Decimal("363"),
        "Fun": Decimal("0"),
    }

    rules = category_budget_rules(
        budgets,
        ignore=frozenset({"Wants", "Needs", "Savings"}),
        legacy=frozenset({"Risparmio"}),
    )

    assert [r.id for r in rules] == ["budget:Casa", "budget:Eating Out and Takeway", "budget:Fun"]
    casa = rules[0]
    assert casa.type == "spending_limit"
    assert casa.limit == Decimal("550")
    assert casa.filter.categories_any == frozenset({"Casa"})
    assert casa.source == "notion"
    assert casa.enabled
    assert rules[2].limit == Decimal("0")


def test_negative_notion_budget_is_an_error() -> None:
    with pytest.raises(ValueError, match="Casa"):
        category_budget_rules({"Casa": Decimal("-1")}, ignore=frozenset(), legacy=frozenset())


def test_zero_budget_means_do_not_spend() -> None:
    rule = limit_rule("budget:Fun", "0", categories=("Fun",))

    assert run(rule, [tx("5", outcome=("Wants", "Needs"))]).state == "LIMIT_REACHED"
    assert run(rule, [tx("5", outcome=("Wants", "Fun"))]).state == "VIOLATED"


def test_exclusions_apply_only_to_notion_budgets_and_rows_of_that_category() -> None:
    exclusions = (
        BudgetExclusion(category="Subscriptions", tags_any=frozenset({"piano_telefono"})),
    )
    phone_in_casa = tx("10", name="operatore telefonico casa", outcome=("Needs", "Casa"))
    phone_in_subs = tx("10", name="operatore telefonico", outcome=("Needs", "Subscriptions"))
    casa_and_subs = limit_rule(
        "budget:Casa", "500", categories=("Casa", "Subscriptions"), source="notion"
    )
    subs_count = limit_rule(
        "abbonamenti",
        "5",
        categories=("Subscriptions",),
        tags=("piano_telefono",),
        rule_type="count_limit",
    )

    # La riga Casa non ha la categoria esclusa: resta nel budget.
    result = run(casa_and_subs, [phone_in_casa, phone_in_subs], exclusions=exclusions)
    assert result.page_ids == (phone_in_casa.page_id,)
    # Una regola del TOML (non un budget Notion) non subisce esclusioni.
    assert run(subs_count, [phone_in_subs], exclusions=exclusions).value == Decimal("1")


def test_results_ignore_the_callers_decimal_context() -> None:
    import decimal

    savings = limit_rule("savings:month", "23.05", rule_type="minimum_savings")
    warning = limit_rule("budget:Fun", "123.45", categories=("Fun",))
    savings_rows = [tx("123.10", income=("Salary",)), tx("100", outcome=("Needs", "Casa"))]
    warning_rows = [tx("98.76", outcome=("Fun",))]
    expected = (run(savings, savings_rows), run(warning, warning_rows))

    with decimal.localcontext() as ctx:
        ctx.prec = 2
        assert (run(savings, savings_rows), run(warning, warning_rows)) == expected

    assert expected[0].value == Decimal("23.10") and expected[0].state == "OK"
    assert expected[1].state == "WARNING"


def test_exclusions_never_apply_to_count_rules_even_from_notion() -> None:
    exclusions = (
        BudgetExclusion(category="Subscriptions", tags_any=frozenset({"piano_telefono"})),
    )
    rule = limit_rule(
        "conteggio", "5", categories=("Subscriptions",), rule_type="count_limit", source="notion"
    )
    row = tx("10", name="operatore telefonico", outcome=("Needs", "Subscriptions"))

    assert run(rule, [row], exclusions=exclusions).value == Decimal("1")
