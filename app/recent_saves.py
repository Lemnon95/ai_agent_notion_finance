# app/recent_saves.py
"""
Memoria in-process delle spese appena salvate, per chat.

Notion puo impiegare qualche istante a rendere visibile una pagina appena creata: due spese
ravvicinate rischiano di non vedersi a vicenda nella riga di stato. Questa memoria tiene per pochi
minuti le coppie (dati salvati, URL) di ogni chat cosi la riga di stato puo aggiungerle alle righe
lette da Notion. Logica pura: nessun I/O, nessuna chiamata a Notion, Telegram o LLM.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterable

from .models import NotionTx

# Le voci scadono dopo cinque minuti; oltre cinquanta per chat si tengono le piu recenti.
RECENT_SAVES_TTL_SECONDS: float = 300.0
RECENT_SAVES_MAX_PER_CHAT: int = 50

# (dati salvati, url, istante di inserimento)
_Entry = tuple[NotionTx, str, float]


class RecentSaves:
    """Coppie (``NotionTx``, URL) salvate di recente, per chat, con scadenza e limite."""

    def __init__(
        self,
        *,
        ttl_seconds: float = RECENT_SAVES_TTL_SECONDS,
        max_per_chat: int = RECENT_SAVES_MAX_PER_CHAT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_per_chat = max_per_chat
        self._clock = clock
        # chat -> {url -> (NotionTx, url, istante)}: il dict conserva l'ordine di inserimento.
        self._by_chat: dict[int | None, dict[str, _Entry]] = {}

    def _purge(self, now: float) -> None:
        """Elimina le voci scadute in tutte le chat e le chat rimaste vuote."""
        for chat_id in list(self._by_chat):
            entries = self._by_chat[chat_id]
            for url in [url for url, (_, _, at) in entries.items() if now - at > self._ttl_seconds]:
                del entries[url]
            if not entries:
                del self._by_chat[chat_id]

    def add(self, chat_id: int | None, saved: Iterable[tuple[NotionTx, str]]) -> None:
        """Ricorda le coppie salvate adesso; un URL gia presente viene sostituito e va in fondo."""
        now = self._clock()
        self._purge(now)
        entries = list(saved)
        if not entries:
            return
        bucket = self._by_chat.setdefault(chat_id, {})
        for tx, url in entries:
            bucket.pop(url, None)
            bucket[url] = (tx, url, now)
        while len(bucket) > self._max_per_chat:
            del bucket[next(iter(bucket))]

    def remove_urls(self, urls: Iterable[str]) -> None:
        """Dimentica gli URL indicati in tutte le chat."""
        to_remove = set(urls)
        for chat_id in list(self._by_chat):
            entries = self._by_chat[chat_id]
            for url in to_remove:
                entries.pop(url, None)
            if not entries:
                del self._by_chat[chat_id]

    def others(self, chat_id: int | None, exclude_url: str) -> list[tuple[NotionTx, str]]:
        """Coppie non scadute della chat, in ordine di inserimento, senza ``exclude_url``."""
        now = self._clock()
        self._purge(now)
        return [
            (tx, url)
            for url, (tx, _, _) in self._by_chat.get(chat_id, {}).items()
            if url != exclude_url
        ]

    def __len__(self) -> int:
        return sum(len(entries) for entries in self._by_chat.values())
