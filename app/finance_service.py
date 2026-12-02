from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from .finance_rules import load_poker_hints
from .idempotency import IdempotencyStore, make_plan_key
from .llm import extract_transaction
from .model_lifecycle import fetch_shutdown_date, openai_model_name, shutdown_warning
from .models import ExtractedTx, NotionTx
from .normalizer import (
    canonical_categories,
    enforce_xor_categories,
    fix_eating_out_macro,
    normalize_account,
    normalize_outcome,
)
from .notion_gateway import NotionGateway, UncertainWriteError
from .observability import log_event
from .rule_parser import RuleParseResult, parse_with_rules
from .settings import settings
from .taxonomy import set_taxonomy, taxonomy

log = logging.getLogger(__name__)
RuleParserMode = Literal["conservative", "balanced"]

_CONSERVATIVE_OUTCOME_DETAILS = {
    "Benzina",
    "Bollette",
    "Casa",
    "Integratori",
    "Salute",
    "Supermarket",
}
_CONSERVATIVE_INCOME_CATEGORIES = {"Salary"}
_MACRO_CATEGORIES = {"Needs", "Savings", "Wants"}

# Rettifiche di saldo (apparamento): la direzione va dedotta dal testo, non dall'LLM.
_APPARAMENT_RE = re.compile(r"apparament", re.IGNORECASE)
_INCOME_WORD_RE = re.compile(r"\bentrat\w*", re.IGNORECASE)
_OUTCOME_WORD_RE = re.compile(r"\buscit\w*", re.IGNORECASE)
# Un numero con segno esplicito; il lookbehind evita la data ISO ("2026-11-30").
_SIGNED_NUMBER_RE = re.compile(r"(?<!\d)([+-])\s*\d")
_LABEL_CATEGORIES = ("Poker", "Apparamento")


def _text_key(chat_id: int | None, text: str) -> tuple[int | None, str]:
    """Chiave della frase per chat: spazi e maiuscole non contano."""
    return chat_id, " ".join(text.split()).casefold()


@dataclass
class SavedTransaction:
    tx: NotionTx
    url: str
    kind: Literal["outcome", "income"]


@dataclass
class ProcessResult:
    saved: list[SavedTransaction]
    parser: Literal["rules", "llm"]
    duplicate: bool = False
    plan_kind: Literal["single", "transfer"] = "single"
    incomplete: bool = False
    # Solo per un piano incompleto: riga la cui scrittura ha avuto esito incerto.
    uncertain: NotionTx | None = None


class TransferRolledBackError(Exception):
    """Trasferimento fallito: le pagine gia create sono state archiviate."""

    def __init__(self, *, uncertain: NotionTx | None = None) -> None:
        super().__init__("transfer rolled back")
        # Riga la cui scrittura ha avuto esito incerto: Notion potrebbe averla salvata.
        self.uncertain = uncertain


class TransferIncompleteError(Exception):
    """Trasferimento incompleto: alcune pagine sono rimaste e vanno cancellate a mano."""

    def __init__(
        self,
        leftover: list[SavedTransaction],
        *,
        repeated: bool = False,
        uncertain: NotionTx | None = None,
    ) -> None:
        super().__init__("transfer incomplete")
        self.leftover = leftover
        self.repeated = repeated
        # Riga la cui scrittura ha avuto esito incerto: Notion potrebbe averla salvata.
        self.uncertain = uncertain


class FinanceService:
    def __init__(
        self,
        gateway: NotionGateway | None = None,
        idempotency: IdempotencyStore[ProcessResult] | None = None,
        poker_hints: Sequence[str] | None = None,
    ) -> None:
        self.gateway = gateway or NotionGateway()
        self.idempotency = idempotency or IdempotencyStore[ProcessResult]()
        # Hint di poker: None significa "caricale dal TOML al bootstrap". Prima del bootstrap
        # restano vuote, cosi process_text non dipende dal file di configurazione.
        self._poker_hints_pending = poker_hints is None
        self.poker_hints: tuple[str, ...] = () if poker_hints is None else tuple(poker_hints)
        # Ultima registrazione per chat (chiave idempotenza + risultato), per /annulla.
        # Solo in memoria: si perde al riavvio del bot.
        self._last_saved: dict[int | None, tuple[str, ProcessResult]] = {}
        # Testo normalizzato del messaggio -> chiave del piano incompleto, per bloccare la stessa
        # frase anche quando il piano (con la data) cambia, es. dopo mezzanotte.
        self._incomplete_texts: dict[tuple[int | None, str], str] = {}
        # Avviso se OpenAI ha annunciato lo spegnimento di LLM_MODEL (vedi check_model_shutdown).
        self.model_warning: str | None = None

    def bootstrap(self) -> None:
        self.gateway.verify_schema()
        set_taxonomy(self.gateway.read_taxonomy())
        if self._poker_hints_pending:
            try:
                self.poker_hints = load_poker_hints()
            except (OSError, ValueError) as exc:
                # Configurazione opzionale: un file illeggibile non deve fermare la registrazione
                # delle spese. Solo il tipo nel log: il messaggio puo contenere valori del file.
                log.warning("Regole non leggibili, hint di poker vuoti: %s", type(exc).__name__)
                self.poker_hints = ()
            self._poker_hints_pending = False
        default_account = settings.default_account
        if default_account and default_account not in taxonomy.accounts:
            raise ValueError(
                f"DEFAULT_ACCOUNT '{default_account}' non esiste tra gli account Notion: "
                f"{list(taxonomy.accounts)}"
            )
        log_event(
            log,
            "taxonomy_loaded",
            accounts=len(taxonomy.accounts),
            outcome_categories=len(taxonomy.outcome_categories),
            income_categories=len(taxonomy.income_categories),
        )

    async def process_text(self, text: str, chat_id: int | None = None) -> ProcessResult:
        # Un apparamento senza direzione non si salva: va chiesto all'utente (prima dell'LLM).
        apparamento_direction = _apparamento_direction(text)
        rule_result = parse_with_rules(text, taxonomy, abstain_hints=self.poker_hints)
        if rule_result and _should_use_rule_result(rule_result, settings.rule_parser_mode):
            parser: Literal["rules", "llm"] = "rules"
            plan = rule_result.transactions
            plan_kind: Literal["single", "transfer"] = (
                "transfer" if rule_result.kind == "transfer" else "single"
            )
        else:
            if rule_result:
                log_event(
                    log,
                    "rule_parser_skipped",
                    mode=settings.rule_parser_mode,
                    kind=rule_result.kind,
                    count=len(rule_result.transactions),
                )
            parser = "llm"
            tx = await self._extract_with_llm(text)
            plan = [_apply_label_rules(tx, apparamento_direction)]
            plan_kind = "single"

        key = make_plan_key(chat_id, plan)
        # Prima dei duplicati: un piano rimasto a meta blocca la stessa frase (anche il giorno
        # dopo), a meno che l'utente abbia cestinato a mano tutte le pagine rimaste.
        blocked = await self._incomplete_retry(chat_id, text, key)
        if blocked is not None:
            raise blocked
        cached = self.idempotency.get(key)
        if cached:
            if cached.incomplete:
                # Difensivo: _incomplete_retry ha gia gestito i piani incompleti. Non toccare
                # _last_saved: un tentativo respinto non deve spostare il bersaglio di /annulla.
                log_event(log, "transfer_incomplete", count=len(cached.saved), repeated=True)
                raise TransferIncompleteError(
                    cached.saved, repeated=True, uncertain=cached.uncertain
                )
            log_event(log, "duplicate_transaction_skipped", parser=parser, count=len(plan))
            return ProcessResult(
                saved=cached.saved,
                parser=cached.parser,
                duplicate=True,
                plan_kind=cached.plan_kind,
            )

        log_event(log, "transaction_plan_ready", parser=parser, kind=plan_kind, count=len(plan))
        saved: list[SavedTransaction] = []
        try:
            for tx in plan:
                url = await asyncio.to_thread(self.gateway.save_transaction, tx)
                saved.append(
                    SavedTransaction(
                        tx=tx,
                        url=url,
                        kind="income" if tx.income_categories else "outcome",
                    )
                )
        except Exception as exc:
            if not saved:
                raise
            uncertain = plan[len(saved)] if isinstance(exc, UncertainWriteError) else None
            leftover = await self._roll_back(saved)
            if not leftover:
                log_event(log, "transfer_rolled_back", count=len(saved))
                raise TransferRolledBackError(uncertain=uncertain) from exc
            log_event(log, "transfer_incomplete", count=len(leftover), repeated=False)
            result = ProcessResult(
                saved=leftover,
                parser=parser,
                plan_kind=plan_kind,
                incomplete=True,
                uncertain=uncertain,
            )
            # Nessuna scadenza: finche le pagine restano, lo stesso piano non va riscritto.
            self.idempotency.set(key, result, ttl_seconds=math.inf)
            self._incomplete_texts[_text_key(chat_id, text)] = key
            self._last_saved[chat_id] = (key, result)
            raise TransferIncompleteError(leftover, uncertain=uncertain) from exc

        result = ProcessResult(saved=saved, parser=parser, plan_kind=plan_kind)
        self.idempotency.set(key, result)
        self._last_saved[chat_id] = (key, result)
        log_event(log, "transaction_saved", parser=parser, kind=plan_kind, count=len(saved))
        return result

    async def _incomplete_retry(
        self, chat_id: int | None, text: str, key: str
    ) -> TransferIncompleteError | None:
        """Blocca la frase di un piano incompleto, salvo che le pagine siano nel cestino.

        Cerca prima per testo normalizzato (la stessa frase il giorno dopo produce una chiave
        diversa) e poi per chiave del piano. Se tutte le pagine salvate di un piano incompleto
        risultano cestinate a mano, sblocca il piano e lascia proseguire il salvataggio normale.
        Restituisce l'errore da sollevare, oppure ``None``.
        """
        text_key = _text_key(chat_id, text)
        indexed = self._incomplete_texts.get(text_key)
        candidates = [indexed] if indexed is not None else []
        if key not in candidates:
            candidates.append(key)
        for candidate in candidates:
            record = self.idempotency.get(candidate)
            if record is None or not record.incomplete:
                if candidate == indexed:
                    self._incomplete_texts.pop(text_key, None)
                continue
            if await self._all_pages_trashed(record.saved):
                self.idempotency.delete(candidate)
                for text_registered, plan_key in list(self._incomplete_texts.items()):
                    if plan_key == candidate:
                        del self._incomplete_texts[text_registered]
                last = self._last_saved.get(chat_id)
                if last is not None and last[0] == candidate:
                    del self._last_saved[chat_id]
                log_event(log, "transfer_unblocked", count=len(record.saved))
                continue
            log_event(log, "transfer_incomplete", count=len(record.saved), repeated=True)
            return TransferIncompleteError(record.saved, repeated=True, uncertain=record.uncertain)
        return None

    async def _all_pages_trashed(self, saved: list[SavedTransaction]) -> bool:
        """True solo se ogni pagina risulta cestinata; errori o dubbi valgono "non confermato"."""
        if not saved:
            return False
        for entry in saved:
            try:
                trashed = await asyncio.to_thread(self.gateway.is_page_trashed, entry.url)
            except Exception as exc:
                log_event(log, "transfer_trash_check_failed", error=type(exc).__name__)
                return False
            if not trashed:
                return False
        return True

    async def _roll_back(self, saved: list[SavedTransaction]) -> list[SavedTransaction]:
        """Archivia in ordine inverso le pagine del piano, restituendo le rimaste."""
        leftover: list[SavedTransaction] = []
        for entry in reversed(saved):
            try:
                await asyncio.to_thread(self.gateway.archive_page, entry.url)
            except Exception as exc:
                log_event(log, "transfer_archive_failed", error=type(exc).__name__)
                leftover.append(entry)
        leftover.reverse()
        return leftover

    async def undo_last(self, chat_id: int | None) -> list[SavedTransaction]:
        """Sposta nel cestino di Notion l'ultima registrazione della chat (una sola volta)."""
        entry = self._last_saved.pop(chat_id, None)
        if entry is None:
            return []
        key, result = entry
        try:
            for saved in result.saved:
                await asyncio.to_thread(self.gateway.archive_page, saved.url)
        except Exception:
            # Riprovabile: archiviare di nuovo una pagina gia archiviata non fa danni.
            self._last_saved[chat_id] = entry
            raise
        # Cosi lo stesso messaggio, se reinviato, viene registrato di nuovo.
        self.idempotency.delete(key)
        log_event(log, "transaction_undone", count=len(result.saved))
        return result.saved

    def check_model_shutdown(self, today: dt.date | None = None) -> None:
        """Imposta `model_warning` se OpenAI ha annunciato lo spegnimento di LLM_MODEL.

        Non blocca mai l'avvio: errori di rete o di API vengono solo registrati nei log.
        """
        model = openai_model_name(settings.llm_model)
        api_key = settings.openai_api_key
        if model is None or api_key is None:
            return
        try:
            with httpx.Client(timeout=5.0) as client:
                shutdown = fetch_shutdown_date(model, api_key.get_secret_value(), client)
        except Exception as e:
            log.warning("Controllo spegnimento modello non riuscito: %s", e)
            return
        self.model_warning = shutdown_warning(model, shutdown, today or dt.date.today())
        if self.model_warning:
            log_event(log, "model_shutdown_announced", model=model, shutdown=str(shutdown))

    async def _extract_with_llm(self, text: str) -> NotionTx:
        return notion_tx_from_llm(await extract_transaction(text), source_text=text)


def notion_tx_from_llm(llm_data: dict[str, Any], source_text: str | None = None) -> NotionTx:
    """
    Normalizza e valida il JSON dell'LLM (usato dal bot e dagli smoke script).

    ``source_text`` e il messaggio originale: la macro del cibo fuori casa guarda anche quello, nel
    caso l'LLM riformuli la descrizione.
    """
    raw = dict(llm_data)

    raw["account"] = normalize_account(
        (raw.get("account") or ""), set(taxonomy.accounts)
    ) or raw.get("account")
    account_is_default = not raw["account"]
    if account_is_default:
        if not settings.default_account:
            # Messaggio intercettato dall'handler Telegram ("Account non valido...").
            raise ValueError("unsupported account: nessun account indicato")
        raw["account"] = settings.default_account
        log_event(log, "default_account_used", account=settings.default_account)

    # Se l'LLM ha già scelto un'entrata valida e nessuna uscita, non dedurre un outcome dal
    # testo: "rimborso spesa esselunga" contiene "spesa" ma resta un'entrata.
    llm_chose_income = bool(
        canonical_categories(raw.get("income_categories"), set(taxonomy.income_categories))
    ) and not raw.get("outcome_categories")
    raw["outcome_categories"] = (
        None
        if llm_chose_income
        else normalize_outcome(
            raw.get("outcome_categories"),
            raw.get("description", ""),
            set(taxonomy.outcome_categories),
        )
    )

    out_fixed, inc_fixed = enforce_xor_categories(
        description=raw.get("description", ""),
        outcome=raw.get("outcome_categories"),
        income=raw.get("income_categories"),
        allowed_outcome=set(taxonomy.outcome_categories),
        allowed_income=set(taxonomy.income_categories),
    )
    raw["outcome_categories"] = fix_eating_out_macro(
        out_fixed,
        f"{source_text or ''} {raw.get('description') or ''}",
        set(taxonomy.outcome_categories),
    )
    raw["income_categories"] = inc_fixed

    ext = ExtractedTx.model_validate(raw)
    tx = NotionTx.from_extracted(ext)
    if account_is_default:
        tx.account_is_default = True
    return tx


def _apparamento_direction(text: str) -> Literal["income", "outcome"] | None:
    """Direzione dell'apparamento, o None se il testo non ne parla.

    Solleva ValueError quando il testo parla di apparamento ma non indica se i soldi sono
    entrati o usciti (o li indica entrambi).
    """
    if not _APPARAMENT_RE.search(text):
        return None
    incoming = bool(_INCOME_WORD_RE.search(text))
    outgoing = bool(_OUTCOME_WORD_RE.search(text))
    signs = _SIGNED_NUMBER_RE.findall(text)
    incoming = incoming or "+" in signs
    outgoing = outgoing or "-" in signs
    if incoming == outgoing:
        raise ValueError("missing direction: apparamento")
    return "income" if incoming else "outcome"


def _apply_label_rules(
    tx: NotionTx, apparamento_direction: Literal["income", "outcome"] | None
) -> NotionTx:
    """Applica la regola Poker/Apparamento a una transazione estratta dall'LLM.

    Un apparamento con direzione forza il lato corrispondente. Altrimenti ``Poker`` o
    ``Apparamento`` sostituiscono tutte le categorie dello stesso lato. Se la categoria non
    esiste nella tassonomia corrente la transazione resta com'era.
    """
    if apparamento_direction == "income":
        if "Apparamento" in taxonomy.income_categories:
            return tx.model_copy(
                update={"income_categories": ["Apparamento"], "outcome_categories": None}
            )
        return tx
    if apparamento_direction == "outcome":
        if "Apparamento" in taxonomy.outcome_categories:
            return tx.model_copy(
                update={"outcome_categories": ["Apparamento"], "income_categories": None}
            )
        return tx

    for label in _LABEL_CATEGORIES:
        if label in (tx.outcome_categories or []) and label in taxonomy.outcome_categories:
            return tx.model_copy(update={"outcome_categories": [label], "income_categories": None})
        if label in (tx.income_categories or []) and label in taxonomy.income_categories:
            return tx.model_copy(update={"income_categories": [label], "outcome_categories": None})
    return tx


def _should_use_rule_result(result: RuleParseResult, mode: RuleParserMode) -> bool:
    if mode == "balanced":
        return True

    if result.kind == "transfer":
        return True

    if len(result.transactions) != 1:
        return False

    tx = result.transactions[0]
    if tx.income_categories:
        return set(tx.income_categories).issubset(_CONSERVATIVE_INCOME_CATEGORIES)

    if not tx.outcome_categories:
        return False

    details = set(tx.outcome_categories) - _MACRO_CATEGORIES
    return bool(details) and details.issubset(_CONSERVATIVE_OUTCOME_DETAILS)
