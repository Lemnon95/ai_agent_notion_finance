"""Passo 7: handler /budget e /report con oggetti finti, senza Telegram ne Notion reali."""

import asyncio
import datetime as dt
import threading
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from telegram.ext import CommandHandler

import app.telegram_bot as bot
from app.analysis.ledger import LedgerConfig
from app.analysis.records import StoredTx
from app.analysis.rules import Rule, RuleFilter
from app.budget_text import REPORT_USAGE_TEXT, TELEGRAM_MAX_CHARS, telegram_length
from app.finance_rules import FinanceRules
from app.month_report_service import load_month_report
from app.report_text import render_month_report

CFG = FinanceRules(
    ledger=LedgerConfig(
        transfer_categories=frozenset({"Trasferimento"}),
        legacy_categories=frozenset(),
        legacy_accounts=frozenset(),
    ),
    ignore_budget_categories=frozenset(),
    tags={"caffe": ("caffetteria",)},
    poker_hints=(),
    review_exclude=(),
    rules=(
        Rule(
            id="caffe",
            name="Caffè_al *bar*",
            type="count_limit",
            limit=Decimal("3"),
            filter=RuleFilter(tags_any=frozenset({"caffe"})),
        ),
    ),
    budget_exclusions=(),
)
TODAY = dt.date(2026, 3, 20)


def tx(page_id: str, amount: str, date: dt.date, name: str, *outcome: str) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=Decimal(amount),
        date=date,
        accounts=("Conto Prova",),
        outcome_categories=outcome,
    )


BASE_ROWS = [
    tx("m1", "300", dt.date(2026, 3, 2), "affitto", "Casa"),
    tx("m2", "2", dt.date(2026, 3, 3), "caffetteria centro", "Svago"),
    tx("f1", "40", dt.date(2026, 2, 12), "affitto febbraio", "Casa"),
]


class FakeGateway:
    def __init__(self, rows: list[StoredTx], fail: bool = False) -> None:
        self.rows = rows
        self.fail = fail
        self.calls: list[tuple[Any, ...]] = []
        self.threads: list[int] = []

    def read_category_budgets(self) -> dict[str, Decimal]:
        self.threads.append(threading.get_ident())
        self.calls.append(("budgets",))
        if self.fail:
            raise ConnectionError("https://api.notion.com/v1 token=segreto-123")
        return {"Casa": Decimal("400")}

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        self.threads.append(threading.get_ident())
        self.calls.append(("query", start, end, include_undated))
        if include_undated:
            return []
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]


class FakeMessage:
    def __init__(self) -> None:
        self.replies: list[tuple[str, dict[str, Any]]] = []

    async def reply_text(self, text: str, **kwargs: Any) -> None:
        self.replies.append((text, kwargs))


def _run(handler: Any, gateway: FakeGateway, args: list[str] | None = None) -> FakeMessage:
    message = FakeMessage()
    update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=7))
    service = SimpleNamespace(gateway=gateway, model_warning=None)
    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"finance_service": service}),
        args=[] if args is None else args,
    )
    asyncio.run(handler(update, context))
    return message


@pytest.fixture(autouse=True)
def _fixed_today_and_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot, "_today_rome", lambda: TODAY)
    monkeypatch.setattr(bot, "load_finance_rules", lambda *a, **k: CFG)


def _texts(message: FakeMessage) -> list[str]:
    return [text for text, _ in message.replies]


def test_budget_replies_with_current_month_status_in_plain_text() -> None:
    gateway = FakeGateway(BASE_ROWS)

    message = _run(bot.cmd_budget, gateway)

    assert len(message.replies) == 1
    text, kwargs = message.replies[0]
    assert text.splitlines()[0] == "Marzo 2026 (al 20)"
    assert "✅ Casa: 300,00€ / 400,00€" in text
    assert "Caffè_al *bar*: 1 / 3" in text
    assert kwargs.get("parse_mode") is None
    assert ("query", dt.date(2026, 1, 1), dt.date(2026, 4, 1), False) in gateway.calls


def test_notion_reads_run_outside_the_event_loop_thread() -> None:
    gateway = FakeGateway(BASE_ROWS)

    _run(bot.cmd_budget, gateway)
    _run(bot.cmd_report, gateway, ["2026-02"])

    assert gateway.threads
    assert threading.get_ident() not in gateway.threads


def test_budget_when_notion_fails_says_unknown_without_details() -> None:
    message = _run(bot.cmd_budget, FakeGateway(BASE_ROWS, fail=True))

    assert len(message.replies) == 1
    text = message.replies[0][0]
    assert "sconosciuto" in text
    for secret in ("segreto", "notion.com", "ConnectionError", "token"):
        assert secret not in text


def test_report_when_notion_fails_says_unknown_without_details() -> None:
    message = _run(bot.cmd_report, FakeGateway(BASE_ROWS, fail=True))

    text = "\n".join(_texts(message))
    assert "sconosciuto" in text
    for secret in ("segreto", "notion.com", "ConnectionError", "token"):
        assert secret not in text


@pytest.mark.parametrize("handler", [bot.cmd_budget, bot.cmd_report])
def test_missing_rules_config_gives_a_clear_message(
    handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*args: Any, **kwargs: Any) -> FinanceRules:
        raise FileNotFoundError("/home/utente/segreto/config/finance_rules.toml")

    monkeypatch.setattr(bot, "load_finance_rules", missing)
    gateway = FakeGateway(BASE_ROWS)

    message = _run(handler, gateway)

    assert _texts(message) == [bot.RULES_MISSING_TEXT]
    assert "finance_rules.example.toml" in bot.RULES_MISSING_TEXT
    assert "segreto" not in bot.RULES_MISSING_TEXT
    assert gateway.calls == []


@pytest.mark.parametrize("handler", [bot.cmd_budget, bot.cmd_report])
def test_invalid_rules_config_gives_a_clear_message_without_the_rejected_value(
    handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def invalid(*args: Any, **kwargs: Any) -> FinanceRules:
        raise ValueError("limit deve essere positivo, trovato 'valore-segreto'")

    monkeypatch.setattr(bot, "load_finance_rules", invalid)
    gateway = FakeGateway(BASE_ROWS)

    message = _run(handler, gateway)

    assert _texts(message) == [bot.RULES_INVALID_TEXT]
    assert "valore-segreto" not in bot.RULES_INVALID_TEXT
    assert gateway.calls == []


@pytest.mark.parametrize("handler", [bot.cmd_budget, bot.cmd_report])
def test_unexpected_error_never_crashes_nor_leaks(
    handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("dettaglio-privato")

    monkeypatch.setattr(bot, "load_month_report", broken)

    message = _run(handler, FakeGateway(BASE_ROWS))

    assert _texts(message) == [bot.REPORT_ERROR_TEXT]
    assert "dettaglio-privato" not in bot.REPORT_ERROR_TEXT


def test_report_without_argument_uses_the_current_month() -> None:
    gateway = FakeGateway(BASE_ROWS)

    message = _run(bot.cmd_report, gateway)

    expected = render_month_report(
        load_month_report(lambda: gateway, CFG, year=2026, month=3, today=TODAY)
    )
    assert _texts(message) == [expected.rstrip("\n")]
    assert all(kwargs.get("parse_mode") is None for _, kwargs in message.replies)


def test_report_with_month_argument() -> None:
    gateway = FakeGateway(BASE_ROWS)

    message = _run(bot.cmd_report, gateway, ["2026-02"])

    assert _texts(message)[0].startswith("Report del mese 2026-02")
    assert ("query", dt.date(2026, 1, 1), dt.date(2026, 3, 1), False) in gateway.calls


@pytest.mark.parametrize("args", [["2026-13"], ["febbraio"], ["2026-02", "2026-03"]])
def test_report_with_invalid_argument_shows_usage_and_reads_nothing(args: list[str]) -> None:
    gateway = FakeGateway(BASE_ROWS)

    message = _run(bot.cmd_report, gateway, args)

    assert _texts(message) == [REPORT_USAGE_TEXT]
    assert gateway.calls == []


def _no_category_rows(count: int) -> list[StoredTx]:
    return [
        StoredTx(
            page_id=f"a{i:04d}",
            name=f"riga senza categoria numero {i:04d} ⚠️",
            amount=Decimal("1"),
            date=dt.date(2026, 3, 5),
            accounts=("Conto Prova",),
        )
        for i in range(count)
    ]


def test_long_report_is_split_in_messages_within_the_telegram_limit() -> None:
    gateway = FakeGateway(BASE_ROWS + _no_category_rows(120))

    message = _run(bot.cmd_report, gateway)

    texts = _texts(message)
    assert len(texts) > 1
    assert all(0 < telegram_length(text) <= TELEGRAM_MAX_CHARS for text in texts)
    expected = render_month_report(
        load_month_report(lambda: gateway, CFG, year=2026, month=3, today=TODAY)
    )
    assert "\n".join(texts) == expected.rstrip("\n")


def test_huge_report_is_truncated_explicitly() -> None:
    gateway = FakeGateway(BASE_ROWS + _no_category_rows(2000))

    message = _run(bot.cmd_report, gateway)

    texts = _texts(message)
    assert 1 < len(texts) <= 5
    assert all(telegram_length(text) <= TELEGRAM_MAX_CHARS for text in texts)
    assert "troncato" in texts[-1]


def test_today_uses_the_rome_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    rome_today = dt.datetime.now(ZoneInfo("Europe/Rome")).date()

    assert bot._today_rome() == rome_today


def test_commands_menu_and_help_mention_budget_and_report() -> None:
    names = [command.command for command in bot.BOT_COMMANDS]
    assert "budget" in names
    assert "report" in names
    assert "/budget" in bot.HELP_TEXT
    assert "/report" in bot.HELP_TEXT


def test_build_application_registers_commands_without_reading_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def must_not_be_called(*args: Any, **kwargs: Any) -> FinanceRules:
        raise AssertionError("le regole si leggono solo quando servono ai comandi")

    monkeypatch.setattr(bot, "load_finance_rules", must_not_be_called)
    service = SimpleNamespace(
        bootstrap=lambda: None, check_model_shutdown=lambda: None, model_warning=None
    )

    application = bot.build_application(service=service)  # type: ignore[arg-type]

    commands = {
        command
        for handler in application.handlers[0]
        if isinstance(handler, CommandHandler)
        for command in handler.commands
    }
    assert {"start", "annulla", "budget", "report"} <= commands
