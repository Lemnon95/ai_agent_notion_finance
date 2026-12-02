"""Blocco status-speed: cache della riga di stato, spese ravvicinate e minori (dati inventati)."""

import asyncio
import copy
import datetime as dt
import importlib
import threading
import time
from collections.abc import Callable, Coroutine
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import app.telegram_bot as bot
from app import notion_gateway
from app.analysis.envelopes import Envelope
from app.analysis.errors import InvalidDataError
from app.analysis.ledger import LedgerConfig
from app.analysis.records import StoredTx
from app.analysis.rules import Rule, RuleFilter
from app.budget_text import render_budget_status
from app.finance_rules import FinanceRules, load_finance_rules
from app.finance_service import ProcessResult, SavedTransaction
from app.models import NotionTx
from app.month_report_service import load_month_report
from app.notion_gateway import NotionGateway
from app.recent_saves import RECENT_SAVES_MAX_PER_CHAT, RECENT_SAVES_TTL_SECONDS, RecentSaves
from app.report_cache import STATUS_CACHE_TTL_SECONDS, CachedReportGateway
from app.status_line_service import load_status_text

LEDGER = LedgerConfig(
    transfer_categories=frozenset({"Prelievo"}),
    legacy_categories=frozenset(),
    legacy_accounts=frozenset(),
)
TAGS: dict[str, tuple[str, ...]] = {"delivery": ("glovo", "deliveroo")}
CFG = FinanceRules(
    ledger=LEDGER,
    ignore_budget_categories=frozenset(),
    tags=TAGS,
    poker_hints=(),
    review_exclude=(),
    rules=(
        Rule(
            id="delivery",
            name="Delivery",
            type="count_limit",
            limit=Decimal("2"),
            filter=RuleFilter(tags_any=frozenset({"delivery"})),
        ),
    ),
    budget_exclusions=(),
)
BUDGETS = {"Eating Out": Decimal("100")}
NOV = dt.date(2026, 11, 20)
ID1 = "11111111111111111111111111111111"
ID2 = "22222222222222222222222222222222"
URL1 = f"https://www.notion.so/Glovo-{ID1}"
URL2 = f"https://www.notion.so/Deliveroo-{ID2}"
ENVELOPE = Envelope(
    page_id="env-1",
    name="Busta prova",
    kind="accantonamento",
    initial_balance=Decimal("0"),
    initial_date=dt.date(2026, 10, 31),
    manual_quota=Decimal("10"),
    keywords=("busta prova",),
)


def stored(
    page_id: str, amount: str, date: dt.date, name: str, *outcome: str, account: str = "Conto"
) -> StoredTx:
    return StoredTx(
        page_id=page_id,
        name=name,
        amount=Decimal(amount),
        date=date,
        accounts=(account,),
        outcome_categories=outcome,
    )


def ntx(description: str, amount: str, date: dt.date = NOV, *outcome: str) -> NotionTx:
    return NotionTx(
        description=description,
        amount=Decimal(amount),
        date=date,
        account="Conto",
        outcome_categories=list(outcome or ("Eating Out",)),
    )


NOTION_ROWS = [stored("a1", "30", dt.date(2026, 11, 3), "glovo pranzo", "Eating Out")]
FIRST = ntx("glovo cena", "22")
SECOND = ntx("deliveroo pranzo", "10")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeGateway:
    """Gateway del report finto con contatori e ``close``."""

    def __init__(
        self,
        rows: list[StoredTx] | None = None,
        *,
        fail_on: str | None = None,
        budgets: dict[str, Decimal] | None = None,
    ) -> None:
        self.rows = list(NOTION_ROWS if rows is None else rows)
        self.fail_on = fail_on
        self.budgets = dict(BUDGETS if budgets is None else budgets)
        self.calls: list[str] = []
        self.closed = 0
        self.on_query: Callable[[], None] | None = None

    def read_category_budgets(self) -> dict[str, Decimal]:
        self.calls.append("budgets")
        if self.fail_on == "budgets":
            raise ConnectionError("token=segreto-123")
        return dict(self.budgets)

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        self.calls.append(f"envelopes:{database_id}")
        if self.fail_on == "envelopes":
            raise ConnectionError("token=segreto-123")
        return [ENVELOPE]

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        self.calls.append("query")
        if self.on_query is not None:
            self.on_query()
        if self.fail_on == "query":
            raise ConnectionError("token=segreto-123")
        return [r for r in self.rows if r.date is not None and start <= r.date <= end]

    def close(self) -> None:
        self.closed += 1


class Factory:
    """Apre un gateway nuovo a ogni chiamata (o fallisce le prime ``failures`` volte)."""

    def __init__(self, make: Callable[[], FakeGateway] | None = None, *, failures: int = 0) -> None:
        self.make = make or FakeGateway
        self.failures = failures
        self.opened: list[FakeGateway] = []
        self.attempts = 0

    def __call__(self) -> FakeGateway:
        self.attempts += 1
        if self.failures:
            self.failures -= 1
            raise RuntimeError("token=segreto-123")
        gateway = self.make()
        self.opened.append(gateway)
        return gateway


# --- A. cache del gateway della riga di stato -----------------------------------------------


def test_status_cache_ttl_is_ten_minutes() -> None:
    assert STATUS_CACHE_TTL_SECONDS == 600


def test_cache_opens_lazily_and_reuses_gateway_budgets_and_envelopes() -> None:
    factory = Factory()
    cache = CachedReportGateway(factory, clock=Clock())
    assert factory.attempts == 0

    assert cache.read_category_budgets() == BUDGETS
    assert cache.read_category_budgets() == BUDGETS
    assert cache.read_envelopes("env-db") == [ENVELOPE]
    assert cache.read_envelopes("env-db") == [ENVELOPE]
    cache.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))
    cache.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert len(factory.opened) == 1
    assert factory.opened[0].calls == ["budgets", "envelopes:env-db", "query", "query"]


def test_envelopes_are_cached_per_database() -> None:
    factory = Factory()
    cache = CachedReportGateway(factory, clock=Clock())

    cache.read_envelopes("db-a")
    cache.read_envelopes("db-b")
    cache.read_envelopes("db-a")

    assert factory.opened[0].calls == ["envelopes:db-a", "envelopes:db-b"]


def test_transactions_are_never_cached() -> None:
    factory = Factory()
    cache = CachedReportGateway(factory, clock=Clock())
    start, end = dt.date(2026, 11, 1), dt.date(2026, 11, 30)

    assert cache.query_transactions(start, end) == NOTION_ROWS
    extra = stored("a2", "5", dt.date(2026, 11, 4), "bar", "Eating Out")
    factory.opened[0].rows.append(extra)

    assert cache.query_transactions(start, end) == [*NOTION_ROWS, extra]


def test_cache_expires_after_the_ttl_and_closes_the_old_gateway() -> None:
    clock = Clock()
    factory = Factory()
    cache = CachedReportGateway(factory, clock=clock)

    cache.read_category_budgets()
    clock.now += STATUS_CACHE_TTL_SECONDS - 1
    cache.read_category_budgets()
    assert len(factory.opened) == 1

    clock.now += 2
    cache.read_category_budgets()

    assert len(factory.opened) == 2
    first, second = factory.opened
    assert first.closed == 1
    assert second.closed == 0
    assert second.calls == ["budgets"]


def test_cache_ttl_is_configurable() -> None:
    clock = Clock()
    factory = Factory()
    cache = CachedReportGateway(factory, ttl_seconds=5, clock=clock)

    cache.read_category_budgets()
    clock.now += 6
    cache.read_category_budgets()

    assert len(factory.opened) == 2


@pytest.mark.parametrize("fail_on", ["budgets", "envelopes", "query"])
def test_an_error_propagates_and_drops_the_cached_gateway(fail_on: str) -> None:
    calls = {"n": 0}

    def make() -> FakeGateway:
        calls["n"] += 1
        return FakeGateway(fail_on=fail_on if calls["n"] == 1 else None)

    factory = Factory(make)
    cache = CachedReportGateway(factory, clock=Clock())
    if fail_on != "budgets":
        cache.read_category_budgets()

    with pytest.raises(ConnectionError):
        if fail_on == "budgets":
            cache.read_category_budgets()
        elif fail_on == "envelopes":
            cache.read_envelopes("env-db")
        else:
            cache.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert factory.opened[0].closed == 1
    # Il valore fallito non resta in cache e il gateway successivo e nuovo: anche i budget letti
    # prima dell'errore si rileggono.
    assert cache.read_category_budgets() == BUDGETS
    assert len(factory.opened) == 2
    assert factory.opened[1].calls == ["budgets"]


def test_open_failure_propagates_and_the_next_use_retries() -> None:
    factory = Factory(failures=1)
    cache = CachedReportGateway(factory, clock=Clock())

    with pytest.raises(RuntimeError):
        cache.read_category_budgets()
    assert cache.read_category_budgets() == BUDGETS
    assert factory.attempts == 2


def test_cached_values_are_returned_as_copies() -> None:
    cache = CachedReportGateway(Factory(), clock=Clock())

    budgets = cache.read_category_budgets()
    budgets["Inventata"] = Decimal("1")
    envelopes = cache.read_envelopes("env-db")
    envelopes.clear()

    assert cache.read_category_budgets() == BUDGETS
    assert cache.read_envelopes("env-db") == [ENVELOPE]


def test_close_closes_the_gateway_and_the_next_use_reopens() -> None:
    factory = Factory()
    cache = CachedReportGateway(factory, clock=Clock())
    cache.read_category_budgets()

    cache.close()
    cache.close()  # idempotente

    assert factory.opened[0].closed == 1
    cache.read_category_budgets()
    assert len(factory.opened) == 2


def test_gateway_without_close_is_accepted() -> None:
    class NoClose:
        def read_category_budgets(self) -> dict[str, Decimal]:
            return dict(BUDGETS)

        def read_envelopes(self, database_id: str) -> list[Envelope]:
            return []

        def query_transactions(
            self, start: dt.date, end: dt.date, *, include_undated: bool = False
        ) -> list[StoredTx]:
            return []

    clock = Clock()
    cache = CachedReportGateway(NoClose, clock=clock)
    cache.read_category_budgets()
    clock.now += STATUS_CACHE_TTL_SECONDS + 1

    assert cache.read_category_budgets() == BUDGETS
    cache.close()


def test_concurrent_first_use_opens_a_single_gateway() -> None:
    def slow() -> FakeGateway:
        time.sleep(0.05)
        return FakeGateway()

    factory = Factory(slow)
    cache = CachedReportGateway(factory)
    barrier = threading.Barrier(6)
    results: list[dict[str, Decimal]] = []

    def worker() -> None:
        barrier.wait()
        results.append(cache.read_category_budgets())

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results == [BUDGETS] * 6
    assert len(factory.opened) == 1
    assert factory.opened[0].calls == ["budgets"]


# --- A. gateway Notion: titoli delle relation e budget ---------------------------------------

TX_DB = "test"  # NOTION_DB_ID finto impostato in conftest
REL_DBS = {"Account": "db-acc", "Outcome": "db-out", "Income": "db-inc"}


def _tx_schema() -> dict[str, Any]:
    props: dict[str, Any] = {
        "Name": {"id": "title", "type": "title"},
        "Amount": {"id": "amt", "type": "number"},
        "Date": {"id": "dte", "type": "date"},
    }
    for name, db_id in REL_DBS.items():
        props[name] = {"id": name.lower(), "type": "relation", "relation": {"database_id": db_id}}
    return props


def _title_page(page_id: str, title: str, budget: Any = ...) -> dict[str, Any]:
    props: dict[str, Any] = {"Name": {"type": "title", "title": [{"plain_text": title}]}}
    if budget is not ...:
        props["Budget"] = {"type": "number", "number": budget}
    return {"id": page_id, "properties": props}


def _rel(*ids: str) -> dict[str, Any]:
    return {"type": "relation", "relation": [{"id": i} for i in ids], "has_more": False}


def _tx_page(page_id: str, *, outcome: tuple[str, ...]) -> dict[str, Any]:
    return {
        "id": page_id,
        "url": f"https://notion.test/{page_id}",
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": "spesa"}]},
            "Amount": {"type": "number", "number": 5},
            "Date": {"type": "date", "date": {"start": "2026-11-10"}},
            "Account": _rel("acc-1"),
            "Outcome": _rel(*outcome),
            "Income": _rel(),
        },
    }


class GwDatabases:
    def __init__(self) -> None:
        self.relation_pages: dict[str, list[dict[str, Any]]] = {
            "db-acc": [_title_page("acc-1", "Conto")],
            "db-out": [
                _title_page("out-a", "Eating Out", 100),
                _title_page("out-b", "Casa", None),
            ],
            "db-inc": [_title_page("inc-1", "Salary")],
        }
        self.schemas: dict[str, dict[str, Any]] = {
            "db-out": {
                "Name": {"id": "title", "type": "title"},
                "Budget": {"id": "bdgt", "type": "number"},
            }
        }
        self.tx_pages: list[dict[str, Any]] = []
        self.queries: list[dict[str, Any]] = []
        self.drop_budget_when_filtered = False
        self.drop_when_filtered: str | None = None

    def retrieve(self, db_id: str) -> dict[str, Any]:
        return {"properties": self.schemas.get(db_id, _tx_schema())}

    def query(self, **kwargs: Any) -> dict[str, Any]:
        self.queries.append(kwargs)
        if kwargs["database_id"] == TX_DB:
            return {"results": list(self.tx_pages), "has_more": False}
        pages = copy.deepcopy(self.relation_pages[kwargs["database_id"]])
        if self.drop_budget_when_filtered and kwargs.get("filter_properties"):
            for page in pages:
                page["properties"].pop("Budget", None)
        if self.drop_when_filtered and kwargs.get("filter_properties"):
            for page in pages:
                page["properties"].pop(self.drop_when_filtered, None)
        return {"results": pages, "has_more": False}

    def reads_of(self, db_id: str) -> list[dict[str, Any]]:
        return [q for q in self.queries if q["database_id"] == db_id]


class GwClient:
    def __init__(self) -> None:
        self.databases = GwDatabases()
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def _real_gateway(monkeypatch: pytest.MonkeyPatch) -> tuple[NotionGateway, GwClient]:
    client = GwClient()
    monkeypatch.setattr(notion_gateway, "Client", lambda auth: client)
    return NotionGateway(), client


NOV_RANGE = (dt.date(2026, 11, 1), dt.date(2026, 11, 30))


def test_relation_titles_are_read_with_only_the_title_property(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    client.databases.tx_pages = [_tx_page("t1", outcome=("out-a",))]

    (row,) = gateway.query_transactions(*NOV_RANGE)

    assert row.outcome_categories == ("Eating Out",)
    for db_id in ("db-acc", "db-out"):
        (read,) = client.databases.reads_of(db_id)
        assert read.get("filter_properties") == ["title"]


def test_reused_gateway_resolves_a_category_created_after_the_first_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    dbs.tx_pages = [_tx_page("t1", outcome=("out-a",))]
    gateway.query_transactions(*NOV_RANGE)

    dbs.relation_pages["db-out"].append(_title_page("out-new", "Nuova"))
    dbs.tx_pages.append(_tx_page("t2", outcome=("out-new",)))
    rows = gateway.query_transactions(*NOV_RANGE)

    assert rows[1].outcome_categories == ("Nuova",)
    assert rows[1].unresolved_relations == {}
    assert len(dbs.reads_of("db-out")) == 2
    assert len(dbs.reads_of("db-acc")) == 1  # nessun id mancante: niente rilettura


def test_unknown_id_reloads_the_titles_at_most_once_per_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    dbs.tx_pages = [_tx_page("t1", outcome=("out-a",))]
    gateway.query_transactions(*NOV_RANGE)

    dbs.tx_pages = [
        _tx_page("t2", outcome=("out-ghost",)),
        _tx_page("t3", outcome=("out-ghost",)),
    ]
    rows = gateway.query_transactions(*NOV_RANGE)

    assert [r.unresolved_relations for r in rows] == [{"Outcome": ("out-ghost",)}] * 2
    assert len(dbs.reads_of("db-out")) == 2


def test_fresh_gateway_does_not_reload_titles_for_an_unknown_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    client.databases.tx_pages = [_tx_page("t1", outcome=("out-ghost",))]

    (row,) = gateway.query_transactions(*NOV_RANGE)

    assert row.unresolved_relations == {"Outcome": ("out-ghost",)}
    assert len(client.databases.reads_of("db-out")) == 1


def test_budgets_read_only_name_and_budget_and_fill_the_outcome_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases

    assert gateway.read_category_budgets() == {"Eating Out": Decimal("100")}
    (budget_read,) = dbs.reads_of("db-out")
    assert budget_read.get("filter_properties") == ["title", "bdgt"]

    dbs.tx_pages = [_tx_page("t1", outcome=("out-a",)), _tx_page("t2", outcome=("out-b",))]
    rows = gateway.query_transactions(*NOV_RANGE)

    assert [r.outcome_categories for r in rows] == [("Eating Out",), ("Casa",)]
    assert len(dbs.reads_of("db-out")) == 1  # titoli gia letti insieme ai budget


def test_budgets_fall_back_to_a_full_read_if_notion_drops_the_budget_property(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    dbs.drop_budget_when_filtered = True

    assert gateway.read_category_budgets() == {"Eating Out": Decimal("100")}
    reads = dbs.reads_of("db-out")
    assert reads[0].get("filter_properties")
    assert not reads[-1].get("filter_properties")


def test_budget_schema_without_property_ids_reads_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    dbs.schemas["db-out"] = {"Name": {"type": "title"}, "Budget": {"type": "number"}}

    assert gateway.read_category_budgets() == {"Eating Out": Decimal("100")}
    assert all(not q.get("filter_properties") for q in dbs.reads_of("db-out"))


def test_gateway_close_closes_the_http_client(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway, client = _real_gateway(monkeypatch)

    gateway.close()

    assert client.closed == 1


# --- C. client HTTP del report chiuso -------------------------------------------------------


@pytest.mark.parametrize("fail_on", [None, "budgets", "query"])
def test_month_report_closes_the_gateway_it_opened(fail_on: str | None) -> None:
    gateway = FakeGateway(fail_on=fail_on)

    load_month_report(lambda: gateway, CFG, year=2026, month=11, today=NOV)

    assert gateway.closed == 1


def test_month_report_ignores_a_failing_close() -> None:
    class BadClose(FakeGateway):
        def close(self) -> None:
            raise RuntimeError("token=segreto-123")

    errors: list[Exception] = []
    report = load_month_report(
        lambda: BadClose(), CFG, year=2026, month=11, today=NOV, on_error=errors.append
    )

    assert report.problem is None
    assert errors == []


def test_budget_and_report_open_a_fresh_gateway_each_time_and_close_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bot, "load_finance_rules", lambda *a, **k: CFG)
    factory = Factory()

    bot._command_parts(factory, 2026, 11, NOV, render_budget_status)
    bot._command_parts(factory, 2026, 11, NOV, render_budget_status)

    assert len(factory.opened) == 2
    assert [g.closed for g in factory.opened] == [1, 1]


# --- B. riga di stato con le spese salvate di recente ----------------------------------------


def _status(rows: list[StoredTx], tx: NotionTx, url: str, **kwargs: Any) -> str | None:
    gateway = FakeGateway(rows)
    return load_status_text(lambda: gateway, lambda: CFG, tx, url, **kwargs)


def _as_read(tx: NotionTx, page_id: str) -> StoredTx:
    """La riga come la restituirebbe Notion dopo averla resa visibile."""
    return stored(page_id, str(tx.amount), tx.date, tx.description, *(tx.outcome_categories or ()))


def test_second_quick_expense_counts_the_first_even_if_notion_shows_neither() -> None:
    reference = _status([*NOTION_ROWS, _as_read(FIRST, ID1)], SECOND, URL2)
    without_memory = _status(NOTION_ROWS, SECOND, URL2)

    with_memory = _status(NOTION_ROWS, SECOND, URL2, recent=[(FIRST, URL1)])

    assert reference is not None
    assert with_memory == reference
    assert without_memory != reference


@pytest.mark.parametrize("read_id", [ID1, "11111111-1111-1111-1111-111111111111", ID1.upper()])
def test_recent_expense_already_visible_in_notion_is_counted_once(read_id: str) -> None:
    rows = [*NOTION_ROWS, _as_read(FIRST, read_id)]

    assert _status(rows, SECOND, URL2, recent=[(FIRST, URL1)]) == _status(rows, SECOND, URL2)


def test_notion_version_of_a_recent_expense_wins() -> None:
    relabelled = stored(ID1, "22", NOV, "glovo cena", "Poker")
    rows = [*NOTION_ROWS, relabelled]

    assert _status(rows, SECOND, URL2, recent=[(FIRST, URL1)]) == _status(rows, SECOND, URL2)


def test_recent_rows_outside_the_month_or_without_page_id_are_ignored() -> None:
    october = ntx("glovo ottobre", "40", dt.date(2026, 10, 30))
    expected = _status(NOTION_ROWS, SECOND, URL2)

    got = _status(
        NOTION_ROWS,
        SECOND,
        URL2,
        recent=[(october, URL1), (FIRST, "https://www.notion.so/senza-id")],
    )

    assert expected is not None
    assert got == expected


def test_recent_entry_for_the_saved_row_itself_is_not_counted_twice() -> None:
    expected = _status(NOTION_ROWS, SECOND, URL2)

    assert _status(NOTION_ROWS, SECOND, URL2, recent=[(SECOND, URL2)]) == expected


def test_duplicate_recent_entries_are_counted_once() -> None:
    reference = _status([*NOTION_ROWS, _as_read(FIRST, ID1)], SECOND, URL2)

    got = _status(NOTION_ROWS, SECOND, URL2, recent=[(FIRST, URL1), (FIRST, URL1)])

    assert got == reference


# --- B. memoria delle spese recenti ---------------------------------------------------------


def test_recent_saves_ttl_is_five_minutes() -> None:
    assert RECENT_SAVES_TTL_SECONDS == 300


def test_recent_saves_are_per_chat_and_exclude_the_current_url() -> None:
    memory = RecentSaves(clock=Clock())
    memory.add(7, [(FIRST, URL1), (SECOND, URL2)])
    memory.add(8, [(FIRST, "https://www.notion.so/altra-chat-" + "3" * 32)])

    assert memory.others(7, exclude_url=URL2) == [(FIRST, URL1)]
    assert memory.others(9, exclude_url=URL2) == []


def test_recent_saves_expire_and_are_purged() -> None:
    clock = Clock()
    memory = RecentSaves(clock=clock)
    memory.add(7, [(FIRST, URL1)])
    clock.now += RECENT_SAVES_TTL_SECONDS + 1

    assert memory.others(7, exclude_url=URL2) == []
    memory.add(8, [(SECOND, URL2)])
    assert len(memory) == 1


def test_recent_saves_forget_undone_urls() -> None:
    memory = RecentSaves(clock=Clock())
    memory.add(7, [(FIRST, URL1), (SECOND, URL2)])

    memory.remove_urls([URL1])

    assert memory.others(7, exclude_url="x") == [(SECOND, URL2)]


def test_recent_saves_do_not_duplicate_the_same_url() -> None:
    memory = RecentSaves(clock=Clock())
    memory.add(7, [(FIRST, URL1)])
    memory.add(7, [(FIRST, URL1)])

    assert memory.others(7, exclude_url="x") == [(FIRST, URL1)]
    assert len(memory) == 1


def test_recent_saves_are_bounded_per_chat_keeping_the_newest() -> None:
    memory = RecentSaves(clock=Clock())
    urls = [f"https://www.notion.so/p-{i:032x}" for i in range(RECENT_SAVES_MAX_PER_CHAT + 10)]
    for url in urls:
        memory.add(7, [(FIRST, url)])

    kept = [url for _, url in memory.others(7, exclude_url="x")]
    assert kept == urls[-RECENT_SAVES_MAX_PER_CHAT:]
    assert len(memory) == RECENT_SAVES_MAX_PER_CHAT


# --- bot: due spese ravvicinate, cache condivisa, /annulla, limiti in memoria ----------------

OWNER_ID = 4242


def _single(tx: NotionTx, url: str, *, duplicate: bool = False) -> ProcessResult:
    return ProcessResult(
        saved=[SavedTransaction(tx=tx, url=url, kind="outcome")],
        parser="llm",
        duplicate=duplicate,
    )


class BotMessage:
    def __init__(self) -> None:
        self.text = "spesa"
        self.message_id = 1
        self.business_connection_id: str | None = None
        self.replies: list[str] = []

    async def reply_text(self, text: str, **kwargs: Any) -> None:
        self.replies.append(text)


class BotService:
    def __init__(self, results: list[ProcessResult]) -> None:
        self.results = list(results)
        self.model_warning: str | None = None
        self.undo: list[SavedTransaction] = []

    async def process_text(self, text: str, chat_id: int | None = None) -> ProcessResult:
        return self.results.pop(0)

    async def undo_last(self, chat_id: int | None) -> list[SavedTransaction]:
        return list(self.undo)


class BotApp:
    def __init__(self, bot_data: dict[str, Any]) -> None:
        self.bot_data = bot_data
        self.tasks: list[Coroutine[Any, Any, Any]] = []

    def create_task(
        self, coroutine: Coroutine[Any, Any, Any], update: object = None, **kwargs: Any
    ) -> None:
        self.tasks.append(coroutine)


class Chat:
    """Una chat privata dell'utente autorizzato, con servizio e gateway finti."""

    def __init__(self, results: list[ProcessResult], factory: Factory | None = None) -> None:
        self.service = BotService(results)
        self.factory = factory or Factory()
        self.app = BotApp(
            {
                "finance_service": self.service,
                "report_gateway_factory": self.factory,
                "allowed_user_ids": frozenset({OWNER_ID}),
            }
        )
        self.context: Any = SimpleNamespace(application=self.app, args=[])
        self.messages: list[BotMessage] = []

    def _update(self, message: BotMessage) -> Any:
        return SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=7, type="private"),
            effective_user=SimpleNamespace(id=OWNER_ID),
        )

    async def send(self) -> BotMessage:
        message = BotMessage()
        self.messages.append(message)
        await bot.handle_text(self._update(message), self.context)
        return message

    async def annulla(self, undone: list[SavedTransaction]) -> None:
        self.service.undo = undone
        await bot.cmd_annulla(self._update(BotMessage()), self.context)

    async def run_tasks(self) -> None:
        tasks, self.app.tasks = self.app.tasks, []
        for task in tasks:
            await task


@pytest.fixture(autouse=True)
def _bot_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot, "load_finance_rules", lambda *a, **k: CFG)


FIRST_RESULT = _single(FIRST, URL1)
SECOND_RESULT = _single(SECOND, URL2)


def test_bot_second_status_counts_the_first_quick_expense() -> None:
    chat = Chat([FIRST_RESULT, SECOND_RESULT])

    async def scenario() -> None:
        await chat.send()
        await chat.run_tasks()
        await chat.send()
        await chat.run_tasks()

    asyncio.run(scenario())

    reference = _status([*NOTION_ROWS, _as_read(FIRST, ID1)], SECOND, URL2)
    assert chat.messages[1].replies[-1] == reference


def test_bot_status_lines_share_one_cached_gateway() -> None:
    chat = Chat([FIRST_RESULT, SECOND_RESULT])

    async def scenario() -> None:
        await chat.send()
        await chat.run_tasks()
        await chat.send()
        await chat.run_tasks()

    asyncio.run(scenario())

    assert len(chat.factory.opened) == 1
    assert chat.factory.opened[0].calls == ["budgets", "query", "query"]


def test_bot_undone_expense_is_not_counted_in_the_next_status() -> None:
    chat = Chat([FIRST_RESULT, SECOND_RESULT])

    async def scenario() -> None:
        await chat.send()
        await chat.run_tasks()
        await chat.annulla(list(FIRST_RESULT.saved))
        await chat.send()
        await chat.run_tasks()

    asyncio.run(scenario())

    assert chat.messages[1].replies[-1] == _status(NOTION_ROWS, SECOND, URL2)


def test_bot_no_status_if_a_counted_recent_expense_is_undone_meanwhile() -> None:
    chat = Chat([FIRST_RESULT, SECOND_RESULT])

    async def scenario() -> None:
        await chat.send()
        await chat.run_tasks()
        await chat.send()
        # Lo stato della seconda conta la prima; la prima viene annullata prima dell'invio.
        await chat.annulla(list(FIRST_RESULT.saved))
        await chat.run_tasks()

    asyncio.run(scenario())

    second = chat.messages[1]
    assert len(second.replies) == 1  # solo la conferma


def test_bot_does_not_remember_duplicates() -> None:
    chat = Chat([_single(FIRST, URL1, duplicate=True)])

    asyncio.run(chat.send())

    memory = chat.app.bot_data.get("recent_saves")
    assert memory is None or len(memory) == 0


def test_bot_remembers_both_legs_of_a_transfer() -> None:
    other = "https://www.notion.so/" + "4" * 32
    transfer = ProcessResult(
        saved=[
            SavedTransaction(tx=ntx("giroconto", "50", NOV, "Prelievo"), url=URL1, kind="outcome"),
            SavedTransaction(
                tx=NotionTx(
                    description="giroconto",
                    amount=Decimal("50"),
                    date=NOV,
                    account="Conto",
                    income_categories=["Prelievo"],
                ),
                url=other,
                kind="income",
            ),
        ],
        parser="rules",
        plan_kind="transfer",
    )
    chat = Chat([transfer])

    asyncio.run(chat.send())

    memory = chat.app.bot_data["recent_saves"]
    assert sorted(url for _, url in memory.others(7, exclude_url="x")) == sorted([URL1, other])


def test_undone_urls_are_bounded_and_keep_the_guarantee(monkeypatch: pytest.MonkeyPatch) -> None:
    assert bot.UNDONE_URLS_TTL_SECONDS > bot.STATUS_MAX_AGE_SECONDS
    clock = Clock()
    monkeypatch.setattr(bot, "_clock", clock)
    chat = Chat([FIRST_RESULT, SECOND_RESULT])

    async def scenario() -> None:
        await chat.send()
        await chat.annulla(list(FIRST_RESULT.saved))
        await chat.run_tasks()
        clock.now += bot.UNDONE_URLS_TTL_SECONDS + 1
        await chat.send()
        await chat.annulla(list(SECOND_RESULT.saved))
        await chat.run_tasks()

    asyncio.run(scenario())

    assert len(chat.app.bot_data["undone_urls"]) == 1
    # Nessuna riga di stato per le spese annullate: solo conferma e annullamento.
    assert [len(m.replies) for m in chat.messages] == [1, 1]


def test_status_older_than_the_max_age_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    monkeypatch.setattr(bot, "_clock", clock)

    def slow_gateway() -> FakeGateway:
        gateway = FakeGateway()

        def advance() -> None:
            clock.now += bot.STATUS_MAX_AGE_SECONDS + 1

        gateway.on_query = advance
        return gateway

    chat = Chat([FIRST_RESULT], Factory(slow_gateway))

    async def scenario() -> None:
        await chat.send()
        await chat.run_tasks()

    asyncio.run(scenario())

    assert len(chat.messages[0].replies) == 1


def test_post_shutdown_closes_the_status_cache() -> None:
    factory = Factory()
    cache = CachedReportGateway(factory, clock=Clock())
    cache.read_category_budgets()
    app: Any = SimpleNamespace(bot_data={"status_gateway": cache})

    asyncio.run(bot._post_shutdown(app))

    assert factory.opened[0].closed == 1


def test_post_shutdown_without_status_cache_does_nothing() -> None:
    app: Any = SimpleNamespace(bot_data={})
    asyncio.run(bot._post_shutdown(app))


# --- C. errori del TOML senza il valore respinto ---------------------------------------------

CLASSIFICATION = '[classification]\ntransfer_categories = ["Prelievo"]\n'
RULE_HEAD = '[[rules]]\nid = "x"\nname = "X"\n'
FILTER = 'filter = { tags_any = ["t"] }\n[tags]\nt = ["parola"]\n'


@pytest.mark.parametrize(
    ("snippet", "key", "secret"),
    [
        (
            RULE_HEAD + 'type = "spending_limit"\nlimit = "segreto987"\n' + FILTER,
            "limit",
            "segreto",
        ),
        (
            RULE_HEAD + 'type = "spending_limit"\nlimit = 8642097531.5\n' + FILTER,
            "limit",
            "8642097",
        ),
        (
            RULE_HEAD + 'type = "spending_limit"\nlimit = "-8642097531"\n' + FILTER,
            "limit",
            "8642097",
        ),
        (RULE_HEAD + 'type = "spending_limit"\nlimit = true\n' + FILTER, "limit", "True"),
        (RULE_HEAD + 'type = "count_limit"\nlimit = "4.75"\n' + FILTER, "limit", "4.75"),
        (RULE_HEAD + 'type = "segretotipo"\nlimit = 1\n' + FILTER, "type", "segretotipo"),
        ("[savings]\nmonthly_goal = 8642097531.5\n", "monthly_goal", "8642097"),
        ('[savings]\nannual_goal = "segreto987"\n', "annual_goal", "segreto"),
    ],
    ids=["testo", "float", "negativo", "booleano", "conteggio", "tipo", "mensile", "annuale"],
)
def test_toml_errors_name_the_key_but_never_the_rejected_value(
    tmp_path: Path, snippet: str, key: str, secret: str
) -> None:
    path = tmp_path / "rules.toml"
    path.write_text(CLASSIFICATION + snippet, encoding="utf-8")

    with pytest.raises(ValueError) as info:
        load_finance_rules(path)

    # Il percorso del file temporaneo non conta: solo il testo del messaggio.
    message = str(info.value).replace(str(path), "rules.toml")
    assert key in message
    assert secret not in message


def test_month_check_stderr_never_shows_the_rejected_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    month_check = importlib.import_module("scripts.month_check")
    path = tmp_path / "rules.toml"
    path.write_text(
        CLASSIFICATION + RULE_HEAD + 'type = "spending_limit"\nlimit = "-8642097531"\n' + FILTER,
        encoding="utf-8",
    )
    monkeypatch.setattr(month_check, "load_finance_rules", lambda *a, **k: load_finance_rules(path))

    code = month_check.main(["--month", "2026-11", "--today", "2026-11-20"])

    captured = capsys.readouterr()
    shown = (captured.err + captured.out).replace(str(path), "rules.toml")
    assert code == 1
    assert "limit" in captured.err
    assert "8642097" not in shown


# --- correzioni dopo la review Codex ---------------------------------------------------------


def test_bot_no_status_if_a_later_expense_is_undone_before_sending() -> None:
    # Lo stato di A, ancora in calcolo, puo leggere da Notion la spesa B salvata dopo: se B viene
    # annullata prima dell'invio, lo stato di A non parte.
    chat = Chat([FIRST_RESULT, SECOND_RESULT])

    async def scenario() -> None:
        await chat.send()
        pending, chat.app.tasks = chat.app.tasks, []
        await chat.send()
        await chat.annulla(list(SECOND_RESULT.saved))
        for task in pending:
            await task
        await chat.run_tasks()

    asyncio.run(scenario())

    assert [len(m.replies) for m in chat.messages] == [1, 1]


def test_status_after_an_older_undo_is_still_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    monkeypatch.setattr(bot, "_clock", clock)
    chat = Chat([FIRST_RESULT, SECOND_RESULT])

    async def scenario() -> None:
        await chat.send()
        await chat.annulla(list(FIRST_RESULT.saved))
        await chat.run_tasks()
        clock.now += 1
        await chat.send()
        await chat.run_tasks()

    asyncio.run(scenario())

    assert chat.messages[1].replies[-1] == _status(NOTION_ROWS, SECOND, URL2)


def test_recent_expense_moved_to_another_month_in_notion_is_not_added_back() -> None:
    end_of_month = ntx("glovo cena", "22", dt.date(2026, 11, 30))
    second = ntx("deliveroo pranzo", "10", dt.date(2026, 11, 30))
    moved = stored(ID1, "22", dt.date(2026, 12, 1), "glovo cena", "Eating Out")
    rows = [*NOTION_ROWS, moved]

    got = _status(rows, second, URL2, recent=[(end_of_month, URL1)])

    assert got == _status(rows, second, URL2)


def test_rename_seen_during_a_reload_fails_once_then_uses_the_new_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    dbs.tx_pages = [_tx_page("t1", outcome=("out-a",))]
    gateway.query_transactions(*NOV_RANGE)

    # Categoria rinominata e categoria nuova: con titoli cambiati a meta lettura (e budget forse
    # letti col vecchio nome) niente righe con titoli misti, ma un errore di dati.
    dbs.relation_pages["db-out"][0] = _title_page("out-a", "Ristoranti", 100)
    dbs.relation_pages["db-out"].append(_title_page("out-new", "Nuova"))
    dbs.tx_pages = [_tx_page("t1", outcome=("out-a",)), _tx_page("t2", outcome=("out-new",))]
    with pytest.raises(InvalidDataError):
        gateway.query_transactions(*NOV_RANGE)

    rows = gateway.query_transactions(*NOV_RANGE)
    assert [r.outcome_categories for r in rows] == [("Ristoranti",), ("Nuova",)]


def test_budgets_fall_back_to_a_full_read_if_notion_drops_the_name_property(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    dbs.drop_when_filtered = "Name"

    assert gateway.read_category_budgets() == {"Eating Out": Decimal("100")}
    assert not dbs.reads_of("db-out")[-1].get("filter_properties")


def test_titles_fall_back_to_a_full_read_if_notion_drops_the_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    dbs.drop_when_filtered = "Name"
    dbs.tx_pages = [_tx_page("t1", outcome=("out-a",))]

    (row,) = gateway.query_transactions(*NOV_RANGE)

    assert row.accounts == ("Conto",)
    assert row.outcome_categories == ("Eating Out",)
    assert row.unresolved_relations == {}


def test_gateway_closes_its_client_if_the_schema_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = GwClient()

    def broken(db_id: str) -> dict[str, Any]:
        raise ConnectionError("token=segreto-123")

    client.databases.retrieve = broken  # type: ignore[method-assign]
    monkeypatch.setattr(notion_gateway, "Client", lambda auth: client)

    with pytest.raises(ConnectionError):
        NotionGateway()
    assert client.closed == 1


@pytest.mark.parametrize(
    "snippet",
    [
        RULE_HEAD + 'type = "count_limit"\nlimit = 1\nfilter = { tags_any = ["segretotag"] }\n',
        '[[budget_exclusions]]\ncategory = "Casa"\ntags_any = ["segretotag"]\n',
    ],
    ids=["regola", "esclusione"],
)
def test_unknown_tag_errors_do_not_repeat_the_tag(tmp_path: Path, snippet: str) -> None:
    path = tmp_path / "rules.toml"
    path.write_text(CLASSIFICATION + snippet, encoding="utf-8")

    with pytest.raises(ValueError) as info:
        load_finance_rules(path)

    message = str(info.value).replace(str(path), "rules.toml")
    assert "tags_any" in message or "tag" in message
    assert "segretotag" not in message


# --- correzioni dopo il ricontrollo Codex ----------------------------------------------------


class FailingUndoService(BotService):
    async def undo_last(self, chat_id: int | None) -> list[SavedTransaction]:
        raise TimeoutError("token=segreto-123")


def test_failed_undo_forgets_recent_saves_and_silences_pending_status() -> None:
    chat = Chat([FIRST_RESULT, SECOND_RESULT])
    chat.service = FailingUndoService([FIRST_RESULT, SECOND_RESULT])
    chat.app.bot_data["finance_service"] = chat.service

    async def scenario() -> None:
        await chat.send()
        await bot.cmd_annulla(chat._update(BotMessage()), chat.context)  # esito incerto
        await chat.run_tasks()
        await chat.send()
        await chat.run_tasks()

    asyncio.run(scenario())

    # Lo stato della prima tace (annullamento forse avvenuto); la seconda non conta la prima.
    assert len(chat.messages[0].replies) == 1
    assert chat.messages[1].replies[-1] == _status(NOTION_ROWS, SECOND, URL2)


def test_undo_in_progress_in_another_chat_silences_the_status() -> None:
    chat = Chat([FIRST_RESULT])
    chat.app.bot_data["undo_pending_chats"] = {99}

    async def scenario() -> None:
        await chat.send()
        await chat.run_tasks()

    asyncio.run(scenario())

    assert len(chat.messages[0].replies) == 1


def test_no_status_if_notion_already_shows_the_expense_in_another_month() -> None:
    saved = ntx("glovo cena", "22", dt.date(2026, 11, 30))
    moved = stored(ID1, "22", dt.date(2026, 12, 1), "glovo cena", "Eating Out")

    assert _status([*NOTION_ROWS, moved], saved, URL1) is None


def test_renamed_category_seen_during_a_reload_gives_invalid_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, client = _real_gateway(monkeypatch)
    dbs = client.databases
    assert gateway.read_category_budgets() == {"Eating Out": Decimal("100")}

    # Rinomina e categoria nuova dopo la lettura dei budget: i budget in mano sono del vecchio nome.
    dbs.relation_pages["db-out"][0] = _title_page("out-a", "Ristoranti", 100)
    dbs.relation_pages["db-out"].append(_title_page("out-new", "Nuova"))
    dbs.tx_pages = [_tx_page("t1", outcome=("out-a",)), _tx_page("t2", outcome=("out-new",))]

    with pytest.raises(InvalidDataError):
        gateway.query_transactions(*NOV_RANGE)
