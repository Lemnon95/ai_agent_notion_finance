# app/notion_gateway.py
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from notion_client import Client
from notion_client.errors import HTTPResponseError

from .analysis.envelopes import Envelope, EnvelopeKind, validate_envelopes
from .analysis.errors import InvalidDataError
from .analysis.free_savings import AccountRows
from .analysis.records import StoredTx
from .models import NotionTx
from .settings import settings
from .taxonomy import Taxonomy

LOCAL_TZ = ZoneInfo("Europe/Rome")
# Segnaposto in ``StoredTx.unresolved_relations`` per una relation che Notion ha troncato.
TRUNCATED_RELATION = "(relation troncata)"
RELATION_PROPS = ("Account", "Outcome", "Income")
# Schema minimo del DB delle transazioni letto dal report.
TX_PROPS = {
    "Name": "title",
    "Amount": "number",
    "Date": "date",
    "Account": "relation",
    "Outcome": "relation",
    "Income": "relation",
}
# Schema atteso del DB delle buste (la formula "Quota mensile" non si legge e non si controlla).
ENVELOPE_PROPS = {
    "Name": "title",
    "Tipo": "select",
    "Saldo iniziale": "number",
    "Data saldo iniziale": "date",
    "Importo previsto": "number",
    "Scadenza": "date",
    "Periodicita (mesi)": "number",
    "Quota manuale": "number",
    "Parole chiave": "rich_text",
    "Attivo": "checkbox",
}
# Property facoltativa (dal 2026-12-02): se manca nel DB ogni riga e un ciclo in corso.
ENVELOPE_CLOSED_PROP = "Chiusa il"


class StalePageError(RuntimeError):
    """La pagina e cambiata, archiviata o nel cestino dopo l'anteprima: nessun aggiornamento."""


class UncertainWriteError(Exception):
    """Notion non ha confermato la creazione: la pagina potrebbe essere stata salvata."""


def _next_cursor(response: dict[str, Any]) -> str | None:
    """
    Cursore della pagina successiva, oppure ``None`` se la risposta e completa.

    Una risposta con ``has_more`` vero ma senza ``next_cursor`` e una paginazione incompleta:
    proseguire restituirebbe risultati parziali, quindi solleva ``RuntimeError``.
    """
    if not response.get("has_more"):
        return None
    cursor = response.get("next_cursor")
    if not cursor:
        raise RuntimeError("paginazione Notion incompleta: has_more vero senza next_cursor")
    return cast(str, cursor)


class NotionGateway:
    def __init__(self) -> None:
        self.client = Client(auth=settings.notion_token.get_secret_value())
        self.db_id = settings.notion_db_id
        try:
            self._props = self._db_properties()  # cache
        except BaseException:
            # Nessuno ricevera il gateway per chiuderlo: il client si chiude qui.
            self.client.close()
            raise
        self._title_id_cache: dict[str, dict[str, str]] = {}
        # db relazionato -> {id pagina senza trattini -> titolo}; include anche i titoli duplicati.
        self._id_title_cache: dict[str, dict[str, str]] = {}
        # DB i cui titoli sono stati letti durante la query del mese in corso: un id non risolto
        # non fa rileggere un DB gia letto in questa query (al massimo una rilettura per DB).
        self._fresh_title_dbs: set[str] = set()
        # Vero se una rilettura durante la query ha trovato un titolo cambiato per un id gia noto.
        self._titles_renamed = False

    def close(self) -> None:
        """Chiude il client HTTP di Notion (il gateway non e piu utilizzabile)."""
        self.client.close()

    @staticmethod
    def _page_id_from_url(url: str) -> str:
        """Estrae l'id (32 caratteri esadecimali) dalla fine di un URL di pagina Notion."""
        match = re.search(r"([0-9a-f]{32})(?:[?#].*)?$", url.replace("-", ""))
        if not match:
            raise ValueError(f"URL Notion senza id di pagina: {url}")
        return match.group(1)

    @staticmethod
    def _norm_id(page_id: str) -> str:
        return page_id.replace("-", "").lower()

    @staticmethod
    def _page_url(page_id: str) -> str:
        clean = page_id.replace("-", "")
        return f"https://www.notion.so/{clean}"

    # ---------- HELPERS DB / PROPS ----------

    def _db_properties(self) -> dict[str, Any]:
        db = cast(dict[str, Any], self.client.databases.retrieve(self.db_id))
        props = cast(dict[str, Any], db.get("properties", {}))
        return props

    def _prop(self, name: str) -> dict[str, Any] | None:
        return cast(dict[str, Any] | None, self._props.get(name))

    def _prop_type(self, name: str) -> str | None:
        p = self._prop(name)
        return None if p is None else cast(str, p.get("type"))

    def _relation_db_id(self, prop_name: str) -> str:
        p = self._prop(prop_name)
        if not p:
            raise ValueError(f"Missing property: '{prop_name}'")
        if p.get("type") != "relation":
            raise ValueError(f"Property '{prop_name}' must be relation")
        rel = cast(dict[str, Any], p.get("relation") or {})
        dbid = cast(str | None, rel.get("database_id"))
        if not dbid:
            raise ValueError(f"{prop_name} is relation but missing 'database_id' metadata")
        return dbid

    # ---------- LIST TITLES FROM RELATED DB ----------

    @staticmethod
    def _extract_title(page: dict[str, Any], title_prop: str = "Name") -> str:
        props = cast(dict[str, Any], page.get("properties", {}))
        tp = cast(dict[str, Any], props.get(title_prop) or {})
        if tp.get("type") != "title":
            return ""
        parts = cast(list[dict[str, Any]], tp.get("title") or [])
        return "".join(p.get("plain_text", "") for p in parts).strip()

    def _query_all_pages(
        self, db_id: str, *, filter_properties: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Tutte le pagine di un database relazionato, con le sole property richieste."""
        pages: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "database_id": db_id,
                "start_cursor": cursor,
                "page_size": 100,
            }
            if filter_properties is not None:
                kwargs["filter_properties"] = filter_properties
            q = cast(dict[str, Any], self.client.databases.query(**kwargs))
            pages.extend(cast(list[dict[str, Any]], q.get("results", [])))
            cursor = _next_cursor(q)
            if cursor is None:
                break
        return pages

    @staticmethod
    def _pages_have(pages: list[dict[str, Any]], props: tuple[str, ...]) -> bool:
        """Vero se ogni pagina restituisce tutte le property indicate (anche vuote)."""
        return all(
            prop in cast(dict[str, Any], page.get("properties", {}))
            for page in pages
            for prop in props
        )

    def _fill_title_caches(
        self, db_id: str, pages: list[dict[str, Any]], title_prop: str = "Name"
    ) -> list[str]:
        """Riempie le cache titolo/id del database dalle pagine (stesse regole di sempre)."""
        titles: list[str] = []
        title_ids: dict[str, str] = {}
        id_titles: dict[str, str] = {}
        for page in pages:
            name = self._extract_title(page, title_prop=title_prop)
            if name:
                titles.append(name)
                title_ids.setdefault(name, cast(str, page["id"]))
                id_titles[self._norm_id(cast(str, page["id"]))] = name
        # dedup preservando ordine
        seen: set[str] = set()
        out: list[str] = []
        for n in titles:
            if n not in seen:
                seen.add(n)
                out.append(n)
        self._title_id_cache[db_id] = {name: title_ids[name] for name in out}
        self._id_title_cache[db_id] = id_titles
        return out

    def _list_titles_from_relation(self, prop_name: str, title_prop: str = "Name") -> list[str]:
        db_id = self._relation_db_id(prop_name)
        pages = self._query_all_pages(db_id, filter_properties=["title"])
        # Se Notion omette il titolo, nessuna categoria sparisce in silenzio: lettura completa.
        if not self._pages_have(pages, (title_prop,)):
            pages = self._query_all_pages(db_id)
        self._fresh_title_dbs.add(db_id)
        return self._fill_title_caches(db_id, pages, title_prop=title_prop)

    def read_taxonomy(self) -> Taxonomy:
        """Legge accounts/outcome/income dai DB relazionati (titolo 'Name')."""
        accounts = self._list_titles_from_relation("Account")
        outcome = self._list_titles_from_relation("Outcome")
        income = self._list_titles_from_relation("Income")
        return Taxonomy(accounts=accounts, outcome_categories=outcome, income_categories=income)

    def _require_tx_schema(self) -> None:
        """
        Schema minimo del DB delle transazioni per le letture del report.

        Una colonna rinominata o di altro tipo darebbe righe lette a meta (es. relation sempre
        vuote, entrate sparite): ``InvalidDataError``, mai conti parziali.
        """
        for prop_name, expected in TX_PROPS.items():
            if self._prop_type(prop_name) != expected:
                raise InvalidDataError(
                    f"nel database delle transazioni manca la colonna {prop_name} "
                    f"di tipo {expected}"
                )

    def read_category_budgets(self) -> dict[str, Decimal]:
        """
        Legge i budget delle categorie Outcome dalla property numerica `Budget`.

        Verifica prima lo schema: la colonna `Budget` deve esistere ed essere `number`, altrimenti
        `InvalidDataError` (le regole di categoria non spariscono in silenzio). Pagina il database
        relazionato da `Outcome` e usa il titolo `Name` come chiave. Le pagine con titolo vuoto
        (dopo strip) o senza un numero `Budget` (valore `None`) vengono escluse; i numeri vengono
        convertiti con `Decimal(str(...))`. Un numero non valido (booleano, NaN, infinito) o una
        categoria duplicata con budget diversi sollevano `InvalidDataError` con il solo nome della
        categoria, mai il valore.
        """
        self._require_tx_schema()
        db_id = self._relation_db_id("Outcome")
        # Senza la colonna numerica le regole di categoria sparirebbero in silenzio: errore di
        # schema (report UNKNOWN), mai "nessun budget".
        db = cast(dict[str, Any], self.client.databases.retrieve(db_id))
        schema = cast(dict[str, Any], db.get("properties", {}))
        name_schema = cast(dict[str, Any], schema.get("Name") or {})
        budget_schema = cast(dict[str, Any], schema.get("Budget") or {})
        if name_schema.get("type") != "title":
            raise InvalidDataError("nel database delle categorie Outcome manca la colonna Name")
        if budget_schema.get("type") != "number":
            raise InvalidDataError(
                "nel database delle categorie Outcome manca la colonna Budget di tipo numero"
            )
        # Con gli id delle property a disposizione Notion restituisce solo Name e Budget: la
        # lettura scende da ~3,5 s a ~0,4 s. Senza id si legge tutto, come prima.
        name_id = name_schema.get("id")
        budget_id = budget_schema.get("id")
        filter_properties: list[str] | None = None
        if isinstance(name_id, str) and name_id and isinstance(budget_id, str) and budget_id:
            filter_properties = [name_id, budget_id]
        pages = self._query_all_pages(db_id, filter_properties=filter_properties)
        # Se Notion non restituisce Name o Budget non si perde nessun budget in silenzio: si rifa
        # una volta la lettura completa.
        if filter_properties is not None and not self._pages_have(pages, ("Name", "Budget")):
            pages = self._query_all_pages(db_id)
        budgets = self._budgets_from_pages(pages)
        # I titoli Outcome sono gia qui: la query del mese non rilegge lo stesso database.
        self._fill_title_caches(db_id, pages)
        return budgets

    def _budgets_from_pages(self, pages: list[dict[str, Any]]) -> dict[str, Decimal]:
        """Converte le pagine del DB categorie nei budget validati (stesse regole di sempre)."""
        budgets: dict[str, Decimal] = {}
        without_budget: set[str] = set()
        for page in pages:
            name = self._extract_title(page)
            if not name:
                continue
            props = cast(dict[str, Any], page.get("properties", {}))
            budget_prop = cast(dict[str, Any], props.get("Budget") or {})
            number = budget_prop.get("number")
            if budget_prop.get("type") != "number" or number is None:
                without_budget.add(name)
                continue
            budget = (
                Decimal(str(number))
                if isinstance(number, int | float) and not isinstance(number, bool)
                else None
            )
            if budget is None or not budget.is_finite():
                raise InvalidDataError(f"Budget non valido per la categoria '{name}'")
            if name in budgets and budgets[name] != budget:
                raise InvalidDataError(f"Categoria '{name}' duplicata in Notion con budget diversi")
            budgets[name] = budget
        ambiguous = sorted(without_budget & set(budgets))
        if ambiguous:
            raise InvalidDataError(
                "Categorie duplicate in Notion, una con Budget e una senza: " + ", ".join(ambiguous)
            )
        return budgets

    # ---------- READ ENVELOPES (sola lettura) ----------

    def read_envelopes(self, database_id: str) -> list[Envelope]:
        """
        Legge le buste virtuali attive dal database ``Accantonamenti`` (sola lettura).

        Pagina come ``read_category_budgets``; le righe con ``Attivo`` diverso da vero vengono
        saltate senza altre validazioni. ``Tipo``, ``Saldo iniziale`` e ``Data saldo iniziale`` sono
        obbligatori; gli altri campi sono opzionali. La formula ``Quota mensile`` non viene mai
        letta. A fine lettura valida l'insieme con :func:`validate_envelopes`.

        Prima delle righe verifica lo schema del database (anche se e vuoto): una property mancante
        o di tipo diverso solleva ``InvalidDataError``, cosi un database rinominato o malformato
        non passa mai per "nessuna busta". Nelle righe attive ogni property deve avere il tipo
        atteso. I messaggi d'errore nominano solo la busta e la property, mai i valori.

        La property ``Chiusa il`` (fine del ciclo) e facoltativa: se il DB non la ha ogni riga e un
        ciclo in corso; se la ha deve essere di tipo ``date`` e si legge in ogni riga attiva.
        """
        db = cast(dict[str, Any], self.client.databases.retrieve(database_id))
        schema = cast(dict[str, Any], db.get("properties", {}))
        for prop_name, expected in ENVELOPE_PROPS.items():
            actual = cast(dict[str, Any], schema.get(prop_name) or {}).get("type")
            if actual != expected:
                raise InvalidDataError(
                    f"DB delle buste: property '{prop_name}' mancante o di tipo {actual!r}, "
                    f"atteso '{expected}'"
                )
        has_closed = ENVELOPE_CLOSED_PROP in schema
        if has_closed:
            actual = cast(dict[str, Any], schema.get(ENVELOPE_CLOSED_PROP) or {}).get("type")
            if actual != "date":
                raise InvalidDataError(
                    f"DB delle buste: property '{ENVELOPE_CLOSED_PROP}' di tipo {actual!r}, "
                    "atteso 'date'"
                )
        envelopes: list[Envelope] = []
        cursor: str | None = None
        while True:
            q = cast(
                dict[str, Any],
                self.client.databases.query(
                    database_id=database_id, start_cursor=cursor, page_size=100
                ),
            )
            for page in cast(list[dict[str, Any]], q.get("results", [])):
                envelope = self._envelope_from_page(page, has_closed=has_closed)
                if envelope is not None:
                    envelopes.append(envelope)
            cursor = _next_cursor(q)
            if cursor is None:
                break
        validate_envelopes(envelopes)
        return envelopes

    def _label(self, page: dict[str, Any]) -> str:
        """Nome della busta per un messaggio d'errore, oppure l'id se il titolo non si legge."""
        try:
            name = self._extract_title(page)
        except (TypeError, AttributeError):
            name = ""
        return f"'{name}'" if name else cast(str, page["id"])

    def _envelope_from_page(
        self, page: dict[str, Any], *, has_closed: bool = False
    ) -> Envelope | None:
        """
        Converte una pagina Notion in ``Envelope``; ``None`` se la riga non e attiva.

        ``has_closed`` dice se il DB ha la property ``Chiusa il``: solo allora la si legge.
        """
        props = cast(dict[str, Any], page.get("properties", {}))
        page_id = cast(str, page["id"])
        active = cast(dict[str, Any] | None, props.get("Attivo"))
        if not isinstance(active, dict) or active.get("type") != "checkbox":
            raise InvalidDataError(
                f"Property 'Attivo' mancante o non checkbox nella busta {self._label(page)}"
            )
        checked = active.get("checkbox")
        if not isinstance(checked, bool):
            raise InvalidDataError(
                f"Property 'Attivo' senza valore booleano nella busta {self._label(page)}"
            )
        if not checked:
            return None

        name = self._extract_title(page)
        if not name:
            raise InvalidDataError(f"Busta senza nome (page_id {page_id})")

        tipo_prop = cast(dict[str, Any] | None, props.get("Tipo"))
        if not isinstance(tipo_prop, dict) or tipo_prop.get("type") != "select":
            raise InvalidDataError(f"Property 'Tipo' mancante o non select nella busta '{name}'")
        select = cast(dict[str, Any] | None, tipo_prop.get("select"))
        kind_name = select.get("name") if isinstance(select, dict) else None
        if not isinstance(kind_name, str) or not kind_name.strip():
            raise InvalidDataError(f"Property 'Tipo' senza valore nella busta '{name}'")

        initial_balance = self._envelope_number(props, "Saldo iniziale", name, required=True)
        target_amount = self._envelope_number(props, "Importo previsto", name)
        manual_quota = self._envelope_number(props, "Quota manuale", name)
        period = self._envelope_number(props, "Periodicita (mesi)", name)
        if period is None:
            period_months: int | None = None
        elif period != period.to_integral_value():
            raise InvalidDataError(
                f"Property 'Periodicita (mesi)' deve essere intera nella busta '{name}'"
            )
        else:
            period_months = int(period)

        initial_date = self._envelope_date(props, "Data saldo iniziale", name, required=True)
        due_date = self._envelope_date(props, "Scadenza", name)
        keywords = self._envelope_keywords(props, name)
        closed_on = self._envelope_date(props, ENVELOPE_CLOSED_PROP, name) if has_closed else None

        return Envelope(
            page_id=page_id,
            name=name,
            kind=cast(EnvelopeKind, kind_name),
            initial_balance=cast(Decimal, initial_balance),
            initial_date=cast(dt.date, initial_date),
            target_amount=target_amount,
            due_date=due_date,
            period_months=period_months,
            manual_quota=manual_quota,
            keywords=keywords,
            closed_on=closed_on,
        )

    @staticmethod
    def _envelope_number(
        props: dict[str, Any], prop_name: str, name: str, *, required: bool = False
    ) -> Decimal | None:
        """Numero di una property: ``None`` se opzionale e assente, errore se non valido."""
        prop = cast(dict[str, Any] | None, props.get(prop_name))
        if not isinstance(prop, dict) or prop.get("type") != "number":
            raise InvalidDataError(
                f"Property '{prop_name}' mancante o non numerica nella busta '{name}'"
            )
        if "number" not in prop:
            raise InvalidDataError(
                f"Property '{prop_name}' senza chiave 'number' nella busta '{name}'"
            )
        number = prop.get("number")
        if number is None:
            if required:
                raise InvalidDataError(f"Property '{prop_name}' senza valore nella busta '{name}'")
            return None
        if not isinstance(number, int | float) or isinstance(number, bool):
            raise InvalidDataError(f"Property '{prop_name}' non numerica nella busta '{name}'")
        value = Decimal(str(number))
        if not value.is_finite():
            raise InvalidDataError(f"Property '{prop_name}' non finita nella busta '{name}'")
        return value

    def _envelope_date(
        self, props: dict[str, Any], prop_name: str, name: str, *, required: bool = False
    ) -> dt.date | None:
        """Data di una property: ``None`` se opzionale e assente, errore se obbligatoria."""
        prop = cast(dict[str, Any] | None, props.get(prop_name))
        if not isinstance(prop, dict) or prop.get("type") != "date":
            raise InvalidDataError(
                f"Property '{prop_name}' mancante o non data nella busta '{name}'"
            )
        if "date" not in prop:
            raise InvalidDataError(
                f"Property '{prop_name}' senza chiave 'date' nella busta '{name}'"
            )
        date_obj = prop.get("date")
        if date_obj is None:
            if required:
                raise InvalidDataError(f"Property '{prop_name}' senza valore nella busta '{name}'")
            return None
        # Vuota solo con null esplicito: un oggetto data senza 'start' testuale e malformato.
        start = date_obj.get("start") if isinstance(date_obj, dict) else None
        if not isinstance(start, str) or not start:
            raise InvalidDataError(
                f"Property '{prop_name}' con data malformata nella busta '{name}'"
            )
        time_zone = date_obj.get("time_zone") if isinstance(date_obj, dict) else None
        try:
            return self._parse_notion_date(start, time_zone)
        except ValueError as exc:
            raise InvalidDataError(
                f"Property '{prop_name}' con data malformata nella busta '{name}'"
            ) from exc

    @staticmethod
    def _envelope_keywords(props: dict[str, Any], name: str) -> tuple[str, ...]:
        """Parole chiave dal rich_text, divise sulle virgole, senza voci vuote."""
        prop = cast(dict[str, Any] | None, props.get("Parole chiave"))
        if not isinstance(prop, dict) or prop.get("type") != "rich_text":
            raise InvalidDataError(
                f"Property 'Parole chiave' mancante o non testo nella busta '{name}'"
            )
        parts = prop.get("rich_text")
        # Vuoto solo con lista vuota: ogni parte deve avere un plain_text testuale.
        if not isinstance(parts, list) or not all(
            isinstance(part, dict) and isinstance(part.get("plain_text"), str) for part in parts
        ):
            raise InvalidDataError(f"Property 'Parole chiave' malformata nella busta '{name}'")
        text = "".join(cast(str, part["plain_text"]) for part in parts)
        return tuple(keyword.strip() for keyword in text.split(",") if keyword.strip())

    # ---------- READ TRANSACTIONS (sola lettura) ----------

    @staticmethod
    def _parse_notion_date(raw: str, time_zone: object = None) -> dt.date:
        """
        Data Notion -> data locale Europe/Rome (le date con orario e fuso vengono convertite).

        ``time_zone`` e il fuso dell'oggetto ``Date`` di Notion: vale per un orario senza offset
        (con l'offset decide l'offset; ``None`` = orario gia locale). Una data non ISO o un fuso
        vuoto, non testuale o sconosciuto, quando serve, sono dati non validi.
        """
        try:
            if len(raw) == 10:
                return dt.date.fromisoformat(raw)
            moment = dt.datetime.fromisoformat(raw)
        except ValueError as exc:
            raise InvalidDataError("data malformata in Notion") from exc
        if moment.tzinfo is None and time_zone is not None:
            if not isinstance(time_zone, str) or not time_zone.strip():
                raise InvalidDataError("data con fuso orario malformato in Notion")
            try:
                moment = moment.replace(tzinfo=ZoneInfo(time_zone))
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise InvalidDataError("data con fuso orario non riconosciuto in Notion") from exc
        if moment.tzinfo is not None:
            moment = moment.astimezone(LOCAL_TZ)
        return moment.date()

    @classmethod
    def _local_date(cls, date_obj: object) -> dt.date | None:
        """
        Data locale dell'intero oggetto ``Date`` di Notion (``start`` e ``time_zone``).

        ``None`` solo per una data assente (``null``); un oggetto senza ``start`` testuale e una
        data malformata (``InvalidDataError``), mai una riga senza data.
        """
        if date_obj is None:
            return None
        if not isinstance(date_obj, dict):
            raise InvalidDataError("data malformata in Notion")
        start = date_obj.get("start")
        if not isinstance(start, str) or not start:
            raise InvalidDataError("data malformata in Notion")
        return cls._parse_notion_date(start, date_obj.get("time_zone"))

    @classmethod
    def _page_in_period(
        cls, page: dict[str, Any], start: dt.date, end: dt.date, include_undated: bool
    ) -> bool:
        """Vero se la data locale e tra ``start`` ed ``end`` (senza data: se richiesta)."""
        props = cast(dict[str, Any], page.get("properties", {}))
        date = cls._local_date(cast(dict[str, Any], props.get("Date") or {}).get("date"))
        if date is None:
            return include_undated
        return start <= date <= end

    def _resolve_titles(self, db_id: str, ids: list[str]) -> tuple[list[str], list[str]]:
        """Risolve gli id con i titoli gia in cache, senza toccare Notion."""
        id_titles = self._id_title_cache.get(db_id, {})
        titles: list[str] = []
        unresolved: list[str] = []
        for rid in ids:
            title = id_titles.get(self._norm_id(rid))
            if title is None:
                unresolved.append(rid)
            else:
                titles.append(title)
        return titles, unresolved

    def _relation_titles(self, prop_name: str, ids: list[str]) -> tuple[list[str], list[str]]:
        """Risolve gli id di una relation nei titoli; ritorna (titoli, id non risolti)."""
        if not ids:
            return [], []
        db_id = self._relation_db_id(prop_name)
        if db_id not in self._id_title_cache:
            self._list_titles_from_relation(prop_name)  # una sola lettura per DB
        titles, unresolved = self._resolve_titles(db_id, ids)
        # Un id sconosciuto puo essere una categoria creata dopo la lettura: una sola rilettura per
        # DB e per query (un gateway nuovo ha gia letto i titoli, quindi non rilegge).
        if unresolved and db_id not in self._fresh_title_dbs:
            before = dict(self._id_title_cache.get(db_id, {}))
            self._list_titles_from_relation(prop_name)
            after = self._id_title_cache.get(db_id, {})
            if any(rid in after and after[rid] != title for rid, title in before.items()):
                self._titles_renamed = True
            titles, unresolved = self._resolve_titles(db_id, ids)
        return titles, unresolved

    def _stored_tx_from_page(self, page: dict[str, Any]) -> StoredTx:
        props = cast(dict[str, Any], page.get("properties", {}))

        amount_raw = cast(dict[str, Any], props.get("Amount") or {}).get("number")
        amount = (
            Decimal(str(amount_raw))
            if isinstance(amount_raw, int | float) and not isinstance(amount_raw, bool)
            else None
        )

        date = self._local_date(cast(dict[str, Any], props.get("Date") or {}).get("date"))

        resolved: dict[str, list[str]] = {}
        unresolved: dict[str, tuple[str, ...]] = {}
        for prop_name in RELATION_PROPS:
            rel_prop = cast(dict[str, Any], props.get(prop_name) or {})
            rel = cast(list[dict[str, Any]], rel_prop.get("relation") or [])
            ids = [cast(str, r["id"]) for r in rel if r.get("id")]
            titles, missing = self._relation_titles(prop_name, ids)
            resolved[prop_name] = titles
            # Una relation troncata non e stata letta per intero: la riga e marcata come non
            # risolta. Chi la usa nella finestra effettiva la tratta come dati incompleti (mai
            # conti parziali); una riga dei giorni di margine non fa fallire tutta la lettura.
            if rel_prop.get("has_more"):
                missing = [*missing, TRUNCATED_RELATION]
            if missing:
                unresolved[prop_name] = tuple(missing)

        url = page.get("url")
        last_edited = page.get("last_edited_time")
        return StoredTx(
            page_id=cast(str, page["id"]),
            name=self._extract_title(page),
            amount=amount,
            date=date,
            accounts=tuple(resolved["Account"]),
            outcome_categories=tuple(resolved["Outcome"]),
            income_categories=tuple(resolved["Income"]),
            unresolved_relations=unresolved,
            url=url if isinstance(url, str) else None,
            last_edited_time=last_edited if isinstance(last_edited, str) else None,
        )

    def read_account(self, name: str) -> AccountRows:
        """
        Saldo iniziale e righe del conto ``name`` dal database ``Account`` (sola lettura).

        Verifica lo schema del DB conti (colonna numerica ``Starting Balance``), cerca il conto per
        titolo esatto fra tutte le pagine (duplicati compresi) e legge tutte le transazioni con
        relation ``Account`` che contiene la pagina del conto, senza filtro per data. Gli id delle
        relation sono risolti come in ``query_transactions`` (rilettura una volta e errore se un
        titolo e stato rinominato durante la lettura); i titoli dei conti si prendono dalla lettura
        appena fatta, non dalla cache, cosi un conto rinominato non perde le sue righe.

        Una lettura parziale o cambiata durante la lettura e ``InvalidDataError``, mai un saldo
        sbagliato: pagina del conto senza ``Starting Balance``, righe senza una delle property del
        calcolo (``Amount``, ``Date``, ``Account``, ``Outcome``, ``Income``), la stessa riga in due
        pagine della paginazione.
        """
        self._require_tx_schema()
        db_id = self._relation_db_id("Account")
        db = cast(dict[str, Any], self.client.databases.retrieve(db_id))
        schema = cast(dict[str, Any], db.get("properties", {}))
        starting_schema = cast(dict[str, Any], schema.get("Starting Balance") or {})
        if starting_schema.get("type") != "number":
            raise InvalidDataError(
                "nel database dei conti manca la colonna Starting Balance di tipo numero"
            )
        wanted = name.strip()
        pages = self._query_all_pages(db_id)
        matches = [page for page in pages if self._extract_title(page) == wanted]
        if not matches:
            raise InvalidDataError(f"il conto {name} non esiste in Notion")
        if len(matches) > 1:
            raise InvalidDataError(f"ci sono piu conti {name} in Notion")
        account_page = matches[0]
        starting_balance = self._starting_balance(account_page, name)

        self._fresh_title_dbs.clear()
        self._titles_renamed = False
        # Titoli dei conti appena letti: la cache puo avere un titolo vecchio (es. dalla query
        # delle buste) e le righe del conto ne uscirebbero in silenzio.
        self._fill_title_caches(db_id, pages)
        self._fresh_title_dbs.add(db_id)
        flt: dict[str, Any] = {
            "property": "Account",
            "relation": {"contains": cast(str, account_page["id"])},
        }
        tx_pages: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "database_id": self.db_id,
                "filter": flt,
                "sorts": [
                    {"property": "Date", "direction": "ascending"},
                    {"timestamp": "created_time", "direction": "ascending"},
                ],
                "page_size": 100,
            }
            if cursor:
                kwargs["start_cursor"] = cursor
            q = cast(dict[str, Any], self.client.databases.query(**kwargs))
            tx_pages.extend(cast(list[dict[str, Any]], q.get("results", [])))
            cursor = _next_cursor(q)
            if cursor is None:
                break
        ids = [cast(str, page["id"]) for page in tx_pages]
        if len(set(ids)) != len(ids):
            raise InvalidDataError("righe del conto cambiate durante la lettura: riprova")
        if not self._pages_have(tx_pages, ("Amount", "Date", *RELATION_PROPS)):
            raise InvalidDataError("lettura incompleta delle righe del conto: riprova")
        out = [self._stored_tx_from_page(page) for page in tx_pages]
        # Titoli letti o riletti durante la conversione (conto o categoria nuovi/rinominati): le
        # righe gia convertite potrebbero avere i titoli vecchi, quindi si riconverte tutto.
        if self._fresh_title_dbs:
            out = [self._stored_tx_from_page(page) for page in tx_pages]
        if self._titles_renamed:
            raise InvalidDataError(
                "categorie o conti rinominati in Notion durante la lettura: riprova"
            )
        return AccountRows(starting_balance=starting_balance, rows=tuple(out))

    @staticmethod
    def _starting_balance(page: dict[str, Any], name: str) -> Decimal:
        """``Starting Balance`` del conto: vuoto vale zero, assente e errore; mai il valore."""
        props = cast(dict[str, Any], page.get("properties", {}))
        if "Starting Balance" not in props:
            raise InvalidDataError(f"lettura incompleta del conto {name}: manca Starting Balance")
        raw = cast(dict[str, Any], props.get("Starting Balance") or {}).get("number")
        if raw is None:
            return Decimal(0)
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            raise InvalidDataError(f"Starting Balance del conto {name} non valido")
        value = Decimal(str(raw))
        if not value.is_finite():
            raise InvalidDataError(f"Starting Balance del conto {name} non valido")
        return value

    def query_transactions(
        self, start: dt.date, end: dt.date, *, include_undated: bool = False
    ) -> list[StoredTx]:
        """
        Legge le transazioni con `Date` tra `start` ed `end` inclusi (date locali), paginando.

        Sola lettura. Le righe senza `Amount` restano con ``amount=None``. Le righe senza `Date`
        non rientrano nel filtro per data: con ``include_undated=True`` vengono aggiunte comunque
        (con ``date=None``), per poterle segnalare.

        Il filtro di Notion su una data con orario puo usare il confine UTC: una riga inserita a
        mano alle 00:30 dell'1/1 a Roma e ancora il 31/12 in UTC. Per questo la query parte dal
        giorno prima di ``start`` e i confini esatti si applicano poi sulla data locale
        (``Europe/Rome``); la fine non serve allargarla, perche Roma e avanti rispetto a UTC.
        """
        if start > end:
            raise ValueError(f"Intervallo non valido: {start} > {end}")
        self._fresh_title_dbs.clear()
        self._titles_renamed = False
        self._require_tx_schema()
        query_start = start - dt.timedelta(days=1)
        flt: dict[str, Any] = {
            "and": [
                {"property": "Date", "date": {"on_or_after": query_start.isoformat()}},
                {"property": "Date", "date": {"on_or_before": end.isoformat()}},
            ]
        }
        if include_undated:
            flt = {"or": [flt, {"property": "Date", "date": {"is_empty": True}}]}

        pages: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "database_id": self.db_id,
                "filter": flt,
                "sorts": [
                    {"property": "Date", "direction": "ascending"},
                    {"timestamp": "created_time", "direction": "ascending"},
                ],
                "page_size": 100,
            }
            if cursor:
                kwargs["start_cursor"] = cursor
            q = cast(dict[str, Any], self.client.databases.query(**kwargs))
            pages.extend(cast(list[dict[str, Any]], q.get("results", [])))
            cursor = _next_cursor(q)
            if cursor is None:
                break
        # Confini esatti sulla data locale, prima di convertire (e risolvere le relation di) righe
        # che non fanno parte del periodo.
        pages = [page for page in pages if self._page_in_period(page, start, end, include_undated)]
        out = [self._stored_tx_from_page(page) for page in pages]
        # Titoli letti o riletti durante la conversione (categoria nuova o rinominata): le righe
        # gia convertite potrebbero avere i titoli vecchi, quindi si riconverte tutto con quelli
        # nuovi (nessuna chiamata a Notion: i DB sono gia freschi per questa query).
        if self._fresh_title_dbs:
            out = [self._stored_tx_from_page(page) for page in pages]
        # Una categoria o un conto rinominati in Notion: budget e titoli letti prima (anche dalla
        # cache della riga di stato) possono usare il vecchio nome. Niente conti misti: errore di
        # dati (riga di stato muta, cache scartata); al tentativo successivo i titoli sono nuovi.
        if self._titles_renamed:
            raise InvalidDataError(
                "categorie o conti rinominati in Notion durante la lettura: riprova"
            )
        return out

    # ---------- VERIFY (tipi base) ----------

    def verify_schema(self) -> None:
        """
        Verifica tipi base:
        - Name: title, Amount: number, Date: date
        - Account/Outcome/Income: relation
        """
        props = self._props
        errors: list[str] = []
        warnings: list[str] = []

        required_exact: dict[str, str] = {
            "Name": "title",
            "Amount": "number",
            "Date": "date",
        }
        for name, expected in required_exact.items():
            p = props.get(name)
            if p is None:
                errors.append(f"Missing property: '{name}' (expected '{expected}')")
                continue
            t = p.get("type")
            if t != expected:
                errors.append(f"Property '{name}' has type '{t}', expected '{expected}'")

        for name in ("Account", "Outcome", "Income"):
            p = props.get(name)
            if p is None:
                errors.append(f"Missing property: '{name}'")
            elif p.get("type") != "relation":
                errors.append(f"Property '{name}' must be relation")

        if errors:
            details = "\n - ".join(errors)
            warn = "\n(warnings)\n - " + "\n - ".join(warnings) if warnings else ""
            raise ValueError(f"Notion DB schema mismatch:\n - {details}{warn}")

        if warnings:
            print("Schema warnings:\n - " + "\n - ".join(warnings))

    # ---------- SAVE TRANSACTION ----------

    def _find_page_id_by_title(self, db_id: str, name: str) -> str | None:
        cached = self._title_id_cache.get(db_id, {}).get(name)
        if cached:
            return cached

        q = cast(
            dict[str, Any],
            self.client.databases.query(
                database_id=db_id,
                filter={"property": "Name", "title": {"equals": name}},
                page_size=1,
            ),
        )
        results = cast(list[dict[str, Any]], q.get("results", []))
        if results:
            page_id = cast(str, results[0]["id"])
            self._title_id_cache.setdefault(db_id, {})[name] = page_id
            return page_id
        return None

    def _resolve_relation_ids(
        self, prop_name: str, names: list[str] | None
    ) -> list[dict[str, str]] | None:
        if not names:
            return None
        rel_db = self._relation_db_id(prop_name)
        missing: list[str] = []
        ids: list[dict[str, str]] = []
        for n in names:
            pid = self._find_page_id_by_title(rel_db, n)
            if not pid:
                missing.append(n)
            else:
                ids.append({"id": pid})
        if missing:
            raise ValueError(f"Missing related pages in '{prop_name}' DB for: {missing}")
        return ids

    def save_transaction(self, tx: NotionTx) -> str:
        """Crea una nuova pagina e restituisce l'URL."""
        props: dict[str, Any] = {
            "Name": {
                "title": [{"type": "text", "text": {"content": tx.description or "Transaction"}}]
            },
            "Amount": {"number": float(tx.amount)},
            "Date": {"date": {"start": tx.date.isoformat()}},
        }

        props["Account"] = {"relation": self._resolve_relation_ids("Account", [tx.account]) or []}
        if tx.outcome_categories:
            props["Outcome"] = {
                "relation": self._resolve_relation_ids("Outcome", tx.outcome_categories) or []
            }
        if tx.income_categories:
            props["Income"] = {
                "relation": self._resolve_relation_ids("Income", tx.income_categories) or []
            }
        if tx.notes:
            props["Notes"] = {"rich_text": [{"type": "text", "text": {"content": tx.notes}}]}

        try:
            page: object = self.client.pages.create(
                parent={"database_id": self.db_id}, properties=props
            )
        except HTTPResponseError as exc:
            # 4xx: Notion ha rifiutato la richiesta, nessuna pagina creata. Altri codici: esito
            # ignoto. APIResponseError e una sottoclasse, quindi questo ramo copre entrambe.
            if 400 <= exc.status < 500:
                raise
            raise UncertainWriteError("Notion non ha confermato la creazione della pagina") from exc
        except httpx.ConnectError:
            # La richiesta non e mai partita: nessuna pagina creata. ConnectTimeout non e una
            # sottoclasse di ConnectError, quindi finisce nel ramo incerto qui sotto.
            raise
        except Exception as exc:
            raise UncertainWriteError("Notion non ha confermato la creazione della pagina") from exc
        # Risposta 2xx ma inutilizzabile: la pagina forse esiste, ma senza riferimento valido non
        # si puo ne archiviare ne annullare.
        if isinstance(page, dict):
            url = page.get("url")
            if isinstance(url, str) and url.strip():
                return url
            page_id = page.get("id")
            if isinstance(page_id, str) and page_id.strip():
                return self._page_url(page_id)
        raise UncertainWriteError("Notion non ha restituito un riferimento valido alla pagina")

    def update_categories(
        self,
        page_id: str,
        *,
        outcome: Sequence[str] | None,
        income: Sequence[str] | None,
        expected_last_edited_time: str,
        expected_outcome: Sequence[str],
        expected_income: Sequence[str],
    ) -> None:
        """
        Sostituisce le categorie `Outcome` o `Income` di una pagina esistente.

        Esattamente uno fra `outcome` e `income` deve essere non vuoto (regola XOR); il lato
        vuoto viene impostato a `[]`, cosi le vecchie categorie vengono rimosse. Prima di
        scrivere controlla che la pagina non sia archiviata o nel cestino, che il suo
        `last_edited_time` coincida con `expected_last_edited_time` e che le categorie correnti
        risolte coincidano (stessa sequenza) con `expected_outcome` e `expected_income`, cioe con
        l'anteprima approvata; altrimenti solleva `StalePageError` senza modificare nulla. Un
        `expected_last_edited_time` vuoto o di soli spazi solleva `ValueError` prima di qualunque
        chiamata.
        """
        if not expected_last_edited_time.strip():
            raise ValueError("expected_last_edited_time non puo essere vuoto")

        has_outcome = bool(outcome)
        has_income = bool(income)
        if has_outcome == has_income:
            raise ValueError("XOR: esattamente una fra 'outcome' e 'income' deve essere non vuota")

        outcome_ids = (
            self._resolve_relation_ids("Outcome", list(outcome) if outcome else None) or []
        )
        income_ids = self._resolve_relation_ids("Income", list(income) if income else None) or []

        current = cast(dict[str, Any], self.client.pages.retrieve(page_id=page_id))
        if current.get("archived") or current.get("in_trash"):
            raise StalePageError(f"La pagina {page_id} e archiviata o nel cestino")
        if current.get("last_edited_time") != expected_last_edited_time:
            raise StalePageError(
                f"La pagina {page_id} e cambiata dopo l'anteprima "
                f"({current.get('last_edited_time')!r} != {expected_last_edited_time!r})"
            )
        current_outcome, current_income = self._current_category_titles(current, page_id)
        if current_outcome != list(expected_outcome) or current_income != list(expected_income):
            raise StalePageError(
                f"Le categorie della pagina {page_id} sono cambiate dopo l'anteprima "
                f"(Outcome {current_outcome!r} != {list(expected_outcome)!r}, "
                f"Income {current_income!r} != {list(expected_income)!r})"
            )

        self.client.pages.update(
            page_id=page_id,
            properties={
                "Outcome": {"relation": outcome_ids},
                "Income": {"relation": income_ids},
            },
        )

    def _current_category_titles(
        self, page: dict[str, Any], page_id: str
    ) -> tuple[list[str], list[str]]:
        """Titoli correnti delle relation `Outcome` e `Income`; id non risolti sono stale."""
        props = cast(dict[str, Any], page.get("properties", {}))
        titles_by_prop: dict[str, list[str]] = {}
        for prop_name in ("Outcome", "Income"):
            rel = cast(
                list[dict[str, Any]],
                cast(dict[str, Any], props.get(prop_name) or {}).get("relation") or [],
            )
            # Relation troncata: le categorie lette non sono tutte, il confronto con l'anteprima
            # non basta e la scrittura toglierebbe quelle mancanti.
            if cast(dict[str, Any], props.get(prop_name) or {}).get("has_more"):
                raise StalePageError(f"La pagina {page_id} ha la relation {prop_name} troncata")
            ids = [cast(str, r["id"]) for r in rel if r.get("id")]
            titles, missing = self._relation_titles(prop_name, ids)
            if missing:
                raise StalePageError(
                    f"La pagina {page_id} ha relation {prop_name} non risolte: {missing}"
                )
            titles_by_prop[prop_name] = titles
        return titles_by_prop["Outcome"], titles_by_prop["Income"]

    def archive_page(self, url: str) -> None:
        """Sposta nel cestino di Notion la pagina indicata (recuperabile da Notion)."""
        page_id = self._page_id_from_url(url)
        self.client.pages.update(page_id=page_id, archived=True)

    def is_page_trashed(self, url: str) -> bool:
        """True se la pagina indicata e archiviata o nel cestino di Notion."""
        page_id = self._page_id_from_url(url)
        page = cast(dict[str, Any], self.client.pages.retrieve(page_id=page_id))
        # Solo un vero booleano conferma: una risposta ambigua lascia il piano bloccato.
        return page.get("archived") is True or page.get("in_trash") is True

    def read_transaction(self, page_id: str) -> StoredTx | None:
        """
        Una transazione letta per id (sola lettura), ``None`` se archiviata o nel cestino.

        Serve alla riga di stato per le pagine appena salvate che la query per data non restituisce
        ancora (o non piu, se la data e stata cambiata a mano): la versione di Notion prevale sulla
        copia locale. Stessa conversione e stessi controlli dei titoli di ``query_transactions``.
        """
        self._fresh_title_dbs.clear()
        self._titles_renamed = False
        self._require_tx_schema()
        page = cast(dict[str, Any], self.client.pages.retrieve(page_id=page_id))
        if page.get("archived") is True or page.get("in_trash") is True:
            return None
        row = self._stored_tx_from_page(page)
        if self._fresh_title_dbs:
            row = self._stored_tx_from_page(page)
        if self._titles_renamed:
            raise InvalidDataError(
                "categorie o conti rinominati in Notion durante la lettura: riprova"
            )
        return row
