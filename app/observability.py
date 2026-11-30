from __future__ import annotations

import json
import logging
from typing import Any


def log_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    """Log strutturato minimale, senza dipendere da librerie esterne."""
    payload = json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str)
    logger.info("event=%s %s", event, payload)


def configure_logging(level: int = logging.INFO) -> None:
    """
    Configura i log del bot.

    ``httpx`` e ``httpcore`` registrano a INFO l'URL completo di ogni richiesta, e gli URL della
    Bot API di Telegram contengono il token: restano a WARNING.
    """
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
