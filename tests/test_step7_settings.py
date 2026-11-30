"""Passo 7: utenti autorizzati, log senza token, mese valido per month_check (dati inventati)."""

import importlib
import logging

import pytest
from pydantic import ValidationError

from app.observability import configure_logging
from app.settings import Settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", frozenset()),
        ("123", frozenset({123})),
        (" 123 , 456 ", frozenset({123, 456})),
        ("123,", frozenset({123})),
    ],
)
def test_allowed_user_ids_from_env(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: frozenset[int]
) -> None:
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", raw)

    assert Settings(_env_file=None).telegram_allowed_user_ids == expected


def test_allowed_user_ids_default_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_ALLOWED_USER_IDS", raising=False)

    assert Settings(_env_file=None).telegram_allowed_user_ids == frozenset()


@pytest.mark.parametrize("raw", ["abc", "12;34", "1.5"])
def test_invalid_allowed_user_ids_are_rejected(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", raw)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_configure_logging_silences_http_request_urls() -> None:
    configure_logging()

    # httpx registra a INFO l'URL completo, che per Telegram contiene il token del bot.
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING


@pytest.mark.parametrize("month", ["0001-01", "1999-12", "2101-01"])
def test_month_check_rejects_years_out_of_range(month: str) -> None:
    month_check = importlib.import_module("scripts.month_check")

    with pytest.raises(SystemExit) as exc_info:
        month_check.main(["--month", month, "--today", "2026-03-20"])

    assert exc_info.value.code == 2


@pytest.mark.parametrize("today", ["0001-01-01", "9999-12-31"])
def test_month_check_rejects_today_out_of_range_without_month(today: str) -> None:
    month_check = importlib.import_module("scripts.month_check")

    with pytest.raises(SystemExit) as exc_info:
        month_check.main(["--today", today])

    assert exc_info.value.code == 2
