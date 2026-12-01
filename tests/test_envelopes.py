"""Passo 9: buste virtuali (accantonamenti e bankroll), motore puro (dati inventati)."""

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest

from app.analysis.envelopes import (
    Envelope,
    EnvelopeReport,
    ceil_cent,
    cycle_quota,
    envelope_reports,
    matching_envelopes,
    months_between,
    quota_in_month,
    quotas_in_months,
    sinking_matcher,
    validate_envelopes,
)
from app.analysis.ledger import LedgerConfig, build_ledger
from app.analysis.records import StoredTx

CONFIG = LedgerConfig(
    transfer_categories=frozenset({"Prelievo"}),
    legacy_categories=frozenset({"Salvadanaio"}),
    legacy_accounts=frozenset({"Salvadanaio"}),
)
REBASE = dt.date(2026, 11, 30)


def env(
    name: str = "Revisione caldaia",
    *,
    kind: Any = "accantonamento",
    initial_balance: str = "50",
    initial_date: dt.date = REBASE,
    target_amount: str | None = "200",
    due_date: dt.date | None = dt.date(2027, 3, 31),
    period_months: int | None = 12,
    manual_quota: str | None = None,
    keywords: tuple[str, ...] = ("caldaia",),
    page_id: str | None = None,
) -> Envelope:
    return Envelope(
        page_id=page_id or f"env-{name}",
        name=name,
        kind=kind,
        initial_balance=Decimal(initial_balance),
        initial_date=initial_date,
        target_amount=None if target_amount is None else Decimal(target_amount),
        due_date=due_date,
        period_months=period_months,
        manual_quota=None if manual_quota is None else Decimal(manual_quota),
        keywords=keywords,
    )


def manual(name: str = "Spese comuni", quota: str = "15.5", **kw: Any) -> Envelope:
    params: dict[str, Any] = dict(
        target_amount=None,
        due_date=None,
        period_months=None,
        manual_quota=quota,
        keywords=("spese comuni",),
    )
    params.update(kw)
    return env(name, **params)


def bankroll(name: str = "Gioco Online", initial_balance: str = "100", **kw: Any) -> Envelope:
    params: dict[str, Any] = dict(
        kind="bankroll",
        initial_balance=initial_balance,
        target_amount=None,
        due_date=None,
        period_months=None,
        keywords=(),
    )
    params.update(kw)
    return env(name, **params)


def tx(
    page_id: str,
    amount: str | None,
    date: dt.date | None,
    name: str,
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=None if amount is None else Decimal(amount),
        date=date,
        accounts=("Conto Prova",),
        outcome_categories=outcome,
        income_categories=income,
    )


# --- mesi e arrotondamento -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "months"),
    [
        (dt.date(2026, 11, 30), dt.date(2027, 7, 27), 8),
        (dt.date(2026, 11, 30), dt.date(2026, 12, 1), 1),
        (dt.date(2026, 11, 1), dt.date(2026, 11, 30), 0),
        (dt.date(2026, 11, 30), dt.date(2026, 10, 31), -1),
        (dt.date(2025, 1, 31), dt.date(2026, 12, 1), 23),
    ],
)
def test_months_between_counts_calendar_months(start: dt.date, end: dt.date, months: int) -> None:
    assert months_between(start, end) == months


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("33.3333", "33.34"),
        ("10", "10.00"),
        ("10.001", "10.01"),
        ("10.0000001", "10.01"),
        ("12.34", "12.34"),
    ],
)
def test_ceil_cent_rounds_up_to_the_cent(value: str, expected: str) -> None:
    result = ceil_cent(Decimal(value))
    assert result == Decimal(expected)
    assert str(result) == expected


# --- quota del ciclo -----------------------------------------------------------------------


def test_cycle_quota_spreads_the_missing_amount_over_the_months_rounding_up() -> None:
    # (200 - 50) / 4 mesi (dicembre-marzo) = 37,50
    assert cycle_quota(env()) == Decimal("37.50")
    # 100 / 3 mesi = 33,333... -> 33,34 (per eccesso)
    three = env(initial_balance="0", target_amount="100", due_date=dt.date(2027, 2, 15))
    assert cycle_quota(three) == Decimal("33.34")


def test_cycle_quota_is_zero_when_the_envelope_is_already_full() -> None:
    assert cycle_quota(env(initial_balance="250")) == Decimal("0.00")
    assert cycle_quota(env(initial_balance="200")) == Decimal("0.00")


@pytest.mark.parametrize(
    "due", [dt.date(2026, 11, 30), dt.date(2026, 11, 1), dt.date(2026, 10, 15)]
)
def test_cycle_quota_with_no_months_left_is_zero(due: dt.date) -> None:
    assert cycle_quota(env(due_date=due)) == Decimal("0.00")


def test_manual_quota_without_due_date_is_used_rounded_to_the_cent() -> None:
    assert cycle_quota(manual(quota="15.5")) == Decimal("15.50")
    assert cycle_quota(manual(quota="15.555")) == Decimal("15.56")


def test_bankroll_has_no_quota() -> None:
    assert cycle_quota(bankroll()) is None


# --- quote maturate ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("year", "month", "expected"),
    [
        (2026, 10, "0.00"),
        (2026, 11, "0.00"),  # mese della data saldo: nessuna quota
        (2026, 12, "37.50"),
        (2027, 1, "37.50"),
        (2027, 3, "37.50"),  # mese di scadenza incluso
        (2027, 4, "0.00"),  # dopo la scadenza: stop
    ],
)
def test_quotas_accrue_after_the_rebase_month_until_the_due_month(
    year: int, month: int, expected: str
) -> None:
    assert quota_in_month(env(), year, month) == Decimal(expected)


def test_rebase_on_the_first_day_still_skips_its_own_month() -> None:
    first = env(initial_date=dt.date(2026, 12, 1), due_date=dt.date(2027, 2, 28))
    assert quota_in_month(first, 2026, 12) == Decimal("0.00")
    assert quota_in_month(first, 2027, 1) == Decimal("75.00")


def test_manual_quota_accrues_every_month_after_the_rebase() -> None:
    m = manual()
    assert quota_in_month(m, 2026, 11) == Decimal("0.00")
    assert quota_in_month(m, 2026, 12) == Decimal("15.50")
    assert quota_in_month(m, 2030, 6) == Decimal("15.50")


def test_no_quota_when_no_months_are_left_or_for_the_bankroll() -> None:
    late = env(due_date=dt.date(2026, 11, 30))
    assert quota_in_month(late, 2026, 12) == Decimal("0.00")
    assert quota_in_month(bankroll(), 2026, 12) == Decimal("0.00")


def test_quotas_in_months_sums_every_envelope_over_the_range() -> None:
    envelopes = [env(), manual(), bankroll()]

    assert quotas_in_months(envelopes, 2027, 1, 1) == Decimal("53.00")
    # gennaio-aprile 2027: 3 quote da 37,50 (aprile e dopo la scadenza) + 4 da 15,50
    assert quotas_in_months(envelopes, 2027, 1, 4) == Decimal("174.50")
    assert quotas_in_months(envelopes, 2026, 1, 11) == Decimal("0.00")
    assert quotas_in_months([], 2027, 1, 12) == Decimal("0.00")


# --- validazione ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"due_date": None, "manual_quota": None}, "Quota manuale"),
        ({"target_amount": None}, "Importo previsto"),
        ({"manual_quota": "10"}, "Quota manuale"),
        ({"manual_quota": "-1", "due_date": None}, "Quota manuale"),
        ({"target_amount": "-5"}, "Importo previsto"),
        ({"target_amount": "NaN"}, "Importo previsto"),
        ({"initial_balance": "Infinity"}, "Saldo iniziale"),
        ({"initial_balance": "1E+31"}, "Saldo iniziale"),
        ({"period_months": 0}, "Periodicita"),
        ({"keywords": ("caldaia", "  ")}, "Parole chiave"),
        ({"kind": "salvadanaio"}, "Tipo"),
        ({"initial_date": dt.date(1899, 12, 31)}, "Data saldo iniziale"),
        ({"due_date": dt.date(2101, 1, 1)}, "Scadenza"),
    ],
)
def test_invalid_envelopes_are_rejected_naming_the_envelope(
    kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message) as exc:
        env("Busta Strana", **kwargs)
    assert "Busta Strana" in str(exc.value)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"manual_quota": "5"},
        {"due_date": dt.date(2027, 1, 1), "target_amount": "10"},
        {"keywords": ("tavolo",)},
    ],
)
def test_bankroll_rejects_quota_fields_and_keywords(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="Gioco Online"):
        bankroll(**kwargs)


def test_envelope_without_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="senza nome"):
        env("  ")


def test_target_amount_without_due_date_is_allowed_with_a_manual_quota() -> None:
    assert cycle_quota(manual(target_amount="300")) == Decimal("15.50")


def test_validate_envelopes_rejects_duplicate_names_and_two_bankrolls() -> None:
    validate_envelopes([env(), manual(), bankroll()])
    with pytest.raises(ValueError, match="Revisione caldaia"):
        validate_envelopes([env(), env("revisione CALDAIA", page_id="other")])
    with pytest.raises(ValueError, match="bankroll"):
        validate_envelopes([bankroll(), bankroll("Secondo Gioco", page_id="b2")])


# --- collegamento delle righe --------------------------------------------------------------


def test_keywords_match_whole_words_case_insensitively() -> None:
    envelopes = [env()]
    day = dt.date(2026, 12, 5)

    assert matching_envelopes(
        tx("t1", "10", day, "Revisione CALDAIA casa", outcome=("Casa",)), envelopes
    )
    assert not matching_envelopes(tx("t2", "10", day, "caldaiaxyz", outcome=("Casa",)), envelopes)
    assert not matching_envelopes(tx("t3", "10", day, "caldaie", outcome=("Casa",)), envelopes)


def test_multi_word_keywords_match_as_a_phrase() -> None:
    envelopes = [manual()]
    day = dt.date(2026, 12, 5)

    assert matching_envelopes(
        tx("t1", "10", day, "rata Spese  Comuni dicembre", outcome=("Casa",)), envelopes
    )
    assert not matching_envelopes(
        tx("t2", "10", day, "spese varie comuni", outcome=("Casa",)), envelopes
    )


@pytest.mark.parametrize(
    ("date", "linked"),
    [
        (None, False),
        (dt.date(2026, 11, 29), False),
        (REBASE, False),  # il giorno del ribasamento e gia nel saldo iniziale
        (dt.date(2026, 12, 1), True),
    ],
)
def test_only_rows_strictly_after_the_rebase_date_are_linked(
    date: dt.date | None, linked: bool
) -> None:
    row = tx("t1", "10", date, "caldaia", outcome=("Casa",))
    assert bool(matching_envelopes(row, [env()])) is linked
    assert sinking_matcher([env()])(row) is linked


def test_bankroll_never_links_rows_by_keyword() -> None:
    row = tx("t1", "10", dt.date(2026, 12, 5), "Gioco Online ricarica", outcome=("Fun",))
    assert matching_envelopes(row, [bankroll()]) == ()
    assert sinking_matcher([bankroll()])(row) is False


def test_ambiguous_rows_list_every_match_in_name_order() -> None:
    alfa = env("Alfa", keywords=("tassa",))
    beta = env("Beta", keywords=("tassa rifiuti",))
    row = tx("t1", "10", dt.date(2026, 12, 5), "tassa rifiuti", outcome=("Casa",))

    assert matching_envelopes(row, [beta, alfa]) == (alfa, beta)


def test_sinking_matcher_without_envelopes_never_matches() -> None:
    assert sinking_matcher([])(tx("t1", "10", dt.date(2026, 12, 5), "caldaia")) is False


# --- saldo delle buste ---------------------------------------------------------------------


def _reports(
    envelopes: list[Envelope], rows: list[StoredTx], start: dt.date, end: dt.date
) -> dict[str, EnvelopeReport]:
    ledger = build_ledger(rows, CONFIG, sinking_matcher(envelopes))
    reports = envelope_reports(envelopes, ledger, start=start, end=end)
    return {r.name: r for r in reports}


JAN_START, JAN_END = dt.date(2027, 1, 1), dt.date(2027, 1, 31)


def test_balance_adds_quotas_and_refunds_and_subtracts_payments() -> None:
    rows = [
        tx("r0", "999", REBASE, "caldaia saldo vecchio", outcome=("Casa",)),
        tx("r1", "10", dt.date(2026, 12, 5), "acconto caldaia", outcome=("Casa",)),
        tx("r2", "30", dt.date(2027, 1, 10), "caldaia tecnico", outcome=("Needs", "Casa")),
        tx("r3", "5", dt.date(2027, 1, 20), "rimborso caldaia", income=("Other Income",)),
        tx("r4", "40", dt.date(2027, 2, 2), "caldaia febbraio", outcome=("Casa",)),
        tx("r5", "8", dt.date(2027, 1, 12), "caffe", outcome=("Wants",)),
    ]

    result = _reports([env()], rows, JAN_START, JAN_END)["Revisione caldaia"]

    assert result.kind == "accantonamento"
    assert result.initial_balance == Decimal("50.00")
    assert result.initial_date == REBASE
    assert result.due_date == dt.date(2027, 3, 31)
    assert result.quota == Decimal("37.50")
    assert result.month_quota == Decimal("37.50")
    assert result.accrued == Decimal("75.00")  # dicembre + gennaio
    assert (result.paid_out, result.paid_in) == (Decimal("40.00"), Decimal("5.00"))
    assert (result.month_out, result.month_in) == (Decimal("30.00"), Decimal("5.00"))
    # 50 + 75 - 40 + 5
    assert result.balance == Decimal("90.00")
    assert result.flags == ()
    assert result.page_ids == ("r1", "r2", "r3")


def test_negative_balance_is_flagged_uncovered() -> None:
    rows = [tx("r1", "200.01", dt.date(2027, 1, 10), "caldaia nuova", outcome=("Casa",))]

    result = _reports([env()], rows, JAN_START, JAN_END)["Revisione caldaia"]

    assert result.balance == Decimal("-75.01")
    assert result.flags == ("uncovered",)


def test_after_the_due_month_quotas_stop_and_the_envelope_needs_a_rebase() -> None:
    march = _reports([env()], [], dt.date(2027, 3, 1), dt.date(2027, 3, 31))["Revisione caldaia"]
    april = _reports([env()], [], dt.date(2027, 4, 1), dt.date(2027, 4, 30))["Revisione caldaia"]

    assert march.accrued == Decimal("150.00")
    assert march.flags == ()
    assert april.month_quota == Decimal("0.00")
    assert april.accrued == Decimal("150.00")
    assert april.balance == Decimal("200.00")
    assert april.flags == ("to_rebase",)


def test_uncovered_and_to_rebase_can_both_apply() -> None:
    rows = [tx("r1", "500", dt.date(2027, 3, 10), "caldaia", outcome=("Casa",))]

    april = _reports([env()], rows, dt.date(2027, 4, 1), dt.date(2027, 4, 30))["Revisione caldaia"]

    assert april.flags == ("uncovered", "to_rebase")


def test_manual_envelope_never_needs_a_rebase() -> None:
    result = _reports([manual()], [], dt.date(2030, 1, 1), dt.date(2030, 1, 31))["Spese comuni"]

    assert result.quota == Decimal("15.50")
    assert result.due_date is None
    assert result.flags == ()


def test_bankroll_moves_with_poker_rows_after_the_rebase() -> None:
    rows = [
        tx("p0", "70", REBASE, "ricarica sito", outcome=("Poker",)),
        tx("p1", "20", dt.date(2026, 12, 3), "ricarica sito", outcome=("Poker",)),
        tx("p2", "50", dt.date(2027, 1, 5), "prelievo sito", income=("Poker",)),
        tx("p3", "10", dt.date(2027, 1, 7), "ricarica sito", outcome=("Poker",)),
        tx("p4", "15", dt.date(2027, 1, 8), "torneo dal vivo", outcome=("Wants", "Fun")),
    ]

    result = _reports([bankroll()], rows, JAN_START, JAN_END)["Gioco Online"]

    assert result.kind == "bankroll"
    assert result.quota is None
    assert (result.month_quota, result.accrued) == (Decimal("0.00"), Decimal("0.00"))
    assert (result.paid_out, result.paid_in) == (Decimal("30.00"), Decimal("50.00"))
    assert (result.month_out, result.month_in) == (Decimal("10.00"), Decimal("50.00"))
    # 100 - 20 + 50 - 10
    assert result.balance == Decimal("120.00")
    assert result.page_ids == ("p1", "p2", "p3")


def test_ambiguous_row_counts_only_in_the_first_envelope_by_name() -> None:
    alfa = env("Alfa", keywords=("tassa",), initial_balance="100")
    beta = env("Beta", keywords=("tassa rifiuti",), initial_balance="100")
    rows = [tx("r1", "30", dt.date(2027, 1, 10), "tassa rifiuti", outcome=("Casa",))]

    result = _reports([beta, alfa], rows, JAN_START, JAN_END)

    assert result["Alfa"].paid_out == Decimal("30.00")
    assert result["Beta"].paid_out == Decimal("0.00")
    assert result["Beta"].page_ids == ()


def test_rows_that_are_not_sinking_do_not_move_the_envelope() -> None:
    rows = [
        tx("r1", None, dt.date(2027, 1, 10), "caldaia senza importo", outcome=("Casa",)),
        tx("r2", "9", dt.date(2027, 1, 11), "apparamento caldaia", outcome=("Apparamento",)),
        tx("r3", "7", dt.date(2027, 1, 12), "caldaia e poker", outcome=("Poker",)),
        tx("r4", "6", dt.date(2027, 1, 13), "caldaia", outcome=("Casa",), income=("Salary",)),
    ]

    result = _reports([env()], rows, JAN_START, JAN_END)["Revisione caldaia"]

    assert result.paid_out == Decimal("0.00")
    assert result.page_ids == ()


def test_row_amounts_are_rounded_to_the_cent_before_summing() -> None:
    rows = [
        tx("r1", "10.005", dt.date(2027, 1, 10), "caldaia", outcome=("Casa",)),
        tx("r2", "10.005", dt.date(2027, 1, 11), "caldaia", outcome=("Casa",)),
    ]

    result = _reports([env()], rows, JAN_START, JAN_END)["Revisione caldaia"]

    assert result.paid_out == Decimal("20.02")


def test_reports_skip_envelopes_rebased_after_the_month_and_are_sorted_by_name() -> None:
    later = env("Zeta futura", initial_date=dt.date(2027, 2, 1), due_date=dt.date(2027, 6, 30))
    envelopes = [later, manual(), bankroll(), env()]

    names = [
        r.name
        for r in envelope_reports(envelopes, build_ledger([], CONFIG), start=JAN_START, end=JAN_END)
    ]

    assert names == ["Gioco Online", "Revisione caldaia", "Spese comuni"]


def test_envelope_rebased_in_the_report_month_shows_its_initial_balance() -> None:
    nov = _reports([env(), bankroll()], [], dt.date(2026, 11, 1), REBASE)

    assert nov["Revisione caldaia"].balance == Decimal("50.00")
    assert nov["Revisione caldaia"].month_quota == Decimal("0.00")
    assert nov["Gioco Online"].balance == Decimal("100.00")


# --- review del passo 9 --------------------------------------------------------------------


def test_rows_without_any_category_are_never_linked() -> None:
    row = tx("t1", "10", dt.date(2027, 1, 10), "caldaia")

    assert matching_envelopes(row, [env()]) == ()
    result = _reports([env()], [row], JAN_START, JAN_END)["Revisione caldaia"]
    assert result.page_ids == ()


def test_validation_ignores_the_callers_decimal_context() -> None:
    import decimal

    with decimal.localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[decimal.Inexact] = True
        ctx.traps[decimal.Rounded] = True
        envelope = env(initial_balance="123.45", target_amount="1234.56")
        assert cycle_quota(envelope) == Decimal("277.78")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("initial_balance", "1.00000000001"),
        ("target_amount", "1.00000000001"),
        # con 100 cifre di precisione la differenza perderebbe questo valore
        ("initial_balance", "-1E-110"),
    ],
)
def test_amounts_with_too_many_decimals_are_rejected(field: str, value: str) -> None:
    with pytest.raises(ValueError, match="Busta Strana"):
        kwargs: dict[str, Any] = {field: value}
        env("Busta Strana", **kwargs)


def test_quota_is_rounded_up_from_the_exact_value() -> None:
    tiny = env(initial_balance="-0.0000000001", target_amount="0.03", due_date=dt.date(2027, 2, 1))

    assert cycle_quota(tiny) == Decimal("0.02")
