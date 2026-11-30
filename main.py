# main.py
from app.observability import configure_logging
from app.telegram_bot import build_application

configure_logging()


def main() -> None:
    app = build_application()
    app.run_polling()


if __name__ == "__main__":
    main()
