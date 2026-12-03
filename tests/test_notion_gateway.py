import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from pytest import MonkeyPatch

from app import notion_gateway
from app.analysis.errors import InvalidDataError
from app.models import NotionTx
from app.notion_gateway import NotionGateway

DB_IDS = {"Account": "db-acc", "Outcome": "db-out", "Income": "db-inc"}


def _schema() -> dict[str, Any]:
    props: dict[str, Any] = {
        "Name": {"type": "title"},
        "Amount": {"type": "number"},
        "Date": {"type": "date"},
    }
    for name, db_id in DB_IDS.items():
        props[name] = {"type": "relation", "relation": {"database_id": db_id}}
    return props


def _page(page_id: str, title: str) -> dict[str, Any]:
    return {
        "id": page_id,
        "properties": {"Name": {"type": "title", "title": [{"plain_text": title}]}},
    }


class FakeDatabases:
    def __init__(self, props: dict[str, Any], pages: dict[str, list[dict[str, Any]]]) -> None:
        self.props = props
        self.pages = pages
        self.queries: list[dict[str, Any]] = []
        # Schema per database diversi da quello delle transazioni (es. buste). Il DB delle
        # categorie Outcome ha la colonna numerica Budget, come in Notion.
        self.schemas: dict[str, dict[str, Any]] = {
            "db-out": {"Name": {"type": "title"}, "Budget": {"type": "number"}}
        }
        self.retrieved: list[str] = []

    def retrieve(self, db_id: str) -> dict[str, Any]:
        self.retrieved.append(db_id)
        return {"properties": self.schemas.get(db_id, self.props)}

    def query(self, **kwargs: Any) -> dict[str, Any]:
        self.queries.append(kwargs)
        pages = self.pages[kwargs["database_id"]]
        flt = kwargs.get("filter")
        if flt:
            name = flt["title"]["equals"]
            hits = [p for p in pages if NotionGateway._extract_title(p) == name]
            return {"results": hits[:1], "has_more": False}
        # Paginazione a blocchi di 2 per esercitare il cursore.
        start = int(kwargs.get("start_cursor") or 0)
        more = start + 2 < len(pages)
        return {
            "results": pages[start : start + 2],
            "has_more": more,
            "next_cursor": str(start + 2) if more else None,
        }


class FakePages:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []

    def update(self, **kwargs: Any) -> dict[str, Any]:
        self.updates.append(kwargs)
        return {"id": kwargs["page_id"]}

    def create(self, **kwargs: Any) -> dict[str, Any]:
        self.created.append(kwargs)
        return {"id": "new-page", "url": "https://notion.test/new-page"}


class FakeClient:
    def __init__(self, props: dict[str, Any], pages: dict[str, list[dict[str, Any]]]) -> None:
        self.databases = FakeDatabases(props, pages)
        self.pages = FakePages()


def _gateway(
    monkeypatch: MonkeyPatch,
    props: dict[str, Any] | None = None,
    pages: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[NotionGateway, FakeClient]:
    client = FakeClient(
        _schema() if props is None else props,
        pages
        or {
            "db-acc": [
                _page("acc-hype", "Hype"),
                _page("acc-rev", "Revolut"),
                _page("acc-blank", "  "),
                _page("acc-hype-dup", "Hype"),
                _page("acc-cash", "Contanti"),
            ],
            "db-out": [_page("out-needs", "Needs"), _page("out-super", "Supermarket")],
            "db-inc": [_page("inc-salary", "Salary")],
        },
    )
    monkeypatch.setattr(notion_gateway, "Client", lambda auth: client)
    return NotionGateway(), client


def test_read_taxonomy_paginates_dedups_and_skips_blank_titles(monkeypatch: MonkeyPatch) -> None:
    gateway, _ = _gateway(monkeypatch)

    tax = gateway.read_taxonomy()

    assert tax.accounts == ["Hype", "Revolut", "Contanti"]
    assert tax.outcome_categories == ["Needs", "Supermarket"]
    assert tax.income_categories == ["Salary"]


def test_verify_schema_accepts_minimal_schema(monkeypatch: MonkeyPatch) -> None:
    gateway, _ = _gateway(monkeypatch)
    gateway.verify_schema()


def test_verify_schema_reports_missing_and_wrong_types(monkeypatch: MonkeyPatch) -> None:
    props = _schema()
    del props["Date"]
    props["Amount"] = {"type": "rich_text"}
    props["Income"] = {"type": "select"}
    gateway, _ = _gateway(monkeypatch, props=props)

    with pytest.raises(ValueError) as exc:
        gateway.verify_schema()

    msg = str(exc.value)
    assert "Missing property: 'Date'" in msg
    assert "'Amount' has type 'rich_text', expected 'number'" in msg
    assert "'Income' must be relation" in msg


def _tx(**overrides: Any) -> NotionTx:
    data: dict[str, Any] = {
        "description": "spesa supermercato",
        "amount": Decimal("27.90"),
        "date": dt.date(2026, 11, 11),
        "account": "Hype",
        "outcome_categories": ["Needs", "Supermarket"],
    }
    data.update(overrides)
    return NotionTx(**data)


def test_save_transaction_builds_payload_with_cached_relation_ids(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _gateway(monkeypatch)
    gateway.read_taxonomy()  # popola la cache titolo -> id, come al bootstrap
    queries_before = len(client.databases.queries)

    url = gateway.save_transaction(_tx())

    assert url == "https://notion.test/new-page"
    assert len(client.databases.queries) == queries_before  # nessuna query: id dalla cache
    created = client.pages.created[0]
    assert created["parent"] == {"database_id": "test"}
    props = created["properties"]
    assert props["Name"]["title"][0]["text"]["content"] == "spesa supermercato"
    assert props["Amount"] == {"number": 27.9}
    assert props["Date"] == {"date": {"start": "2026-11-11"}}
    assert props["Account"] == {"relation": [{"id": "acc-hype"}]}
    assert props["Outcome"] == {"relation": [{"id": "out-needs"}, {"id": "out-super"}]}
    assert "Income" not in props
    assert "Notes" not in props


def test_save_transaction_income_with_notes_looks_up_uncached_titles(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway, client = _gateway(monkeypatch)  # senza read_taxonomy: cache vuota

    gateway.save_transaction(
        _tx(
            description="stipendio",
            account="Revolut",
            outcome_categories=None,
            income_categories=["Salary"],
            notes="novembre",
        )
    )

    props = client.pages.created[0]["properties"]
    assert props["Account"] == {"relation": [{"id": "acc-rev"}]}
    assert props["Income"] == {"relation": [{"id": "inc-salary"}]}
    assert "Outcome" not in props
    assert props["Notes"]["rich_text"][0]["text"]["content"] == "novembre"
    assert any("filter" in q for q in client.databases.queries)


def test_save_transaction_fails_when_related_page_is_missing(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _gateway(monkeypatch)

    with pytest.raises(ValueError, match="Missing related pages in 'Account'"):
        gateway.save_transaction(_tx(account="Satispay"))

    assert client.pages.created == []


def test_archive_page_extracts_id_from_notion_url(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _gateway(monkeypatch)

    page_id = "0123456789abcdef0123456789abcdef"
    gateway.archive_page(f"https://www.notion.so/Cena-18-{page_id}")
    gateway.archive_page(f"https://www.notion.so/{page_id[:8]}-{page_id[8:12]}-{page_id[12:]}")

    assert client.pages.updates == [{"page_id": page_id, "archived": True}] * 2


def test_archive_page_rejects_url_without_id(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _gateway(monkeypatch)
    with pytest.raises(ValueError, match="senza id"):
        gateway.archive_page("https://www.notion.so/qualcosa")
    assert client.pages.updates == []


# ---------- query_transactions ----------

TX_DB = "test"  # NOTION_DB_ID finto impostato in conftest


def _rel(*ids: str) -> dict[str, Any]:
    return {"type": "relation", "relation": [{"id": i} for i in ids], "has_more": False}


def _tx_page(
    page_id: str,
    name: str,
    amount: Any,
    date: str | None,
    account: tuple[str, ...] = (),
    outcome: tuple[str, ...] = (),
    income: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "id": page_id,
        "url": f"https://notion.test/{page_id}",
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": name}]},
            "Amount": {"type": "number", "number": amount},
            "Date": {"type": "date", "date": None if date is None else {"start": date}},
            "Account": _rel(*account),
            "Outcome": _rel(*outcome),
            "Income": _rel(*income),
        },
    }


class FakeTxDatabases(FakeDatabases):
    """Restituisce le pagine del DB transazioni a blocchi di 2 e registra i filtri ricevuti."""

    def __init__(
        self,
        props: dict[str, Any],
        pages: dict[str, list[dict[str, Any]]],
        tx_pages: list[dict[str, Any]],
    ) -> None:
        super().__init__(props, pages)
        self.tx_pages = tx_pages
        self.tx_queries: list[dict[str, Any]] = []

    def query(self, **kwargs: Any) -> dict[str, Any]:
        if kwargs["database_id"] != TX_DB:
            return super().query(**kwargs)
        self.tx_queries.append(kwargs)
        start = int(kwargs.get("start_cursor") or 0)
        more = start + 2 < len(self.tx_pages)
        return {
            "results": self.tx_pages[start : start + 2],
            "has_more": more,
            "next_cursor": str(start + 2) if more else None,
        }


def _tx_gateway(
    monkeypatch: MonkeyPatch, tx_pages: list[dict[str, Any]]
) -> tuple[NotionGateway, FakeTxDatabases]:
    gateway, client = _gateway(monkeypatch)
    dbs = FakeTxDatabases(client.databases.props, client.databases.pages, tx_pages)
    client.databases = dbs
    return gateway, dbs


def test_query_transactions_paginates_and_sends_inclusive_date_filter(
    monkeypatch: MonkeyPatch,
) -> None:
    pages = [
        _tx_page(f"tx-{i}", f"spesa {i}", 10 + i, f"2026-11-0{i + 1}", account=("acc-hype",))
        for i in range(5)
    ]
    gateway, dbs = _tx_gateway(monkeypatch, pages)

    rows = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert [r.page_id for r in rows] == [f"tx-{i}" for i in range(5)]
    assert len(dbs.tx_queries) == 3  # 2 + 2 + 1
    assert "start_cursor" not in dbs.tx_queries[0]
    assert [q.get("start_cursor") for q in dbs.tx_queries[1:]] == ["2", "4"]
    # Dal giorno prima (blocco report-edge-cases): confine UTC di Notion per le date con orario.
    assert dbs.tx_queries[0]["filter"] == {
        "and": [
            {"property": "Date", "date": {"on_or_after": "2026-10-31"}},
            {"property": "Date", "date": {"on_or_before": "2026-11-30"}},
        ]
    }
    assert dbs.tx_queries[0]["sorts"][0] == {"property": "Date", "direction": "ascending"}


def test_query_transactions_include_undated_adds_is_empty_branch(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway, dbs = _tx_gateway(monkeypatch, [])

    rows = gateway.query_transactions(
        dt.date(2026, 11, 1), dt.date(2026, 11, 30), include_undated=True
    )

    assert rows == []
    flt = dbs.tx_queries[0]["filter"]
    assert flt["or"][1] == {"property": "Date", "date": {"is_empty": True}}
    assert "and" in flt["or"][0]


def test_query_transactions_rejects_inverted_range(monkeypatch: MonkeyPatch) -> None:
    gateway, dbs = _tx_gateway(monkeypatch, [])
    with pytest.raises(ValueError, match="Intervallo non valido"):
        gateway.query_transactions(dt.date(2026, 11, 30), dt.date(2026, 11, 1))
    assert dbs.tx_queries == []


def test_query_transactions_converts_amount_to_decimal_from_str(
    monkeypatch: MonkeyPatch,
) -> None:
    pages = [
        _tx_page("tx-float", "caffe", 0.1 + 0.2, "2026-11-03"),
        _tx_page("tx-int", "affitto", 500, "2026-11-04"),
    ]
    gateway, _ = _tx_gateway(monkeypatch, pages)

    rows = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert rows[0].amount == Decimal(str(0.1 + 0.2))  # niente rumore binario di Decimal(float)
    assert rows[0].amount != Decimal(0.1 + 0.2)
    assert rows[1].amount == Decimal("500")


def test_query_transactions_resolves_relations_and_keeps_unknown_ids(
    monkeypatch: MonkeyPatch,
) -> None:
    pages = [
        _tx_page(
            "tx-1",
            "spesa supermercato",
            27.9,
            "2026-11-11",
            account=("acc-hype-dup",),  # titolo duplicato: deve risolversi comunque
            outcome=("out-needs", "out-super"),
        ),
        _tx_page(
            "tx-2",
            "stipendio",
            1200,
            "2026-11-27",
            account=("acc-rev",),
            income=("inc-salary", "inc-sparita"),
        ),
    ]
    gateway, dbs = _tx_gateway(monkeypatch, pages)

    first, second = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert first.name == "spesa supermercato"
    assert first.accounts == ("Hype",)
    assert first.outcome_categories == ("Needs", "Supermarket")
    assert first.income_categories == ()
    assert first.unresolved_relations == {}
    assert first.url == "https://notion.test/tx-1"
    assert second.accounts == ("Revolut",)
    assert second.income_categories == ("Salary",)
    assert second.unresolved_relations == {"Income": ("inc-sparita",)}

    # Ogni DB relazionato viene letto una sola volta, non per riga.
    related_reads = [q["database_id"] for q in dbs.queries]
    assert sorted(set(related_reads)) == ["db-acc", "db-inc", "db-out"]
    assert related_reads.count("db-inc") == 1


def test_query_transactions_uses_taxonomy_cache_and_dashed_ids(monkeypatch: MonkeyPatch) -> None:
    dashed = "0123abcd-0000-0000-0000-000000000001"
    gateway, dbs = _tx_gateway(monkeypatch, [])
    dbs.pages["db-acc"].append(_page(dashed, "Satispay"))
    gateway.read_taxonomy()
    reads_after_bootstrap = len(dbs.queries)
    dbs.tx_pages.append(
        _tx_page("tx-1", "bar", 2, "2026-11-05", account=(dashed.replace("-", "").upper(),))
    )

    rows = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert rows[0].accounts == ("Satispay",)
    assert len(dbs.queries) == reads_after_bootstrap  # tassonomia gia in cache


def test_query_transactions_surfaces_missing_fields(monkeypatch: MonkeyPatch) -> None:
    pages = [
        _tx_page("tx-noamount", "", None, "2026-11-02"),
        _tx_page("tx-nodate", "rettifica", 40, None),
    ]
    gateway, _ = _tx_gateway(monkeypatch, pages)

    rows = gateway.query_transactions(
        dt.date(2026, 11, 1), dt.date(2026, 11, 30), include_undated=True
    )

    assert [r.page_id for r in rows] == ["tx-noamount", "tx-nodate"]
    assert rows[0].amount is None
    assert rows[0].name == ""
    assert rows[0].accounts == ()
    assert rows[1].date is None
    assert rows[1].amount == Decimal("40")


def test_query_transactions_starts_a_day_early_and_applies_local_bounds(
    monkeypatch: MonkeyPatch,
) -> None:
    # Blocco report-edge-cases: il filtro di Notion su una data con orario puo usare il confine
    # UTC; la query parte dal giorno prima e i confini esatti si applicano sulla data locale.
    pages = [
        _tx_page("tx-prima", "giorno prima", 5, "2025-12-31"),
        # 23:30 UTC del 31/12 e gia l'1/1 a Roma: deve restare.
        _tx_page("tx-mezzanotte", "capodanno", 6, "2025-12-31T23:30:00.000Z"),
        _tx_page("tx-fine", "fine mese", 7, "2026-01-31"),
        _tx_page("tx-dopo", "mese dopo", 8, "2026-02-01T00:30:00.000+01:00"),
        _tx_page("tx-senza-data", "senza data", 9, None),
    ]
    gateway, dbs = _tx_gateway(monkeypatch, pages)

    rows = gateway.query_transactions(dt.date(2026, 1, 1), dt.date(2026, 1, 31))
    with_undated = gateway.query_transactions(
        dt.date(2026, 1, 1), dt.date(2026, 1, 31), include_undated=True
    )

    assert [r.page_id for r in rows] == ["tx-mezzanotte", "tx-fine"]
    assert [r.page_id for r in with_undated] == ["tx-mezzanotte", "tx-fine", "tx-senza-data"]
    assert dbs.tx_queries[0]["filter"] == {
        "and": [
            {"property": "Date", "date": {"on_or_after": "2025-12-31"}},
            {"property": "Date", "date": {"on_or_before": "2026-01-31"}},
        ]
    }


@pytest.mark.parametrize(
    "date_obj",
    [
        # Orario senza offset con il fuso di Notion: 20:30 a New York = 02:30 dell'1/1 a Roma.
        {"start": "2026-12-31T20:30:00.000", "end": None, "time_zone": "America/New_York"},
        {"start": "2026-12-31T20:30:00.000-05:00", "end": None, "time_zone": "America/New_York"},
    ],
)
def test_query_transactions_uses_the_time_zone_of_the_notion_date(
    monkeypatch: MonkeyPatch, date_obj: dict[str, Any]
) -> None:
    page = _tx_page("tx-ny", "cena", 30, "2026-12-31")
    page["properties"]["Date"]["date"] = date_obj
    gateway, _ = _tx_gateway(monkeypatch, [page])

    january = gateway.query_transactions(dt.date(2027, 1, 1), dt.date(2027, 1, 31))
    december = gateway.query_transactions(dt.date(2026, 12, 1), dt.date(2026, 12, 31))

    assert [(r.page_id, r.date) for r in january] == [("tx-ny", dt.date(2027, 1, 1))]
    assert december == []


@pytest.mark.parametrize(
    ("date_obj", "expected"),
    [
        # L'offset decide anche se c'e un time_zone diverso.
        (
            {"start": "2026-12-31T23:30:00.000+01:00", "time_zone": "America/New_York"},
            dt.date(2026, 12, 31),
        ),
        # time_zone null su un orario senza offset: l'orario e gia locale.
        ({"start": "2026-12-31T23:30:00.000", "time_zone": None}, dt.date(2026, 12, 31)),
        # Data senza orario: il fuso non sposta il giorno.
        ({"start": "2027-01-01", "time_zone": "America/New_York"}, dt.date(2027, 1, 1)),
        (
            {"start": "2026-12-31T20:30:00.000", "time_zone": "America/New_York"},
            dt.date(2027, 1, 1),
        ),
    ],
)
def test_query_and_read_by_id_agree_on_the_local_day(
    monkeypatch: MonkeyPatch, date_obj: dict[str, Any], expected: dt.date
) -> None:
    # Review report-edge-cases (ricontrollo): stesse regole per la query e per la lettura per id.
    page = _tx_page("tx-tz", "cena", 30, "2026-12-31")
    page["properties"]["Date"]["date"] = date_obj
    gateway, client = _tx_gateway(monkeypatch, [page])
    client_pages: Any = gateway.client.pages
    client_pages.retrieve = lambda page_id: page

    found = gateway.query_transactions(dt.date(2026, 12, 1), dt.date(2027, 1, 31))
    by_id = gateway.read_transaction("tx-tz")

    assert [(r.page_id, r.date) for r in found] == [("tx-tz", expected)]
    assert by_id is not None and by_id.date == expected


@pytest.mark.parametrize(
    "date_obj",
    [
        {"start": 20261101},
        {"start": "2026-13-45"},
        {"start": ""},
        {"end": "2026-11-02"},
        "2026-11-01",
        {"start": "2026-11-01T10:00:00.000", "time_zone": ""},
        {"start": "2026-11-01T10:00:00.000", "time_zone": 5},
    ],
    ids=["numeric", "bad-string", "empty", "no-start", "not-an-object", "tz-empty", "tz-number"],
)
def test_malformed_transaction_date_is_invalid_data(
    monkeypatch: MonkeyPatch, date_obj: Any
) -> None:
    # None solo per le date assenti: una data malformata non deve sparire dai totali.
    page = _tx_page("tx-bad", "spesa", 30, "2026-11-01")
    page["properties"]["Date"]["date"] = date_obj
    gateway, _ = _tx_gateway(monkeypatch, [page])

    with pytest.raises(InvalidDataError):
        gateway.query_transactions(
            dt.date(2026, 11, 1), dt.date(2026, 11, 30), include_undated=True
        )


def test_time_zone_is_not_needed_with_an_offset_or_without_a_time(
    monkeypatch: MonkeyPatch,
) -> None:
    pages = [
        _tx_page("tx-offset", "a", 1, "2026-11-01"),
        _tx_page("tx-day", "b", 2, "2026-11-02"),
    ]
    pages[0]["properties"]["Date"]["date"] = {
        "start": "2026-11-01T10:00:00.000+01:00",
        "time_zone": "",
    }
    pages[1]["properties"]["Date"]["date"] = {"start": "2026-11-02", "time_zone": ""}
    gateway, _ = _tx_gateway(monkeypatch, pages)

    rows = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert [r.date for r in rows] == [dt.date(2026, 11, 1), dt.date(2026, 11, 2)]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-11-30", dt.date(2026, 11, 30)),
        ("2026-11-30T23:30:00.000+01:00", dt.date(2026, 11, 30)),
        # 23:30 UTC del 30/11 e gia il 1/12 a Roma (UTC+1 in inverno).
        ("2026-11-30T23:30:00.000Z", dt.date(2026, 12, 1)),
        ("2026-11-30T23:30:00", dt.date(2026, 11, 30)),
    ],
)
def test_parse_notion_date_uses_europe_rome(raw: str, expected: dt.date) -> None:
    assert NotionGateway._parse_notion_date(raw) == expected


# ---------- last_edited_time e update_categories (passo 3) ----------


def test_query_transactions_keeps_last_edited_time(monkeypatch: MonkeyPatch) -> None:
    page = _tx_page("tx-1", "poker", 10, "2026-11-01", outcome=("out-needs",))
    page["last_edited_time"] = "2026-11-02T10:15:00.000Z"
    gateway, _ = _tx_gateway(monkeypatch, [page])

    rows = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert rows[0].last_edited_time == "2026-11-02T10:15:00.000Z"


def test_query_transactions_last_edited_time_defaults_to_none(monkeypatch: MonkeyPatch) -> None:
    gateway, _ = _tx_gateway(monkeypatch, [_tx_page("tx-1", "x", 1, "2026-11-01")])

    rows = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert rows[0].last_edited_time is None


EDITED = "2026-11-02T10:15:00.000Z"


def _current_page(
    outcome: tuple[str, ...] = ("out-wants",),
    income: tuple[str, ...] = (),
    **fields: Any,
) -> dict[str, Any]:
    """Pagina come la restituisce pages.retrieve, con le relation delle categorie."""
    page: dict[str, Any] = {
        "id": "tx-1",
        "last_edited_time": EDITED,
        "archived": False,
        "properties": {"Outcome": _rel(*outcome), "Income": _rel(*income)},
    }
    page.update(fields)
    return page


def _update_gateway(
    monkeypatch: MonkeyPatch, page: dict[str, Any] | None = None
) -> tuple[NotionGateway, FakeClient]:
    gateway, client = _gateway(
        monkeypatch,
        pages={
            "db-acc": [_page("acc-hype", "Hype")],
            "db-out": [_page("out-wants", "Wants"), _page("out-poker", "Poker")],
            "db-inc": [_page("inc-poker", "Poker"), _page("inc-other", "Other Income")],
        },
    )
    current = page or _current_page()
    client.pages.retrieve = lambda page_id: current  # type: ignore[attr-defined]
    gateway.read_taxonomy()
    return gateway, client


def test_update_categories_replaces_outcome_and_clears_income(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _update_gateway(monkeypatch)

    gateway.update_categories(
        "tx-1",
        outcome=["Poker"],
        income=None,
        expected_last_edited_time=EDITED,
        expected_outcome=["Wants"],
        expected_income=[],
    )

    assert client.pages.updates == [
        {
            "page_id": "tx-1",
            "properties": {
                "Outcome": {"relation": [{"id": "out-poker"}]},
                "Income": {"relation": []},
            },
        }
    ]


def test_update_categories_income_side(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _update_gateway(monkeypatch)

    gateway.update_categories(
        "tx-1",
        outcome=None,
        income=["Poker"],
        expected_last_edited_time=EDITED,
        expected_outcome=["Wants"],
        expected_income=[],
    )

    assert client.pages.updates[0]["properties"] == {
        "Outcome": {"relation": []},
        "Income": {"relation": [{"id": "inc-poker"}]},
    }


@pytest.mark.parametrize(
    ("outcome", "income"),
    [(None, None), ([], []), (["Poker"], ["Poker"])],
)
def test_update_categories_enforces_xor_before_writing(
    monkeypatch: MonkeyPatch, outcome: list[str] | None, income: list[str] | None
) -> None:
    gateway, client = _update_gateway(monkeypatch)

    with pytest.raises(ValueError, match="XOR"):
        gateway.update_categories(
            "tx-1",
            outcome=outcome,
            income=income,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


def test_update_categories_refuses_page_edited_since_preview(monkeypatch: MonkeyPatch) -> None:
    page = _current_page(last_edited_time="2026-11-05T08:00:00.000Z")
    gateway, client = _update_gateway(monkeypatch, page)

    with pytest.raises(notion_gateway.StalePageError):
        gateway.update_categories(
            "tx-1",
            outcome=["Poker"],
            income=None,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


@pytest.mark.parametrize("prop", ["Outcome", "Income"])
def test_update_categories_refuses_a_truncated_relation(
    monkeypatch: MonkeyPatch, prop: str
) -> None:
    # Review report-edge-cases: le prime categorie uguali all'anteprima non bastano se Notion ha
    # troncato la relation (la pagina ha piu categorie di quelle lette).
    page = _current_page()
    page["properties"][prop]["has_more"] = True
    gateway, client = _update_gateway(monkeypatch, page)

    with pytest.raises(notion_gateway.StalePageError):
        gateway.update_categories(
            "tx-1",
            outcome=["Poker"],
            income=None,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


@pytest.mark.parametrize("flag", ["archived", "in_trash"])
def test_update_categories_refuses_archived_page(monkeypatch: MonkeyPatch, flag: str) -> None:
    page = _current_page()
    page[flag] = True
    gateway, client = _update_gateway(monkeypatch, page)

    with pytest.raises(notion_gateway.StalePageError):
        gateway.update_categories(
            "tx-1",
            outcome=["Poker"],
            income=None,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


def test_update_categories_unknown_category_fails_before_writing(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway, client = _update_gateway(monkeypatch)

    with pytest.raises(ValueError, match="Missing related pages"):
        gateway.update_categories(
            "tx-1",
            outcome=["Inesistente"],
            income=None,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


def test_update_categories_refuses_page_whose_categories_changed_in_the_same_minute(
    monkeypatch: MonkeyPatch,
) -> None:
    # Notion arrotonda last_edited_time al minuto: il timestamp coincide, le categorie no.
    page = _current_page(outcome=("out-poker",))
    gateway, client = _update_gateway(monkeypatch, page)

    with pytest.raises(notion_gateway.StalePageError):
        gateway.update_categories(
            "tx-1",
            outcome=["Poker"],
            income=None,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


def test_update_categories_refuses_unexpected_income_categories(monkeypatch: MonkeyPatch) -> None:
    page = _current_page(income=("inc-other",))
    gateway, client = _update_gateway(monkeypatch, page)

    with pytest.raises(notion_gateway.StalePageError):
        gateway.update_categories(
            "tx-1",
            outcome=["Poker"],
            income=None,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


def test_update_categories_refuses_unresolved_current_relations(monkeypatch: MonkeyPatch) -> None:
    page = _current_page(outcome=("out-wants", "id-sconosciuto"))
    gateway, client = _update_gateway(monkeypatch, page)

    with pytest.raises(notion_gateway.StalePageError):
        gateway.update_categories(
            "tx-1",
            outcome=["Poker"],
            income=None,
            expected_last_edited_time=EDITED,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


@pytest.mark.parametrize("edited", ["", "   "])
def test_update_categories_rejects_empty_expected_timestamp(
    monkeypatch: MonkeyPatch, edited: str
) -> None:
    page = _current_page(last_edited_time=edited)
    gateway, client = _update_gateway(monkeypatch, page)

    with pytest.raises(ValueError, match="last_edited_time"):
        gateway.update_categories(
            "tx-1",
            outcome=["Poker"],
            income=None,
            expected_last_edited_time=edited,
            expected_outcome=["Wants"],
            expected_income=[],
        )

    assert client.pages.updates == []


# ---------- Budget delle categorie (passo 5) ----------


def _budget_page(page_id: str, title: str, budget: Any) -> dict[str, Any]:
    page = _page(page_id, title)
    if budget is not ...:
        page["properties"]["Budget"] = {"type": "number", "number": budget}
    return page


def test_read_category_budgets_reads_outcome_budget_as_decimal(monkeypatch: MonkeyPatch) -> None:
    gateway, _ = _gateway(
        monkeypatch,
        pages={
            "db-acc": [_page("acc-hype", "Hype")],
            "db-out": [
                _budget_page("o1", "Casa", 550),
                _budget_page("o2", "Eating Out and Takeway", 150.5),
                _budget_page("o3", "Fun", None),
                _budget_page("o4", "Senza Property", ...),
                _budget_page("o5", "  ", 99),
            ],
            "db-inc": [_page("inc-salary", "Salary")],
        },
    )

    budgets = gateway.read_category_budgets()

    assert budgets == {"Casa": Decimal("550"), "Eating Out and Takeway": Decimal("150.5")}
    assert all(isinstance(v, Decimal) for v in budgets.values())


def _budget_gateway(monkeypatch: MonkeyPatch, pages: list[dict[str, Any]]) -> NotionGateway:
    gateway, _ = _gateway(
        monkeypatch,
        pages={"db-acc": [_page("acc-hype", "Hype")], "db-out": pages, "db-inc": []},
    )
    return gateway


def test_read_category_budgets_accepts_duplicates_with_the_same_budget(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway = _budget_gateway(
        monkeypatch,
        [
            _budget_page("o1", "Casa", 50),
            _budget_page("o2", "Fun", 10),
            _budget_page("o3", "Casa", 50),
        ],
    )

    assert gateway.read_category_budgets() == {"Casa": Decimal("50"), "Fun": Decimal("10")}


def test_read_category_budgets_rejects_ambiguous_duplicates(monkeypatch: MonkeyPatch) -> None:
    gateway = _budget_gateway(
        monkeypatch,
        [
            _budget_page("o1", "Casa", 50),
            _budget_page("o2", "Fun", 10),
            _budget_page("o3", "Casa", 100),
        ],
    )

    with pytest.raises(InvalidDataError, match="Casa") as info:
        gateway.read_category_budgets()
    # Il messaggio puo arrivare all'utente: nessun importo.
    assert "50" not in str(info.value) and "100" not in str(info.value)


@pytest.mark.parametrize("value", [True, float("nan"), float("inf")])
def test_read_category_budgets_rejects_malformed_numbers(
    monkeypatch: MonkeyPatch, value: Any
) -> None:
    gateway = _budget_gateway(monkeypatch, [_budget_page("o1", "Casa", value)])

    with pytest.raises(InvalidDataError, match="Casa") as info:
        gateway.read_category_budgets()
    assert repr(value) not in str(info.value)


def test_read_category_budgets_rejects_duplicate_with_and_without_budget(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway = _budget_gateway(
        monkeypatch, [_budget_page("o1", "Casa", None), _budget_page("o2", "Casa", 100)]
    )

    with pytest.raises(InvalidDataError, match="Casa"):
        gateway.read_category_budgets()


@pytest.mark.parametrize(
    "budget_schema",
    [None, {"type": "formula"}, {"type": "rich_text"}],
    ids=["missing", "formula", "text"],
)
def test_read_category_budgets_requires_a_numeric_budget_column(
    monkeypatch: MonkeyPatch, budget_schema: dict[str, Any] | None
) -> None:
    # Report-integrity: senza la colonna Budget numerica le regole di categoria sparirebbero in
    # silenzio; e un errore di schema, mai "nessun budget".
    gateway, client = _gateway(
        monkeypatch,
        pages={"db-acc": [], "db-out": [_budget_page("o1", "Casa", ...)], "db-inc": []},
    )
    schema: dict[str, Any] = {"Name": {"type": "title"}}
    if budget_schema is not None:
        schema["Budget"] = budget_schema
    client.databases.schemas["db-out"] = schema

    with pytest.raises(InvalidDataError, match="Budget"):
        gateway.read_category_budgets()
    assert "db-out" in client.databases.retrieved


def test_read_category_budgets_with_the_column_but_no_values_is_empty(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway = _budget_gateway(monkeypatch, [_budget_page("o1", "Casa", None)])

    assert gateway.read_category_budgets() == {}


# ---------- paginazione incompleta e relation troncate (review passo 6) ----------


class BrokenCursorDatabases(FakeTxDatabases):
    """Notion risponde has_more=True ma senza next_cursor, su ogni database."""

    def query(self, **kwargs: Any) -> dict[str, Any]:
        result = dict(super().query(**kwargs))
        result["has_more"] = True
        result["next_cursor"] = None
        return result


def _broken_gateway(monkeypatch: MonkeyPatch) -> NotionGateway:
    gateway, client = _gateway(monkeypatch)
    client.databases = BrokenCursorDatabases(
        client.databases.props, client.databases.pages, [_tx_page("tx-1", "x", 1, "2026-11-01")]
    )
    return gateway


def test_query_transactions_refuses_incomplete_pagination(monkeypatch: MonkeyPatch) -> None:
    gateway = _broken_gateway(monkeypatch)

    with pytest.raises(RuntimeError, match="paginazione"):
        gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))


def test_taxonomy_and_budgets_refuse_incomplete_pagination(monkeypatch: MonkeyPatch) -> None:
    gateway = _broken_gateway(monkeypatch)

    with pytest.raises(RuntimeError, match="paginazione"):
        gateway.read_taxonomy()
    with pytest.raises(RuntimeError, match="paginazione"):
        gateway.read_category_budgets()


def test_truncated_relation_marks_the_row_as_unresolved(monkeypatch: MonkeyPatch) -> None:
    # Una relation troncata darebbe conti parziali. Prima faceva fallire tutta la lettura, anche
    # per una riga del giorno di margine (review envelope-command): ora la riga e marcata come non
    # risolta, cosi nella finestra effettiva il report e incompleto e nel margine e ignorata.
    page = _tx_page("tx-1", "spesa", 10, "2026-11-01", outcome=("out-needs",))
    page["properties"]["Outcome"]["has_more"] = True
    other = _tx_page("tx-2", "altra spesa", 5, "2026-11-02", outcome=("out-super",))
    gateway, _ = _tx_gateway(monkeypatch, [page, other])

    rows = gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))

    assert [r.page_id for r in rows] == ["tx-1", "tx-2"]
    assert rows[0].outcome_categories == ("Needs",)
    assert rows[0].unresolved_relations["Outcome"] == (notion_gateway.TRUNCATED_RELATION,)
    assert rows[1].unresolved_relations == {}


# ---------- buste virtuali (passo 9) ----------

ENV_DB = "db-env"


def _env_page(
    page_id: str,
    title: str,
    *,
    tipo: str | None = "accantonamento",
    saldo: Any = 50,
    data_saldo: str | None = "2026-11-30",
    previsto: Any = 200.5,
    scadenza: str | None = "2027-03-31",
    periodicita: Any = 12,
    quota_manuale: Any = None,
    parole: str = "caldaia, revisione caldaia ,, ",
    attivo: Any = True,
) -> dict[str, Any]:
    page = _page(page_id, title)
    props = page["properties"]
    props["Tipo"] = {"type": "select", "select": None if tipo is None else {"name": tipo}}
    props["Saldo iniziale"] = {"type": "number", "number": saldo}
    props["Data saldo iniziale"] = {
        "type": "date",
        "date": None if data_saldo is None else {"start": data_saldo},
    }
    props["Importo previsto"] = {"type": "number", "number": previsto}
    props["Scadenza"] = {"type": "date", "date": None if scadenza is None else {"start": scadenza}}
    props["Periodicita (mesi)"] = {"type": "number", "number": periodicita}
    props["Quota manuale"] = {"type": "number", "number": quota_manuale}
    # La formula esiste in Notion ma il motore non la legge mai.
    props["Quota mensile"] = {"type": "formula", "formula": {"type": "number", "number": 999}}
    props["Parole chiave"] = {
        "type": "rich_text",
        "rich_text": [{"plain_text": parole[:5]}, {"plain_text": parole[5:]}] if parole else [],
    }
    props["Attivo"] = {"type": "checkbox", "checkbox": attivo}
    return page


def _env_gateway(
    monkeypatch: MonkeyPatch, pages: list[dict[str, Any]]
) -> tuple[NotionGateway, FakeClient]:
    gateway, client = _gateway(
        monkeypatch,
        pages={
            "db-acc": [_page("acc-hype", "Hype")],
            "db-out": [],
            "db-inc": [],
            ENV_DB: pages,
        },
    )
    client.databases.schemas[ENV_DB] = _env_schema()
    return gateway, client


ENV_SCHEMA_TYPES = {
    "Name": "title",
    "Tipo": "select",
    "Saldo iniziale": "number",
    "Data saldo iniziale": "date",
    "Importo previsto": "number",
    "Scadenza": "date",
    "Periodicita (mesi)": "number",
    "Quota manuale": "number",
    "Quota mensile": "formula",
    "Parole chiave": "rich_text",
    "Attivo": "checkbox",
}


def _env_schema(**overrides: str | None) -> dict[str, Any]:
    types: dict[str, str | None] = {**ENV_SCHEMA_TYPES, **overrides}
    return {name: {"type": kind} for name, kind in types.items() if kind is not None}


def test_read_envelopes_parses_active_envelopes_and_paginates(monkeypatch: MonkeyPatch) -> None:
    pages = [
        _env_page("e1", "Revisione caldaia"),
        _env_page(
            "e2",
            "Spese comuni",
            previsto=None,
            scadenza=None,
            periodicita=None,
            quota_manuale=15.5,
            parole="spese comuni",
        ),
        _env_page("e3", "Vecchia busta", attivo=False, saldo=None, tipo="boh"),
        _env_page(
            "e4",
            "Gioco Online",
            tipo="bankroll",
            saldo=100,
            previsto=None,
            scadenza=None,
            periodicita=None,
            parole="",
        ),
    ]
    gateway, client = _env_gateway(monkeypatch, pages)

    envelopes = {e.name: e for e in gateway.read_envelopes(ENV_DB)}

    assert set(envelopes) == {"Revisione caldaia", "Spese comuni", "Gioco Online"}
    caldaia = envelopes["Revisione caldaia"]
    assert caldaia.page_id == "e1"
    assert caldaia.kind == "accantonamento"
    assert caldaia.initial_balance == Decimal("50")
    assert caldaia.initial_date == dt.date(2026, 11, 30)
    assert caldaia.target_amount == Decimal("200.5")
    assert caldaia.due_date == dt.date(2027, 3, 31)
    assert caldaia.period_months == 12
    assert caldaia.manual_quota is None
    assert caldaia.keywords == ("caldaia", "revisione caldaia")
    assert envelopes["Spese comuni"].manual_quota == Decimal("15.5")
    assert envelopes["Gioco Online"].kind == "bankroll"
    assert envelopes["Gioco Online"].keywords == ()
    assert all(isinstance(e.initial_balance, Decimal) for e in envelopes.values())
    # paginazione a blocchi di 2, sempre sul DB indicato, nessuna scrittura
    env_queries = [q for q in client.databases.queries if q["database_id"] == ENV_DB]
    assert len(env_queries) == 2
    assert client.pages.created == [] and client.pages.updates == []


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"saldo": None}, "Saldo iniziale"),
        ({"saldo": True}, "Saldo iniziale"),
        ({"saldo": float("nan")}, "Saldo iniziale"),
        ({"data_saldo": None}, "Data saldo iniziale"),
        ({"tipo": None}, "Tipo"),
        ({"tipo": "salvadanaio"}, "Tipo"),
        ({"periodicita": 1.5}, "Periodicita"),
        ({"previsto": float("inf")}, "Importo previsto"),
        ({"scadenza": None}, "Quota manuale"),  # nessuna scadenza ne quota manuale
        ({"quota_manuale": 10}, "Quota manuale"),  # entrambe
    ],
)
def test_read_envelopes_rejects_malformed_rows_naming_the_envelope(
    monkeypatch: MonkeyPatch, kwargs: dict[str, Any], message: str
) -> None:
    gateway, _ = _env_gateway(monkeypatch, [_env_page("e1", "Busta Strana", **kwargs)])

    with pytest.raises(InvalidDataError, match=message) as exc:
        gateway.read_envelopes(ENV_DB)
    assert "Busta Strana" in str(exc.value)


def test_read_envelopes_rejects_an_active_row_without_name(monkeypatch: MonkeyPatch) -> None:
    gateway, _ = _env_gateway(monkeypatch, [_env_page("e1", "   ")])

    with pytest.raises(InvalidDataError, match="senza nome"):
        gateway.read_envelopes(ENV_DB)


def test_read_envelopes_rejects_missing_properties(monkeypatch: MonkeyPatch) -> None:
    page = _env_page("e1", "Revisione caldaia")
    del page["properties"]["Saldo iniziale"]
    gateway, _ = _env_gateway(monkeypatch, [page])

    with pytest.raises(InvalidDataError, match="Saldo iniziale"):
        gateway.read_envelopes(ENV_DB)


def test_read_envelopes_rejects_rows_without_the_active_checkbox(
    monkeypatch: MonkeyPatch,
) -> None:
    page = _env_page("e1", "Revisione caldaia")
    del page["properties"]["Attivo"]
    gateway, _ = _env_gateway(monkeypatch, [page])

    with pytest.raises(InvalidDataError, match="Attivo"):
        gateway.read_envelopes(ENV_DB)


def test_read_envelopes_validates_the_whole_set(monkeypatch: MonkeyPatch) -> None:
    bankroll: dict[str, Any] = dict(
        tipo="bankroll", previsto=None, scadenza=None, periodicita=None, parole=""
    )
    gateway, _ = _env_gateway(
        monkeypatch,
        [_env_page("b1", "Gioco Uno", **bankroll), _env_page("b2", "Gioco Due", **bankroll)],
    )

    with pytest.raises(InvalidDataError, match="bankroll"):
        gateway.read_envelopes(ENV_DB)


def test_read_envelopes_refuses_incomplete_pagination(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _env_gateway(monkeypatch, [_env_page("e1", "Revisione caldaia")])
    client.databases = BrokenCursorDatabases(client.databases.props, client.databases.pages, [])
    client.databases.schemas[ENV_DB] = _env_schema()

    with pytest.raises(RuntimeError, match="paginazione"):
        gateway.read_envelopes(ENV_DB)


# ---------- review del passo 9: schema e tipi delle buste ----------


@pytest.mark.parametrize(
    ("override", "prop"),
    [
        ({"Parole chiave": "select"}, "Parole chiave"),
        ({"Attivo": None}, "Attivo"),
        ({"Saldo iniziale": "rich_text"}, "Saldo iniziale"),
        ({"Scadenza": None}, "Scadenza"),
        ({"Tipo": "multi_select"}, "Tipo"),
        ({"Quota manuale": None}, "Quota manuale"),
    ],
)
def test_read_envelopes_checks_the_database_schema_even_when_empty(
    monkeypatch: MonkeyPatch, override: dict[str, str | None], prop: str
) -> None:
    gateway, client = _env_gateway(monkeypatch, [])
    client.databases.schemas[ENV_DB] = _env_schema(**override)

    with pytest.raises(InvalidDataError, match=prop):
        gateway.read_envelopes(ENV_DB)


def test_read_envelopes_with_a_valid_empty_database_returns_nothing(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway, client = _env_gateway(monkeypatch, [])

    assert gateway.read_envelopes(ENV_DB) == []
    assert ENV_DB in client.databases.retrieved


def test_read_envelopes_rejects_a_non_boolean_active_value(monkeypatch: MonkeyPatch) -> None:
    gateway, _ = _env_gateway(monkeypatch, [_env_page("e1", "Revisione caldaia", attivo=None)])

    with pytest.raises(InvalidDataError, match="Attivo"):
        gateway.read_envelopes(ENV_DB)


def test_read_envelopes_rejects_keywords_of_the_wrong_type_on_a_row(
    monkeypatch: MonkeyPatch,
) -> None:
    page = _env_page("e1", "Revisione caldaia")
    page["properties"]["Parole chiave"] = {"type": "select", "select": {"name": "caldaia"}}
    gateway, _ = _env_gateway(monkeypatch, [page])

    with pytest.raises(InvalidDataError, match="Parole chiave"):
        gateway.read_envelopes(ENV_DB)


def test_read_envelopes_rejects_optional_numbers_of_the_wrong_type_on_a_row(
    monkeypatch: MonkeyPatch,
) -> None:
    page = _env_page("e1", "Revisione caldaia")
    page["properties"]["Quota manuale"] = {"type": "rich_text", "rich_text": []}
    gateway, _ = _env_gateway(monkeypatch, [page])

    with pytest.raises(InvalidDataError, match="Quota manuale"):
        gateway.read_envelopes(ENV_DB)


@pytest.mark.parametrize(
    ("prop", "value", "label"),
    [
        ("Parole chiave", {"type": "rich_text", "rich_text": [{}]}, "Parole chiave"),
        ("Parole chiave", {"type": "rich_text"}, "Parole chiave"),
        ("Scadenza", {"type": "date", "date": {}}, "Scadenza"),
        ("Quota manuale", {"type": "number"}, "Quota manuale"),
    ],
)
def test_read_envelopes_rejects_malformed_values_of_the_right_type(
    monkeypatch: MonkeyPatch, prop: str, value: dict[str, Any], label: str
) -> None:
    page = _env_page("e1", "Revisione caldaia")
    page["properties"][prop] = value
    gateway, _ = _env_gateway(monkeypatch, [page])

    with pytest.raises(InvalidDataError, match=label):
        gateway.read_envelopes(ENV_DB)


# ---------- review report-integrity: schema delle transazioni e messaggi delle buste ----------


@pytest.mark.parametrize(
    ("prop", "override"),
    [
        ("Income", None),
        ("Outcome", {"type": "rich_text"}),
        ("Account", None),
        ("Amount", {"type": "formula"}),
        ("Date", None),
        ("Name", {"type": "rich_text"}),
    ],
)
def test_query_transactions_requires_the_transaction_schema(
    monkeypatch: MonkeyPatch, prop: str, override: dict[str, Any] | None
) -> None:
    # Una colonna rinominata farebbe leggere la relation come vuota: entrate sparite in silenzio.
    schema = _schema()
    if override is None:
        del schema[prop]
    else:
        schema[prop] = override
    gateway, client = _gateway(monkeypatch, props=schema)
    client.databases = FakeTxDatabases(schema, client.databases.pages, [])

    with pytest.raises(InvalidDataError, match=prop):
        gateway.query_transactions(dt.date(2026, 11, 1), dt.date(2026, 11, 30))


def test_read_category_budgets_requires_the_name_title(monkeypatch: MonkeyPatch) -> None:
    gateway, client = _gateway(
        monkeypatch,
        pages={"db-acc": [], "db-out": [_budget_page("o1", "Casa", 50)], "db-inc": []},
    )
    client.databases.schemas["db-out"] = {
        "Nome": {"type": "title"},
        "Budget": {"type": "number"},
    }

    with pytest.raises(InvalidDataError, match="Name"):
        gateway.read_category_budgets()


def test_unknown_envelope_type_is_not_echoed(monkeypatch: MonkeyPatch) -> None:
    gateway, _ = _env_gateway(monkeypatch, [_env_page("e1", "Busta Strana", tipo="123,45")])

    with pytest.raises(InvalidDataError, match="Tipo") as info:
        gateway.read_envelopes(ENV_DB)
    assert "Busta Strana" in str(info.value)
    assert "123" not in str(info.value)


def test_active_checkbox_error_names_the_envelope(monkeypatch: MonkeyPatch) -> None:
    page = _env_page("e1", "Revisione caldaia", attivo=None)
    gateway, _ = _env_gateway(monkeypatch, [page])

    with pytest.raises(InvalidDataError, match="Attivo") as info:
        gateway.read_envelopes(ENV_DB)
    assert "Revisione caldaia" in str(info.value)


# ---------- ricontrollo Codex report-integrity ----------


def test_read_category_budgets_checks_the_transaction_schema_first(
    monkeypatch: MonkeyPatch,
) -> None:
    schema = _schema()
    schema["Categoria"] = schema.pop("Outcome")
    gateway, _ = _gateway(monkeypatch, props=schema)

    with pytest.raises(InvalidDataError, match="Outcome"):
        gateway.read_category_budgets()


def test_inactive_envelope_with_a_malformed_title_is_skipped(monkeypatch: MonkeyPatch) -> None:
    page = _env_page("e1", "Vecchia busta", attivo=False)
    page["properties"]["Name"]["title"] = [{"plain_text": None}]
    gateway, _ = _env_gateway(monkeypatch, [page])

    assert gateway.read_envelopes(ENV_DB) == []


@pytest.mark.parametrize(
    ("date_obj", "expected"),
    [
        ({"start": "2026-11-30T20:30:00.000", "time_zone": "America/New_York"}, "ok"),
        ({"start": "2026-11-30T20:30:00.000", "time_zone": ""}, "error"),
        ({"start": "2026-11-30T20:30:00.000", "time_zone": 3}, "error"),
    ],
)
def test_envelope_dates_use_the_time_zone_and_reject_a_malformed_one(
    monkeypatch: MonkeyPatch, date_obj: dict[str, Any], expected: str
) -> None:
    # Review report-edge-cases (ricontrollo): stesse regole delle transazioni per le buste.
    page = _env_page("e1", "Revisione caldaia")
    page["properties"]["Data saldo iniziale"]["date"] = date_obj
    gateway, _ = _env_gateway(monkeypatch, [page])

    if expected == "ok":
        (envelope,) = gateway.read_envelopes(ENV_DB)
        assert envelope.initial_date == dt.date(2026, 12, 1)
    else:
        with pytest.raises(InvalidDataError, match="Revisione caldaia"):
            gateway.read_envelopes(ENV_DB)


# --- blocco free-savings: lettura del conto centrale ------------------------------------------


def _account_page(page_id: str, title: str, starting: Any) -> dict[str, Any]:
    page = _page(page_id, title)
    if starting is not ...:
        page["properties"]["Starting Balance"] = {"type": "number", "number": starting}
    return page


ACCOUNT_SCHEMA: dict[str, Any] = {
    "Name": {"type": "title"},
    "Starting Balance": {"type": "number"},
    "Current Balance": {"type": "formula"},
}


def _account_gateway(
    monkeypatch: MonkeyPatch,
    accounts: list[dict[str, Any]],
    tx_pages: list[dict[str, Any]],
    schema: dict[str, Any] | None = None,
) -> tuple[NotionGateway, FakeTxDatabases]:
    gateway, client = _gateway(
        monkeypatch,
        pages={
            "db-acc": accounts,
            "db-out": [_page("out-casa", "Casa")],
            "db-inc": [_page("inc-salary", "Salary")],
        },
    )
    dbs = FakeTxDatabases(client.databases.props, client.databases.pages, tx_pages)
    dbs.schemas["db-acc"] = ACCOUNT_SCHEMA if schema is None else schema
    client.databases = dbs
    return gateway, dbs


def test_read_account_reads_starting_balance_and_every_row_of_the_account(
    monkeypatch: MonkeyPatch,
) -> None:
    accounts = [
        _account_page("acc-other", "Altro Conto", 5),
        _account_page("acc-cc", "Conto Centrale", 1000.5),
    ]
    tx_pages = [
        _tx_page("t1", "stipendio", 200, "2026-11-01", account=("acc-cc",), income=("inc-salary",)),
        _tx_page("t2", "affitto", 50, "2026-11-02", account=("acc-cc",), outcome=("out-casa",)),
        _tx_page("t3", "senza data", 10, None, account=("acc-cc",), income=("inc-salary",)),
    ]
    gateway, dbs = _account_gateway(monkeypatch, accounts, tx_pages)

    data = gateway.read_account("Conto Centrale")

    assert data.starting_balance == Decimal("1000.5")
    assert isinstance(data.starting_balance, Decimal)
    assert [r.page_id for r in data.rows] == ["t1", "t2", "t3"]
    assert data.rows[0].accounts == ("Conto Centrale",)
    assert data.rows[0].income_categories == ("Salary",)
    assert data.rows[1].outcome_categories == ("Casa",)
    assert data.rows[2].date is None
    # Tutte le righe del conto, anche senza data: filtro sulla sola relation, paginato.
    assert len(dbs.tx_queries) == 2
    assert dbs.tx_queries[0]["filter"] == {
        "property": "Account",
        "relation": {"contains": "acc-cc"},
    }
    assert [q.get("start_cursor") for q in dbs.tx_queries[1:]] == ["2"]


def test_read_account_with_empty_starting_balance_starts_from_zero(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway, _ = _account_gateway(
        monkeypatch, [_account_page("acc-cc", "Conto Centrale", None)], []
    )

    data = gateway.read_account("Conto Centrale")

    assert data.starting_balance == Decimal("0")
    assert data.rows == ()


@pytest.mark.parametrize(
    "accounts",
    [
        [_account_page("acc-other", "Altro Conto", 5)],
        [
            _account_page("acc-cc", "Conto Centrale", 1),
            _account_page("acc-cc-2", "Conto Centrale", 2),
        ],
    ],
    ids=["missing", "duplicate"],
)
def test_read_account_requires_exactly_one_account_with_that_name(
    monkeypatch: MonkeyPatch, accounts: list[dict[str, Any]]
) -> None:
    gateway, dbs = _account_gateway(monkeypatch, accounts, [])

    with pytest.raises(InvalidDataError, match="Conto Centrale"):
        gateway.read_account("Conto Centrale")
    assert dbs.tx_queries == []


@pytest.mark.parametrize(
    "schema",
    [
        {"Name": {"type": "title"}},
        {"Name": {"type": "title"}, "Starting Balance": {"type": "rich_text"}},
    ],
    ids=["missing", "not-a-number"],
)
def test_read_account_requires_a_numeric_starting_balance_column(
    monkeypatch: MonkeyPatch, schema: dict[str, Any]
) -> None:
    gateway, _ = _account_gateway(
        monkeypatch, [_account_page("acc-cc", "Conto Centrale", 1)], [], schema=schema
    )

    with pytest.raises(InvalidDataError, match="Starting Balance"):
        gateway.read_account("Conto Centrale")


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf")])
def test_read_account_rejects_a_malformed_starting_balance(
    monkeypatch: MonkeyPatch, bad: Any
) -> None:
    gateway, _ = _account_gateway(monkeypatch, [_account_page("acc-cc", "Conto Centrale", bad)], [])

    with pytest.raises(InvalidDataError, match="Conto Centrale"):
        gateway.read_account("Conto Centrale")


# --- review Codex free-savings: letture parziali o cambiate durante la lettura -----------------


def test_read_account_uses_the_current_titles_of_the_accounts(monkeypatch: MonkeyPatch) -> None:
    tx_pages = [
        _tx_page("t1", "spesa", 50, "2026-11-01", account=("acc-cc",), outcome=("out-casa",))
    ]
    gateway, dbs = _account_gateway(
        monkeypatch, [_account_page("acc-cc", "Vecchio Nome", 100)], tx_pages
    )
    gateway.read_taxonomy()  # cache con il vecchio titolo, come dopo la query delle buste
    dbs.pages["db-acc"][0] = _account_page("acc-cc", "Conto Centrale", 100)

    data = gateway.read_account("Conto Centrale")

    assert data.rows[0].accounts == ("Conto Centrale",)


def test_read_account_rejects_an_account_page_without_starting_balance(
    monkeypatch: MonkeyPatch,
) -> None:
    gateway, _ = _account_gateway(monkeypatch, [_account_page("acc-cc", "Conto Centrale", ...)], [])

    with pytest.raises(InvalidDataError, match="Conto Centrale"):
        gateway.read_account("Conto Centrale")


@pytest.mark.parametrize("prop", ["Date", "Amount", "Account", "Outcome", "Income"])
def test_read_account_rejects_rows_with_omitted_properties(
    monkeypatch: MonkeyPatch, prop: str
) -> None:
    page = _tx_page("t1", "spesa", 50, "2027-01-01", account=("acc-cc",), outcome=("out-casa",))
    del page["properties"][prop]
    gateway, _ = _account_gateway(
        monkeypatch, [_account_page("acc-cc", "Conto Centrale", 1)], [page]
    )

    with pytest.raises(InvalidDataError):
        gateway.read_account("Conto Centrale")


def test_read_account_rejects_a_row_repeated_across_pages(monkeypatch: MonkeyPatch) -> None:
    first = _tx_page("t1", "spesa", 50, "2026-11-01", account=("acc-cc",), outcome=("out-casa",))
    second = _tx_page("t2", "spesa", 50, "2026-11-02", account=("acc-cc",), outcome=("out-casa",))
    gateway, _ = _account_gateway(
        monkeypatch, [_account_page("acc-cc", "Conto Centrale", 1000)], [first, second, first]
    )

    with pytest.raises(InvalidDataError, match="riprova"):
        gateway.read_account("Conto Centrale")
