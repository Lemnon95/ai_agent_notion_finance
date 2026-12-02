"""Blocco envelope-command, correzioni della review Codex (dati inventati).

- P1: la riga di stato verifica per id in Notion la spesa appena salvata e le spese recenti che la
  query per data non restituisce, prima di usare la copia locale.
- P2: ``/accantonamenti`` non mostra saldi "completi" se una riga non valida puo toccare una busta.
- P2: la versione Notion della spesa deve essere ancora una spesa normale (non trasferimento ne
  legacy) per dire "dopo questo pagamento".
"""

import dataclasses
import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from pytest import MonkeyPatch

from app import notion_gateway
from app.analysis.envelopes import Envelope
from app.analysis.ledger import LedgerConfig
from app.analysis.records import StoredTx
from app.envelope_service import EnvelopeOverview, load_envelope_overview
from app.envelope_text import render_envelope_overview
from app.finance_rules import FinanceRules
from app.models import NotionTx
from app.notion_gateway import NotionGateway
from app.report_cache import CachedReportGateway
from app.status_line_service import load_status_text

LEDGER = LedgerConfig(
    transfer_categories=frozenset({"Trasferimento"}),
    legacy_categories=frozenset({"Salvadanaio"}),
    legacy_accounts=frozenset({"Salvadanaio"}),
)
ENV_DB = "fedcba9876543210fedcba9876543210"
CFG = FinanceRules(
    ledger=LEDGER,
    ignore_budget_categories=frozenset(),
    tags={},
    poker_hints=(),
    review_exclude=(),
    rules=(),
    budget_exclusions=(),
    envelopes_database_id=ENV_DB,
)
TODAY = dt.date(2026, 12, 2)

# Quota (160 - 40) / 6 mesi = 20: a oggi 40 + 2 quote = 80.
BOLLO = Envelope(
    page_id="bollo-2",
    name="Bollo auto",
    kind="accantonamento",
    initial_balance=Decimal("40"),
    initial_date=dt.date(2026, 10, 31),
    target_amount=Decimal("160"),
    due_date=dt.date(2027, 4, 30),
    keywords=("bollo auto",),
)
BOLLO_OLD = Envelope(
    page_id="bollo-1",
    name="Bollo auto",
    kind="accantonamento",
    initial_balance=Decimal("0"),
    initial_date=dt.date(2026, 4, 30),
    manual_quota=Decimal("5"),
    keywords=("bollo auto",),
    closed_on=dt.date(2026, 10, 31),
)
BANKROLL = Envelope(
    page_id="bank-1",
    name="Bankroll prova",
    kind="bankroll",
    initial_balance=Decimal("300"),
    initial_date=dt.date(2026, 11, 30),
)
ENVELOPES = [BOLLO, BOLLO_OLD, BANKROLL]


def tx(
    page_id: str,
    amount: str | None,
    date: dt.date | None,
    name: str,
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=None if amount is None else Decimal(amount),
        date=date,
        accounts=("Conto Prova",),
        outcome_categories=outcome,
        income_categories=income,
    )


ROWS = [tx("p-spesa", "40", dt.date(2026, 12, 1), "spesa supermercato", ("Spesa",))]


def _norm(page_id: str) -> str:
    return page_id.replace("-", "").lower()


class FakeGateway:
    def __init__(
        self,
        rows: list[StoredTx],
        pages: dict[str, StoredTx | None] | None = None,
    ) -> None:
        self.rows = rows
        # Pagine lette per id: valore None = pagina nel cestino.
        self.pages = {_norm(k): v for k, v in (pages or {}).items()}
        self.calls: list[tuple[Any, ...]] = []

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        self.calls.append(("envelopes", database_id))
        return list(ENVELOPES)

    def read_category_budgets(self) -> dict[str, Decimal]:
        self.calls.append(("budgets",))
        return {}

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        self.calls.append(("query", start, end, include_undated))
        if include_undated:
            return []
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]

    def read_transaction(self, page_id: str) -> StoredTx | None:
        self.calls.append(("page", _norm(page_id)))
        return self.pages.get(_norm(page_id))


class NoPageGateway(FakeGateway):
    """Gateway senza lettura per id: la copia locale non e verificabile."""

    read_transaction = None  # type: ignore[assignment]


SAVED_ID = "0123456789abcdef0123456789abcdef"
SAVED_URL = f"https://www.notion.so/Bollo-{SAVED_ID}"
RECENT_ID = "abcdefabcdefabcdefabcdefabcdef12"
RECENT_URL = f"https://www.notion.so/Bollo-{RECENT_ID}"


def notion_tx(description: str, amount: str, date: dt.date = TODAY) -> NotionTx:
    return NotionTx(
        description=description,
        amount=Decimal(amount),
        date=date,
        account="Conto Prova",
        outcome_categories=["Auto"],
    )


PAYMENT = notion_tx("bollo auto", "50")
SAVED_IN_NOTION = tx(SAVED_ID, "50", TODAY, "bollo auto", ("Auto",))
RECENT = notion_tx("bollo auto saldo", "15", dt.date(2026, 12, 1))
RECENT_IN_NOTION = tx(RECENT_ID, "15", dt.date(2026, 12, 1), "bollo auto saldo", ("Auto",))


def _status(
    gateway: FakeGateway, *, recent: list[tuple[NotionTx, str]] | None = None
) -> str | None:
    errors: list[Exception] = []
    return load_status_text(
        lambda: gateway,
        lambda: CFG,
        PAYMENT,
        SAVED_URL,
        today=TODAY,
        recent=recent or [],
        on_error=errors.append,
    )


# --- P1: verifica per id delle pagine che la query non restituisce ---------------------------


def test_saved_page_missing_from_the_query_is_read_by_id() -> None:
    gateway = FakeGateway(ROWS, {SAVED_ID: SAVED_IN_NOTION})

    assert _status(gateway) == "✉️ Bollo auto: saldo 30,00€ dopo questo pagamento"
    assert ("page", SAVED_ID) in gateway.calls


def test_saved_page_read_by_id_wins_over_the_local_copy() -> None:
    edited = dataclasses.replace(SAVED_IN_NOTION, amount=Decimal("70"))

    assert _status(FakeGateway(ROWS, {SAVED_ID: edited})) == (
        "✉️ Bollo auto: saldo 10,00€ dopo questo pagamento"
    )


@pytest.mark.parametrize(
    "notion_version",
    [
        None,  # cestinata
        dataclasses.replace(SAVED_IN_NOTION, date=dt.date(2026, 10, 20)),  # prima del ciclo
        dataclasses.replace(SAVED_IN_NOTION, date=None),  # data cancellata
    ],
)
def test_saved_page_trashed_or_moved_out_of_the_window_gives_no_status(
    notion_version: StoredTx | None,
) -> None:
    assert _status(FakeGateway(ROWS, {SAVED_ID: notion_version})) is None


def test_without_a_lookup_by_id_the_local_copy_is_not_trusted() -> None:
    assert _status(NoPageGateway(ROWS)) is None


def test_recent_page_missing_from_the_query_is_read_by_id() -> None:
    gateway = FakeGateway(ROWS, {SAVED_ID: SAVED_IN_NOTION, RECENT_ID: RECENT_IN_NOTION})

    text = _status(gateway, recent=[(RECENT, RECENT_URL)])

    assert text == "✉️ Bollo auto: saldo 15,00€ dopo questo pagamento"
    assert ("page", RECENT_ID) in gateway.calls


@pytest.mark.parametrize(
    "notion_version",
    [
        None,  # cestinata a mano
        dataclasses.replace(RECENT_IN_NOTION, date=dt.date(2026, 10, 1)),  # spostata prima
        dataclasses.replace(RECENT_IN_NOTION, date=None),  # data cancellata
    ],
)
def test_recent_page_trashed_or_moved_is_not_counted(notion_version: StoredTx | None) -> None:
    gateway = FakeGateway(ROWS, {SAVED_ID: SAVED_IN_NOTION, RECENT_ID: notion_version})

    text = _status(gateway, recent=[(RECENT, RECENT_URL)])

    assert text == "✉️ Bollo auto: saldo 30,00€ dopo questo pagamento"


def test_recent_page_read_by_id_uses_the_notion_amount() -> None:
    edited = dataclasses.replace(RECENT_IN_NOTION, amount=Decimal("5"))
    gateway = FakeGateway(ROWS, {SAVED_ID: SAVED_IN_NOTION, RECENT_ID: edited})

    text = _status(gateway, recent=[(RECENT, RECENT_URL)])

    assert text == "✉️ Bollo auto: saldo 25,00€ dopo questo pagamento"


def test_pages_already_in_the_query_are_not_read_again() -> None:
    gateway = FakeGateway([*ROWS, SAVED_IN_NOTION, RECENT_IN_NOTION])

    text = _status(gateway, recent=[(RECENT, RECENT_URL)])

    assert text == "✉️ Bollo auto: saldo 15,00€ dopo questo pagamento"
    assert not [call for call in gateway.calls if call[0] == "page"]


# --- P2: la versione Notion deve essere ancora una spesa normale -----------------------------


@pytest.mark.parametrize("category", ["Trasferimento", "Salvadanaio"])
@pytest.mark.parametrize("source", ["query", "page"])
def test_saved_page_recategorized_as_transfer_or_legacy_gives_no_status(
    category: str, source: str
) -> None:
    changed = dataclasses.replace(SAVED_IN_NOTION, outcome_categories=(category,))
    if source == "query":
        gateway = FakeGateway([*ROWS, changed])
    else:
        gateway = FakeGateway(ROWS, {SAVED_ID: changed})

    assert _status(gateway) is None


# --- cache della riga di stato --------------------------------------------------------------


def test_cache_reads_pages_by_id_without_caching_them() -> None:
    inner = FakeGateway(ROWS, {SAVED_ID: SAVED_IN_NOTION})
    cache = CachedReportGateway(lambda: inner)

    assert cache.read_transaction(SAVED_ID) == SAVED_IN_NOTION
    assert cache.read_transaction(SAVED_ID) == SAVED_IN_NOTION
    assert inner.calls == [("page", SAVED_ID), ("page", SAVED_ID)]


# --- gateway Notion: lettura per id ---------------------------------------------------------


def _rel(*ids: str) -> dict[str, Any]:
    return {"type": "relation", "relation": [{"id": i} for i in ids], "has_more": False}


def _page(**extra: Any) -> dict[str, Any]:
    page: dict[str, Any] = {
        "id": "01234567-89ab-cdef-0123-456789abcdef",
        "url": "https://notion.test/pagina",
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": "bollo auto"}]},
            "Amount": {"type": "number", "number": 50},
            "Date": {"type": "date", "date": {"start": "2026-12-02"}},
            "Account": _rel("acc-1"),
            "Outcome": _rel("out-1"),
            "Income": _rel(),
        },
    }
    page.update(extra)
    return page


class _Pages:
    def __init__(self, page: dict[str, Any]) -> None:
        self.page = page
        self.retrieved: list[str] = []

    def retrieve(self, page_id: str) -> dict[str, Any]:
        self.retrieved.append(page_id)
        return self.page


def _gateway(monkeypatch: MonkeyPatch, page: dict[str, Any]) -> tuple[NotionGateway, _Pages]:
    pages = _Pages(page)

    class _Client:
        def __init__(self, auth: str) -> None:
            self.pages = pages

        def close(self) -> None:
            pass

    monkeypatch.setattr(notion_gateway, "Client", _Client)
    monkeypatch.setattr(NotionGateway, "_db_properties", lambda self: {})
    monkeypatch.setattr(NotionGateway, "_require_tx_schema", lambda self: None)
    titles = {"acc-1": "Conto Prova", "out-1": "Auto"}
    monkeypatch.setattr(
        NotionGateway,
        "_relation_titles",
        lambda self, prop, ids: ([titles[i] for i in ids], []),
    )
    return NotionGateway(), pages


def test_gateway_reads_one_transaction_by_id(monkeypatch: MonkeyPatch) -> None:
    gateway, pages = _gateway(monkeypatch, _page(archived=False, in_trash=False))

    row = gateway.read_transaction(SAVED_ID)

    assert row is not None
    assert row.name == "bollo auto"
    assert row.amount == Decimal("50")
    assert row.date == TODAY
    assert row.outcome_categories == ("Auto",)
    assert row.accounts == ("Conto Prova",)
    assert pages.retrieved == [SAVED_ID]


@pytest.mark.parametrize("flags", [{"archived": True}, {"in_trash": True}])
def test_gateway_returns_none_for_a_trashed_page(
    monkeypatch: MonkeyPatch, flags: dict[str, bool]
) -> None:
    gateway, _ = _gateway(monkeypatch, _page(**flags))

    assert gateway.read_transaction(SAVED_ID) is None


# --- P2: /accantonamenti con righe non valide che possono toccare una busta ------------------


def _overview(rows: list[StoredTx]) -> EnvelopeOverview:
    return load_envelope_overview(lambda: FakeGateway(rows), CFG, today=TODAY)


@pytest.mark.parametrize(
    "bad",
    [
        tx("p-bad", None, dt.date(2026, 11, 20), "bollo auto"),  # importo e categoria mancanti
        tx("p-bad", None, dt.date(2026, 11, 20), "bollo auto", ("Auto",)),  # importo mancante
        tx("p-bad", "30", dt.date(2026, 11, 20), "bollo auto"),  # senza categoria
        tx("p-bad", "30", dt.date(2026, 11, 20), "bollo auto", ("Auto",), ("Rimborsi",)),  # XOR
        tx("p-bad", None, dt.date(2026, 12, 1), "torneo", ("Poker",)),  # bankroll
        tx("p-bad", "30", dt.date(2026, 12, 1), "torneo", ("Poker",), ("Poker",)),  # bankroll
    ],
)
def test_invalid_row_that_may_touch_an_envelope_makes_the_balances_unknown(
    bad: StoredTx,
) -> None:
    overview = _overview([*ROWS, bad])

    assert overview.problem is not None
    assert overview.problem.kind == "incomplete_data"
    assert [row.page_id for row in overview.problem.rows] == ["p-bad"]
    assert overview.items == ()
    text = render_envelope_overview(overview)
    assert "✅" not in text
    assert "Dati incompleti: 1 movimento non valido o non riconosciuto" in text
    assert f"{bad.date:%d/%m/%Y} — {bad.name} — " in text


@pytest.mark.parametrize(
    "harmless",
    [
        tx("p-ok", None, dt.date(2026, 11, 20), "caffè"),  # nessuna parola chiave
        tx("p-ok", None, dt.date(2026, 10, 20), "bollo auto", ("Auto",)),  # ciclo chiuso
        tx("p-ok", None, dt.date(2026, 11, 29), "torneo", ("Poker",)),  # prima del bankroll
    ],
)
def test_invalid_row_that_cannot_touch_a_running_envelope_is_ignored(harmless: StoredTx) -> None:
    overview = _overview([*ROWS, harmless])

    assert overview.problem is None
    assert [item.envelope.page_id for item in overview.items] == ["bollo-2", "bank-1"]


def test_incomplete_text_names_the_reason_of_each_row() -> None:
    rows = [
        *ROWS,
        tx("p-a", None, dt.date(2026, 11, 20), "bollo auto", ("Auto",)),
        tx("p-b", "30", dt.date(2026, 11, 21), "bollo auto"),
    ]

    text = render_envelope_overview(_overview(rows))

    assert "Dati incompleti: 2 movimenti non validi o non riconosciuti" in text
    assert "20/11/2026 — bollo auto — importo mancante" in text
    assert "21/11/2026 — bollo auto — senza categoria" in text
