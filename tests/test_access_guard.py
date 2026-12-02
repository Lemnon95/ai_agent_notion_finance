"""Allowlist su tutti gli handler: update Telegram veri (de_json) passati all'Application reale.

Nessuna chiamata di rete: il bot e un finto che registra gli invii; servizio e gateway sono spie
che registrano ogni chiamata (un utente non ammesso non deve mai raggiungerli).
"""

import asyncio
import datetime as dt
import logging
from decimal import Decimal
from typing import Any

import pytest
from telegram import Update, User
from telegram.ext import TypeHandler

import app.telegram_bot as bot
from app.analysis.ledger import LedgerConfig
from app.finance_rules import FinanceRules
from app.models import NotionTx
from app.settings import settings

# Gli handler con block=False creano task fuori da un'Application avviata: li aspetta il test.
pytestmark = pytest.mark.filterwarnings("ignore:Tasks created via:UserWarning")

OWNER_ID = 4242
STRANGER_ID = 999
PRIVATE_CHAT_ID = 7
GROUP_CHAT_ID = -55
RULES = FinanceRules(
    ledger=LedgerConfig(
        transfer_categories=frozenset(),
        legacy_categories=frozenset(),
        legacy_accounts=frozenset(),
    ),
    ignore_budget_categories=frozenset(),
    tags={},
    poker_hints=(),
    review_exclude=(),
    rules=(),
    budget_exclusions=(),
)


class FakeBot:
    """Al posto del Bot di Telegram: registra invii e risposte alle callback."""

    username = "prova_bot"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, Any]] = []
        self.answers: list[dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> None:
        if self.fail:
            raise ConnectionError("https://api.telegram.org/botSEGRETO/sendMessage")
        self.sent.append(kwargs)

    async def answer_callback_query(self, **kwargs: Any) -> None:
        if self.fail:
            raise ConnectionError("https://api.telegram.org/botSEGRETO/answerCallbackQuery")
        self.answers.append(kwargs)


class SpyService:
    """Servizio finto: ogni uso viene registrato; ``process_text`` fallisce sempre."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def bootstrap(self) -> None:
        pass

    def check_model_shutdown(self) -> None:
        pass

    @property
    def model_warning(self) -> str | None:
        self.calls.append(("model_warning",))
        return None

    async def process_text(self, text: str, chat_id: int | None = None) -> Any:
        self.calls.append(("process_text", text, chat_id))
        raise ValueError("boom")

    async def undo_last(self, chat_id: int | None) -> list[Any]:
        self.calls.append(("undo_last", chat_id))
        return []


class Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, allowed: frozenset[int]) -> None:
        monkeypatch.setattr(settings, "telegram_allowed_user_ids", allowed)
        self.service = SpyService()
        self.gateways_opened = 0
        self.app = bot.build_application(service=self.service)  # type: ignore[arg-type]
        self.app.bot_data["report_gateway_factory"] = self._open_gateway
        # Niente initialize(): chiamerebbe Telegram. process_update vuole solo il flag e l'utente
        # del bot (per i nomi dei task degli handler con block=False).
        self.app._initialized = True
        self.app.bot._bot_user = User(id=1, first_name="Bot", is_bot=True, username="prova_bot")
        # Spia dopo tutti gli handler: registra ogni update che il controllo ha lasciato passare.
        self.passed: list[Update] = []
        self.app.add_handler(TypeHandler(Update, self._record_passed), group=1)

    async def _record_passed(self, update: Update, context: Any) -> None:
        self.passed.append(update)

    def _open_gateway(self) -> Any:
        self.gateways_opened += 1
        raise AssertionError("Notion non va aperto")

    def process(self, data: dict[str, Any], fake_bot: FakeBot | None = None) -> FakeBot:
        fake_bot = FakeBot() if fake_bot is None else fake_bot
        update = Update.de_json({"update_id": 1, **data}, fake_bot)  # type: ignore[arg-type]

        async def run() -> None:
            await self.app.process_update(update)
            # Gli handler con block=False girano in task separati: aspettali.
            current = asyncio.current_task()
            pending = [t for t in asyncio.all_tasks() if t is not current]
            await asyncio.gather(*pending, return_exceptions=True)

        asyncio.run(run())
        return fake_bot

    def untouched(self) -> bool:
        return self.service.calls == [] and self.gateways_opened == 0 and self.passed == []


def _user(user_id: int) -> dict[str, Any]:
    return {"id": user_id, "is_bot": False, "first_name": "Prova"}


def _chat(chat_type: str) -> dict[str, Any]:
    if chat_type == "private":
        return {"id": PRIVATE_CHAT_ID, "type": "private"}
    return {"id": GROUP_CHAT_ID, "type": chat_type, "title": "Gruppo di prova"}


def _message(text: str, user_id: int = STRANGER_ID, chat_type: str = "private") -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": 5,
        "date": 0,
        "chat": _chat(chat_type),
        "from": _user(user_id),
        "text": text,
    }
    if text.startswith("/"):
        length = len(text.split()[0])
        msg["entities"] = [{"type": "bot_command", "offset": 0, "length": length}]
    return msg


def _callback(user_id: int = STRANGER_ID, chat_type: str = "private") -> dict[str, Any]:
    return {
        "callback_query": {
            "id": "q1",
            "chat_instance": "ci",
            "from": _user(user_id),
            "data": "azione",
            "message": {"message_id": 5, "date": 0, "chat": _chat(chat_type)},
        }
    }


MESSAGE_TEXTS = [
    "caffe 2 euro con Conto Prova",
    "/start",
    "/annulla",
    "/budget",
    "/report 2026-02",
    "/report boh",
    "/comandoinesistente",
]


@pytest.fixture
def closed_to_strangers(monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(monkeypatch, frozenset({OWNER_ID}))


@pytest.fixture
def closed_to_everyone(monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(monkeypatch, frozenset())


# --- utente non ammesso in chat privata ---------------------------------------------------


@pytest.mark.parametrize("text", MESSAGE_TEXTS)
def test_stranger_in_private_chat_gets_only_a_short_refusal(
    closed_to_strangers: Harness, text: str
) -> None:
    fake_bot = closed_to_strangers.process({"message": _message(text)})

    assert closed_to_strangers.untouched()
    assert [sent["text"] for sent in fake_bot.sent] == [bot.UNAUTHORIZED_TEXT]
    assert fake_bot.sent[0]["chat_id"] == PRIVATE_CHAT_ID


@pytest.mark.parametrize("text", MESSAGE_TEXTS)
def test_stranger_edited_message_is_refused_too(closed_to_strangers: Harness, text: str) -> None:
    edited = {**_message(text), "edit_date": 1}

    fake_bot = closed_to_strangers.process({"edited_message": edited})

    assert closed_to_strangers.untouched()
    assert [sent["text"] for sent in fake_bot.sent] == [bot.UNAUTHORIZED_TEXT]


def test_refusal_text_is_generic_and_reveals_nothing() -> None:
    text = bot.UNAUTHORIZED_TEXT
    assert text.startswith("🔒")
    assert len(text) <= 200
    # Vale per ogni messaggio, non solo per i comandi di budget.
    assert "comando" not in text.lower()
    for private in ("€", "/budget", "/report", "Notion", "TELEGRAM_ALLOWED_USER_IDS"):
        assert private not in text


def test_stranger_callback_query_is_answered_without_running_anything(
    closed_to_strangers: Harness,
) -> None:
    fake_bot = closed_to_strangers.process(_callback())

    assert closed_to_strangers.untouched()
    assert len(fake_bot.answers) == 1
    assert fake_bot.answers[0]["callback_query_id"] == "q1"
    assert fake_bot.answers[0].get("text") in (None, bot.UNAUTHORIZED_TEXT)
    assert fake_bot.sent == []


def test_failed_refusal_still_blocks_everything(
    closed_to_strangers: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    closed_to_strangers.process({"message": _message("caffe 2 euro")}, FakeBot(fail=True))
    closed_to_strangers.process(_callback(), FakeBot(fail=True))

    assert closed_to_strangers.untouched()
    assert "SEGRETO" not in caplog.text


# --- gruppi, canali, chat Business: silenzio ----------------------------------------------


@pytest.mark.parametrize("user_id", [OWNER_ID, STRANGER_ID])
@pytest.mark.parametrize("chat_type", ["group", "supergroup"])
@pytest.mark.parametrize("text", ["caffe 2 euro", "/start", "/annulla", "/budget"])
def test_groups_are_ignored_silently_even_for_the_owner(
    closed_to_strangers: Harness, user_id: int, chat_type: str, text: str
) -> None:
    fake_bot = closed_to_strangers.process({"message": _message(text, user_id, chat_type)})

    assert closed_to_strangers.untouched()
    assert fake_bot.sent == []


def test_channel_posts_are_ignored_silently(closed_to_strangers: Harness) -> None:
    post = {
        "message_id": 1,
        "date": 0,
        "chat": {"id": -100, "type": "channel", "title": "Canale di prova"},
        "text": "caffe 2 euro",
    }

    fake_bot = closed_to_strangers.process({"channel_post": post})

    assert closed_to_strangers.untouched()
    assert fake_bot.sent == []


@pytest.mark.parametrize("update_key", ["business_message", "message"])
@pytest.mark.parametrize("text", ["caffe 2 euro", "/start", "/annulla", "/budget"])
def test_business_chats_are_ignored_silently_even_for_the_owner(
    closed_to_strangers: Harness, update_key: str, text: str
) -> None:
    msg = {**_message(text, OWNER_ID), "business_connection_id": "bc-1"}

    fake_bot = closed_to_strangers.process({update_key: msg})

    assert closed_to_strangers.untouched()
    # Una risposta in chat Business partirebbe a nome dell'utente verso l'altra persona.
    assert fake_bot.sent == []


def test_owner_callback_query_in_a_group_is_answered_but_not_run(
    closed_to_strangers: Harness,
) -> None:
    fake_bot = closed_to_strangers.process(_callback(OWNER_ID, "group"))

    assert closed_to_strangers.untouched()
    assert len(fake_bot.answers) == 1
    assert fake_bot.sent == []


def test_updates_without_chat_or_message_are_ignored(closed_to_strangers: Harness) -> None:
    answer = {"poll_id": "p1", "user": _user(STRANGER_ID), "option_ids": [0]}
    poll_answer = {"poll_answer": {**answer, "option_persistent_ids": ["o1"]}}

    fake_bot = closed_to_strangers.process(poll_answer)

    assert closed_to_strangers.untouched()
    assert fake_bot.sent == []
    assert fake_bot.answers == []


# --- lista vuota: bot chiuso per tutti ----------------------------------------------------


@pytest.mark.parametrize("text", MESSAGE_TEXTS)
def test_empty_allowlist_closes_the_bot_and_shows_the_user_id(
    closed_to_everyone: Harness, text: str
) -> None:
    fake_bot = closed_to_everyone.process({"message": _message(text, OWNER_ID)})

    assert closed_to_everyone.untouched()
    texts = [sent["text"] for sent in fake_bot.sent]
    assert len(texts) == 1
    assert "TELEGRAM_ALLOWED_USER_IDS" in texts[0]
    assert str(OWNER_ID) in texts[0]
    # Il bot e chiuso del tutto, non solo /budget e /report.
    assert "/budget" not in texts[0]


def test_empty_allowlist_stays_silent_in_groups(closed_to_everyone: Harness) -> None:
    fake_bot = closed_to_everyone.process({"message": _message("caffe 2", OWNER_ID, "group")})

    assert closed_to_everyone.untouched()
    assert fake_bot.sent == []


def test_empty_allowlist_logs_a_warning_at_startup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="app.telegram_bot")

    Harness(monkeypatch, frozenset())

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "TELEGRAM_ALLOWED_USER_IDS" in warnings[0].getMessage()


def test_configured_allowlist_logs_no_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="app.telegram_bot")

    Harness(monkeypatch, frozenset({OWNER_ID}))

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- proprietario in chat privata: tutto come prima ---------------------------------------


def test_owner_text_reaches_the_service(closed_to_strangers: Harness) -> None:
    fake_bot = closed_to_strangers.process({"message": _message("caffe 2 euro", OWNER_ID)})

    assert closed_to_strangers.service.calls == [("process_text", "caffe 2 euro", PRIVATE_CHAT_ID)]
    assert [sent["text"] for sent in fake_bot.sent] == [
        "❌ Non sono riuscito a registrare. Riprova riformulando."
    ]


def test_owner_start_and_undo_work(closed_to_strangers: Harness) -> None:
    start = closed_to_strangers.process({"message": _message("/start", OWNER_ID)})
    undo = closed_to_strangers.process({"message": _message("/annulla", OWNER_ID)})

    assert start.sent[0]["text"].startswith("👋 Ciao!")
    assert ("undo_last", PRIVATE_CHAT_ID) in closed_to_strangers.service.calls
    assert undo.sent[0]["text"].startswith("ℹ️")


def test_owner_budget_still_reaches_the_report_gateway(
    closed_to_strangers: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot, "load_finance_rules", lambda *a, **k: RULES)

    fake_bot = closed_to_strangers.process({"message": _message("/budget", OWNER_ID)})

    assert closed_to_strangers.gateways_opened == 1
    assert len(fake_bot.sent) == 1
    assert "sconosciuto" in fake_bot.sent[0]["text"]


def test_guard_runs_before_every_handler_and_blocks(closed_to_strangers: Harness) -> None:
    groups = sorted(closed_to_strangers.app.handlers)

    assert groups[0] < 0
    assert closed_to_strangers.app.handlers[groups[0]][0].callback is bot.access_guard
    # Un controllo con block=False non fermerebbe gli handler dei gruppi successivi.
    assert all(handler.block is True for handler in closed_to_strangers.app.handlers[groups[0]])


# --- correzioni dopo la review Codex ------------------------------------------------------


def test_guest_messages_are_ignored_silently_even_for_the_owner(
    closed_to_strangers: Harness,
) -> None:
    # Modalita guest: il bot citato in una chat privata fra due persone.
    msg = {**_message("caffe 2 euro", OWNER_ID), "guest_query_id": "gq-1"}

    fake_bot = closed_to_strangers.process({"guest_message": msg})

    assert closed_to_strangers.untouched()
    assert fake_bot.sent == []
    assert fake_bot.answers == []


def test_owner_updates_of_kinds_the_bot_does_not_handle_are_stopped(
    closed_to_strangers: Harness,
) -> None:
    reaction = {
        "chat": _chat("private"),
        "message_id": 5,
        "user": _user(OWNER_ID),
        "date": 0,
        "old_reaction": [],
        "new_reaction": [{"type": "emoji", "emoji": "👍"}],
    }

    fake_bot = closed_to_strangers.process({"message_reaction": reaction})

    assert closed_to_strangers.untouched()
    assert fake_bot.sent == []


def test_owner_private_message_and_callback_pass_the_guard(closed_to_strangers: Harness) -> None:
    closed_to_strangers.process({"message": _message("/start", OWNER_ID)})
    fake_bot = closed_to_strangers.process(_callback(OWNER_ID))

    assert len(closed_to_strangers.passed) == 2
    # Il controllo non risponde alle callback ammesse: tocca all'handler che le gestisce.
    assert fake_bot.answers == []


def _inline_callback() -> dict[str, Any]:
    return {
        "callback_query": {
            "id": "q2",
            "chat_instance": "ci",
            "from": _user(OWNER_ID),
            "data": "azione",
            "inline_message_id": "im-1",
        }
    }


def _business_callback() -> dict[str, Any]:
    data = _callback(OWNER_ID)
    data["callback_query"]["message"]["business_connection_id"] = "bc-1"
    return data


@pytest.mark.parametrize(
    "data",
    [_callback(), _inline_callback(), _business_callback(), _callback(OWNER_ID, "group")],
    ids=["stranger", "inline", "business", "group"],
)
def test_refused_callbacks_are_answered_without_text_and_stopped(
    closed_to_strangers: Harness, data: dict[str, Any]
) -> None:
    fake_bot = closed_to_strangers.process(data)

    assert closed_to_strangers.untouched()
    assert len(fake_bot.answers) == 1
    assert fake_bot.answers[0].get("text") is None
    assert fake_bot.sent == []


def test_missing_allowlist_key_closes_the_bot(closed_to_strangers: Harness) -> None:
    del closed_to_strangers.app.bot_data["allowed_user_ids"]

    fake_bot = closed_to_strangers.process({"message": _message("caffe 2 euro", OWNER_ID)})

    assert closed_to_strangers.untouched()
    assert len(fake_bot.sent) == 1
    assert "TELEGRAM_ALLOWED_USER_IDS" in fake_bot.sent[0]["text"]


def test_error_in_the_access_check_closes_the_bot(
    closed_to_strangers: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: Any, **kwargs: Any) -> str | None:
        raise RuntimeError("dettaglio-privato")

    monkeypatch.setattr(bot, "_refusal", broken)
    caplog.set_level(logging.DEBUG)

    closed_to_strangers.process({"message": _message("caffe 2 euro", OWNER_ID)})
    closed_to_strangers.process(_callback(OWNER_ID))

    assert closed_to_strangers.untouched()
    assert "dettaglio-privato" not in caplog.text


class SlowBot(FakeBot):
    """Bot i cui invii restano in attesa finche il test non li sblocca."""

    def __init__(self) -> None:
        super().__init__()
        self.started = 0
        self.release = asyncio.Event()

    async def send_message(self, **kwargs: Any) -> None:
        self.started += 1
        await self.release.wait()
        self.sent.append(kwargs)


def test_slow_refusals_do_not_hold_the_owner_updates(closed_to_strangers: Harness) -> None:
    app = closed_to_strangers.app
    slow = SlowBot()
    limit = bot.MAX_PENDING_REFUSALS
    assert 1 <= limit <= 100

    async def run() -> None:
        for i in range(limit + 10):
            spam = Update.de_json({"update_id": i, "message": _message("spam")}, slow)  # type: ignore[arg-type]
            await asyncio.wait_for(app.process_update(spam), 1)
        owner_data = {"update_id": 900, "message": _message("caffe 2 euro", OWNER_ID)}
        owner = Update.de_json(owner_data, FakeBot())  # type: ignore[arg-type]
        await asyncio.wait_for(app.process_update(owner), 1)
        for _ in range(5):
            await asyncio.sleep(0)

        assert closed_to_strangers.service.calls == [
            ("process_text", "caffe 2 euro", PRIVATE_CHAT_ID)
        ]
        # Oltre il limite i rifiuti si scartano: niente coda infinita di invii.
        assert slow.started == limit

        slow.release.set()
        current = asyncio.current_task()
        await asyncio.gather(*[t for t in asyncio.all_tasks() if t is not current])
        assert len(slow.sent) == limit

        # Finiti gli invii, i rifiuti ripartono.
        again = Update.de_json({"update_id": 901, "message": _message("spam")}, slow)  # type: ignore[arg-type]
        await app.process_update(again)
        await asyncio.gather(*[t for t in asyncio.all_tasks() if t is not current])
        assert len(slow.sent) == limit + 1

    asyncio.run(run())


# --- messaggi modificati (blocco transfer-atomic) ------------------------------------------


def _edited(text: str, user_id: int = OWNER_ID, chat_type: str = "private") -> dict[str, Any]:
    return {"edited_message": {**_message(text, user_id, chat_type), "edit_date": 10}}


class SavingService(SpyService):
    """Servizio finto che registra ogni messaggio come un trasferimento (niente riga di stato)."""

    def __init__(self) -> None:
        super().__init__()
        self.duplicate_next = False
        self.undo_result: list[Any] = []

    async def process_text(self, text: str, chat_id: int | None = None) -> Any:
        from app.finance_service import ProcessResult, SavedTransaction

        self.calls.append(("process_text", text, chat_id))
        tx = NotionTx(
            description=text,
            amount=Decimal("40"),
            date=dt.date(2026, 11, 10),
            account="Conto Prova",
            outcome_categories=["Prelievo"],
        )
        saved = [SavedTransaction(tx=tx, url="https://notion.test/p1", kind="outcome")]
        duplicate, self.duplicate_next = self.duplicate_next, False
        self.undo_result = saved
        return ProcessResult(saved=saved, parser="rules", duplicate=duplicate, plan_kind="transfer")

    async def undo_last(self, chat_id: int | None) -> list[Any]:
        self.calls.append(("undo_last", chat_id))
        return self.undo_result


def _send_new(harness: Harness, text: str, message_id: int) -> FakeBot:
    return harness.process({"message": {**_message(text, OWNER_ID), "message_id": message_id}})


def _edit(harness: Harness, text: str, message_id: int) -> FakeBot:
    data = _edited(text)
    data["edited_message"]["message_id"] = message_id
    return harness.process(data)


@pytest.fixture
def saving(closed_to_strangers: Harness) -> Harness:
    closed_to_strangers.service = SavingService()
    closed_to_strangers.app.bot_data["finance_service"] = closed_to_strangers.service
    return closed_to_strangers


def test_owner_edited_message_saves_nothing_and_explains(saving: Harness) -> None:
    _send_new(saving, "prelievo 40", 5)
    calls_before = list(saving.service.calls)

    fake_bot = _edit(saving, "prelievo 50", 5)

    assert saving.service.calls == calls_before
    assert saving.gateways_opened == 0
    assert [sent["text"] for sent in fake_bot.sent] == [bot.EDITED_MESSAGE_TEXT]
    assert fake_bot.sent[0]["chat_id"] == PRIVATE_CHAT_ID
    # La risposta cita il messaggio modificato.
    assert fake_bot.sent[0]["reply_parameters"].message_id == 5
    assert (
        "Ho visto la modifica, ma non cambio le spese già salvate. Per correggere usa /annulla e "
        "riscrivi la spesa." in bot.EDITED_MESSAGE_TEXT
    )


def test_edit_of_a_message_that_is_not_the_last_saved_does_not_suggest_undo(
    saving: Harness,
) -> None:
    _send_new(saving, "prelievo 40", 5)
    _send_new(saving, "prelievo 60", 6)

    older = _edit(saving, "prelievo 45", 5)
    latest = _edit(saving, "prelievo 65", 6)

    assert [sent["text"] for sent in older.sent] == [bot.EDITED_NOT_LAST_TEXT]
    assert older.sent[0]["reply_parameters"].message_id == 5
    assert "a mano" in bot.EDITED_NOT_LAST_TEXT
    assert bot.EDITED_NOT_LAST_TEXT != bot.EDITED_MESSAGE_TEXT
    assert [sent["text"] for sent in latest.sent] == [bot.EDITED_MESSAGE_TEXT]


def test_edit_of_a_never_saved_message_does_not_suggest_undo(closed_to_strangers: Harness) -> None:
    fake_bot = _edit(closed_to_strangers, "caffe 3 euro con Conto Prova", 5)

    assert closed_to_strangers.service.calls == []
    assert [sent["text"] for sent in fake_bot.sent] == [bot.EDITED_NOT_LAST_TEXT]


def test_duplicate_does_not_change_the_last_saved_message(saving: Harness) -> None:
    _send_new(saving, "prelievo 40", 5)
    saving.service.duplicate_next = True  # type: ignore[attr-defined]
    _send_new(saving, "prelievo 40", 6)

    assert [s["text"] for s in _edit(saving, "x", 5).sent] == [bot.EDITED_MESSAGE_TEXT]
    assert [s["text"] for s in _edit(saving, "x", 6).sent] == [bot.EDITED_NOT_LAST_TEXT]


def test_after_undo_the_edit_no_longer_suggests_undo(saving: Harness) -> None:
    _send_new(saving, "prelievo 40", 5)
    _send_new(saving, "/annulla", 6)

    assert [s["text"] for s in _edit(saving, "x", 5).sent] == [bot.EDITED_NOT_LAST_TEXT]


def test_fresh_incomplete_transfer_is_the_undo_target(closed_to_strangers: Harness) -> None:
    closed_to_strangers.app.bot_data["finance_service"] = IncompleteTransferService()
    _send_new(closed_to_strangers, "prelievo 40", 5)

    fake_bot = _edit(closed_to_strangers, "prelievo 45", 5)

    assert [sent["text"] for sent in fake_bot.sent] == [bot.EDITED_MESSAGE_TEXT]


def test_repeated_incomplete_transfer_is_not_the_undo_target(closed_to_strangers: Harness) -> None:
    closed_to_strangers.app.bot_data["finance_service"] = IncompleteTransferService(repeated=True)
    _send_new(closed_to_strangers, "prelievo 40", 5)

    fake_bot = _edit(closed_to_strangers, "prelievo 45", 5)

    assert [sent["text"] for sent in fake_bot.sent] == [bot.EDITED_NOT_LAST_TEXT]


@pytest.mark.parametrize(
    "text", ["/start", "/annulla", "/budget", "/report 2026-02", "/report boh", "/sconosciuto"]
)
def test_owner_edited_command_is_ignored_silently(closed_to_strangers: Harness, text: str) -> None:
    fake_bot = closed_to_strangers.process(_edited(text))

    assert closed_to_strangers.service.calls == []
    assert closed_to_strangers.gateways_opened == 0
    assert fake_bot.sent == []


def test_owner_edited_message_in_a_group_stays_silent(closed_to_strangers: Harness) -> None:
    fake_bot = closed_to_strangers.process(_edited("caffe 3 euro", chat_type="group"))

    assert closed_to_strangers.untouched()
    assert fake_bot.sent == []


def test_owner_new_message_still_reaches_the_service(closed_to_strangers: Harness) -> None:
    closed_to_strangers.process({"message": _message("caffe 2 euro", OWNER_ID)})

    assert closed_to_strangers.service.calls == [("process_text", "caffe 2 euro", PRIVATE_CHAT_ID)]


# --- trasferimento incompleto: messaggio all'utente ----------------------------------------


class IncompleteTransferService(SpyService):
    def __init__(self, repeated: bool = False) -> None:
        super().__init__()
        self.repeated = repeated

    async def process_text(self, text: str, chat_id: int | None = None) -> Any:
        from app.finance_service import SavedTransaction, TransferIncompleteError

        self.calls.append(("process_text", text, chat_id))
        tx = NotionTx(
            description="prelievo di prova",
            amount=Decimal("40"),
            date=dt.date(2026, 11, 10),
            account="Conto Prova",
            outcome_categories=["Prelievo"],
        )
        url = "https://www.notion.so/Prelievo_di_prova-0123456789abcdef0123456789abcdef"
        leftover = [SavedTransaction(tx=tx, url=url, kind="outcome")]
        raise TransferIncompleteError(leftover, repeated=self.repeated)


def test_incomplete_transfer_reply_is_plain_text_with_the_link(
    closed_to_strangers: Harness,
) -> None:
    closed_to_strangers.app.bot_data["finance_service"] = IncompleteTransferService()

    fake_bot = closed_to_strangers.process({"message": _message("prelievo 40", OWNER_ID)})

    assert len(fake_bot.sent) == 1
    text = fake_bot.sent[0]["text"]
    assert "https://www.notion.so/Prelievo_di_prova-0123456789abcdef0123456789abcdef" in text
    assert "a mano" in text
    # Testo semplice: un link con "_" non deve rompere il Markdown.
    assert fake_bot.sent[0].get("parse_mode") is None
