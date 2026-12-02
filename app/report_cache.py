# app/report_cache.py
"""
Cache in-process del gateway della riga di stato.

La riga di stato che segue una spesa non deve riaprire ogni volta un ``NotionGateway`` (schema e
titoli di tutte le relation): la cache tiene un gateway aperto per un tempo breve e ricorda solo
cio che cambia raramente, cioe i budget delle categorie e le buste virtuali. Le transazioni del
mese non vengono mai messe in cache: ogni ``query_transactions`` arriva a Notion.

La scadenza e ``STATUS_CACHE_TTL_SECONDS``: passato il tempo, il vecchio gateway viene chiuso, i
budget e le buste in cache vengono scartati e alla chiamata successiva se ne apre uno nuovo. La
cache e thread-safe: un lock e tenuto per tutta la durata di ogni metodo pubblico (anche durante la
lettura da Notion), cosi due righe di stato contemporanee aprono un solo gateway e un gateway non
viene chiuso mentre un altro thread lo sta usando.

``/budget`` e ``/report`` non usano questa cache: aprono un gateway nuovo a ogni comando, perche
devono vedere subito budget e categorie cambiati in Notion.
"""
from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable
from decimal import Decimal
from typing import cast

from .analysis.envelopes import Envelope
from .analysis.errors import InvalidDataError
from .analysis.records import StoredTx
from .month_report_service import ReportGateway, close_gateway

# Scadenza della cache della riga di stato (dieci minuti).
STATUS_CACHE_TTL_SECONDS: float = 600.0


class CachedReportGateway:
    """Gateway del report con gateway, budget e buste riusati entro la scadenza."""

    def __init__(
        self,
        open_gateway: Callable[[], ReportGateway],
        *,
        ttl_seconds: float = STATUS_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._open_gateway = open_gateway
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._gateway: ReportGateway | None = None
        self._opened_at = 0.0
        self._budgets: dict[str, Decimal] | None = None
        self._envelopes: dict[str, list[Envelope]] = {}

    # ---------- interni (chiamati con il lock gia tenuto) ----------

    def _drop(self) -> None:
        """Chiude il gateway (se aperto) e scarta budget e buste in cache."""
        gateway, self._gateway = self._gateway, None
        self._budgets = None
        self._envelopes = {}
        if gateway is not None:
            close_gateway(gateway)

    def _ensure_gateway(self) -> ReportGateway:
        """Gateway aperto e valido, aprendone uno nuovo se scaduto o assente."""
        if self._gateway is not None and self._clock() - self._opened_at >= self._ttl_seconds:
            self._drop()
        if self._gateway is None:
            self._gateway = self._open_gateway()
            self._opened_at = self._clock()
        return self._gateway

    # ---------- protocollo ReportGateway ----------

    def read_category_budgets(self) -> dict[str, Decimal]:
        """Budget delle categorie, in cache fino alla scadenza; sempre una copia."""
        with self._lock:
            try:
                gateway = self._ensure_gateway()
                if self._budgets is None:
                    self._budgets = dict(gateway.read_category_budgets())
                return dict(self._budgets)
            except Exception:
                self._drop()
                raise

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        """Buste di un database, in cache fino alla scadenza; sempre una copia."""
        with self._lock:
            try:
                gateway = self._ensure_gateway()
                if database_id not in self._envelopes:
                    self._envelopes[database_id] = list(gateway.read_envelopes(database_id))
                return list(self._envelopes[database_id])
            except Exception:
                self._drop()
                raise

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        """Transazioni del periodo: sempre delegate a Notion, mai in cache."""
        with self._lock:
            try:
                gateway = self._ensure_gateway()
                return gateway.query_transactions(start, end, include_undated=include_undated)
            except Exception:
                self._drop()
                raise

    def read_transaction(self, page_id: str) -> StoredTx | None:
        """Una transazione letta per id: sempre delegata a Notion, mai in cache."""
        with self._lock:
            try:
                gateway = self._ensure_gateway()
                read = getattr(gateway, "read_transaction", None)
                if not callable(read):
                    raise InvalidDataError("lettura per id non disponibile")
                return cast(StoredTx | None, read(page_id))
            except Exception:
                self._drop()
                raise

    # ---------- chiusura ----------

    def close(self) -> None:
        """Chiude il gateway e scarta la cache; idempotente, il prossimo uso riapre."""
        with self._lock:
            self._drop()
