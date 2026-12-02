"""Passo 8: regole toccate, riga di stato e handler dopo il salvataggio (dati inventati)."""

import asyncio
import dataclasses
import datetime as dt
import logging
import threading
from collections.abc import Coroutine
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

import app.telegram_bot as bot
from app.analysis.envelopes import Envelope, sinking_matcher
from app.analysis.ledger import LedgerConfig
from app.analysis.records import StoredTx
from app.analysis.rules import BudgetExclusion, Rule, RuleFilter, category_budget_rules
from app.analysis.status import status_results, touched_rules
from app.budget_text import TELEGRAM_MAX_CHARS, render_status_line, telegram_length
from app.finance_rules import FinanceRules
from app.finance_service import ProcessResult, SavedTransaction
from app.models import NotionTx
from app.status_line_service import load_status_text

LEDGER = LedgerConfig(
    transfer_categories=frozenset({"Prelievo"}),
    legacy_categories=frozenset({"Salvadanaio"}),
    legacy_accounts=frozenset({"Salvadanaio"}),
)
TAGS: dict[str, tuple[str, ...]] = {
    "delivery": ("glovo", "deliveroo"),
    "telefono": ("operatore telefonico",),
    "deepseek": ("deepseek",),
}
TOML_RULES = (
    Rule(
        id="delivery",
        name="Delivery",
        type="count_limit",
        limit=Decimal("2"),
        filter=RuleFilter(tags_any=frozenset({"delivery"})),
    ),
    Rule(
        id="deepseek",
        name="Crediti DeepSeek",
        type="spending_limit",
        limit=Decimal("15"),
        filter=RuleFilter(tags_any=frozenset({"deepseek"})),
    ),
    Rule(
        id="delivery_off",
        name="Delivery spenta",
        type="count_limit",
        limit=Decimal("1"),
        filter=RuleFilter(tags_any=frozenset({"delivery"})),
        enabled=False,
    ),
    Rule(
        id="delivery_year",
        name="Delivery annuale",
        type="count_limit",
        limit=Decimal("20"),
        filter=RuleFilter(tags_any=frozenset({"delivery"})),
        period="year",
    ),
    Rule(
        id="savings:month",
        name="Risparmio minimo mensile",
        type="minimum_savings",
        limit=Decimal("100"),
    ),
)
BUDGETS = {
    "Eating Out": Decimal("100"),
    "Subscriptions": Decimal("50"),
    "Wants": Decimal("999"),  # ignorata
    "Salvadanaio": Decimal("70"),  # legacy
}
EXCLUSIONS = (BudgetExclusion(category="Subscriptions", tags_any=frozenset({"telefono"})),)
RULES = (
    category_budget_rules(BUDGETS, ignore=frozenset({"Wants"}), legacy=frozenset({"Salvadanaio"}))
    + TOML_RULES
)
CFG = FinanceRules(
    ledger=LEDGER,
    ignore_budget_categories=frozenset({"Wants"}),
    tags=TAGS,
    poker_hints=(),
    review_exclude=(),
    rules=TOML_RULES,
    budget_exclusions=EXCLUSIONS,
)

SAVED_ID = "0123456789abcdef0123456789abcdef"
SAVED_ID_DASHED = "01234567-89ab-cdef-0123-456789abcdef"
SAVED_URL = f"https://www.notion.so/Glovo-{SAVED_ID}"
NOV = dt.date(2026, 11, 20)


def row(
    page_id: str,
    amount: str,
    date: dt.date | None,
    name: str,
    *outcome: str,
    income: tuple[str, ...] = (),
    account: str = "Conto Prova",
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=Decimal(amount),
        date=date,
        accounts=(account,),
        outcome_categories=outcome,
        income_categories=income,
    )


def _touched(tx: StoredTx) -> list[str]:
    found = touched_rules(tx, RULES, ledger_config=LEDGER, tags=TAGS, exclusions=EXCLUSIONS)
    return [rule.id for rule in found]


# --- regole toccate -------------------------------------------------------------------------


def test_delivery_in_eating_out_touches_the_category_budget_and_the_count() -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")
    assert _touched(saved) == ["budget:Eating Out", "delivery"]


def test_multiple_categories_still_touch_the_category_budget() -> None:
    saved = row(SAVED_ID, "22", NOV, "glovo cena", "Wants", "Eating Out")
    assert _touched(saved) == ["budget:Eating Out", "delivery"]


def test_budget_exclusion_removes_the_row_from_the_category_budget() -> None:
    saved = row(SAVED_ID, "12", NOV, "operatore telefonico", "Subscriptions")
    assert _touched(saved) == []


def test_tag_rule_and_category_budget_together() -> None:
    saved = row(SAVED_ID, "5", NOV, "ricarica DeepSeek", "Subscriptions")
    assert _touched(saved) == ["budget:Subscriptions", "deepseek"]


def test_untouched_expense_gives_no_rule() -> None:
    saved = row(SAVED_ID, "40", NOV, "spesa", "Supermarket")
    assert _touched(saved) == []


@pytest.mark.parametrize(
    "saved",
    [
        row(SAVED_ID, "22", NOV, "glovo torneo", "Poker"),
        row(SAVED_ID, "22", NOV, "glovo rettifica", "Apparamento"),
        row(SAVED_ID, "22", NOV, "glovo prelievo", "Prelievo"),
        row(SAVED_ID, "22", NOV, "glovo vecchio", "Salvadanaio"),
        row(SAVED_ID, "22", NOV, "glovo", "Eating Out", account="Salvadanaio"),
        row(SAVED_ID, "22", NOV, "glovo rimborso", income=("Eating Out",)),
        row(SAVED_ID, "22", NOV, "glovo", "Eating Out", income=("Salary",)),
        row(SAVED_ID, "22", None, "glovo", "Eating Out"),
        row(SAVED_ID, "0", NOV, "glovo", "Eating Out"),
    ],
    ids=[
        "poker",
        "apparamento",
        "trasferimento",
        "legacy-categoria",
        "legacy-account",
        "entrata",
        "xor-violato",
        "senza-data",
        "importo-zero",
    ],
)
def test_only_effective_expenses_touch_rules(saved: StoredTx) -> None:
    assert _touched(saved) == []


def test_disabled_yearly_and_savings_rules_are_never_touched() -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")
    ids = _touched(saved)
    assert "delivery_off" not in ids
    assert "delivery_year" not in ids
    assert "savings:month" not in ids


# --- valori delle regole toccate ------------------------------------------------------------

OTHER_ROWS = [
    row("a1", "30", dt.date(2026, 11, 3), "glovo pranzo", "Eating Out"),
    row("a2", "25", dt.date(2026, 11, 10), "deliveroo cena", "Eating Out"),
    row("a3", "10", dt.date(2026, 11, 12), "pizzeria", "Eating Out"),
    row("a4", "12", dt.date(2026, 11, 5), "operatore telefonico", "Subscriptions"),
    row("a5", "50", dt.date(2026, 11, 6), "glovo prelievo", "Prelievo"),
]


def _results(saved: StoredTx, rows: list[StoredTx]) -> dict[str, tuple[str, Decimal | None]]:
    results = status_results(
        saved, rows, RULES, ledger_config=LEDGER, tags=TAGS, exclusions=EXCLUSIONS
    )
    return {result.rule_id: (result.state, result.value) for result in results}


def test_saved_row_missing_from_the_read_is_added() -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")

    results = _results(saved, OTHER_ROWS)

    assert results == {
        "budget:Eating Out": ("WARNING", Decimal("87.00")),
        "delivery": ("VIOLATED", Decimal("3")),
    }


@pytest.mark.parametrize("read_id", [SAVED_ID, SAVED_ID_DASHED, SAVED_ID.upper()])
def test_saved_row_already_in_the_read_is_not_counted_twice(read_id: str) -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")
    read_copy = row(read_id, "22", NOV, "Glovo", "Eating Out")

    results = _results(saved, [*OTHER_ROWS, read_copy])

    assert results == {
        "budget:Eating Out": ("WARNING", Decimal("87.00")),
        "delivery": ("VIOLATED", Decimal("3")),
    }


def test_values_use_the_month_of_the_transaction_date() -> None:
    saved = row(SAVED_ID, "22", dt.date(2026, 10, 31), "Glovo", "Eating Out")
    rows = [
        row("o1", "30", dt.date(2026, 10, 2), "glovo", "Eating Out"),
        row("o0", "99", dt.date(2026, 9, 30), "glovo", "Eating Out"),
        *OTHER_ROWS,  # novembre: fuori dal mese della spesa
    ]

    results = _results(saved, rows)

    assert results == {
        "budget:Eating Out": ("OK", Decimal("52.00")),
        "delivery": ("LIMIT_REACHED", Decimal("2")),
    }


def test_exclusions_also_apply_to_the_other_rows_of_the_month() -> None:
    saved = row(SAVED_ID, "5", NOV, "ricarica DeepSeek", "Subscriptions")

    results = _results(saved, OTHER_ROWS)

    assert results == {
        "budget:Subscriptions": ("OK", Decimal("5.00")),
        "deepseek": ("OK", Decimal("5.00")),
    }


def test_no_touched_rule_gives_no_results() -> None:
    saved = row(SAVED_ID, "40", NOV, "spesa", "Supermarket")
    assert _results(saved, OTHER_ROWS) == {}


# --- testo ----------------------------------------------------------------------------------


def test_status_text_reuses_report_icons_and_words() -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")
    results = status_results(
        saved, OTHER_ROWS, RULES, ledger_config=LEDGER, tags=TAGS, exclusions=EXCLUSIONS
    )

    assert render_status_line(results) == (
        "⚠️ Eating Out: 87,00€ / 100,00€ — attenzione\n❌ Delivery: 3 / 2 — superato"
    )


def test_status_text_is_none_without_results() -> None:
    assert render_status_line(()) is None


# --- lettura da Notion (finta) --------------------------------------------------------------


class FakeGateway:
    def __init__(
        self,
        rows: list[StoredTx],
        fail_on: str | None = None,
        envelopes: list[Envelope] | None = None,
    ) -> None:
        self.rows = rows
        self.fail_on = fail_on
        self.envelopes = envelopes or []
        self.calls: list[tuple[Any, ...]] = []
        self.threads: list[int] = []
        # Pagine lette per id dal percorso della busta (review envelope-command).
        self.pages: dict[str, StoredTx | None] = {}

    def read_transaction(self, page_id: str) -> StoredTx | None:
        normalized = page_id.replace("-", "").lower()
        self.calls.append(("page", normalized))
        return self.pages.get(normalized)

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        self.calls.append(("envelopes", database_id))
        if self.fail_on == "envelopes":
            raise ConnectionError("https://api.notion.com token=segreto-123")
        return list(self.envelopes)

    def read_category_budgets(self) -> dict[str, Decimal]:
        self.calls.append(("budgets",))
        if self.fail_on == "budgets":
            raise ConnectionError("https://api.notion.com token=segreto-123")
        return dict(BUDGETS)

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        self.calls.append(("query", start, end, include_undated))
        if self.fail_on == "query":
            raise ConnectionError("https://api.notion.com token=segreto-123")
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]


class Factory:
    def __init__(self, gateway: FakeGateway | None, fail: bool = False) -> None:
        self.gateway = gateway
        self.fail = fail
        self.opened = 0

    def __call__(self) -> FakeGateway:
        self.opened += 1
        if self.fail or self.gateway is None:
            raise RuntimeError("token=segreto-123")
        return self.gateway


def notion_tx(
    description: str,
    amount: str,
    date: dt.date = NOV,
    *,
    outcome: list[str] | None = None,
    income: list[str] | None = None,
    account: str = "Conto Prova",
) -> NotionTx:
    return NotionTx(
        description=description,
        amount=Decimal(amount),
        date=date,
        account=account,
        outcome_categories=outcome,
        income_categories=income,
    )


GLOVO = notion_tx("Glovo", "22", outcome=["Eating Out"])
EXPECTED_GLOVO = "⚠️ Eating Out: 87,00€ / 100,00€ — attenzione\n❌ Delivery: 3 / 2 — superato"


def test_service_reads_only_the_month_and_adds_the_saved_row() -> None:
    gateway = FakeGateway(
        [*OTHER_ROWS, row("y1", "30", dt.date(2026, 2, 1), "glovo", "Eating Out")]
    )

    text = load_status_text(Factory(gateway), lambda: CFG, GLOVO, SAVED_URL)

    assert text == EXPECTED_GLOVO
    queries = [call for call in gateway.calls if call[0] == "query"]
    assert len(queries) == 1
    _, start, end, include_undated = queries[0]
    assert include_undated is False
    # Solo il mese della spesa (al massimo un giorno di margine), mai l'anno intero.
    assert dt.date(2026, 10, 31) <= start <= dt.date(2026, 11, 1)
    assert dt.date(2026, 11, 30) <= end <= dt.date(2026, 12, 1)


def test_service_does_not_count_the_saved_row_twice() -> None:
    gateway = FakeGateway([*OTHER_ROWS, row(SAVED_ID_DASHED, "22", NOV, "Glovo", "Eating Out")])

    assert load_status_text(Factory(gateway), lambda: CFG, GLOVO, SAVED_URL) == EXPECTED_GLOVO


@pytest.mark.parametrize(
    "tx",
    [
        notion_tx("torneo", "20", outcome=["Poker"]),
        notion_tx("rettifica", "3", outcome=["Apparamento"]),
        notion_tx("prelievo", "50", outcome=["Prelievo"]),
        notion_tx("stipendio", "900", income=["Salary"]),
        notion_tx("glovo", "22", outcome=["Eating Out"], account="Salvadanaio"),
    ],
    ids=["poker", "apparamento", "trasferimento", "entrata", "legacy-account"],
)
def test_non_expenses_give_no_status_without_touching_notion(tx: NotionTx) -> None:
    factory = Factory(FakeGateway(OTHER_ROWS))

    assert load_status_text(factory, lambda: CFG, tx, SAVED_URL) is None
    assert factory.opened == 0


def test_expense_without_touched_rules_skips_the_month_query() -> None:
    gateway = FakeGateway(OTHER_ROWS)
    tx = notion_tx("spesa", "40", outcome=["Supermarket"])

    assert load_status_text(Factory(gateway), lambda: CFG, tx, SAVED_URL) is None
    assert not [call for call in gateway.calls if call[0] == "query"]


@pytest.mark.parametrize(
    "error", [FileNotFoundError("config/finance_rules.toml"), ValueError("limit = segreto-123")]
)
def test_missing_or_invalid_rules_give_no_status(error: Exception) -> None:
    errors: list[Exception] = []
    factory = Factory(FakeGateway(OTHER_ROWS))

    def broken_rules() -> FinanceRules:
        raise error

    text = load_status_text(factory, broken_rules, GLOVO, SAVED_URL, on_error=errors.append)

    assert text is None
    assert errors == [error]
    assert factory.opened == 0


@pytest.mark.parametrize("fail_on", ["budgets", "query", "open"])
def test_notion_errors_give_no_status(fail_on: str) -> None:
    errors: list[Exception] = []
    gateway = FakeGateway(OTHER_ROWS, fail_on=fail_on)
    factory = Factory(gateway, fail=fail_on == "open")

    text = load_status_text(factory, lambda: CFG, GLOVO, SAVED_URL, on_error=errors.append)

    assert text is None
    assert len(errors) == 1


def test_errors_without_on_error_do_not_raise() -> None:
    gateway = FakeGateway(OTHER_ROWS, fail_on="query")
    assert load_status_text(Factory(gateway), lambda: CFG, GLOVO, SAVED_URL) is None


def test_url_without_page_id_gives_no_status() -> None:
    factory = Factory(FakeGateway(OTHER_ROWS))
    assert load_status_text(factory, lambda: CFG, GLOVO, "https://www.notion.so/") is None


# --- handler Telegram (oggetti finti) ---------------------------------------------------------

OWNER_ID = 4242
EXPECTED = EXPECTED_GLOVO


def _tx(
    description: str,
    amount: str,
    *,
    outcome: list[str] | None = None,
    income: list[str] | None = None,
) -> NotionTx:
    return NotionTx(
        description=description,
        amount=Decimal(amount),
        date=NOV,
        account="Conto Prova",
        outcome_categories=outcome,
        income_categories=income,
    )


def _single(tx: NotionTx, *, duplicate: bool = False) -> ProcessResult:
    kind: Any = "income" if tx.income_categories else "outcome"
    return ProcessResult(
        saved=[SavedTransaction(tx=tx, url=SAVED_URL, kind=kind)],
        parser="llm",
        duplicate=duplicate,
    )


GLOVO_RESULT = _single(_tx("Glovo", "22", outcome=["Eating Out"]))


class FakeMessage:
    def __init__(
        self,
        text: str = "glovo 22 euro",
        fail_on: int | None = None,
        business_connection_id: str | None = None,
    ) -> None:
        self.text = text
        self.fail_on = fail_on
        self.business_connection_id = business_connection_id
        self.replies: list[tuple[str, dict[str, Any]]] = []

    async def reply_text(self, text: str, **kwargs: Any) -> None:
        if self.fail_on is not None and len(self.replies) == self.fail_on:
            self.fail_on = None
            raise RuntimeError("telegram down token=segreto-123")
        self.replies.append((text, kwargs))


class FakeService:
    def __init__(self, result: ProcessResult) -> None:
        self.result = result
        self.model_warning: str | None = None

    async def process_text(self, text: str, chat_id: int | None = None) -> ProcessResult:
        return self.result

    async def undo_last(self, chat_id: int | None) -> list[SavedTransaction]:
        return list(self.result.saved)


class FakeApplication:
    def __init__(self, bot_data: dict[str, Any]) -> None:
        self.bot_data = bot_data
        self.tasks: list[Coroutine[Any, Any, Any]] = []

    def create_task(
        self, coroutine: Coroutine[Any, Any, Any], update: object = None, **kwargs: Any
    ) -> None:
        # Non parte subito: il test controlla che l'handler sia gia tornato prima del calcolo.
        self.tasks.append(coroutine)


class Run:
    def __init__(
        self,
        result: ProcessResult,
        *,
        gateway: FakeGateway | None = None,
        chat_type: str = "private",
        user_id: int = OWNER_ID,
        allowed: frozenset[int] = frozenset({OWNER_ID}),
        message: FakeMessage | None = None,
    ) -> None:
        self.gateway = FakeGateway(list(OTHER_ROWS)) if gateway is None else gateway
        self.factory = Factory(self.gateway)
        self.message = FakeMessage() if message is None else message
        self.application = FakeApplication(
            {
                "finance_service": FakeService(result),
                "report_gateway_factory": self.factory,
                "allowed_user_ids": allowed,
            }
        )
        self.update: Any = SimpleNamespace(
            effective_message=self.message,
            effective_chat=SimpleNamespace(id=7, type=chat_type),
            effective_user=SimpleNamespace(id=user_id),
        )
        self.context: Any = SimpleNamespace(application=self.application, args=[])
        self.opened_during_handler = -1

    def handle(self, *, undo_before_status: bool = False) -> "Run":
        async def scenario() -> None:
            await bot.handle_text(self.update, self.context)
            self.opened_during_handler = self.factory.opened
            if undo_before_status:
                await bot.cmd_annulla(self.update, self.context)
            for task in self.application.tasks:
                await task

        asyncio.run(scenario())
        return self

    def texts(self) -> list[str]:
        return [text for text, _ in self.message.replies]


@pytest.fixture(autouse=True)
def _rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot, "load_finance_rules", lambda *a, **k: CFG)


def test_confirmation_first_then_status_as_a_separate_plain_message() -> None:
    run = Run(GLOVO_RESULT).handle()

    assert len(run.application.tasks) == 1
    # Il calcolo dello stato parte dopo che l'handler ha gia confermato il salvataggio.
    assert run.opened_during_handler == 0
    assert run.texts() == [bot._format_result_message(GLOVO_RESULT), EXPECTED]
    assert run.message.replies[0][1].get("parse_mode") is not None
    assert run.message.replies[1][1].get("parse_mode") is None


def test_status_notion_work_runs_outside_the_event_loop_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[int] = []
    real_budgets = FakeGateway.read_category_budgets

    def recording(self: FakeGateway) -> dict[str, Decimal]:
        threads.append(threading.get_ident())
        return real_budgets(self)

    monkeypatch.setattr(FakeGateway, "read_category_budgets", recording)

    run = Run(GLOVO_RESULT).handle()

    assert run.texts()[-1] == EXPECTED
    assert threads
    assert threading.get_ident() not in threads


def test_saved_row_already_visible_in_notion_is_counted_once() -> None:
    rows: list[StoredTx] = [
        *OTHER_ROWS,
        StoredTx(
            page_id="01234567-89ab-cdef-0123-456789abcdef",
            name="Glovo",
            amount=Decimal("22"),
            date=NOV,
            accounts=("Conto Prova",),
            outcome_categories=("Eating Out",),
        ),
    ]

    run = Run(GLOVO_RESULT, gateway=FakeGateway(rows)).handle()

    assert run.texts()[-1] == EXPECTED


TRANSFER = ProcessResult(
    saved=[
        SavedTransaction(
            tx=_tx("glovo giroconto", "50", outcome=["Prelievo"]), url=SAVED_URL, kind="outcome"
        ),
        SavedTransaction(
            tx=_tx("glovo giroconto", "50", income=["Prelievo"]),
            url="https://www.notion.so/ffffffffffffffffffffffffffffffff",
            kind="income",
        ),
    ],
    parser="rules",
    plan_kind="transfer",
)


@pytest.mark.parametrize(
    "result",
    [
        _single(_tx("Glovo", "22", outcome=["Eating Out"]), duplicate=True),
        TRANSFER,
        _single(_tx("stipendio", "900", income=["Salary"])),
    ],
    ids=["duplicato", "trasferimento", "entrata"],
)
def test_no_status_for_duplicates_transfers_and_income(result: ProcessResult) -> None:
    run = Run(result).handle()

    assert run.texts() == [bot._format_result_message(result)]
    assert run.factory.opened == 0


def test_no_status_for_poker_without_touching_notion() -> None:
    result = _single(_tx("glovo torneo", "20", outcome=["Poker"]))

    run = Run(result).handle()

    assert run.texts() == [bot._format_result_message(result)]
    assert run.factory.opened == 0


@pytest.mark.parametrize(
    ("chat_type", "user_id", "allowed"),
    [
        ("group", OWNER_ID, frozenset({OWNER_ID})),
        ("private", 99, frozenset({OWNER_ID})),
        ("private", OWNER_ID, frozenset()),
    ],
    ids=["gruppo", "altro-utente", "senza-allowlist"],
)
def test_status_only_for_allowed_users_in_private_chat(
    chat_type: str, user_id: int, allowed: frozenset[int]
) -> None:
    run = Run(GLOVO_RESULT, chat_type=chat_type, user_id=user_id, allowed=allowed).handle()

    assert run.texts() == [bot._format_result_message(GLOVO_RESULT)]
    assert run.application.tasks == []
    assert run.factory.opened == 0


def test_no_status_when_the_confirmation_cannot_be_sent() -> None:
    run = Run(GLOVO_RESULT, message=FakeMessage(fail_on=0)).handle()

    assert run.texts() == []
    assert run.application.tasks == []


def test_status_errors_are_silent_for_the_user_and_log_only_the_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    run = Run(GLOVO_RESULT, gateway=FakeGateway(list(OTHER_ROWS), fail_on="query")).handle()

    assert run.texts() == [bot._format_result_message(GLOVO_RESULT)]
    assert "ConnectionError" in caplog.text
    assert "segreto" not in caplog.text


def test_missing_rules_config_gives_no_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("config/finance_rules.toml")

    monkeypatch.setattr(bot, "load_finance_rules", missing)

    run = Run(GLOVO_RESULT).handle()

    assert run.texts() == [bot._format_result_message(GLOVO_RESULT)]
    assert run.factory.opened == 0


def test_status_send_failure_never_escapes(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    run = Run(GLOVO_RESULT, message=FakeMessage(fail_on=1)).handle()

    assert run.texts() == [bot._format_result_message(GLOVO_RESULT)]
    assert "segreto" not in caplog.text


def test_expense_without_touched_rules_sends_nothing_more() -> None:
    result = _single(_tx("spesa", "40", outcome=["Supermarket"]))

    run = Run(result).handle()

    assert run.texts() == [bot._format_result_message(result)]


# --- correzioni dopo la review Codex --------------------------------------------------------


def test_no_status_in_telegram_business_chats() -> None:
    run = Run(GLOVO_RESULT, message=FakeMessage(business_connection_id="bc-1")).handle()

    assert run.texts() == [bot._format_result_message(GLOVO_RESULT)]
    assert run.application.tasks == []
    assert run.factory.opened == 0


def test_budget_commands_refuse_telegram_business_chats() -> None:
    run = Run(GLOVO_RESULT, message=FakeMessage(business_connection_id="bc-1"))

    assert bot._refusal(run.update, run.context) == bot.UNAUTHORIZED_TEXT


def test_no_status_for_an_expense_undone_before_the_status_is_sent() -> None:
    run = Run(GLOVO_RESULT).handle(undo_before_status=True)

    texts = run.texts()
    assert texts[0] == bot._format_result_message(GLOVO_RESULT)
    assert len(texts) == 2
    assert texts[1].startswith("↩️")
    assert EXPECTED not in texts


def test_status_quotes_the_expense_message() -> None:
    run = Run(GLOVO_RESULT).handle()

    assert run.message.replies[-1][0] == EXPECTED
    assert run.message.replies[-1][1].get("do_quote") is True


def test_long_status_is_split_within_the_telegram_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    long_text = "\n".join(f"❌ Regola {index}: " + "x" * 120 for index in range(60))
    monkeypatch.setattr(bot, "load_status_text", lambda *a, **k: long_text)

    run = Run(GLOVO_RESULT).handle()

    parts = run.texts()[1:]
    assert len(parts) > 1
    assert all(telegram_length(part) <= TELEGRAM_MAX_CHARS for part in parts)


def test_selected_rules_follow_the_row_read_from_notion() -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")
    relabelled = row(SAVED_ID_DASHED, "22", NOV, "Glovo", "Poker")

    assert _results(saved, [*OTHER_ROWS, relabelled]) == {}


def test_selected_rules_follow_the_read_name_and_categories() -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")
    renamed = row(SAVED_ID_DASHED, "22", NOV, "pizzeria", "Eating Out")

    assert _results(saved, [*OTHER_ROWS, renamed]) == {
        "budget:Eating Out": ("WARNING", Decimal("87.00")),
    }


def test_no_status_while_an_undo_is_still_waiting_for_notion() -> None:
    run = Run(GLOVO_RESULT)
    release = asyncio.Event()
    service = run.application.bot_data["finance_service"]

    async def slow_undo(chat_id: int | None) -> list[SavedTransaction]:
        await release.wait()
        return list(GLOVO_RESULT.saved)

    service.undo_last = slow_undo

    async def scenario() -> None:
        await bot.handle_text(run.update, run.context)
        undo = asyncio.ensure_future(bot.cmd_annulla(run.update, run.context))
        await asyncio.sleep(0)  # /annulla parte e aspetta Notion
        for task in run.application.tasks:
            await task
        release.set()
        await undo

    asyncio.run(scenario())

    texts = run.texts()
    assert EXPECTED not in texts
    assert texts[-1].startswith("↩️")


# --- buste virtuali (passo 9) ---------------------------------------------------------------

ENV_DB = "0123456789abcdef0123456789abcdef"
CFG_ENV = dataclasses.replace(CFG, envelopes_database_id=ENV_DB)
RIFIUTI = Envelope(
    page_id="env-rifiuti",
    name="Tassa rifiuti",
    kind="accantonamento",
    initial_balance=Decimal("0"),
    initial_date=dt.date(2026, 10, 31),
    manual_quota=Decimal("20"),
    keywords=("tassa rifiuti",),
)
# Un pagamento della busta nella stessa categoria della spesa: per il report non e una spesa.
SINKING_ROW = row("s1", "50", dt.date(2026, 11, 8), "tassa rifiuti glovo", "Eating Out")


def test_pure_status_ignores_rows_linked_to_an_envelope() -> None:
    saved = row(SAVED_ID, "22", NOV, "Glovo", "Eating Out")

    results = status_results(
        saved,
        [*OTHER_ROWS, SINKING_ROW],
        RULES,
        ledger_config=LEDGER,
        tags=TAGS,
        exclusions=EXCLUSIONS,
        is_sinking=sinking_matcher([RIFIUTI]),
    )

    assert {r.rule_id: (r.state, r.value) for r in results} == {
        "budget:Eating Out": ("WARNING", Decimal("87.00")),
        "delivery": ("VIOLATED", Decimal("3")),
    }


def test_pure_touched_rules_skip_a_payment_linked_to_an_envelope() -> None:
    saved = row(SAVED_ID, "22", NOV, "tassa rifiuti", "Eating Out")

    touched = touched_rules(
        saved,
        RULES,
        ledger_config=LEDGER,
        tags=TAGS,
        exclusions=EXCLUSIONS,
        is_sinking=sinking_matcher([RIFIUTI]),
    )

    assert touched == ()


def test_service_with_envelopes_matches_the_report_for_normal_expenses() -> None:
    gateway = FakeGateway([*OTHER_ROWS, SINKING_ROW], envelopes=[RIFIUTI])

    text = load_status_text(Factory(gateway), lambda: CFG_ENV, GLOVO, SAVED_URL)

    assert text == EXPECTED_GLOVO
    assert gateway.calls[0] == ("envelopes", ENV_DB)
    assert len([call for call in gateway.calls if call[0] == "envelopes"]) == 1


def test_service_gives_the_envelope_balance_for_a_payment_linked_to_an_envelope() -> None:
    # Blocco envelope-command: al posto delle regole, il saldo della busta dopo il pagamento.
    gateway = FakeGateway(OTHER_ROWS, envelopes=[RIFIUTI])
    payment = notion_tx("tassa rifiuti", "60", outcome=["Eating Out"])

    gateway.pages[SAVED_ID] = row(SAVED_ID, "60", NOV, "tassa rifiuti", "Eating Out")

    text = load_status_text(
        Factory(gateway), lambda: CFG_ENV, payment, SAVED_URL, today=dt.date(2026, 11, 25)
    )

    assert text == (
        "✉️ Tassa rifiuti: saldo -40,00€ dopo questo pagamento\n"
        "❌ Busta scoperta: il saldo è sotto zero."
    )
    assert gateway.calls == [
        ("envelopes", ENV_DB),
        ("query", dt.date(2026, 10, 31), dt.date(2026, 11, 26), False),
        ("page", SAVED_ID),
    ]


def test_service_envelope_errors_give_no_status() -> None:
    errors: list[Exception] = []
    gateway = FakeGateway(OTHER_ROWS, fail_on="envelopes", envelopes=[RIFIUTI])

    text = load_status_text(
        Factory(gateway), lambda: CFG_ENV, GLOVO, SAVED_URL, on_error=errors.append
    )

    assert text is None
    assert len(errors) == 1


def test_service_without_envelope_config_never_reads_envelopes() -> None:
    gateway = FakeGateway(OTHER_ROWS, envelopes=[RIFIUTI])

    load_status_text(Factory(gateway), lambda: CFG, GLOVO, SAVED_URL)

    assert not [call for call in gateway.calls if call[0] == "envelopes"]
