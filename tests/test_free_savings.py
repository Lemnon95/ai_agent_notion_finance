"""Blocco free-savings: saldo del conto centrale e risparmi liberi (motore puro e configurazione).

Dati inventati: nessun importo o nome reale.
"""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from app.analysis.envelopes import EnvelopeKind, EnvelopeReport
from app.analysis.free_savings import (
    AccountBalance,
    AccountRows,
    account_balance,
    free_savings,
)
from app.analysis.records import StoredTx
from app.finance_rules import load_finance_rules

ACCOUNT = "Conto Centrale"
TODAY = dt.date(2026, 12, 3)
EXAMPLE = Path(__file__).resolve().parent.parent / "config" / "finance_rules.example.toml"


def row(
    page_id: str,
    amount: str | None,
    date: dt.date | None,
    *,
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    accounts: tuple[str, ...] = (ACCOUNT,),
    unresolved: bool = False,
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=f"movimento {page_id}",
        amount=None if amount is None else Decimal(amount),
        date=date,
        accounts=accounts,
        outcome_categories=outcome,
        income_categories=income,
        unresolved_relations={"Account": ("id-sconosciuto",)} if unresolved else {},
    )


def balance_of(*rows: StoredTx, start: str = "1000") -> AccountBalance:
    return account_balance(ACCOUNT, AccountRows(Decimal(start), tuple(rows)), TODAY)


# --- saldo del conto: stessa regola di Current Balance in Notion, fino a oggi -----------------


def test_balance_is_starting_balance_plus_income_minus_outcome_of_every_kind() -> None:
    result = balance_of(
        row("r1", "200", dt.date(2026, 11, 1), income=("Stipendio",)),
        row("r2", "50", dt.date(2026, 11, 2), outcome=("Needs", "Spesa")),
        # Trasferimenti e rettifiche contano come in Notion: conteggio meccanico per conto.
        row("r3", "100", dt.date(2026, 11, 3), outcome=("Prelievo",)),
        row("r4", "3.5", dt.date(2026, 11, 4), income=("Apparamento",)),
        row("r5", "20", dt.date(2026, 11, 5), outcome=("Poker",)),
    )

    assert result == AccountBalance(
        balance=Decimal("1033.5"), future_rows=0, undated_rows=0, problems=()
    )


def test_rows_after_today_are_left_out_and_counted() -> None:
    result = balance_of(
        row("oggi", "10", TODAY, income=("Altro",)),
        row("domani", "500", TODAY + dt.timedelta(days=1), income=("Stipendio",)),
        row("poi", "70", dt.date(2027, 1, 1), outcome=("Casa",)),
    )

    assert result.balance == Decimal("1010")
    assert result.future_rows == 2
    assert result.undated_rows == 0


def test_rows_without_date_are_counted_like_notion_and_reported() -> None:
    result = balance_of(
        row("nd1", "10", None, income=("Altro",)),
        row("nd2", "4", None, outcome=("Casa",)),
    )

    assert result.balance == Decimal("1006")
    assert result.undated_rows == 2
    assert result.problems == ()


def test_negative_amounts_are_summed_as_they_are() -> None:
    result = balance_of(row("neg", "-5", dt.date(2026, 11, 1), outcome=("Casa",)))

    assert result.balance == Decimal("1005")


def test_rows_of_other_accounts_are_ignored() -> None:
    result = balance_of(
        row("altro", "80", dt.date(2026, 11, 1), outcome=("Casa",), accounts=("Altro Conto",))
    )

    assert result.balance == Decimal("1000")
    assert result.problems == ()


def test_invalid_rows_up_to_today_make_the_balance_incomplete() -> None:
    result = balance_of(
        row("ok", "10", dt.date(2026, 11, 1), income=("Altro",)),
        row("xor", "10", dt.date(2026, 11, 3), outcome=("Casa",), income=("Altro",)),
        row("nocat", "10", dt.date(2026, 11, 2)),
        row("noamount", None, None, outcome=("Casa",)),
        row("unres", "10", dt.date(2026, 11, 2), outcome=("Casa",), unresolved=True),
        row(
            "multi",
            "10",
            dt.date(2026, 11, 4),
            outcome=("Casa",),
            accounts=(ACCOUNT, "Altro Conto"),
        ),
        # Dopo oggi non conta: niente problema.
        row("future-bad", "10", TODAY + dt.timedelta(days=3)),
    )

    by_id = {problem.page_id: problem.codes for problem in result.problems}
    assert by_id == {
        "noamount": ("missing_amount",),
        "nocat": ("no_category",),
        "unres": ("unresolved_relations",),
        "xor": ("xor_violation",),
        "multi": ("multiple_accounts",),
    }
    # Ordine per data (senza data in testa) e page_id.
    assert [problem.page_id for problem in result.problems] == [
        "noamount",
        "nocat",
        "unres",
        "xor",
        "multi",
    ]
    assert result.problems[0].date is None
    assert result.problems[0].name == "movimento noamount"
    assert result.future_rows == 1


def test_non_finite_amount_is_an_invalid_row() -> None:
    result = balance_of(row("nan", "NaN", dt.date(2026, 11, 1), outcome=("Casa",)))

    assert result.balance == Decimal("1000")
    assert [p.codes for p in result.problems] == [("invalid_amount",)]


# --- risparmi liberi: conto − buste − bankroll, saldi negativi contati zero ------------------


def report(name: str, kind: EnvelopeKind, balance: str) -> EnvelopeReport:
    return EnvelopeReport(
        page_id=f"page-{name}",
        name=name,
        kind=kind,
        initial_balance=Decimal("0"),
        initial_date=dt.date(2026, 11, 30),
        due_date=None,
        quota=None,
        month_quota=Decimal("0"),
        accrued=Decimal("0"),
        paid_out=Decimal("0"),
        paid_in=Decimal("0"),
        month_out=Decimal("0"),
        month_in=Decimal("0"),
        balance=Decimal(balance),
        flags=(),
        page_ids=(),
    )


def test_free_savings_subtracts_envelopes_and_bankroll_counting_negatives_as_zero() -> None:
    balance = AccountBalance(balance=Decimal("1000"), future_rows=2, undated_rows=1, problems=())
    reports = [
        report("Busta A", "accantonamento", "120"),
        report("Busta B", "accantonamento", "-30"),
        report("Bankroll", "bankroll", "200"),
    ]

    result = free_savings(ACCOUNT, balance, reports)

    assert result.account == ACCOUNT
    assert result.account_balance == Decimal("1000")
    assert result.envelopes == Decimal("120")
    assert result.bankroll == Decimal("200")
    assert result.free == Decimal("680")
    assert result.uncovered == ("Busta B",)
    assert result.future_rows == 2
    assert result.undated_rows == 1


def test_negative_bankroll_counts_zero_and_free_can_be_negative() -> None:
    balance = AccountBalance(balance=Decimal("100"), future_rows=0, undated_rows=0, problems=())
    reports = [
        report("Bankroll", "bankroll", "-15"),
        report("Busta A", "accantonamento", "150.25"),
    ]

    result = free_savings(ACCOUNT, balance, reports)

    assert result.bankroll == Decimal("0")
    assert result.envelopes == Decimal("150.25")
    assert result.free == Decimal("-50.25")
    assert result.uncovered == ("Bankroll",)


def test_free_savings_without_envelopes_is_the_account_balance() -> None:
    balance = AccountBalance(balance=Decimal("42"), future_rows=0, undated_rows=0, problems=())

    result = free_savings(ACCOUNT, balance, [])

    assert (result.envelopes, result.bankroll, result.free) == (
        Decimal("0"),
        Decimal("0"),
        Decimal("42"),
    )
    assert result.uncovered == ()


def test_free_savings_refuses_an_incomplete_balance() -> None:
    balance = balance_of(row("nocat", "10", dt.date(2026, 11, 2)))

    with pytest.raises(ValueError):
        free_savings(ACCOUNT, balance, [])


# --- configurazione [free_savings] ------------------------------------------------------------


CLASSIFICATION = '[classification]\ntransfer_categories = ["Prelievo"]\n'


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "rules.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_free_savings_is_disabled_without_the_section(tmp_path: Path) -> None:
    rules = load_finance_rules(_write(tmp_path, CLASSIFICATION))

    assert rules.free_savings_account is None


@pytest.mark.parametrize("value", ["Conto Centrale", "  Conto Centrale  "])
def test_free_savings_account_is_read_and_stripped(tmp_path: Path, value: str) -> None:
    text = CLASSIFICATION + f'[free_savings]\naccount = "{value}"\n'

    rules = load_finance_rules(_write(tmp_path, text))

    assert rules.free_savings_account == "Conto Centrale"


@pytest.mark.parametrize(
    "snippet",
    [
        "[free_savings]\n",
        '[free_savings]\naccount = ""\n',
        '[free_savings]\naccount = "   "\n',
        "[free_savings]\naccount = 123\n",
        '[free_savings]\naccount = ["Conto Centrale"]\n',
        '[free_savings]\naccount = "Conto Centrale"\naccounts = "x"\n',
        'free_savings = "Conto Centrale"\n',
    ],
)
def test_invalid_free_savings_config_is_rejected(tmp_path: Path, snippet: str) -> None:
    with pytest.raises(ValueError, match="free_savings"):
        load_finance_rules(_write(tmp_path, snippet + CLASSIFICATION))


def test_committed_example_documents_free_savings_commented() -> None:
    rules = load_finance_rules(EXAMPLE)
    text = EXAMPLE.read_text(encoding="utf-8")

    assert rules.free_savings_account is None
    assert "# [free_savings]" in text
    assert "# account = " in text
