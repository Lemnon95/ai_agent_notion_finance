"""Passo 6a: MonthReport strutturato (dati inventati)."""

import datetime as dt
import json
from decimal import Decimal

from app.analysis.envelopes import Envelope
from app.analysis.ledger import LedgerConfig
from app.analysis.records import StoredTx
from app.analysis.report import MonthReport, build_month_report
from app.analysis.rules import BudgetExclusion, Rule, RuleFilter

CONFIG = LedgerConfig(
    transfer_categories=frozenset({"Prelievo"}),
    legacy_categories=frozenset({"Risparmio"}),
    legacy_accounts=frozenset({"Risparmio"}),
)
IGNORE = frozenset({"Wants", "Needs", "Savings"})
TAGS = {"delivery": ("glovo",), "piano_telefono": ("operatore telefonico",)}
_ids = iter(range(10_000))


def tx(
    amount: str | None,
    name: str = "spesa",
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    date: dt.date | None = dt.date(2026, 3, 10),
    accounts: tuple[str, ...] = ("Hype",),
) -> StoredTx:
    return StoredTx(
        page_id=f"p{next(_ids):04d}",
        name=name,
        amount=None if amount is None else Decimal(amount),
        date=date,
        accounts=accounts,
        outcome_categories=outcome,
        income_categories=income,
    )


def _march() -> list[StoredTx]:
    return [
        tx("2000", "stipendio", income=("Salary",)),
        tx("20", "interessi", income=("Other Income",)),
        tx("600", "affitto", outcome=("Needs", "Casa")),
        tx("200", "supermercato", outcome=("Needs", "Supermarket")),
        tx("100", "esselunga", outcome=("Supermarket", "Needs")),
        tx("30", "glovo sushi", outcome=("Wants", "Eating Out and Takeway")),
        tx("10", "operatore telefonico", outcome=("Needs", "Subscriptions")),
        tx("50", "ricarica pokerstars", outcome=("Poker",)),
        tx("80", "vincita pokerstars", income=("Poker",)),
        tx("15", "apparamento hype", outcome=("Apparamento",)),
        tx("5", "apparamento contanti", income=("Apparamento",)),
        tx("300", "prelievo", outcome=("Prelievo",)),
        tx("300", "prelievo", income=("Prelievo",), accounts=("Contanti",)),
        tx("40", "ricarica sisal bonus", outcome=("Wants", "Fun")),  # probabile poker
        tx("25", "corso sisal", outcome=("Learning",)),  # escluso dalla revisione
        tx("7", "riga misteriosa", accounts=()),  # nessuna categoria, nessun conto
    ]


RULES = (
    Rule(
        id="budget:Casa",
        name="Casa",
        type="spending_limit",
        limit=Decimal("550"),
        filter=RuleFilter(categories_any=frozenset({"Casa"})),
        source="notion",
    ),
    Rule(
        id="budget:Subscriptions",
        name="Subscriptions",
        type="spending_limit",
        limit=Decimal("100"),
        filter=RuleFilter(categories_any=frozenset({"Subscriptions"})),
        source="notion",
    ),
    Rule(
        id="delivery",
        name="Delivery",
        type="count_limit",
        limit=Decimal("2"),
        filter=RuleFilter(tags_any=frozenset({"delivery"})),
    ),
    Rule(id="savings:month", name="Mese", type="minimum_savings", limit=Decimal("420")),
    Rule(
        id="savings:year",
        name="Anno",
        type="minimum_savings",
        limit=Decimal("5000"),
        period="year",
    ),
)
EXCLUSIONS = (BudgetExclusion(category="Subscriptions", tags_any=frozenset({"piano_telefono"})),)


def _manual_envelope(
    quota: str,
    initial_date: dt.date,
    name: str = "Spese comuni",
    keywords: tuple[str, ...] = ("spese comuni",),
    initial_balance: str = "0",
) -> Envelope:
    return Envelope(
        page_id=f"env-{name}",
        name=name,
        kind="accantonamento",
        initial_balance=Decimal(initial_balance),
        initial_date=initial_date,
        manual_quota=Decimal(quota),
        keywords=keywords,
    )


def report(
    rows: list[StoredTx] | None = None,
    ytd: list[StoredTx] | None = None,
    today: dt.date = dt.date(2026, 4, 2),
    **kw: object,
) -> MonthReport:
    month_rows = _march() if rows is None else rows
    params: dict[str, object] = dict(
        year=2026,
        month=3,
        rows=month_rows,
        ytd_rows=month_rows if ytd is None else ytd,
        undated_count=2,
        ledger_config=CONFIG,
        rules=RULES,
        tags=TAGS,
        exclusions=EXCLUSIONS,
        poker_hints=("sisal", "pokerstars"),
        review_exclude=("corso",),
        ignore_categories=IGNORE,
        today=today,
    )
    params.update(kw)
    return build_month_report(**params)  # type: ignore[arg-type]


def test_period_and_status() -> None:
    r = report()

    assert r.month == "2026-03"
    assert (r.start, r.end) == (dt.date(2026, 3, 1), dt.date(2026, 3, 31))
    assert r.status == "OK"
    assert r.undated_count == 2


def test_effective_totals_and_free_savings() -> None:
    # Una busta a quota manuale ribasata a febbraio matura 100 di quota a marzo.
    r = report(envelopes=[_manual_envelope("100", dt.date(2026, 2, 10))], envelope_rows=[])

    assert r.effective_income == Decimal("2020.00")
    assert r.effective_expense == Decimal("1005.00")
    # 2020 - 1005 - 100 di quote delle buste
    assert r.free_savings == Decimal("915.00")
    assert r.totals is not None
    assert r.totals.gross_out == Decimal("1370.00")


def test_adjustments_and_poker_are_reported_separately() -> None:
    r = report()

    assert (r.adjustments_out, r.adjustments_in) == (Decimal("15.00"), Decimal("5.00"))
    assert (r.poker_out, r.poker_in) == (Decimal("50.00"), Decimal("80.00"))


def test_expense_by_category_skips_macros_and_is_sorted() -> None:
    r = report()

    assert r.expense_by_category == (
        ("Casa", Decimal("600.00")),
        ("Supermarket", Decimal("300.00")),
        ("Fun", Decimal("40.00")),
        ("Eating Out and Takeway", Decimal("30.00")),
        ("Learning", Decimal("25.00")),
        ("Subscriptions", Decimal("10.00")),
    )
    assert sum(v for _, v in r.expense_by_category) == r.effective_expense


def test_rules_month_and_year_to_date() -> None:
    january = tx("3000", "stipendio", income=("Salary",), date=dt.date(2026, 1, 31))
    r = report(ytd=[*_march(), january])
    results = {res.rule_id: res for res in r.rules}

    assert [res.rule_id for res in r.rules] == [rule.id for rule in RULES]
    assert results["budget:Casa"].state == "VIOLATED"
    # la ricarica telefonica e esclusa dal budget Subscriptions
    assert results["budget:Subscriptions"].value == Decimal("0.00")
    assert results["delivery"].value == Decimal("1")
    assert results["savings:month"].state == "OK"
    # l'obiettivo annuale usa i mesi da gennaio e resta in attesa fino a fine anno
    assert results["savings:year"].value == Decimal("4015.00")
    assert results["savings:year"].state == "PENDING"


def test_month_savings_pending_until_month_end() -> None:
    r = report(today=dt.date(2026, 3, 20))

    assert {res.rule_id: res.state for res in r.rules}["savings:month"] == "PENDING"


def test_anomalies_include_probable_unlabelled_poker() -> None:
    r = report()
    by_name = {a.name: a for a in r.anomalies}

    assert "probable_unlabeled_poker" in by_name["ricarica sisal bonus"].codes
    assert "corso sisal" not in by_name  # parola esclusa
    assert "ricarica pokerstars" not in by_name  # gia Poker
    assert {"no_category", "no_account"} <= set(by_name["riga misteriosa"].codes)
    assert all(a.codes for a in r.anomalies)


def test_unknown_report_when_notion_is_unavailable() -> None:
    r = report(rows=None, ytd=None, undated_count=None)

    assert r.status == "UNKNOWN"
    assert r.totals is None
    assert r.effective_expense is None and r.free_savings is None
    assert {res.state for res in r.rules} == {"UNKNOWN"}
    assert r.anomalies == ()


def test_to_dict_is_json_serializable_with_decimal_strings() -> None:
    data = report().to_dict()
    text = json.dumps(data)

    assert data["month"] == "2026-03"
    assert data["effective_expense"] == "1005.00"
    assert data["rules"][0]["rule_id"] == "budget:Casa"
    assert data["rules"][0]["state"] == "VIOLATED"
    assert "probable_unlabeled_poker" in text


def test_report_is_deterministic() -> None:
    rows = _march()

    assert report(rows=rows) == report(rows=list(reversed(rows)), ytd=rows)


# ---------- correzioni della review (passo 6) ----------


def test_report_is_unknown_when_year_data_is_missing_for_an_active_year_rule() -> None:
    r = build_month_report(
        year=2026,
        month=3,
        rows=_march(),
        ytd_rows=None,
        undated_count=0,
        ledger_config=CONFIG,
        rules=RULES,
        tags=TAGS,
        exclusions=EXCLUSIONS,
        poker_hints=(),
        review_exclude=(),
        ignore_categories=IGNORE,
        today=dt.date(2026, 4, 2),
    )

    assert r.status == "UNKNOWN"


def test_year_goal_stays_pending_for_a_past_month_opened_after_year_end() -> None:
    late = dt.date(2027, 1, 5)
    march = {res.rule_id: res for res in report(today=late).rules}

    assert march["savings:year"].state == "PENDING"
    assert march["savings:month"].state == "OK"


def test_year_goal_is_final_in_december_after_year_end() -> None:
    december = [
        tx("2000", "stipendio", income=("Salary",), date=dt.date(2026, 12, 1)),
        tx("100", "spesa", outcome=("Needs", "Supermarket"), date=dt.date(2026, 12, 2)),
    ]
    r = report(rows=december, ytd=december, today=dt.date(2027, 1, 5), month=12)

    assert {res.rule_id: res.state for res in r.rules}["savings:year"] == "VIOLATED"


def test_transfer_across_the_month_boundary_is_not_one_leg() -> None:
    out_jan = tx("300", "prelievo", outcome=("Prelievo",), date=dt.date(2026, 1, 31))
    in_feb = tx("300", "prelievo", income=("Prelievo",), date=dt.date(2026, 2, 1))
    feb_expense = tx("10", "pane", outcome=("Needs", "Supermarket"), date=dt.date(2026, 2, 3))
    rows = [out_jan, in_feb, feb_expense]

    feb = report(rows=rows, ytd=rows, month=2)
    jan = report(rows=rows, ytd=rows, month=1)

    assert feb.anomalies == () and jan.anomalies == ()
    # totali e regole solo sulle righe del mese
    assert feb.totals is not None and jan.totals is not None
    assert feb.totals.in_by_type["transfer"] == Decimal("300.00")
    assert feb.totals.out_by_type["transfer"] == Decimal("0.00")
    assert feb.effective_expense == Decimal("10.00")
    assert jan.totals.out_by_type["transfer"] == Decimal("300.00")
    assert jan.effective_expense == Decimal("0.00")


def test_real_one_leg_transfer_at_the_boundary_is_still_flagged() -> None:
    out_jan = tx("300", "prelievo", outcome=("Prelievo",), date=dt.date(2026, 1, 31))

    jan = report(rows=[out_jan], ytd=[out_jan], month=1)

    assert jan.anomalies[0].codes == ("one_leg_transfer",)


def test_expense_order_ignores_the_callers_decimal_context() -> None:
    import decimal

    rows = [
        tx("123.40", "a", outcome=("Fun",)),
        tx("123.10", "b", outcome=("Travel",)),
    ]
    with decimal.localcontext() as ctx:
        ctx.prec = 2
        order = [c for c, _ in report(rows=rows, ytd=rows).expense_by_category]

    assert order == ["Fun", "Travel"]


def test_already_labelled_poker_with_xor_violation_is_not_probable_poker() -> None:
    row = tx("10", "ricarica pokerstars", outcome=("Poker",), income=("Other Income",))

    r = report(rows=[row], ytd=[row])

    assert r.anomalies[0].codes == ("xor_violation",)


# ---------- buste virtuali (passo 9) ----------

CALDAIA = Envelope(
    page_id="env-caldaia",
    name="Revisione caldaia",
    kind="accantonamento",
    initial_balance=Decimal("50"),
    initial_date=dt.date(2026, 1, 31),
    target_amount=Decimal("250"),
    due_date=dt.date(2026, 5, 31),
    keywords=("caldaia",),
)
GIOCO = Envelope(
    page_id="env-gioco",
    name="Gioco Online",
    kind="bankroll",
    initial_balance=Decimal("100"),
    initial_date=dt.date(2026, 1, 31),
)


def _envelope_case() -> tuple[list[StoredTx], list[StoredTx]]:
    """Marzo con un pagamento della busta e, prima, un acconto di febbraio."""
    acconto = tx("20", "acconto caldaia", outcome=("Needs", "Casa"), date=dt.date(2026, 2, 15))
    vecchia = tx("999", "caldaia vecchia", outcome=("Casa",), date=dt.date(2026, 1, 31))
    pagamento = tx("60", "caldaia tecnico", outcome=("Needs", "Casa"), date=dt.date(2026, 3, 12))
    march = [*_march(), pagamento]
    return march, [vecchia, acconto, *march]


def test_rows_linked_to_an_envelope_are_sinking_and_out_of_budgets_and_expenses() -> None:
    march, history = _envelope_case()

    r = report(rows=march, ytd=history, envelopes=[CALDAIA, GIOCO], envelope_rows=history)
    results = {res.rule_id: res for res in r.rules}

    assert r.status == "OK"
    assert r.effective_expense == Decimal("1005.00")  # il pagamento non e una spesa effettiva
    assert r.totals is not None
    assert r.totals.out_by_type["sinking"] == Decimal("60.00")
    assert r.totals.gross_out == Decimal("1430.00")
    assert results["budget:Casa"].value == Decimal("600.00")
    assert ("Casa", Decimal("600.00")) in r.expense_by_category


def test_free_savings_subtract_the_quotas_of_the_month_and_of_the_year() -> None:
    march, history = _envelope_case()

    r = report(rows=march, ytd=history, envelopes=[CALDAIA, GIOCO], envelope_rows=history)
    results = {res.rule_id: res for res in r.rules}

    # quota (250 - 50) / 4 mesi = 50; bankroll senza quote
    assert r.envelope_quotas == Decimal("50.00")
    assert r.free_savings == Decimal("2020.00") - Decimal("1005.00") - Decimal("50.00")
    assert results["savings:month"].value == Decimal("965.00")
    # anno: la riga del 31/01 (giorno del ribasamento) resta una spesa, l'acconto di febbraio e
    # della busta; poi si tolgono le quote di febbraio e marzo
    assert results["savings:year"].value == Decimal("2020.00") - Decimal("2004.00") - Decimal(
        "100.00"
    )


def test_report_exposes_every_envelope_with_quota_payments_balance_and_flags() -> None:
    march, history = _envelope_case()

    r = report(rows=march, ytd=history, envelopes=[CALDAIA, GIOCO], envelope_rows=history)
    by_name = {e.name: e for e in r.envelopes}

    assert [e.name for e in r.envelopes] == ["Gioco Online", "Revisione caldaia"]
    caldaia = by_name["Revisione caldaia"]
    assert caldaia.quota == Decimal("50.00")
    assert caldaia.month_quota == Decimal("50.00")
    assert caldaia.month_out == Decimal("60.00")
    assert caldaia.paid_out == Decimal("80.00")
    # 50 + 2 quote - 20 - 60
    assert caldaia.balance == Decimal("70.00")
    gioco = by_name["Gioco Online"]
    # poker di marzo: 50 in uscita, 80 in entrata
    assert gioco.balance == Decimal("130.00")
    assert (gioco.month_out, gioco.month_in) == (Decimal("50.00"), Decimal("80.00"))


def test_envelopes_are_serialized_in_to_dict() -> None:
    march, history = _envelope_case()

    data = report(
        rows=march, ytd=history, envelopes=[CALDAIA, GIOCO], envelope_rows=history
    ).to_dict()
    json.dumps(data)

    assert data["envelope_quotas"] == "50.00"
    caldaia = data["envelopes"][1]
    assert caldaia["name"] == "Revisione caldaia"
    assert caldaia["kind"] == "accantonamento"
    assert caldaia["quota"] == "50.00"
    assert caldaia["balance"] == "70.00"
    assert caldaia["initial_date"] == "2026-01-31"
    assert caldaia["due_date"] == "2026-05-31"
    assert caldaia["flags"] == []
    assert data["envelopes"][0]["quota"] is None


def test_report_without_envelopes_has_zero_quotas_and_no_envelopes() -> None:
    r = report()

    assert r.envelopes == ()
    assert r.envelope_quotas == Decimal("0.00")
    assert r.to_dict()["envelopes"] == []


def test_envelopes_without_their_rows_give_an_unknown_report() -> None:
    r = report(envelopes=[CALDAIA])

    assert r.status == "UNKNOWN"
    assert r.envelopes == ()
    assert r.free_savings is None


def test_row_linked_to_two_envelopes_is_flagged_as_ambiguous() -> None:
    tassa = _manual_envelope("10", dt.date(2026, 1, 31), name="Tassa", keywords=("tassa",))
    rifiuti = _manual_envelope(
        "10", dt.date(2026, 1, 31), name="Rifiuti", keywords=("tassa rifiuti",)
    )
    row = tx("40", "tassa rifiuti", outcome=("Needs", "Casa"), date=dt.date(2026, 3, 5))

    r = report(rows=[row], ytd=[row], envelopes=[tassa, rifiuti], envelope_rows=[row])
    by_name = {e.name: e for e in r.envelopes}

    assert r.anomalies[0].codes == ("ambiguous_envelope",)
    assert by_name["Rifiuti"].paid_out == Decimal("40.00")  # primo per nome
    assert by_name["Tassa"].paid_out == Decimal("0.00")


def test_rows_on_or_before_the_rebase_date_keep_their_type() -> None:
    # Il mese della data saldo non cambia: niente quote, niente righe collegate.
    vecchia = tx("30", "caldaia", outcome=("Casa",), date=dt.date(2026, 1, 31))
    plain = report(rows=[vecchia], ytd=[vecchia], month=1)
    with_env = report(
        rows=[vecchia], ytd=[vecchia], month=1, envelopes=[CALDAIA], envelope_rows=[vecchia]
    )

    assert with_env.totals == plain.totals
    assert with_env.free_savings == plain.free_savings
    assert with_env.envelopes[0].balance == Decimal("50.00")
