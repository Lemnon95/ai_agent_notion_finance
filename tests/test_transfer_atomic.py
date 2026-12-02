"""Trasferimenti a due righe: se una scrittura dopo la prima fallisce, niente righe orfane.

Gateway finto con scritture e archiviazioni che falliscono a comando: nessuna chiamata reale.
Importi e conti inventati.
"""

import asyncio
import datetime as dt
import time
from decimal import Decimal
from typing import Any, cast

import httpx
import pytest
from notion_client.errors import APIErrorCode, APIResponseError, RequestTimeoutError
from pytest import MonkeyPatch

from app.finance_service import (
    FinanceService,
    SavedTransaction,
    TransferIncompleteError,
    TransferRolledBackError,
)
from app.idempotency import IdempotencyStore
from app.models import NotionTx
from app.notion_gateway import NotionGateway, UncertainWriteError
from app.rule_parser import RuleParseResult, parse_with_rules
from app.settings import settings
from app.taxonomy import Taxonomy, set_taxonomy
from app.telegram_bot import TRANSFER_ROLLED_BACK_TEXT, _user_error_message

TRANSFER = "prelievo 100€ da Hype"
THREE_LINES = "piano di prova a tre righe"


def _taxonomy() -> Taxonomy:
    return Taxonomy(
        accounts=["Hype", "Contanti", "Conto Prova"],
        outcome_categories=["Needs", "Prelievo", "Barbiere"],
        income_categories=["Salary", "Prelievo"],
    )


def _url(n: int) -> str:
    return f"https://notion.test/pagina-{n}"


class FlakyGateway:
    """Registra ogni chiamata; la scrittura numero N o l'archiviazione di un URL fallisce.

    ``uncertain_save_at``: la scrittura numero N solleva ``UncertainWriteError`` (Notion potrebbe
    averla eseguita). ``trashed``: pagine che l'utente ha cestinato a mano in Notion.
    """

    def __init__(
        self,
        fail_save_at: set[int] | None = None,
        fail_archive: set[str] | None = None,
        uncertain_save_at: set[int] | None = None,
    ) -> None:
        self.fail_save_at = set() if fail_save_at is None else fail_save_at
        self.fail_archive = set() if fail_archive is None else fail_archive
        self.uncertain_save_at = set() if uncertain_save_at is None else uncertain_save_at
        self.save_calls = 0
        self.saved: list[str] = []
        self.archive_calls: list[str] = []
        self.archived: list[str] = []
        self.trashed: set[str] = set()
        self.fail_trash_check = False
        self.trash_checks: list[str] = []

    def save_transaction(self, tx: NotionTx) -> str:
        self.save_calls += 1
        if self.save_calls in self.fail_save_at:
            raise RuntimeError("notion giu")
        if self.save_calls in self.uncertain_save_at:
            raise UncertainWriteError("timeout")
        url = _url(self.save_calls)
        self.saved.append(url)
        return url

    def archive_page(self, url: str) -> None:
        self.archive_calls.append(url)
        if url in self.fail_archive:
            raise RuntimeError("archiviazione giu")
        self.archived.append(url)

    def is_page_trashed(self, url: str) -> bool:
        self.trash_checks.append(url)
        if self.fail_trash_check:
            raise RuntimeError("lettura giu")
        return url in self.trashed or url in self.archived


def _tx(account: str, *, outcome: bool) -> NotionTx:
    return NotionTx(
        description="movimento di prova",
        amount=Decimal("30"),
        date=dt.date(2026, 11, 10),
        account=account,
        outcome_categories=["Prelievo"] if outcome else None,
        income_categories=None if outcome else ["Prelievo"],
    )


@pytest.fixture
def service_for(monkeypatch: MonkeyPatch) -> Any:
    set_taxonomy(_taxonomy())
    monkeypatch.setattr(settings, "rule_parser_mode", "conservative")

    # Il parser vero produce al massimo due righe: per l'ordine inverso serve un piano a tre.
    def parse(text: str, *args: Any, **kwargs: Any) -> RuleParseResult | None:
        if text == THREE_LINES:
            return RuleParseResult(
                transactions=[
                    _tx("Hype", outcome=True),
                    _tx("Contanti", outcome=False),
                    _tx("Conto Prova", outcome=False),
                ],
                kind="transfer",
            )
        return parse_with_rules(text, *args, **kwargs)

    monkeypatch.setattr("app.finance_service.parse_with_rules", parse)

    async def fake_extract(self: FinanceService, text: str) -> NotionTx:
        return NotionTx(
            description=text,
            amount=Decimal("18"),
            date=dt.date(2026, 11, 10),
            account="Contanti",
            outcome_categories=["Barbiere"],
        )

    monkeypatch.setattr(FinanceService, "_extract_with_llm", fake_extract)

    def make(gateway: FlakyGateway, ttl: float = 60.0) -> FinanceService:
        return FinanceService(
            gateway=cast(Any, gateway), idempotency=IdempotencyStore(ttl_seconds=ttl)
        )

    return make


def _run(service: FinanceService, text: str, chat_id: int = 7) -> Any:
    return asyncio.run(service.process_text(text, chat_id=chat_id))


# --- seconda scrittura fallita, archiviazione riuscita ----------------------------------------


def test_second_write_failure_archives_first_page_and_nothing_is_left(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2})
    service = service_for(gateway)

    with pytest.raises(TransferRolledBackError):
        _run(service, TRANSFER)

    assert gateway.saved == [_url(1)]
    assert gateway.archived == [_url(1)]
    # Niente da annullare: la registrazione non esiste piu.
    assert asyncio.run(service.undo_last(7)) == []


def test_retry_after_rollback_saves_the_whole_transfer_again(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2})
    service = service_for(gateway)
    with pytest.raises(TransferRolledBackError):
        _run(service, TRANSFER)

    result = _run(service, TRANSFER)

    assert not result.duplicate
    assert [saved.url for saved in result.saved] == [_url(3), _url(4)]
    assert [(saved.tx.account, saved.kind) for saved in result.saved] == [
        ("Hype", "outcome"),
        ("Contanti", "income"),
    ]
    assert gateway.archived == [_url(1)]


def test_rollback_archives_in_reverse_order_only_pages_of_the_current_plan(
    service_for: Any,
) -> None:
    gateway = FlakyGateway(fail_save_at={5})
    service = service_for(gateway)
    earlier = _run(service, TRANSFER)  # pagine 1 e 2, di un altro piano
    assert [saved.url for saved in earlier.saved] == [_url(1), _url(2)]

    with pytest.raises(TransferRolledBackError):
        _run(service, THREE_LINES)  # pagine 3 e 4, la terza scrittura fallisce

    assert gateway.archive_calls == [_url(4), _url(3)]
    # /annulla tocca ancora il piano precedente, riuscito.
    assert [saved.url for saved in asyncio.run(service.undo_last(7))] == [_url(1), _url(2)]


def test_rolled_back_error_keeps_the_original_cause(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2})
    service = service_for(gateway)

    with pytest.raises(TransferRolledBackError) as info:
        _run(service, TRANSFER)

    assert isinstance(info.value.__cause__, RuntimeError)


# --- archiviazione fallita -----------------------------------------------------------------


def test_archive_failure_reports_leftover_pages(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, TRANSFER)

    assert not info.value.repeated
    assert [saved.url for saved in info.value.leftover] == [_url(1)]
    assert [(saved.tx.account, saved.kind) for saved in info.value.leftover] == [
        ("Hype", "outcome")
    ]


def test_retry_after_archive_failure_does_not_create_duplicates(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, TRANSFER)

    assert info.value.repeated
    assert [saved.url for saved in info.value.leftover] == [_url(1)]
    assert gateway.save_calls == 2


def test_incomplete_transfer_is_remembered_beyond_the_idempotency_window(
    service_for: Any, monkeypatch: MonkeyPatch
) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway, ttl=60.0)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)

    later = time.monotonic() + 1_000_000
    monkeypatch.setattr("app.idempotency.time.monotonic", lambda: later)

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, TRANSFER)

    assert info.value.repeated
    assert gateway.save_calls == 2


def test_partial_archive_failure_keeps_only_unarchived_pages(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={3}, fail_archive={_url(2)})
    service = service_for(gateway)

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, THREE_LINES)

    # Ordine inverso, e un fallimento non ferma l'archiviazione delle altre pagine.
    assert gateway.archive_calls == [_url(2), _url(1)]
    assert gateway.archived == [_url(1)]
    assert [saved.url for saved in info.value.leftover] == [_url(2)]


def test_undo_after_incomplete_transfer_archives_leftover_and_allows_resending(
    service_for: Any,
) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)
    gateway.fail_archive.clear()

    undone = asyncio.run(service.undo_last(7))

    assert [saved.url for saved in undone] == [_url(1)]
    assert gateway.archived == [_url(1)]
    again = _run(service, TRANSFER)
    assert not again.duplicate
    assert [saved.url for saved in again.saved] == [_url(3), _url(4)]


def test_retry_of_incomplete_transfer_does_not_steal_undo(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)
    other = _run(service, "barbiere 18 euro contanti")  # pagina 3, nel frattempo
    assert [saved.url for saved in other.saved] == [_url(3)]

    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)  # nuovo tentativo respinto

    # /annulla resta sulla spesa registrata per ultima.
    assert [saved.url for saved in asyncio.run(service.undo_last(7))] == [_url(3)]


def test_incomplete_transfer_in_another_chat_does_not_block_this_chat(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER, chat_id=7)

    result = _run(service, TRANSFER, chat_id=8)

    assert not result.duplicate
    assert [saved.url for saved in result.saved] == [_url(3), _url(4)]


# --- casi invariati ------------------------------------------------------------------------


def test_first_write_failure_keeps_the_original_error_and_archives_nothing(
    service_for: Any,
) -> None:
    gateway = FlakyGateway(fail_save_at={1})
    service = service_for(gateway)

    with pytest.raises(RuntimeError) as info:
        _run(service, TRANSFER)

    assert not isinstance(info.value, TransferRolledBackError | TransferIncompleteError)
    assert gateway.archive_calls == []
    # Nessun ricordo del tentativo: riprovando si salva normalmente.
    result = _run(service, TRANSFER)
    assert not result.duplicate
    assert [saved.url for saved in result.saved] == [_url(2), _url(3)]


def test_single_expense_failure_is_unchanged(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={1})
    service = service_for(gateway)

    with pytest.raises(RuntimeError) as info:
        _run(service, "barbiere 18 euro contanti")

    assert not isinstance(info.value, TransferRolledBackError | TransferIncompleteError)
    assert gateway.archive_calls == []


def test_successful_transfer_is_unchanged(service_for: Any) -> None:
    gateway = FlakyGateway()
    service = service_for(gateway)

    result = _run(service, TRANSFER)
    retry = _run(service, TRANSFER)

    assert result.plan_kind == "transfer" and not result.duplicate
    assert [saved.url for saved in result.saved] == [_url(1), _url(2)]
    assert retry.duplicate
    assert gateway.save_calls == 2
    assert gateway.archive_calls == []


# --- messaggi all'utente -------------------------------------------------------------------


def _saved(url: str) -> SavedTransaction:
    return SavedTransaction(tx=_tx("Hype", outcome=True), url=url, kind="outcome")


def test_rolled_back_message_says_nothing_was_saved() -> None:
    assert _user_error_message(TransferRolledBackError()) == TRANSFER_ROLLED_BACK_TEXT
    assert (
        "Non sono riuscito a salvare il trasferimento: non ho salvato niente, riprova."
        in TRANSFER_ROLLED_BACK_TEXT
    )


def test_incomplete_message_lists_pages_to_delete_by_hand() -> None:
    leftover = [_saved(_url(1)), _saved(_url(2))]

    message = _user_error_message(TransferIncompleteError(leftover))

    assert _url(1) in message and _url(2) in message
    assert "a mano" in message
    assert "/annulla" in message
    assert "non ho salvato niente" not in message


def test_repeated_incomplete_message_says_the_transfer_is_incomplete() -> None:
    leftover = [_saved(_url(1))]

    first = _user_error_message(TransferIncompleteError(leftover))
    repeated = _user_error_message(TransferIncompleteError(leftover, repeated=True))

    assert "incompleto" in repeated
    assert _url(1) in repeated and "a mano" in repeated
    assert repeated != first


# --- review: esito incerto, giorno dopo, cancellazione a mano ------------------------------


def test_uncertain_second_write_is_reported_not_called_nothing_saved(service_for: Any) -> None:
    gateway = FlakyGateway(uncertain_save_at={2})
    service = service_for(gateway)

    with pytest.raises(TransferRolledBackError) as info:
        _run(service, TRANSFER)

    assert gateway.archived == [_url(1)]
    assert info.value.uncertain is not None
    assert info.value.uncertain.account == "Contanti"
    assert isinstance(info.value.__cause__, UncertainWriteError)


def test_certain_rollback_has_no_uncertain_row(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2})
    service = service_for(gateway)

    with pytest.raises(TransferRolledBackError) as info:
        _run(service, TRANSFER)

    assert info.value.uncertain is None


def test_uncertain_write_with_failed_archive_reports_both(service_for: Any) -> None:
    gateway = FlakyGateway(uncertain_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, TRANSFER)

    assert [saved.url for saved in info.value.leftover] == [_url(1)]
    assert info.value.uncertain is not None
    assert info.value.uncertain.account == "Contanti"


def test_same_text_on_another_day_is_still_blocked(
    service_for: Any, monkeypatch: MonkeyPatch
) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    day = [dt.date(2026, 11, 10)]

    def parse(text: str, *args: Any, **kwargs: Any) -> RuleParseResult:
        txs = [_tx("Hype", outcome=True), _tx("Contanti", outcome=False)]
        return RuleParseResult(
            transactions=[tx.model_copy(update={"date": day[0]}) for tx in txs], kind="transfer"
        )

    monkeypatch.setattr("app.finance_service.parse_with_rules", parse)
    with pytest.raises(TransferIncompleteError):
        _run(service, "prelievo 30 da Hype")

    day[0] = dt.date(2026, 11, 11)  # dopo mezzanotte: stessa frase, piano con un'altra data
    with pytest.raises(TransferIncompleteError) as info:
        _run(service, "  Prelievo 30   da hype ")

    assert info.value.repeated
    assert [saved.url for saved in info.value.leftover] == [_url(1)]
    assert gateway.save_calls == 2


def test_pages_trashed_by_hand_unblock_the_retry(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)
    gateway.trashed.add(_url(1))  # l'utente la cestina a mano in Notion

    result = _run(service, TRANSFER)

    assert not result.duplicate
    assert [saved.url for saved in result.saved] == [_url(3), _url(4)]
    assert gateway.trash_checks == [_url(1)]
    assert gateway.archive_calls == [_url(1)]  # nessuna nuova archiviazione


def test_failed_trash_check_keeps_the_retry_blocked(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)
    gateway.trashed.add(_url(1))
    gateway.fail_trash_check = True

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, TRANSFER)

    assert info.value.repeated
    assert gateway.save_calls == 2


def test_partially_trashed_leftover_keeps_the_retry_blocked(service_for: Any) -> None:
    gateway = FlakyGateway(fail_save_at={3}, fail_archive={_url(1), _url(2)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, THREE_LINES)
    gateway.trashed.add(_url(2))

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, THREE_LINES)

    assert [saved.url for saved in info.value.leftover] == [_url(1), _url(2)]
    assert gateway.save_calls == 3


def test_uncertain_rollback_message_names_the_row_to_check() -> None:
    uncertain = _tx("Contanti", outcome=False)

    message = _user_error_message(TransferRolledBackError(uncertain=uncertain))

    assert "non ho salvato niente" not in message
    assert "Contanti" in message and "30,00€" in message
    assert "Notion" in message and "a mano" in message


def test_uncertain_incomplete_message_lists_pages_and_the_row_to_check() -> None:
    uncertain = _tx("Contanti", outcome=False)

    message = _user_error_message(TransferIncompleteError([_saved(_url(1))], uncertain=uncertain))

    assert _url(1) in message
    assert "Contanti" in message and "30,00€" in message


def test_repeated_incomplete_message_points_to_notion_not_to_undo() -> None:
    message = _user_error_message(TransferIncompleteError([_saved(_url(1))], repeated=True))

    assert "/annulla" not in message
    assert "a mano" in message and _url(1) in message


# --- gateway: esito certo o incerto della creazione, pagina nel cestino ---------------------


class _Pages:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.retrieved: list[str] = []

    def create(self, **kwargs: Any) -> dict[str, Any]:
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return cast(dict[str, Any], self.outcome)

    def retrieve(self, page_id: str) -> dict[str, Any]:
        self.retrieved.append(page_id)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return cast(dict[str, Any], self.outcome)


def _gateway_with(monkeypatch: MonkeyPatch, outcome: Any) -> NotionGateway:
    monkeypatch.setattr(NotionGateway, "_db_properties", lambda self: {})
    monkeypatch.setattr(
        NotionGateway, "_resolve_relation_ids", lambda self, prop, names: [{"id": "rel"}]
    )

    class _Client:
        def __init__(self, auth: str) -> None:
            self.pages = _Pages(outcome)

    monkeypatch.setattr("app.notion_gateway.Client", _Client)
    return NotionGateway()


def _http_error(status: int) -> APIResponseError:
    request = httpx.Request("POST", "https://api.notion.test/v1/pages")
    response = httpx.Response(status, request=request)
    return APIResponseError(response, "errore di prova", APIErrorCode.ValidationError)


@pytest.mark.parametrize(
    "error",
    [
        _http_error(400),
        _http_error(404),
        _http_error(409),
        _http_error(429),
        httpx.ConnectError("nessuna connessione"),
    ],
)
def test_certain_create_failures_keep_their_type(monkeypatch: MonkeyPatch, error: Any) -> None:
    gateway = _gateway_with(monkeypatch, error)

    with pytest.raises(type(error)) as info:
        gateway.save_transaction(_tx("Hype", outcome=True))

    assert not isinstance(info.value, UncertainWriteError)


@pytest.mark.parametrize(
    "error",
    [
        RequestTimeoutError(),
        httpx.ReadTimeout("lettura scaduta"),
        httpx.RemoteProtocolError("connessione chiusa"),
        _http_error(500),
        _http_error(502),
        _http_error(503),
    ],
)
def test_uncertain_create_failures_become_uncertain_write_error(
    monkeypatch: MonkeyPatch, error: Any
) -> None:
    gateway = _gateway_with(monkeypatch, error)

    with pytest.raises(UncertainWriteError) as info:
        gateway.save_transaction(_tx("Hype", outcome=True))

    assert info.value.__cause__ is error


def test_unreadable_create_response_is_uncertain(monkeypatch: MonkeyPatch) -> None:
    gateway = _gateway_with(monkeypatch, {"object": "page"})

    with pytest.raises(UncertainWriteError):
        gateway.save_transaction(_tx("Hype", outcome=True))


PAGE_ID = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ({"id": PAGE_ID, "archived": True, "in_trash": False}, True),
        ({"id": PAGE_ID, "archived": False, "in_trash": True}, True),
        ({"id": PAGE_ID, "in_trash": True}, True),
        ({"id": PAGE_ID, "archived": False, "in_trash": False}, False),
        ({"id": PAGE_ID}, False),
    ],
)
def test_is_page_trashed_reads_the_page(
    monkeypatch: MonkeyPatch, page: dict[str, Any], expected: bool
) -> None:
    gateway = _gateway_with(monkeypatch, page)

    assert gateway.is_page_trashed(f"https://www.notion.so/Prova-{PAGE_ID}") is expected
    assert cast(Any, gateway.client).pages.retrieved == [PAGE_ID]


def test_is_page_trashed_propagates_read_errors(monkeypatch: MonkeyPatch) -> None:
    gateway = _gateway_with(monkeypatch, _http_error(404))

    with pytest.raises(APIResponseError):
        gateway.is_page_trashed(f"https://www.notion.so/Prova-{PAGE_ID}")


# --- ricontrollo: esiti incerti residui ----------------------------------------------------


@pytest.mark.parametrize("response", [None, [], "pagina", {"url": "", "id": ""}, {"id": 7}])
def test_malformed_create_response_is_uncertain(monkeypatch: MonkeyPatch, response: Any) -> None:
    gateway = _gateway_with(monkeypatch, {})
    cast(Any, gateway.client).pages.outcome = response

    with pytest.raises(UncertainWriteError):
        gateway.save_transaction(_tx("Hype", outcome=True))


def test_empty_url_falls_back_to_the_page_id(monkeypatch: MonkeyPatch) -> None:
    gateway = _gateway_with(monkeypatch, {"url": "", "id": PAGE_ID})

    assert gateway.save_transaction(_tx("Hype", outcome=True)) == (
        f"https://www.notion.so/{PAGE_ID}"
    )


@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_is_page_trashed_wants_real_booleans(monkeypatch: MonkeyPatch, value: Any) -> None:
    gateway = _gateway_with(monkeypatch, {"id": PAGE_ID, "archived": value, "in_trash": value})

    assert gateway.is_page_trashed(f"https://www.notion.so/Prova-{PAGE_ID}") is False


def test_uncertain_first_write_tells_to_check_notion() -> None:
    message = _user_error_message(UncertainWriteError("timeout"))

    assert "Notion" in message
    assert "Riprova riformulando" not in message


def test_uncertain_first_write_of_a_transfer_keeps_its_error(service_for: Any) -> None:
    gateway = FlakyGateway(uncertain_save_at={1})
    service = service_for(gateway)

    with pytest.raises(UncertainWriteError):
        _run(service, TRANSFER)

    assert gateway.archive_calls == []


def test_retry_of_incomplete_transfer_keeps_the_uncertain_row(service_for: Any) -> None:
    gateway = FlakyGateway(uncertain_save_at={2}, fail_archive={_url(1)})
    service = service_for(gateway)
    with pytest.raises(TransferIncompleteError):
        _run(service, TRANSFER)

    with pytest.raises(TransferIncompleteError) as info:
        _run(service, TRANSFER)

    assert info.value.repeated
    assert info.value.uncertain is not None
    assert info.value.uncertain.account == "Contanti"
