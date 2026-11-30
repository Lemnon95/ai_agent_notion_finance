from app.taxonomy import Taxonomy, set_taxonomy
from app.telegram_bot import _user_error_message


def test_missing_direction_error_asks_if_money_came_in_or_out() -> None:
    message = _user_error_message(ValueError("missing direction: apparamento"))

    assert "entrati" in message
    assert "usciti" in message
    assert "+5" in message and "-5" in message


def test_existing_error_messages_are_unchanged() -> None:
    set_taxonomy(Taxonomy(accounts=["Hype"], outcome_categories=["Needs"], income_categories=[]))

    assert _user_error_message(ValueError("unsupported account: x")) == (
        "⚠️ Account non valido. Prova a specificare: Hype."
    )
    assert _user_error_message(RuntimeError("boom")) == (
        "❌ Non sono riuscito a registrare. Riprova riformulando."
    )
