#!/usr/bin/env python3
from __future__ import annotations

from app.observability import configure_logging
from app.telegram_bot import build_application  # aggiorna path se diverso

configure_logging()


def main() -> None:
    app = build_application()
    print("Bot in polling…")
    # run_polling è SINCRONO in PTB 22
    app.run_polling(close_loop=False)


if __name__ == "__main__":
    main()
