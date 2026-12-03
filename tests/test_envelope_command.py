"""Blocco envelope-command: comando /accantonamenti e saldo della busta nella riga di stato.

Dati inventati: nessun importo o nome reale.
"""

import asyncio
import dataclasses
import datetime as dt
import threading
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from telegram.ext import CommandHandler

import app.telegram_bot as bot
from app.analysis.envelopes import Envelope, current_cycles, envelope_report, sinking_matcher
from app.analysis.errors import InvalidDataError
from app.analysis.free_savings import AccountRows, FreeSavings
from app.analysis.ledger import LedgerConfig, build_ledger
from app.analysis.records import StoredTx
from app.analysis.report import AnomalyRow, ReportProblem
from app.envelope_service import EnvelopeOverview, FreeSavingsView, load_envelope_overview
from app.envelope_text import (
    ENVELOPES_NOT_CONFIGURED_TEXT,
    render_envelope_overview,
    render_envelope_payment,
)
from app.finance_rules import FinanceRules
from app.models import NotionTx
from app.month_report_service import load_month_report
from app.report_text import REBASE_HINT
from app.settings import settings
from app.status_line_service import load_status_text
from app.ux import fmt_amount_eur, fmt_date

LEDGER = LedgerConfig(
    transfer_categories=frozenset({"Trasferimento"}),
    legacy_categories=frozenset({"Salvadanaio"}),
    legacy_accounts=frozenset({"Salvadanaio"}),
)
ENV_DB = "fedcba9876543210fedcba9876543210"
CFG = FinanceRules(
    ledger=LEDGER,
    ignore_budget_categories=frozenset(),
    tags={},
    poker_hints=(),
    review_exclude=(),
    rules=(),
    budget_exclusions=(),
    envelopes_database_id=ENV_DB,
)
CFG_NO_ENV = dataclasses.replace(CFG, envelopes_database_id=None)
TODAY = dt.date(2026, 12, 2)

# Quota (160 - 40) / 6 mesi = 20; ciclo precedente chiuso il giorno in cui parte questo.
BOLLO = Envelope(
    page_id="bollo-2",
    name="Bollo auto",
    kind="accantonamento",
    initial_balance=Decimal("40"),
    initial_date=dt.date(2026, 10, 31),
    target_amount=Decimal("160"),
    due_date=dt.date(2027, 4, 30),
    keywords=("bollo auto",),
)
BOLLO_OLD = Envelope(
    page_id="bollo-1",
    name="Bollo auto",
    kind="accantonamento",
    initial_balance=Decimal("0"),
    initial_date=dt.date(2026, 4, 30),
    manual_quota=Decimal("5"),
    keywords=("bollo auto",),
    closed_on=dt.date(2026, 10, 31),
)
CONDOMINIO = Envelope(
    page_id="cond-1",
    name="condominio",
    kind="accantonamento",
    initial_balance=Decimal("10"),
    initial_date=dt.date(2026, 11, 30),
    manual_quota=Decimal("30"),
    keywords=("condominio",),
)
# Scadenza passata a novembre: a dicembre e da ribasare. Quota (220 - 100) / 6 = 20.
TAGLIANDO = Envelope(
    page_id="tag-1",
    name="Tagliando",
    kind="accantonamento",
    initial_balance=Decimal("100"),
    initial_date=dt.date(2026, 5, 31),
    target_amount=Decimal("220"),
    due_date=dt.date(2026, 11, 30),
    keywords=("tagliando",),
)
BANKROLL = Envelope(
    page_id="bank-1",
    name="Bankroll prova",
    kind="bankroll",
    initial_balance=Decimal("300"),
    initial_date=dt.date(2026, 11, 30),
)
ENVELOPES = [BANKROLL, TAGLIANDO, BOLLO_OLD, CONDOMINIO, BOLLO]


def tx(
    page_id: str,
    amount: str,
    date: dt.date | None,
    name: str,
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
    unresolved: bool = False,
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=Decimal(amount),
        date=date,
        accounts=("Conto Prova",),
        outcome_categories=outcome,
        income_categories=income,
        unresolved_relations={"Outcome": ("id-sconosciuto",)} if unresolved else {},
    )


ROWS = [
    tx("p-old", "25", dt.date(2026, 6, 15), "bollo auto", outcome=("Auto",)),
    tx("p-tag", "50", dt.date(2026, 7, 10), "tagliando", outcome=("Auto",)),
    tx("p-rimb", "10", dt.date(2026, 11, 15), "rimborso bollo auto", income=("Rimborsi",)),
    tx("p-cond", "75", dt.date(2026, 12, 1), "condominio dicembre", outcome=("Casa",)),
    tx("p-pin", "50", dt.date(2026, 12, 1), "torneo", income=("Poker",)),
    tx("p-pout", "20", dt.date(2026, 12, 2), "buy-in", outcome=("Poker",)),
    tx("p-spesa", "40", dt.date(2026, 12, 1), "spesa supermercato", outcome=("Spesa",)),
]


class FakeGateway:
    def __init__(
        self,
        rows: list[StoredTx],
        envelopes: list[Envelope] | None = None,
        *,
        fail_on: str | None = None,
        error: Exception | None = None,
    ) -> None:
        self.rows = rows
        self.envelopes = ENVELOPES if envelopes is None else envelopes
        self.fail_on = fail_on
        self.error = error or ConnectionError("https://api.notion.com token=segreto-123")
        self.calls: list[tuple[Any, ...]] = []
        self.threads: list[int] = []
        self.closed = 0
        # Pagine lette per id (review: la riga di stato verifica le pagine assenti dalla query).
        self.pages: dict[str, StoredTx | None] = {}

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        self.threads.append(threading.get_ident())
        self.calls.append(("envelopes", database_id))
        if self.fail_on == "envelopes":
            raise self.error
        return list(self.envelopes)

    def read_category_budgets(self) -> dict[str, Decimal]:
        self.calls.append(("budgets",))
        return {}

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        self.threads.append(threading.get_ident())
        self.calls.append(("query", start, end, include_undated))
        if self.fail_on == "query":
            raise self.error
        if include_undated:
            return []
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]

    def read_transaction(self, page_id: str) -> StoredTx | None:
        normalized = page_id.replace("-", "").lower()
        self.calls.append(("page", normalized))
        return self.pages.get(normalized)

    def close(self) -> None:
        self.closed += 1


def _overview(
    rows: list[StoredTx] | None = None,
    envelopes: list[Envelope] | None = None,
    **kwargs: Any,
) -> tuple[EnvelopeOverview, FakeGateway]:
    gateway = FakeGateway(ROWS if rows is None else rows, envelopes, **kwargs)
    overview = load_envelope_overview(lambda: gateway, CFG, today=TODAY)
    return overview, gateway


# --- motore puro: cicli in corso e saldo a oggi ---------------------------------------------


def test_current_cycles_lists_open_sinking_funds_by_name_then_the_bankroll() -> None:
    cycles = current_cycles(ENVELOPES, TODAY)

    assert [c.page_id for c in cycles] == ["bollo-2", "cond-1", "tag-1", "bank-1"]


def test_current_cycles_skip_closed_and_not_yet_started_cycles() -> None:
    closing_today = dataclasses.replace(CONDOMINIO, closed_on=TODAY)
    closing_later = dataclasses.replace(TAGLIANDO, closed_on=dt.date(2026, 12, 20))
    starting_today = dataclasses.replace(BOLLO, initial_date=TODAY)
    future = dataclasses.replace(BANKROLL, initial_date=dt.date(2026, 12, 3))

    cycles = current_cycles([closing_today, closing_later, starting_today, future], TODAY)

    # Il giorno di chiusura appartiene al ciclo vecchio: non e piu in corso; una chiusura futura
    # lascia il ciclo in corso; un ciclo che parte oggi e in corso, uno che parte domani no.
    assert [c.page_id for c in cycles] == ["bollo-2", "tag-1"]


def test_envelope_report_is_the_report_engine_up_to_today() -> None:
    matcher = sinking_matcher(ENVELOPES)
    ledger = build_ledger(ROWS, LEDGER, matcher)

    report = envelope_report(BOLLO, ENVELOPES, ledger, start=dt.date(2026, 12, 1), end=TODAY)

    # 40 + quote di novembre e dicembre (2 x 20) + rimborso 10; il pagamento di giugno era del
    # ciclo chiuso.
    assert report.balance == Decimal("90.00")
    assert report.month_quota == Decimal("20.00")
    assert report.flags == ()


# --- servizio /accantonamenti ---------------------------------------------------------------


def test_overview_reads_envelopes_and_one_query_from_the_oldest_open_cycle() -> None:
    overview, gateway = _overview()

    assert overview.configured is True
    assert overview.problem is None
    assert overview.today == TODAY
    # Nessun budget, nessuna riga senza data: buste, poi una query dalla data saldo piu vecchia
    # dei cicli in corso (il ciclo chiuso non allarga la lettura) a domani.
    assert gateway.calls == [
        ("envelopes", ENV_DB),
        ("query", dt.date(2026, 5, 31), dt.date(2026, 12, 3), False),
    ]
    assert gateway.closed == 1


def test_overview_balances_and_flags() -> None:
    overview, _ = _overview()

    summary = {
        item.envelope.page_id: (item.report.balance, item.report.flags) for item in overview.items
    }
    assert [item.envelope.page_id for item in overview.items] == [
        "bollo-2",
        "cond-1",
        "tag-1",
        "bank-1",
    ]
    assert summary == {
        "bollo-2": (Decimal("90.00"), ()),
        "cond-1": (Decimal("-35.00"), ("uncovered",)),
        "tag-1": (Decimal("170.00"), ("to_rebase",)),
        "bank-1": (Decimal("330.00"), ()),
    }


def test_overview_balances_match_the_current_month_report() -> None:
    overview, _ = _overview()
    gateway = FakeGateway(ROWS)
    report = load_month_report(lambda: gateway, CFG, year=2026, month=12, today=TODAY)

    assert report.status == "OK"
    from_report = {e.page_id: (e.balance, e.flags, e.month_quota) for e in report.envelopes}
    from_overview = {
        item.envelope.page_id: (item.report.balance, item.report.flags, item.report.month_quota)
        for item in overview.items
    }
    assert from_overview == from_report


def test_overview_counts_only_movements_up_to_today() -> None:
    future = tx("p-fut", "30", dt.date(2026, 12, 20), "bollo auto", outcome=("Auto",))
    rows = [*ROWS, future]

    overview, _ = _overview(rows)
    report = load_month_report(lambda: FakeGateway(rows), CFG, year=2026, month=12, today=TODAY)

    bollo = next(item.report for item in overview.items if item.envelope.page_id == "bollo-2")
    in_report = next(e for e in report.envelopes if e.page_id == "bollo-2")
    # Il report del mese conta anche le righe datate dopo oggi; il saldo a oggi no.
    assert bollo.balance == Decimal("90.00")
    assert in_report.balance == Decimal("60.00")


def test_overview_without_envelopes_section_does_not_open_notion() -> None:
    opened: list[int] = []

    def factory() -> FakeGateway:
        opened.append(1)
        return FakeGateway(ROWS)

    overview = load_envelope_overview(factory, CFG_NO_ENV, today=TODAY)

    assert overview.configured is False
    assert overview.items == ()
    assert opened == []
    assert render_envelope_overview(overview) == ENVELOPES_NOT_CONFIGURED_TEXT
    assert "[envelopes]" in ENVELOPES_NOT_CONFIGURED_TEXT


def test_overview_with_no_open_cycle_does_not_query_transactions() -> None:
    overview, gateway = _overview(envelopes=[BOLLO_OLD])

    assert overview.items == ()
    assert overview.problem is None
    assert gateway.calls == [("envelopes", ENV_DB)]
    assert gateway.closed == 1
    assert "Nessuna busta in corso" in render_envelope_overview(overview)


def test_invalid_envelope_data_names_the_envelope() -> None:
    errors: list[Exception] = []
    gateway = FakeGateway(
        ROWS,
        fail_on="envelopes",
        error=InvalidDataError("Busta 'Bollo auto' - Scadenza: anno fuori dall'intervallo"),
    )

    overview = load_envelope_overview(lambda: gateway, CFG, today=TODAY, on_error=errors.append)

    assert overview.problem is not None
    assert overview.problem.kind == "invalid_data"
    assert overview.items == ()
    assert len(errors) == 1
    assert gateway.closed == 1
    text = render_envelope_overview(overview)
    assert "Dati in Notion non validi: Busta 'Bollo auto' - Scadenza" in text
    assert "raggiungibil" not in text


@pytest.mark.parametrize("fail_on", ["envelopes", "query", "open"])
def test_unreachable_notion_never_leaks_details(fail_on: str) -> None:
    errors: list[Exception] = []
    gateway = FakeGateway(ROWS, fail_on=fail_on)

    def factory() -> FakeGateway:
        if fail_on == "open":
            raise ConnectionError("token=segreto-123")
        return gateway

    overview = load_envelope_overview(factory, CFG, today=TODAY, on_error=errors.append)

    assert overview.problem is not None
    assert overview.problem.kind == "unreachable"
    assert overview.items == ()
    assert len(errors) == 1
    if fail_on != "open":
        assert gateway.closed == 1
    text = render_envelope_overview(overview)
    assert "Notion non è raggiungibile" in text
    for secret in ("segreto", "notion.com", "ConnectionError", "token"):
        assert secret not in text


def test_unresolved_rows_in_the_window_make_the_balances_unknown() -> None:
    broken = tx(
        "p-x",
        "12",
        dt.date(2026, 11, 3),
        "pagamento misterioso",
        outcome=("Casa",),
        unresolved=True,
    )
    # Prima della data saldo piu vecchia dei cicli in corso: non conta.
    old = tx("p-y", "9", dt.date(2026, 5, 31), "riga vecchia", outcome=("Casa",), unresolved=True)

    overview, _ = _overview([*ROWS, broken, old])

    assert overview.problem is not None
    assert overview.problem.kind == "incomplete_data"
    assert [row.page_id for row in overview.problem.rows] == ["p-x"]
    assert overview.items == ()
    text = render_envelope_overview(overview)
    assert "Dati incompleti: 1 movimento con categoria o conto non riconosciuti" in text
    assert "03/11/2026 — pagamento misterioso" in text


def test_unresolved_row_before_the_oldest_open_cycle_is_ignored() -> None:
    old = tx("p-y", "9", dt.date(2026, 5, 31), "riga vecchia", outcome=("Casa",), unresolved=True)

    overview, _ = _overview([*ROWS, old])

    assert overview.problem is None
    assert len(overview.items) == 4


def test_engine_error_is_reported_without_details() -> None:
    errors: list[Exception] = []
    duplicate = dataclasses.replace(ROWS[3], name="condominio doppio")
    gateway = FakeGateway([*ROWS, duplicate])

    overview = load_envelope_overview(lambda: gateway, CFG, today=TODAY, on_error=errors.append)

    assert overview.problem is not None
    assert overview.problem.kind == "engine_error"
    assert len(errors) == 1
    text = render_envelope_overview(overview)
    assert "Errore nel calcolo" in text
    assert "p-cond" not in text


# --- testo di /accantonamenti ---------------------------------------------------------------


def test_overview_text_is_compact_plain_italian() -> None:
    overview, _ = _overview()

    assert render_envelope_overview(overview) == "\n".join(
        [
            "✉️ Accantonamenti al 02/12/2026",
            "",
            "✅ Bollo auto: 90,00€",
            "   quota 20,00€ al mese · scadenza 30/04/2027, previsti 160,00€",
            "❌ condominio: -35,00€ — scoperta",
            "   quota 30,00€ al mese · senza scadenza",
            "⚠️ Tagliando: 170,00€ — da ribasare",
            "   quota ferma dopo la scadenza · scadenza 30/11/2026, previsti 220,00€",
            "✅ Bankroll prova (bankroll): 330,00€",
            "",
            "Saldi con la quota di dicembre e i movimenti fino a oggi.",
            REBASE_HINT,
        ]
    )


def test_overview_text_without_rebase_has_no_procedure() -> None:
    overview, _ = _overview(envelopes=[BOLLO, BOLLO_OLD])

    text = render_envelope_overview(overview)

    assert REBASE_HINT not in text
    assert text.endswith("Saldi con la quota di dicembre e i movimenti fino a oggi.")


def test_uncovered_bankroll_is_flagged() -> None:
    loss = tx("p-loss", "400", dt.date(2026, 12, 1), "buy-in grosso", outcome=("Poker",))

    overview, _ = _overview([loss], envelopes=[BANKROLL])

    assert render_envelope_overview(overview).splitlines()[2] == (
        "❌ Bankroll prova (bankroll): -100,00€ — scoperta"
    )


# --- comando Telegram -----------------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.replies: list[tuple[str, dict[str, Any]]] = []

    async def reply_text(self, text: str, **kwargs: Any) -> None:
        self.replies.append((text, kwargs))


OWNER_ID = 4242


def _run(
    gateway: FakeGateway | None,
    *,
    user_id: int = OWNER_ID,
    chat_type: str = "private",
    factory: Any = None,
    message: Any = None,
) -> Any:
    message = FakeMessage() if message is None else message
    update = SimpleNamespace(
        effective_message=message,
        effective_chat=SimpleNamespace(id=7, type=chat_type),
        effective_user=SimpleNamespace(id=user_id),
    )
    context = SimpleNamespace(
        application=SimpleNamespace(
            bot_data={
                "report_gateway_factory": (lambda: gateway) if factory is None else factory,
                "allowed_user_ids": frozenset({OWNER_ID}),
            }
        ),
        args=[],
    )
    handler: Any = bot.cmd_accantonamenti
    asyncio.run(handler(update, context))
    return message


@pytest.fixture
def fixed_bot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot, "_today_rome", lambda: TODAY)
    monkeypatch.setattr(bot, "load_finance_rules", lambda *a, **k: CFG)


def _texts(message: FakeMessage) -> list[str]:
    return [text for text, _ in message.replies]


@pytest.mark.usefixtures("fixed_bot")
def test_command_replies_with_the_overview_in_plain_text() -> None:
    gateway = FakeGateway(ROWS)

    message = _run(gateway)

    expected = render_envelope_overview(
        load_envelope_overview(lambda: FakeGateway(ROWS), CFG, today=TODAY)
    )
    assert _texts(message) == [expected]
    assert all(kwargs.get("parse_mode") is None for _, kwargs in message.replies)
    assert gateway.threads
    assert threading.get_ident() not in gateway.threads
    assert gateway.closed == 1


@pytest.mark.usefixtures("fixed_bot")
def test_command_opens_a_fresh_gateway_each_time() -> None:
    opened: list[int] = []

    def factory() -> FakeGateway:
        opened.append(threading.get_ident())
        return FakeGateway(ROWS)

    _run(None, factory=factory)
    _run(None, factory=factory)

    assert len(opened) == 2
    assert threading.get_ident() not in opened


@pytest.mark.usefixtures("fixed_bot")
def test_command_without_envelopes_section(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot, "load_finance_rules", lambda *a, **k: CFG_NO_ENV)
    gateway = FakeGateway(ROWS)

    message = _run(gateway)

    assert _texts(message) == [ENVELOPES_NOT_CONFIGURED_TEXT]
    assert gateway.calls == []


@pytest.mark.usefixtures("fixed_bot")
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (FileNotFoundError("/home/utente/segreto/finance_rules.toml"), "RULES_MISSING_TEXT"),
        (ValueError("limite 'valore-segreto' non valido"), "RULES_INVALID_TEXT"),
    ],
)
def test_command_with_missing_or_invalid_rules(
    monkeypatch: pytest.MonkeyPatch, error: Exception, expected: str
) -> None:
    def broken(*args: Any, **kwargs: Any) -> FinanceRules:
        raise error

    monkeypatch.setattr(bot, "load_finance_rules", broken)
    gateway = FakeGateway(ROWS)

    message = _run(gateway)

    assert _texts(message) == [getattr(bot, expected)]
    assert gateway.calls == []


@pytest.mark.usefixtures("fixed_bot")
def test_command_invalid_data_names_the_envelope() -> None:
    gateway = FakeGateway(
        ROWS,
        fail_on="envelopes",
        error=InvalidDataError("Busta 'Bollo auto' - Tipo: valore non ammesso"),
    )

    text = "\n".join(_texts(_run(gateway)))

    assert "Dati in Notion non validi: Busta 'Bollo auto' - Tipo" in text


@pytest.mark.usefixtures("fixed_bot")
def test_command_unexpected_error_never_leaks(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("dettaglio-privato")

    monkeypatch.setattr(bot, "load_envelope_overview", broken)

    message = _run(FakeGateway(ROWS))

    assert _texts(message) == [bot.ENVELOPES_ERROR_TEXT]
    assert "dettaglio-privato" not in bot.ENVELOPES_ERROR_TEXT


@pytest.mark.usefixtures("fixed_bot")
@pytest.mark.parametrize(("user_id", "chat_type"), [(999, "private"), (OWNER_ID, "group")])
def test_command_refuses_strangers_and_groups(user_id: int, chat_type: str) -> None:
    gateway = FakeGateway(ROWS)

    message = _run(gateway, user_id=user_id, chat_type=chat_type)

    assert gateway.calls == []
    assert _texts(message) == [bot.UNAUTHORIZED_TEXT]


@pytest.mark.usefixtures("fixed_bot")
def test_command_long_text_is_split_within_the_telegram_limit() -> None:
    many = [
        dataclasses.replace(BOLLO, page_id=f"b-{i:03d}", name=f"Busta numero {i:03d} " + "x" * 60)
        for i in range(120)
    ]

    message = _run(FakeGateway([], envelopes=many))

    texts = _texts(message)
    assert len(texts) > 1
    assert all(len(text.encode("utf-16-le")) // 2 <= 4096 for text in texts)


class BrokenMessage:
    def __init__(self) -> None:
        self.attempts = 0

    async def reply_text(self, text: str, **kwargs: Any) -> None:
        self.attempts += 1
        raise ConnectionError("https://api.telegram.org/botSEGRETO/sendMessage")


@pytest.mark.usefixtures("fixed_bot")
def test_command_send_failure_never_escapes() -> None:
    message = BrokenMessage()

    _run(FakeGateway(ROWS), message=message)

    assert message.attempts >= 1


def test_command_is_registered_non_blocking_and_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    def must_not_be_called(*args: Any, **kwargs: Any) -> FinanceRules:
        raise AssertionError("le regole si leggono solo quando servono ai comandi")

    monkeypatch.setattr(bot, "load_finance_rules", must_not_be_called)
    monkeypatch.setattr(settings, "telegram_allowed_user_ids", frozenset({OWNER_ID}))
    service = SimpleNamespace(
        bootstrap=lambda: None, check_model_shutdown=lambda: None, model_warning=None
    )

    application = bot.build_application(service=service)  # type: ignore[arg-type]

    blocking = {
        command: handler.block
        for handler in application.handlers[0]
        if isinstance(handler, CommandHandler)
        for command in handler.commands
    }
    assert blocking["accantonamenti"] is False
    assert "accantonamenti" in [command.command for command in bot.BOT_COMMANDS]
    assert "/accantonamenti" in bot.HELP_TEXT


# --- riga di stato: saldo della busta dopo un pagamento -------------------------------------

SAVED_ID = "0123456789abcdef0123456789abcdef"
SAVED_URL = f"https://www.notion.so/Bollo-{SAVED_ID}"
RECENT_ID = "abcdefabcdefabcdefabcdefabcdef12"
RECENT_URL = f"https://www.notion.so/Bollo-{RECENT_ID}"


def notion_tx(
    description: str,
    amount: str,
    date: dt.date = TODAY,
    *,
    outcome: list[str] | None = None,
    income: list[str] | None = None,
) -> NotionTx:
    return NotionTx(
        description=description,
        amount=Decimal(amount),
        date=date,
        account="Conto Prova",
        outcome_categories=outcome,
        income_categories=income,
    )


BOLLO_PAYMENT = notion_tx("bollo auto", "50", outcome=["Auto"])


def _stored(saved: NotionTx, page_id: str) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=saved.description,
        amount=saved.amount,
        date=saved.date,
        accounts=(saved.account,),
        outcome_categories=tuple(saved.outcome_categories or ()),
        income_categories=tuple(saved.income_categories or ()),
    )


def _status(
    saved: NotionTx = BOLLO_PAYMENT,
    rows: list[StoredTx] | None = None,
    envelopes: list[Envelope] | None = None,
    *,
    url: str = SAVED_URL,
    today: dt.date = TODAY,
    **kwargs: Any,
) -> tuple[str | None, FakeGateway]:
    fail_on = kwargs.pop("fail_on", None)
    gateway = FakeGateway(ROWS if rows is None else rows, envelopes, fail_on=fail_on)
    # Notion ha gia le pagine salvate (la lettura per id le trova) anche se la query per data non
    # le restituisce ancora.
    gateway.pages[SAVED_ID] = _stored(saved, SAVED_ID)
    for recent_tx, recent_url in kwargs.get("recent", []):
        recent_id = recent_url.rsplit("-", 1)[-1]
        gateway.pages[recent_id] = _stored(recent_tx, recent_id)
    text = load_status_text(lambda: gateway, lambda: CFG, saved, url, today=today, **kwargs)
    return text, gateway


def test_payment_from_an_envelope_shows_the_balance_after_it() -> None:
    text, gateway = _status()

    # 90 a oggi meno il pagamento appena salvato (non ancora visibile nella query).
    assert text == "✉️ Bollo auto: saldo 40,00€ dopo questo pagamento"
    # Solo buste, una query dalla data saldo del ciclo della busta e la lettura per id della
    # pagina salvata che la query non restituisce: niente budget.
    assert gateway.calls == [
        ("envelopes", ENV_DB),
        ("query", dt.date(2026, 10, 31), dt.date(2026, 12, 3), False),
        ("page", SAVED_ID),
    ]


def test_payment_already_visible_in_notion_is_not_counted_twice() -> None:
    visible = tx("01234567-89ab-cdef-0123-456789abcdef", "50", TODAY, "bollo auto", ("Auto",))

    text, _ = _status(rows=[*ROWS, visible])

    assert text == "✉️ Bollo auto: saldo 40,00€ dopo questo pagamento"


def test_notion_version_of_the_payment_wins() -> None:
    edited = tx(SAVED_ID, "70", TODAY, "bollo auto", ("Auto",))

    text, _ = _status(rows=[*ROWS, edited])

    assert text == "✉️ Bollo auto: saldo 20,00€ dopo questo pagamento"


def test_payment_that_empties_the_envelope_warns_it_is_uncovered() -> None:
    saved = notion_tx("condominio gennaio", "50", outcome=["Casa"])

    text, _ = _status(saved)

    # 10 + 30 - 75 - 50
    assert text == (
        "✉️ condominio: saldo -85,00€ dopo questo pagamento\n"
        "❌ Busta scoperta: il saldo è sotto zero."
    )


def test_recent_payments_not_yet_in_notion_are_counted_once() -> None:
    recent_tx = notion_tx("bollo auto saldo", "15", dt.date(2026, 12, 1), outcome=["Auto"])
    recent = [(recent_tx, RECENT_URL), (recent_tx, RECENT_URL)]

    text, _ = _status(recent=recent)

    assert text == "✉️ Bollo auto: saldo 25,00€ dopo questo pagamento"


def test_recent_payment_already_in_notion_uses_the_notion_row() -> None:
    recent_tx = notion_tx("bollo auto saldo", "15", dt.date(2026, 12, 1), outcome=["Auto"])
    in_notion = tx(RECENT_ID, "5", dt.date(2026, 12, 1), "bollo auto saldo", ("Auto",))

    text, _ = _status(rows=[*ROWS, in_notion], recent=[(recent_tx, RECENT_URL)])

    assert text == "✉️ Bollo auto: saldo 35,00€ dopo questo pagamento"


def test_backdated_payment_gives_the_balance_as_of_today() -> None:
    saved = notion_tx("bollo auto", "50", dt.date(2026, 11, 20), outcome=["Auto"])

    text, _ = _status(saved)

    assert text == "✉️ Bollo auto: saldo 40,00€ dopo questo pagamento"


@pytest.mark.parametrize(
    "bad",
    [
        tx("p-x", "12", dt.date(2026, 11, 3), "pagamento", outcome=("Casa",), unresolved=True),
        tx("p-y", "12", dt.date(2026, 11, 3), "xor", outcome=("Casa",), income=("Rimborsi",)),
    ],
)
def test_incomplete_or_invalid_rows_in_the_window_give_no_status(bad: StoredTx) -> None:
    errors: list[Exception] = []

    text, _ = _status(rows=[*ROWS, bad], on_error=errors.append)

    assert text is None
    assert len(errors) == 1


def test_incomplete_rows_before_the_cycle_do_not_block_the_status() -> None:
    old = tx("p-x", "12", dt.date(2026, 10, 30), "vecchia", outcome=("Casa",), unresolved=True)

    text, _ = _status(rows=[*ROWS, old])

    assert text == "✉️ Bollo auto: saldo 40,00€ dopo questo pagamento"


def test_payment_moved_out_of_the_cycle_in_notion_gives_no_status() -> None:
    moved = tx(SAVED_ID, "50", dt.date(2026, 10, 31), "bollo auto", ("Auto",))

    text, _ = _status(rows=[*ROWS, moved])

    assert text is None


def test_payment_renamed_in_notion_gives_no_status() -> None:
    renamed = tx(SAVED_ID, "50", TODAY, "assicurazione", ("Auto",))

    text, _ = _status(rows=[*ROWS, renamed])

    assert text is None


def test_payment_of_a_closed_cycle_gives_no_status() -> None:
    saved = notion_tx("bollo auto", "50", dt.date(2026, 6, 20), outcome=["Auto"])

    text, gateway = _status(saved)

    assert text is None
    assert [call[0] for call in gateway.calls] == ["envelopes"]


def test_query_error_gives_no_status_and_reports_the_error() -> None:
    errors: list[Exception] = []

    text, _ = _status(fail_on="query", on_error=errors.append)

    assert text is None
    assert len(errors) == 1


def test_income_and_poker_rows_still_give_no_envelope_status() -> None:
    refund = notion_tx("rimborso bollo auto", "10", income=["Rimborsi"])
    poker = notion_tx("buy-in", "10", outcome=["Poker"])

    assert _status(refund)[0] is None
    assert _status(poker)[0] is None


def test_normal_expense_status_is_unchanged_by_envelopes() -> None:
    saved = notion_tx("spesa supermercato", "10", outcome=["Spesa"])

    text, gateway = _status(saved)

    # Nessuna regola nel TOML ne budget: nessuna riga di stato, come prima.
    assert text is None
    assert ("budgets",) in gateway.calls


def test_payment_payment_text_helper() -> None:
    matcher = sinking_matcher([BOLLO])
    ledger = build_ledger([], LEDGER, matcher)
    report = envelope_report(BOLLO, [BOLLO], ledger, start=dt.date(2026, 12, 1), end=TODAY)

    assert render_envelope_payment(report) == "✉️ Bollo auto: saldo 80,00€ dopo questo pagamento"


# --- correzioni dopo la review (riga di stato) ----------------------------------------------


@pytest.mark.parametrize(
    "changed",
    [
        tx(SAVED_ID, "50", TODAY, "bollo auto", outcome=("Poker",)),
        tx(SAVED_ID, "50", TODAY, "bollo auto", outcome=("Apparamento",)),
        tx(SAVED_ID, "50", TODAY, "bollo auto", income=("Rimborsi",)),
    ],
)
def test_payment_whose_notion_version_is_no_longer_a_payment_gives_no_status(
    changed: StoredTx,
) -> None:
    # La pagina modificata a mano in Notion non e piu un pagamento della busta (poker, rettifica,
    # entrata): niente riga "dopo questo pagamento".
    text, _ = _status(rows=[*ROWS, changed])

    assert text is None


def test_payment_of_a_cycle_closing_later_shows_the_balance() -> None:
    closing_later = dataclasses.replace(BOLLO, closed_on=dt.date(2026, 12, 20))
    envelopes = [closing_later if e is BOLLO else e for e in ENVELOPES]

    text, _ = _status(envelopes=envelopes)

    # Ciclo ancora in corso oggi (come in /accantonamenti): stesso saldo.
    assert text == "✉️ Bollo auto: saldo 40,00€ dopo questo pagamento"


def test_payment_of_a_cycle_closing_today_gives_no_status() -> None:
    closing_today = dataclasses.replace(BOLLO, closed_on=TODAY)
    envelopes = [closing_today if e is BOLLO else e for e in ENVELOPES]

    text, _ = _status(envelopes=envelopes)

    assert text is None


# --- blocco free-savings: risparmi liberi in /accantonamenti -----------------------------------

FREE_ACCOUNT = "Conto Prova"
CFG_FREE = dataclasses.replace(CFG, free_savings_account=FREE_ACCOUNT)
# Saldo a oggi: 1000 + 200 - 50 + 10 (senza data) = 1160; la riga di domani non conta.
ACCOUNT_DATA = AccountRows(
    Decimal("1000"),
    (
        tx("a1", "200", dt.date(2026, 11, 5), "stipendio", income=("Stipendio",)),
        tx("a2", "50", dt.date(2026, 12, 1), "spesa", outcome=("Spesa",)),
        tx("a3", "999", dt.date(2026, 12, 3), "futuro", income=("Stipendio",)),
        tx("a4", "10", None, "senza data", income=("Altro",)),
    ),
)


class AccountGateway(FakeGateway):
    def __init__(
        self,
        rows: list[StoredTx],
        envelopes: list[Envelope] | None = None,
        *,
        account: AccountRows = ACCOUNT_DATA,
        account_error: Exception | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(rows, envelopes, **kwargs)
        self.account = account
        self.account_error = account_error

    def read_account(self, name: str) -> AccountRows:
        self.calls.append(("account", name))
        if self.account_error is not None:
            raise self.account_error
        return self.account


def _free_overview(
    gateway: FakeGateway, cfg: FinanceRules = CFG_FREE, errors: list[Exception] | None = None
) -> EnvelopeOverview:
    on_error = None if errors is None else errors.append
    return load_envelope_overview(lambda: gateway, cfg, today=TODAY, on_error=on_error)


def _expected_reserves(overview: EnvelopeOverview) -> tuple[Decimal, Decimal]:
    envelopes = sum(
        (max(Decimal(0), i.report.balance) for i in overview.items if i.report.kind != "bankroll"),
        Decimal(0),
    )
    bankroll = sum(
        (max(Decimal(0), i.report.balance) for i in overview.items if i.report.kind == "bankroll"),
        Decimal(0),
    )
    return envelopes, bankroll


def test_free_savings_are_computed_from_the_account_and_the_current_cycles() -> None:
    gateway = AccountGateway(ROWS)

    overview = _free_overview(gateway)

    assert overview.problem is None
    assert overview.items
    assert overview.free is not None
    assert overview.free.account == FREE_ACCOUNT
    assert overview.free.problem is None
    savings = overview.free.savings
    assert savings is not None
    envelopes, bankroll = _expected_reserves(overview)
    assert bankroll > 0
    assert savings.account_balance == Decimal("1160")
    assert (savings.envelopes, savings.bankroll) == (envelopes, bankroll)
    assert savings.free == Decimal("1160") - envelopes - bankroll
    assert (savings.future_rows, savings.undated_rows) == (1, 1)
    assert ("account", FREE_ACCOUNT) in gateway.calls
    assert gateway.closed == 1


def test_free_savings_are_absent_without_the_config() -> None:
    gateway = AccountGateway(ROWS)

    overview = _free_overview(gateway, CFG)

    assert overview.free is None
    assert all(call[0] != "account" for call in gateway.calls)


def test_free_savings_need_the_envelopes_config() -> None:
    gateway = AccountGateway(ROWS)

    overview = load_envelope_overview(
        lambda: gateway,
        dataclasses.replace(CFG_NO_ENV, free_savings_account=FREE_ACCOUNT),
        today=TODAY,
    )

    assert overview.configured is False
    assert overview.free is None


def test_free_savings_without_cycles_are_the_account_balance() -> None:
    gateway = AccountGateway(ROWS, envelopes=[])

    overview = _free_overview(gateway)

    assert overview.items == ()
    assert overview.free is not None and overview.free.savings is not None
    assert overview.free.savings.free == Decimal("1160")
    assert gateway.closed == 1


def test_invalid_account_data_keeps_the_envelopes_visible() -> None:
    errors: list[Exception] = []
    gateway = AccountGateway(
        ROWS, account_error=InvalidDataError("il conto Conto Prova non esiste in Notion")
    )

    overview = _free_overview(gateway, errors=errors)

    assert overview.problem is None
    assert overview.items
    assert overview.free is not None
    assert overview.free.savings is None
    assert overview.free.problem == ReportProblem(
        kind="invalid_data", detail="il conto Conto Prova non esiste in Notion"
    )
    assert len(errors) == 1
    assert gateway.closed == 1


def test_unreachable_account_keeps_the_envelopes_visible_without_details() -> None:
    errors: list[Exception] = []
    gateway = AccountGateway(
        ROWS, account_error=ConnectionError("https://api.notion.com token=segreto-123")
    )

    overview = _free_overview(gateway, errors=errors)

    assert overview.items
    assert overview.free is not None
    assert overview.free.problem == ReportProblem(kind="unreachable")
    assert len(errors) == 1
    assert "segreto" not in render_envelope_overview(overview)


def test_invalid_account_rows_make_free_savings_unknown_with_the_rows() -> None:
    bad = dataclasses.replace(ACCOUNT_DATA.rows[0], page_id="a-xor", outcome_categories=("Spesa",))
    gateway = AccountGateway(ROWS, account=AccountRows(Decimal("1000"), (bad,)))

    overview = _free_overview(gateway)

    assert overview.items
    assert overview.free is not None and overview.free.problem is not None
    assert overview.free.problem.kind == "incomplete_data"
    assert [r.page_id for r in overview.free.problem.rows] == ["a-xor"]
    assert overview.free.problem.rows[0].codes == ("xor_violation",)


def test_envelope_problem_hides_free_savings() -> None:
    gateway = AccountGateway(ROWS, fail_on="query")

    overview = _free_overview(gateway)

    assert overview.problem is not None
    assert overview.free is None


def test_gateway_without_account_reader_is_an_engine_error_for_free_savings() -> None:
    gateway = FakeGateway(ROWS)

    overview = _free_overview(gateway)

    assert overview.items
    assert overview.free is not None
    assert overview.free.problem == ReportProblem(kind="engine_error")


# --- testo -------------------------------------------------------------------------------------


def test_render_shows_the_free_savings_block_after_the_envelopes() -> None:
    overview = _free_overview(AccountGateway(ROWS))
    assert overview.free is not None and overview.free.savings is not None
    savings = overview.free.savings

    text = render_envelope_overview(overview)
    lines = text.splitlines()

    header = lines.index(f"💶 Risparmi liberi su {FREE_ACCOUNT}")
    assert header > lines.index(next(line for line in lines if line.startswith("Saldi con la")))
    assert lines[header - 1] == ""
    assert lines[header + 1 : header + 5] == [
        f"Saldo del conto: {fmt_amount_eur(savings.account_balance)}",
        f"− Buste: {fmt_amount_eur(savings.envelopes)}",
        f"− Bankroll: {fmt_amount_eur(savings.bankroll)}",
        f"= Risparmi liberi: {fmt_amount_eur(savings.free)}",
    ]
    assert "ℹ️ 1 movimento con data futura non contato." in lines
    assert "ℹ️ 1 movimento senza data contato nel saldo, come in Notion." in lines
    assert lines[-1] == "ℹ️ Non contati i soldi sugli altri conti."


def _view(savings: FreeSavings | None = None, problem: ReportProblem | None = None) -> str:
    overview = EnvelopeOverview(
        TODAY,
        configured=True,
        items=(),
        free=FreeSavingsView(account=FREE_ACCOUNT, savings=savings, problem=problem),
    )
    return render_envelope_overview(overview)


def test_render_flags_uncovered_envelopes_negative_free_and_plurals() -> None:
    savings = FreeSavings(
        account=FREE_ACCOUNT,
        account_balance=Decimal("100"),
        envelopes=Decimal("80"),
        bankroll=Decimal("25"),
        free=Decimal("-5"),
        uncovered=("Bollo auto", "Bankroll prova"),
        future_rows=2,
        undated_rows=3,
    )

    lines = _view(savings).splitlines()

    assert "Nessuna busta in corso." in lines
    assert f"= Risparmi liberi: {fmt_amount_eur(Decimal('-5'))}" in lines
    assert "⚠️ Bollo auto è scoperta: contata 0." in lines
    assert "⚠️ Bankroll prova è scoperta: contata 0." in lines
    assert "❌ Buste e bankroll superano il saldo del conto." in lines
    assert "ℹ️ 2 movimenti con data futura non contati." in lines
    assert "ℹ️ 3 movimenti senza data contati nel saldo, come in Notion." in lines


def test_render_omits_zero_counters_and_warnings() -> None:
    savings = FreeSavings(
        account=FREE_ACCOUNT,
        account_balance=Decimal("100"),
        envelopes=Decimal("0"),
        bankroll=Decimal("0"),
        free=Decimal("100"),
        uncovered=(),
        future_rows=0,
        undated_rows=0,
    )

    text = _view(savings)

    assert "data futura" not in text
    assert "senza data" not in text
    assert "scoperta" not in text
    assert "superano" not in text
    assert text.splitlines()[-1] == "ℹ️ Non contati i soldi sugli altri conti."


@pytest.mark.parametrize(
    ("problem", "line"),
    [
        (
            ReportProblem(kind="invalid_data", detail="il conto Conto Prova non esiste in Notion"),
            "❔ Risparmi liberi sconosciuti: il conto Conto Prova non esiste in Notion.",
        ),
        (
            ReportProblem(kind="unreachable"),
            "❔ Risparmi liberi sconosciuti: Notion non è raggiungibile.",
        ),
        (
            ReportProblem(kind="engine_error"),
            "❔ Risparmi liberi sconosciuti: errore nel calcolo.",
        ),
    ],
)
def test_render_free_savings_problems(problem: ReportProblem, line: str) -> None:
    lines = _view(problem=problem).splitlines()

    assert f"💶 Risparmi liberi su {FREE_ACCOUNT}" in lines
    assert lines[-1] == line
    assert not any(item.startswith("= Risparmi liberi") for item in lines)


def test_render_incomplete_account_rows() -> None:
    problem = ReportProblem(
        kind="incomplete_data",
        rows=(
            AnomalyRow(page_id="p1", date=None, name="senza data", codes=("missing_amount",)),
            AnomalyRow(
                page_id="p2",
                date=dt.date(2026, 11, 4),
                name="doppio conto",
                codes=("multiple_accounts",),
            ),
        ),
    )

    lines = _view(problem=problem).splitlines()

    assert "❔ Risparmi liberi sconosciuti: 2 movimenti del conto da correggere in Notion:" in lines
    assert "senza data — senza data — importo mancante" in lines
    assert f"{fmt_date(dt.date(2026, 11, 4))} — doppio conto — collegata a più conti" in lines


def test_render_incomplete_single_row_is_singular() -> None:
    problem = ReportProblem(
        kind="incomplete_data",
        rows=(
            AnomalyRow(page_id="p1", date=dt.date(2026, 11, 1), name="x", codes=("xor_violation",)),
        ),
    )

    text = _view(problem=problem)

    assert "❔ Risparmi liberi sconosciuti: 1 movimento del conto da correggere in Notion:" in text


def test_render_without_free_savings_has_no_block() -> None:
    overview = _free_overview(AccountGateway(ROWS), CFG)

    assert "Risparmi liberi" not in render_envelope_overview(overview)
