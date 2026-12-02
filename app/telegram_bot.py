# app/telegram_bot.py
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, cast
from zoneinfo import ZoneInfo

from telegram import BotCommand, Message, MessageEntity, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from .analysis.report import MonthReport
from .budget_text import (
    REPORT_USAGE_TEXT,
    parse_report_month,
    render_budget_status,
    split_message,
)
from .envelope_service import load_envelope_overview
from .envelope_text import render_envelope_overview
from .finance_rules import load_finance_rules
from .finance_service import (
    FinanceService,
    ProcessResult,
    SavedTransaction,
    TransferIncompleteError,
    TransferRolledBackError,
)
from .models import NotionTx
from .month_report_service import ReportGateway, load_month_report
from .notion_gateway import NotionGateway, UncertainWriteError
from .recent_saves import RecentSaves
from .report_cache import CachedReportGateway
from .report_text import render_month_report
from .settings import settings
from .status_line_service import load_status_text
from .taxonomy import taxonomy
from .ux import TxnView, emoji_for_account, emoji_for_category, escape_md, fmt_amount_eur, fmt_date

log = logging.getLogger(__name__)

HELP_TEXT = (
    "Scrivimi frasi come:\n"
    "• 'ho comprato un caffè 1,20€ con Hype ieri'\n"
    "• 'abbonamento metro 42€ con Revolut oggi'\n"
    "Io estraggo importo, data, account e salvo su Notion.\n"
    "Se ho registrato male, /annulla sposta l'ultima registrazione nel cestino di Notion.\n"
    "Con /budget vedi lo stato del mese; con /report (es. /report 2026-11) il report completo.\n"
    "Con /accantonamenti vedi quanto c'è in ogni busta."
)

BOT_COMMANDS = [
    BotCommand("start", "Come usare il bot"),
    BotCommand("annulla", "Annulla l'ultima registrazione"),
    BotCommand("budget", "Stato del budget del mese"),
    BotCommand("report", "Report del mese (es. /report 2026-11)"),
    BotCommand("accantonamenti", "Saldo delle buste ad oggi"),
]

RULES_MISSING_TEXT = (
    "ℹ️ Configurazione delle regole mancante: copia config/finance_rules.example.toml in "
    "config/finance_rules.toml e adattalo. La registrazione delle spese funziona comunque."
)

RULES_INVALID_TEXT = (
    "⚠️ La configurazione delle regole (config/finance_rules.toml) non è valida: controlla il "
    "file. La registrazione delle spese funziona comunque."
)

REPORT_ERROR_TEXT = "❔ Non sono riuscito a calcolare lo stato del mese: riprova più tardi."

ENVELOPES_ERROR_TEXT = "❔ Non sono riuscito a calcolare i saldi delle buste: riprova più tardi."

TRANSFER_ROLLED_BACK_TEXT = (
    "❌ Non sono riuscito a salvare il trasferimento: non ho salvato niente, riprova."
)

EDITED_MESSAGE_TEXT = (
    "ℹ️ Ho visto la modifica, ma non cambio le spese già salvate. Per correggere usa /annulla e "
    "riscrivi la spesa."
)

UNCERTAIN_SAVE_TEXT = (
    "⚠️ Notion non ha confermato il salvataggio: potrebbe averlo fatto lo stesso. Controlla in "
    "Notion prima di riscrivere il messaggio, così non crei un doppione."
)

EDITED_NOT_LAST_TEXT = (
    "ℹ️ Ho visto la modifica, ma non cambio le spese già salvate. Non è l'ultima registrazione, "
    "quindi /annulla non la toccherebbe: se era stata salvata, cancellala a mano in Notion e "
    "riscrivi la spesa."
)

UNAUTHORIZED_TEXT = "🔒 Questo bot è privato: risponde solo al suo proprietario, in chat privata."

BOT_CLOSED_TEXT = (
    "🔒 Il bot è chiuso: aggiungi il tuo id Telegram ({user_id}) a "
    "TELEGRAM_ALLOWED_USER_IDS nel file .env e riavvia il bot."
)


# --- HANDLERS ---
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not msg:
        return
    await msg.reply_text("👋 Ciao! Sono il tuo bot spese su Notion.\n\n" + HELP_TEXT)
    service = cast(FinanceService, context.application.bot_data["finance_service"])
    if service.model_warning:
        await msg.reply_text(service.model_warning)


async def cmd_annulla(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not msg:
        return
    service = cast(FinanceService, context.application.bot_data["finance_service"])
    chat_id = update.effective_chat.id if update.effective_chat else None
    # Finche l'annullamento aspetta Notion, e dopo per le pagine annullate, nessuna riga di stato
    # ancora in calcolo per questa chat va inviata: potrebbe contare la spesa annullata.
    bot_data = context.application.bot_data
    undoing = cast(set[int | None], bot_data.setdefault("undo_pending_chats", set()))
    undoing.add(chat_id)
    try:
        undone = await service.undo_last(chat_id)
        undone_urls = [saved.url for saved in undone]
        _mark_undone(bot_data, undone_urls)
        if undone:
            _recent_saves(bot_data).remove_urls(undone_urls)
            _last_saved_messages(bot_data).pop(chat_id, None)
    except Exception as e:
        # Esito incerto: Notion potrebbe aver cestinato lo stesso. Le spese recenti della chat
        # non entrano piu nei calcoli (forse annullate) e nessuno stato in attesa parte.
        memory = _recent_saves(bot_data)
        memory.remove_urls([url for _, url in memory.others(chat_id, exclude_url="")])
        log.exception("Errore durante /annulla: %s", e)
        await msg.reply_text("❌ Non sono riuscito ad annullare. Riprova o controlla su Notion.")
        return
    finally:
        undoing.discard(chat_id)
        # Ogni tentativo di /annulla, riuscito o no, ferma gli stati programmati prima.
        bot_data["last_undo_at"] = _clock()
    if not undone:
        await msg.reply_text("ℹ️ Non c'è nessuna registrazione recente da annullare.")
        return
    await msg.reply_text(_format_undo_message(undone), parse_mode=ParseMode.MARKDOWN)


def _today_rome() -> dt.date:
    """Data di oggi nel fuso ``Europe/Rome``."""
    return dt.datetime.now(ZoneInfo("Europe/Rome")).date()


def _month_report_or_message(
    open_gateway: Callable[[], ReportGateway], year: int, month: int, today: dt.date
) -> MonthReport | str:
    """
    Prepara il report del mese oppure il messaggio d'errore da mandare all'utente.

    La configurazione delle regole si legge qui, solo quando il comando la richiede; se manca o e
    invalida si restituisce un messaggio chiaro senza toccare Notion. Il gateway si apre a ogni
    report (le categorie create dopo l'avvio del bot vengono risolte) e in caso di errore si
    registra solo il nome del tipo.
    """
    try:
        cfg = load_finance_rules()
    except FileNotFoundError:
        return RULES_MISSING_TEXT
    except Exception:
        return RULES_INVALID_TEXT

    def on_error(exc: Exception) -> None:
        log.warning("Lettura del report mensile fallita: %s", type(exc).__name__)

    return load_month_report(
        open_gateway, cfg, year=year, month=month, today=today, on_error=on_error
    )


def _command_parts(
    open_gateway: Callable[[], ReportGateway],
    year: int,
    month: int,
    today: dt.date,
    render: Callable[[MonthReport], str],
) -> list[str]:
    """Lavoro sincrono di /budget e /report (da eseguire fuori dal loop): parti da inviare."""
    result = _month_report_or_message(open_gateway, year, month, today)
    text = result if isinstance(result, str) else render(result)
    return split_message(text)


# Update che arrivano da chat condivise con un'altra persona: Telegram Business (la chat
# dell'utente con un terzo) e modalita guest (il bot citato in una chat fra due persone).
_SHARED_CHAT_UPDATE_FIELDS = (
    "business_connection",
    "business_message",
    "edited_business_message",
    "deleted_business_messages",
    "guest_message",
)

# Gli unici tipi di update gestiti dagli handler del bot: ogni altro tipo si ferma in silenzio.
_HANDLED_UPDATE_FIELDS = ("message", "edited_message", "callback_query")

# Rifiuti in invio contemporaneamente; oltre il limite si scartano (niente coda infinita).
MAX_PENDING_REFUSALS = 20

# Una riga di stato programmata da piu di questa soglia non viene piu inviata: ormai e troppo
# tardi per essere utile all'utente. Deve restare minore di UNDONE_URLS_TTL_SECONDS: cosi ogni
# riga di stato ancora in attesa e piu giovane del TTL degli annullamenti e non puo contare una
# spesa annullata di cui la memoria si e gia dimenticata.
STATUS_MAX_AGE_SECONDS: float = 180.0

# Un URL annullato resta in memoria per questo tempo; a ogni annullamento si scartano le voci piu
# vecchie, cosi il dizionario non cresce senza limite. L'invariante TTL > eta massima della riga di
# stato (vedi sopra) tiene in piedi la garanzia: nessuna riga di stato che conta una spesa
# annullata viene inviata.
UNDONE_URLS_TTL_SECONDS: float = 600.0


def _clock() -> float:
    """Istante corrente monotono; i test lo sostituiscono con ``monkeypatch.setattr``."""
    return time.monotonic()


def _is_shared_chat(update: Update) -> bool:
    """Vero se l'update arriva da una chat Business o guest (privata ma condivisa con un terzo)."""
    # I test esistenti passano ``SimpleNamespace`` al posto di ``Update``: sempre ``getattr``.
    if any(getattr(update, field, None) is not None for field in _SHARED_CHAT_UPDATE_FIELDS):
        return True
    message = update.effective_message
    return message is not None and bool(getattr(message, "business_connection_id", None))


def _refusal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> str | None:
    """Messaggio di rifiuto se chi scrive non può usare il bot, altrimenti ``None``."""
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        return UNAUTHORIZED_TEXT
    # Una chat Business o guest è privata ma la vede anche l'altra persona: nessuna risposta lì.
    if _is_shared_chat(update):
        return UNAUTHORIZED_TEXT
    allowed = cast(
        frozenset[int], context.application.bot_data.get("allowed_user_ids", frozenset())
    )
    user_id = update.effective_user.id if update.effective_user else None
    if not allowed:
        return BOT_CLOSED_TEXT.format(user_id="sconosciuto" if user_id is None else user_id)
    if user_id is None or user_id not in allowed:
        return UNAUTHORIZED_TEXT
    return None


async def access_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Unico controllo di accesso davanti a tutti gli handler (gruppo ``-1``).

    Ammessi solo messaggi, messaggi modificati e callback degli id di
    ``TELEGRAM_ALLOWED_USER_IDS``, solo in chat privata e mai in chat Business o guest. Se
    l'update è rifiutato solleva sempre ``ApplicationHandlerStop``, anche se il calcolo del rifiuto
    fallisce: senza di esso python-telegram-bot passerebbe l'update ai gruppi successivi e un
    handler girerebbe comunque. Il rifiuto parte in un task (la coda non aspetta Telegram): testo
    solo in chat privata non condivisa, callback chiuse sempre senza testo, altrove silenzio. Nei
    log entra solo il tipo dell'eccezione, mai il messaggio (può contenere l'URL con il token).
    """
    query = update.callback_query
    reply_to: Message | None = None
    try:
        handled = any(getattr(update, f, None) is not None for f in _HANDLED_UPDATE_FIELDS)
        refusal = _refusal(update, context) if handled else UNAUTHORIZED_TEXT
        chat = update.effective_chat
        if handled and query is None and chat is not None and chat.type == "private":
            reply_to = None if _is_shared_chat(update) else update.effective_message
    except Exception as exc:  # noqa: BLE001 - in caso di errore il bot resta chiuso
        log.warning("Controllo di accesso fallito: %s", type(exc).__name__)
        refusal, reply_to = UNAUTHORIZED_TEXT, None
    if refusal is None:
        return
    try:
        if query is not None:
            _schedule_refusal(context, query.answer)
        elif reply_to is not None:
            message, text = reply_to, refusal
            _schedule_refusal(context, lambda: message.reply_text(text))
    except Exception as exc:  # noqa: BLE001 - un errore qui non deve sbloccare gli handler
        log.warning("Invio del rifiuto fallito: %s", type(exc).__name__)
    raise ApplicationHandlerStop


def _schedule_refusal(
    context: ContextTypes.DEFAULT_TYPE, send: Callable[[], Awaitable[Any]]
) -> None:
    """Invia il rifiuto in un task, al massimo ``MAX_PENDING_REFUSALS`` alla volta."""
    bot_data = context.application.bot_data
    pending = cast(int, bot_data.get("pending_refusals", 0))
    if pending >= MAX_PENDING_REFUSALS:
        return
    bot_data["pending_refusals"] = pending + 1

    async def run() -> None:
        try:
            await send()
        except Exception as exc:
            log.warning("Invio del rifiuto fallito: %s", type(exc).__name__)
        finally:
            bot_data["pending_refusals"] = cast(int, bot_data["pending_refusals"]) - 1

    context.application.create_task(run())


async def _send(msg: Message, parts: list[str], command: str) -> None:
    """Invia le parti in ordine; un errore di invio si registra col solo tipo, mai propagato."""
    try:
        for part in parts:
            await msg.reply_text(part)
    except Exception as e:
        log.warning("Invio della risposta a /%s fallito: %s", command, type(e).__name__)


async def _month_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    command: str,
    render: Callable[[MonthReport], str],
) -> None:
    """Flusso comune di /budget e /report: autorizzazione, mese, lavoro nel thread, invio."""
    msg = update.effective_message
    if not msg:
        return
    refusal = _refusal(update, context)
    if refusal is not None:
        await _send(msg, [refusal], command)
        return
    today = _today_rome()
    if command == "report":
        parsed = parse_report_month(context.args or [], today)
        if parsed is None:
            await _send(msg, [REPORT_USAGE_TEXT], command)
            return
        year, month = parsed
    else:
        year, month = today.year, today.month
    open_gateway = cast(
        Callable[[], ReportGateway], context.application.bot_data["report_gateway_factory"]
    )
    try:
        parts = await asyncio.to_thread(_command_parts, open_gateway, year, month, today, render)
    except Exception as e:
        log.warning("Errore durante /%s: %s", command, type(e).__name__)
        parts = [REPORT_ERROR_TEXT]
    await _send(msg, parts, command)


async def cmd_budget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _month_command(update, context, "budget", render_budget_status)


async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _month_command(update, context, "report", render_month_report)


def _envelope_parts(open_gateway: Callable[[], ReportGateway], today: dt.date) -> list[str]:
    """Lavoro sincrono di /accantonamenti (da eseguire fuori dal loop): parti da inviare."""
    try:
        cfg = load_finance_rules()
    except FileNotFoundError:
        return [RULES_MISSING_TEXT]
    except Exception:
        return [RULES_INVALID_TEXT]

    def on_error(exc: Exception) -> None:
        log.warning("Lettura delle buste fallita: %s", type(exc).__name__)

    overview = load_envelope_overview(open_gateway, cfg, today=today, on_error=on_error)
    return split_message(render_envelope_overview(overview))


async def cmd_accantonamenti(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Saldo ad oggi di ogni busta in corso, letto da Notion fuori dal loop."""
    msg = update.effective_message
    if not msg:
        return
    refusal = _refusal(update, context)
    if refusal is not None:
        await _send(msg, [refusal], "accantonamenti")
        return
    today = _today_rome()
    open_gateway = cast(
        Callable[[], ReportGateway], context.application.bot_data["report_gateway_factory"]
    )
    try:
        parts = await asyncio.to_thread(_envelope_parts, open_gateway, today)
    except Exception as e:
        log.warning("Errore durante /accantonamenti: %s", type(e).__name__)
        parts = [ENVELOPES_ERROR_TEXT]
    await _send(msg, parts, "accantonamenti")


def _row_description(tx: NotionTx) -> str:
    """Riga leggibile per l'utente: lato, conto e importo (testo semplice)."""
    kind = "Entrata" if tx.income_categories else "Uscita"
    return f"{kind} · {tx.account} · {fmt_amount_eur(tx.amount)}"


def _user_error_message(e: Exception) -> str:
    """Traduce un'eccezione del servizio nel messaggio Telegram per l'utente."""
    if isinstance(e, UncertainWriteError):
        return UNCERTAIN_SAVE_TEXT
    if isinstance(e, TransferRolledBackError):
        if e.uncertain is None:
            return TRANSFER_ROLLED_BACK_TEXT
        return (
            "⚠️ Non sono riuscito a salvare il trasferimento. Ho tolto le righe salvate, ma "
            f"Notion non ha confermato la riga «{_row_description(e.uncertain)}»: potrebbe "
            "averla salvata lo stesso. Controlla in Notion e, se c'è, cancellala a mano prima "
            "di riscriverlo."
        )
    if isinstance(e, TransferIncompleteError):
        urls = "\n".join(saved.url for saved in e.leftover)
        uncertain_note = (
            f"\nNotion non ha confermato la riga «{_row_description(e.uncertain)}»: potrebbe "
            "averla salvata lo stesso. Controllala in Notion."
            if e.uncertain is not None
            else ""
        )
        if e.repeated:
            return (
                "⚠️ Questo trasferimento è incompleto: non lo salvo di nuovo per non creare "
                "doppioni. Cancella a mano in Notion queste pagine, poi riscrivilo:\n"
                f"{urls}{uncertain_note}"
            )
        return (
            "⚠️ Non sono riuscito a salvare il trasferimento e nemmeno a cancellare la parte "
            "già salvata. Cancellala a mano in Notion (o usa subito /annulla) prima di "
            f"riscriverlo:\n{urls}{uncertain_note}"
        )
    emsg = str(e)
    if "missing direction" in emsg:
        return (
            "⚠️ Per un apparamento dimmi la direzione: riscrivi il messaggio con "
            "«entrati»/«usciti» oppure +5/-5."
        )
    if "unsupported account" in emsg:
        accounts = ", ".join(taxonomy.accounts) or "un account configurato in Notion"
        return f"⚠️ Account non valido. Prova a specificare: {accounts}."
    if "unknown category" in emsg or "provide at least one" in emsg:
        return "⚠️ Categoria non riconosciuta. Aggiungi dettagli " "(es. 'al bar', 'supermercato')."
    if "amount must be > 0" in emsg:
        return "⚠️ L'importo deve essere maggiore di 0."
    if "date too far" in emsg:
        return "⚠️ La data sembra troppo lontana: usa oggi/ieri o una data recente."
    return "❌ Non sono riuscito a registrare. Riprova riformulando."


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not msg or not msg.text:
        return

    text = msg.text.strip()
    chat_id = update.effective_chat.id if update.effective_chat else None
    try:
        service = cast(FinanceService, context.application.bot_data["finance_service"])
        result = await service.process_text(text, chat_id=chat_id)

    except Exception as e:
        if isinstance(e, TransferIncompleteError) and not e.repeated:
            # Le righe rimaste sono l'ultima registrazione: /annulla punta a questo messaggio.
            _remember_last_saved_message(context, chat_id, getattr(msg, "message_id", None))
        log.exception("Errore durante l'elaborazione del messaggio: %s", e)
        # Testo semplice: i messaggi di errore possono contenere URL con "_" non escapati.
        await msg.reply_text(_user_error_message(e), parse_mode=None)
        return

    if not result.duplicate:
        _remember_last_saved_message(context, chat_id, getattr(msg, "message_id", None))
        # La pagina esiste gia: ricordala prima di confermare, cosi la riga di stato della prossima
        # spesa la conta anche se la conferma fallisce o Notion non la mostra ancora.
        _recent_saves(context.application.bot_data).add(
            chat_id, [(saved.tx, saved.url) for saved in result.saved]
        )

    # Da qui in poi la pagina Notion e gia stata creata: non mandare messaggi di fallimento
    # che potrebbero spingere l'utente a ritentare e duplicare la transazione.
    try:
        await msg.reply_text(
            _format_result_message(result),
            parse_mode=ParseMode.MARKDOWN,
            disable_web_page_preview=True,
        )
    except Exception:
        urls = [saved.url for saved in result.saved]
        log.exception("Transazione salvata su Notion, ma invio conferma Telegram fallito: %s", urls)
        return

    _schedule_status_line(update, context, result)
    await _maybe_send_model_warning(update, context, service)


def _is_command_message(update: Update, msg: Message) -> bool:
    """True se il messaggio e un comando (entity ``bot_command`` all'inizio, o filtro PTB)."""
    if any(
        entity.type == MessageEntity.BOT_COMMAND and entity.offset == 0
        for entity in (msg.entities or [])
    ):
        return True
    return bool(filters.COMMAND.check_update(update))


async def handle_edited_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Un messaggio modificato non salva nulla e non fa ripartire i comandi."""
    msg = update.edited_message
    if msg is None:
        return
    try:
        if msg.text and not _is_command_message(update, msg):
            chat_id = update.effective_chat.id if update.effective_chat else None
            last_id = _last_saved_messages(context.application.bot_data).get(chat_id)
            text = EDITED_MESSAGE_TEXT if last_id == msg.message_id else EDITED_NOT_LAST_TEXT
            await msg.reply_text(text, do_quote=True)
    except Exception as exc:
        log.warning("Risposta al messaggio modificato non inviata: %s", type(exc).__name__)
    # CommandHandler e handle_text accettano anche i messaggi modificati: ferma tutto il gruppo 0.
    raise ApplicationHandlerStop


def _last_saved_messages(bot_data: dict[str, Any]) -> dict[int | None, int]:
    """Chat -> id del messaggio dell'ultima registrazione annullabile con /annulla."""
    return cast(dict[int | None, int], bot_data.setdefault("last_saved_message_ids", {}))


def _remember_last_saved_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int | None, message_id: int | None
) -> None:
    if message_id is None:
        return
    _last_saved_messages(context.application.bot_data)[chat_id] = message_id


def _status_gateway(bot_data: dict[str, Any]) -> CachedReportGateway:
    """Cache condivisa del gateway della riga di stato, creata al primo uso nel processo."""
    cache = cast(CachedReportGateway | None, bot_data.get("status_gateway"))
    if cache is None:
        cache = CachedReportGateway(
            cast(Callable[[], ReportGateway], bot_data["report_gateway_factory"])
        )
        bot_data["status_gateway"] = cache
    return cache


def _recent_saves(bot_data: dict[str, Any]) -> RecentSaves:
    """Memoria delle spese appena salvate per chat, creata al primo uso."""
    memory = cast(RecentSaves | None, bot_data.get("recent_saves"))
    if memory is None:
        memory = RecentSaves(clock=lambda: _clock())
        bot_data["recent_saves"] = memory
    return memory


def _undone_urls(bot_data: dict[str, Any]) -> dict[str, float]:
    """URL annullati con l'istante dell'annullamento, creato al primo uso."""
    return cast(dict[str, float], bot_data.setdefault("undone_urls", {}))


def _mark_undone(bot_data: dict[str, Any], urls: list[str]) -> None:
    """Registra gli URL annullati adesso, scartando le voci piu vecchie del TTL."""
    now = _clock()
    undone = _undone_urls(bot_data)
    for url in [url for url, at in undone.items() if now - at > UNDONE_URLS_TTL_SECONDS]:
        del undone[url]
    for url in urls:
        undone[url] = now


def _schedule_status_line(
    update: Update, context: ContextTypes.DEFAULT_TYPE, result: ProcessResult
) -> None:
    """
    Programma la riga di stato dopo la conferma, senza fare I/O.

    Solo per una singola spesa effettiva (non duplicato, non trasferimento, una riga ``outcome``) e
    solo per gli utenti autorizzati in chat privata, come i comandi di budget. Il lavoro gira in un
    task separato: la conferma e gia partita e non aspetta Notion. La riga usa la cache condivisa
    del gateway e lo snapshot delle altre spese recenti della chat; ``still_valid`` verifica prima
    di ogni invio che nessuna di quelle spese sia stata annullata e che la riga non sia diventata
    troppo vecchia.
    """
    msg = update.effective_message
    if msg is None:
        return
    if result.duplicate or result.plan_kind != "single":
        return
    if len(result.saved) != 1 or result.saved[0].kind != "outcome":
        return
    if _refusal(update, context) is not None:
        return
    bot_data = context.application.bot_data
    chat_id = update.effective_chat.id if update.effective_chat else None
    cache = _status_gateway(bot_data)
    saved = result.saved[0]
    recent = _recent_saves(bot_data).others(chat_id, exclude_url=saved.url)
    scheduled_at = _clock()
    undoing = cast(set[int | None], bot_data.setdefault("undo_pending_chats", set()))
    counted_urls = [saved.url, *(url for _, url in recent)]

    def still_valid() -> bool:
        # Un /annulla in corso in qualunque chat (stesso database Notion) ferma lo stato.
        if undoing:
            return False
        if _clock() - scheduled_at > STATUS_MAX_AGE_SECONDS:
            return False
        undone = _undone_urls(bot_data)
        if any(url in undone for url in counted_urls):
            return False
        # Il calcolo puo aver letto da Notion anche spese salvate dopo questa: un annullamento
        # (anche fallito) avvenuto dopo la programmazione potrebbe riguardarne una: niente stato.
        last_undo = cast(float | None, bot_data.get("last_undo_at"))
        return last_undo is None or last_undo < scheduled_at

    def open_gateway() -> ReportGateway:
        return cache

    context.application.create_task(
        _send_status_line(msg, open_gateway, saved, still_valid, recent=recent),
        update=update,
    )


async def _send_status_line(
    msg: Message,
    open_gateway: Callable[[], ReportGateway],
    saved: SavedTransaction,
    still_valid: Callable[[], bool],
    *,
    recent: Sequence[tuple[NotionTx, str]] = (),
) -> None:
    """
    Calcola e invia la riga di stato, senza mai propagare errori ne mandare messaggi di errore.

    ``load_finance_rules`` si legge dal namespace del modulo al momento della chiamata, cosi i test
    possono sostituirlo. Nel log finisce solo il tipo dell'eccezione, mai il messaggio. ``recent``
    sono le altre spese appena salvate nella chat: entrano nel calcolo se Notion non le mostra
    ancora. Prima di ogni parte ``still_valid`` dice se la riga e ancora valida (nessun /annulla in
    corso o riuscito su una spesa contata, e non troppo tempo dall'invio programmato).
    """

    def on_error(exc: Exception) -> None:
        log.warning("Riga di stato non calcolata: %s", type(exc).__name__)

    try:
        text = await asyncio.to_thread(
            load_status_text,
            open_gateway,
            load_finance_rules,
            saved.tx,
            saved.url,
            recent=recent,
            on_error=on_error,
        )
    except Exception as exc:  # noqa: BLE001 - il calcolo non deve rompere nulla
        log.warning("Riga di stato non calcolata: %s", type(exc).__name__)
        return
    if text is None:
        return
    try:
        # Citare il messaggio della spesa lega lo stato alla sua conferma anche se arriva tardi.
        for part in split_message(text):
            # /annulla in corso o riuscito mentre lo stato era in calcolo: non e piu vero.
            if not still_valid():
                return
            await msg.reply_text(part, do_quote=True)
    except Exception as exc:  # noqa: BLE001 - nessun messaggio d'errore all'utente
        log.warning("Invio della riga di stato fallito: %s", type(exc).__name__)


async def _maybe_send_model_warning(
    update: Update, context: ContextTypes.DEFAULT_TYPE, service: FinanceService
) -> None:
    """Invia l'avviso di spegnimento del modello una volta per chat (per avvio del bot)."""
    msg = update.effective_message
    chat_id = update.effective_chat.id if update.effective_chat else None
    if not service.model_warning or not msg:
        return
    warned = cast(set[int | None], context.application.bot_data.setdefault("model_warned", set()))
    if chat_id in warned:
        return
    warned.add(chat_id)
    try:
        await msg.reply_text(service.model_warning)
    except Exception:
        log.exception("Invio avviso spegnimento modello fallito")


# --- COSTRUZIONE APP (sincrona, mypy-friendly) ---
def _format_result_message(result: ProcessResult) -> str:
    duplicate_prefix = "ℹ️ *Già registrata di recente*\n" if result.duplicate else ""

    if result.plan_kind == "transfer":
        title = "Trasferimento registrato"
        if result.duplicate:
            title = "Trasferimento già registrato di recente"
        lines = [f"✅ *{title}*"]
        for saved in result.saved:
            tx = saved.tx
            categories = tx.outcome_categories or tx.income_categories or []
            cats = " • ".join(f"{emoji_for_category(cat)} {escape_md(cat)}" for cat in categories)
            label = "Entrata" if saved.kind == "income" else "Uscita"
            lines.append(
                f"*{label}* · {emoji_for_account(tx.account)} {escape_md(tx.account)} · "
                f"{fmt_amount_eur(tx.amount)} · {fmt_date(tx.date)}"
            )
            if cats:
                lines.append(cats)
            lines.append(f"🔗 [Apri in Notion]({saved.url})")
        return "\n".join(lines)

    saved = result.saved[0]
    tx = saved.tx
    view = TxnView(
        description=tx.description,
        amount=tx.amount,
        account=tx.account,
        currency="EUR",
        date=tx.date,
        notion_url=saved.url,
        categories=tx.outcome_categories or tx.income_categories or [],
        kind=saved.kind,
        account_is_default=tx.account_is_default,
    )
    return duplicate_prefix + view.confirmation_message()


def _format_undo_message(undone: list[SavedTransaction]) -> str:
    title = "Trasferimento annullato" if len(undone) > 1 else "Registrazione annullata"
    lines = [f"↩️ *{title}*"]
    for saved in undone:
        tx = saved.tx
        lines.append(
            f"{escape_md(tx.description)} · {fmt_amount_eur(tx.amount)} · "
            f"{emoji_for_account(tx.account)} {escape_md(tx.account)}"
        )
    lines.append("🗑️ Spostata nel cestino di Notion: da lì puoi ancora recuperarla.")
    return "\n".join(lines)


async def _post_init(app: Application[Any, Any, Any, Any, Any, Any]) -> None:
    # Menu dei comandi mostrato da Telegram accanto al campo di testo.
    await app.bot.set_my_commands(BOT_COMMANDS)


async def _post_shutdown(app: Application[Any, Any, Any, Any, Any, Any]) -> None:
    """Chiude la cache della riga di stato, se aperta; nessun errore viene propagato."""
    cache = cast(CachedReportGateway | None, app.bot_data.get("status_gateway"))
    if cache is None:
        return
    try:
        await asyncio.to_thread(cache.close)
    except Exception as exc:  # noqa: BLE001 - la chiusura non deve mai far fallire lo shutdown
        log.warning("Chiusura della cache della riga di stato fallita: %s", type(exc).__name__)


def build_application(
    service: FinanceService | None = None,
) -> Application[Any, Any, Any, Any, Any, Any]:
    # Carichiamo tassonomia PRIMA di costruire l'app (sincrono)
    finance_service = service or FinanceService()
    finance_service.bootstrap()
    finance_service.check_model_shutdown()

    app = (
        Application.builder()
        .token(settings.telegram_bot_token.get_secret_value())
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.bot_data["finance_service"] = finance_service
    # L'allowlist vale per tutto il bot: un solo controllo nel gruppo -1 gira prima di ogni
    # handler e, se l'update è rifiutato, lo ferma con ApplicationHandlerStop. /budget e /report
    # sono comunque block=False: un report lento non trattiene in coda le spese inviate subito dopo.
    app.bot_data["report_gateway_factory"] = NotionGateway
    app.bot_data["allowed_user_ids"] = settings.telegram_allowed_user_ids
    if not settings.telegram_allowed_user_ids:
        log.warning(
            "TELEGRAM_ALLOWED_USER_IDS è vuota: il bot rifiuta ogni messaggio finché non "
            "aggiungi il tuo id Telegram nel file .env e riavvii il bot."
        )
    # block=True esplicito: con block=False il rifiuto non fermerebbe i gruppi successivi.
    app.add_handler(TypeHandler(Update, access_guard, block=True), group=-1)
    # Primo del gruppo 0: i messaggi modificati non devono arrivare a comandi o handle_text, che
    # accettano anche gli update di modifica.
    app.add_handler(MessageHandler(filters.UpdateType.EDITED_MESSAGE, handle_edited_message))
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("annulla", cmd_annulla))
    app.add_handler(CommandHandler("budget", cmd_budget, block=False))
    app.add_handler(CommandHandler("report", cmd_report, block=False))
    app.add_handler(CommandHandler("accantonamenti", cmd_accantonamenti, block=False))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    return app
