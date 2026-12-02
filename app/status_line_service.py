# app/status_line_service.py
"""
Riga di stato delle regole mensili toccate dalla spesa appena salvata.

Lettura sincrona da Notion (da eseguire in ``asyncio.to_thread``): apre un gateway nuovo, legge i
budget delle categorie e le sole righe del mese della spesa, poi lascia il calcolo al motore puro
``app.analysis.status``. Qualunque errore produce ``None`` e, se fornito, un ``on_error``: la
conferma del salvataggio non deve mai fallire per colpa di questa lettura.
"""
from __future__ import annotations

import calendar
import datetime as dt
from collections.abc import Callable, Sequence
from typing import cast
from zoneinfo import ZoneInfo

from .analysis.envelopes import (
    Envelope,
    current_cycles,
    envelope_report,
    matching_envelopes,
    sinking_matcher,
)
from .analysis.errors import InvalidDataError
from .analysis.ledger import build_ledger, classify
from .analysis.records import StoredTx
from .analysis.rules import category_budget_rules, depends_on_name
from .analysis.status import status_results, touched_rules
from .budget_text import render_status_line
from .envelope_text import render_envelope_payment
from .finance_rules import FinanceRules
from .models import NotionTx
from .month_report_service import ReportGateway
from .notion_gateway import NotionGateway


def _norm_id(page_id: str) -> str:
    """Id di pagina senza trattini e in minuscolo, per confrontare le righe lette da Notion."""
    return page_id.replace("-", "").lower()


def _stored_from_saved(tx: NotionTx, url: str, page_id: str) -> StoredTx:
    """Riga ``StoredTx`` costruita dai dati appena salvati e dal loro URL."""
    return StoredTx(
        page_id=page_id,
        name=tx.description,
        amount=tx.amount,
        date=tx.date,
        accounts=(tx.account,),
        outcome_categories=tuple(tx.outcome_categories or ()),
        income_categories=tuple(tx.income_categories or ()),
        url=url,
    )


def _envelope_payment_text(
    gateway: ReportGateway,
    cfg: FinanceRules,
    row: StoredTx,
    envelopes: Sequence[Envelope],
    matcher: Callable[[StoredTx], bool],
    recent: Sequence[tuple[NotionTx, str]],
    today: dt.date,
) -> str | None:
    """
    Saldo della busta dopo un pagamento collegato, oppure ``None``.

    La query copre il solo ciclo della busta, dalla sua data saldo inclusa al giorno piu avanzato
    fra oggi e la data della spesa. Se Notion mostra gia la riga salvata vale la versione letta: se
    la sua data e fuori dal ciclo o la riga non ricade piu nella stessa busta lo stato non e
    affidabile e si restituisce ``None``. Le spese recenti della chat entrano una sola volta, solo
    dentro la finestra del ciclo. Righe con relation non risolte o non classificabili dentro la
    finestra rendono lo stato sconosciuto con ``InvalidDataError``.
    """
    if row.date is None:  # pragma: no cover - il chiamante scarta le righe senza data
        return None
    matches = matching_envelopes(row, envelopes)
    if not matches:  # pragma: no cover - il chiamante classifica prima come ``sinking``
        return None
    cycle = matches[0]
    # Solo un ciclo in corso oggi, come in /accantonamenti: un pagamento datato in un ciclo gia
    # chiuso (anche oggi) non muove la busta attuale.
    if cycle not in current_cycles(envelopes, today):
        return None

    end = max(today, row.date)
    day = dt.timedelta(days=1)
    read = gateway.query_transactions(cycle.initial_date, end + day)

    def in_window(other: StoredTx) -> bool:
        return other.date is not None and cycle.initial_date < other.date <= end

    rows = [other for other in read if other.date is not None and other.date <= end]
    seen = {_norm_id(other.page_id) for other in read}
    fetch = getattr(gateway, "read_transaction", None)

    def from_notion(page_id: str) -> StoredTx | None:
        # Pagina assente dalla query per data: Notion puo non mostrarla ancora, oppure la data e
        # stata cambiata a mano o la pagina cestinata. Vale la versione letta per id; senza una
        # lettura per id la copia locale non e verificabile.
        if not callable(fetch):
            raise InvalidDataError("pagina non verificabile in Notion")
        fresh = cast(StoredTx | None, fetch(page_id))
        if fresh is not None and fresh.date is not None and fresh.date <= end:
            rows.append(fresh)
            seen.add(_norm_id(page_id))
        return fresh

    saved_id = _norm_id(row.page_id)
    found = next((other for other in read if _norm_id(other.page_id) == saved_id), None)
    if found is None:
        found = from_notion(row.page_id)
        if found is None:  # cestinata
            return None
    if not in_window(found):
        return None
    read_matches = matching_envelopes(found, envelopes)
    if not read_matches or read_matches[0].page_id != cycle.page_id:
        return None
    # Modificata a mano in Notion non e piu una spesa pagata dalla busta (trasferimento, legacy,
    # poker, rettifica, entrata): niente riga "dopo questo pagamento". Il saldo usa comunque la
    # precedenza del motore.
    if (
        classify(found, cfg.ledger) != "expense"
        or classify(found, cfg.ledger, matcher) != "sinking"
    ):
        return None

    for recent_tx, recent_url in recent:
        try:
            recent_id = NotionGateway._page_id_from_url(recent_url)
        except (TypeError, ValueError):
            continue
        normalized = _norm_id(recent_id)
        if normalized == saved_id or normalized in seen:
            continue
        if not in_window(_stored_from_saved(recent_tx, recent_url, recent_id)):
            continue
        from_notion(recent_id)

    window = [other for other in rows if in_window(other)]
    # Una riga con categoria o conto non riconosciuti potrebbe muovere la busta: saldo sconosciuto.
    if any(any(other.unresolved_relations.values()) for other in window):
        raise InvalidDataError("movimenti della busta con categoria o conto non riconosciuti")
    if any(classify(other, cfg.ledger, matcher) == "unclassified" for other in window):
        raise InvalidDataError("movimenti della busta non validi")
    ledger = build_ledger(rows, cfg.ledger, matcher)
    report = envelope_report(cycle, envelopes, ledger, start=end.replace(day=1), end=end)
    return render_envelope_payment(report)


def load_status_text(
    open_gateway: Callable[[], ReportGateway],
    load_rules: Callable[[], FinanceRules],
    tx: NotionTx,
    url: str,
    *,
    recent: Sequence[tuple[NotionTx, str]] = (),
    on_error: Callable[[Exception], None] | None = None,
    today: dt.date | None = None,
) -> str | None:
    """
    Testo della riga di stato per la riga appena salvata, oppure ``None``.

    Si procede solo per una spesa effettiva: una riga che il ledger classifica diversamente da
    ``expense`` non apre nemmeno il gateway. Se le buste virtuali sono configurate si leggono
    subito dopo l'apertura (prima dei budget), una volta sola: un pagamento collegato a un
    accantonamento e ``sinking`` e produce il saldo della busta dopo il pagamento (``today`` vale
    come data di oggi, ``Europe/Rome`` se assente) invece della riga delle regole, senza leggere i
    budget. Dopo aver costruito le regole dai budget Notion, se nessuna regola mensile e toccata non
    si interroga il mese. La query copre solo il mese della data della spesa. ``recent`` sono le
    spese salvate negli ultimi minuti nella stessa chat: si aggiungono alle righe lette da Notion se
    non ci sono gia (deduplica per id di pagina, vale la versione letta da Notion; le voci senza id
    di pagina o fuori dal mese si saltano). Ogni eccezione viene catturata: si chiama ``on_error``
    (se dato) e si restituisce ``None``, senza mai rilanciare e senza esporre il messaggio
    dell'errore.

    Il gateway ricevuto non viene chiuso: il chiamante puo passare una cache condivisa e resta lui
    a possederla.
    """
    if today is None:
        today = dt.datetime.now(ZoneInfo("Europe/Rome")).date()
    try:
        cfg = load_rules()
        row = _stored_from_saved(tx, url, NotionGateway._page_id_from_url(url))
        if classify(row, cfg.ledger) != "expense" or row.date is None:
            return None

        gateway = open_gateway()
        matcher: Callable[[StoredTx], bool] | None = None
        if cfg.envelopes_database_id is not None:
            envelopes = gateway.read_envelopes(cfg.envelopes_database_id)
            matcher = sinking_matcher(envelopes)
            row_type = classify(row, cfg.ledger, matcher)
            # Un pagamento collegato a una busta mostra il saldo della busta, non le regole.
            if row_type == "sinking":
                return _envelope_payment_text(gateway, cfg, row, envelopes, matcher, recent, today)
            if row_type != "expense":
                return None
        budgets = gateway.read_category_budgets()
        rules = (
            category_budget_rules(
                budgets,
                ignore=cfg.ignore_budget_categories,
                legacy=cfg.ledger.legacy_categories,
            )
            + cfg.rules
        )
        touched = touched_rules(
            row,
            rules,
            ledger_config=cfg.ledger,
            tags=cfg.tags,
            exclusions=cfg.budget_exclusions,
            is_sinking=matcher,
        )
        if not touched:
            return None

        start = dt.date(row.date.year, row.date.month, 1)
        end = dt.date(
            row.date.year,
            row.date.month,
            calendar.monthrange(row.date.year, row.date.month)[1],
        )
        # Un giorno di margine (il filtro di Notion su date con orario puo usare confini UTC), poi
        # i confini locali prima dei controlli: conta solo il mese della data della spesa.
        day = dt.timedelta(days=1)
        read = gateway.query_transactions(start - day, end + day)
        rows = [other for other in read if other.date is not None and start <= other.date <= end]
        # Notion puo non mostrare ancora una pagina salvata pochi istanti prima: le spese recenti
        # della chat entrano nel calcolo se non sono gia tra le righe lette (vale la versione di
        # Notion) e se non sono la riga stessa.
        saved_id = _norm_id(row.page_id)
        # Notion mostra gia la spesa con una data fuori dal mese (modificata a mano): lo stato
        # calcolato con la data salvata sarebbe sbagliato, quindi niente stato.
        if any(
            _norm_id(other.page_id) == saved_id
            and (other.date is None or not start <= other.date <= end)
            for other in read
        ):
            return None
        # Anche le righe lette fuori dal mese (giorno di margine): una spesa recente spostata in
        # Notion a un altro mese non torna nel calcolo con la data vecchia.
        seen = {_norm_id(other.page_id) for other in read}
        for recent_tx, recent_url in recent:
            try:
                recent_id = NotionGateway._page_id_from_url(recent_url)
            except (TypeError, ValueError):
                continue
            normalized = _norm_id(recent_id)
            if normalized == saved_id or normalized in seen:
                continue
            if recent_tx.date is None or not start <= recent_tx.date <= end:
                continue
            rows.append(_stored_from_saved(recent_tx, recent_url, recent_id))
            seen.add(normalized)
        # Una riga con categoria o conto non riconosciuti potrebbe toccare le stesse regole: niente
        # stato basato su dati incompleti.
        if any(any(other.unresolved_relations.values()) for other in rows):
            raise InvalidDataError("movimenti del mese con categoria o conto non riconosciuti")
        # Stesso principio per le righe non valide (importo, XOR, nessuna categoria): potrebbero
        # essere spese delle regole toccate, quindi nessuno stato finche non si correggono.
        if any(classify(other, cfg.ledger, matcher) == "unclassified" for other in rows):
            raise InvalidDataError("movimenti del mese non validi")
        # Una sola versione della riga, scelta dopo la lettura: se Notion la mostra gia vale quella
        # (puo essere stata ricategorizzata a mano), per il controllo qui sotto e per il risultato.
        current = next((other for other in rows if _norm_id(other.page_id) == saved_id), row)
        touched = touched_rules(
            current,
            rules,
            ledger_config=cfg.ledger,
            tags=cfg.tags,
            exclusions=cfg.budget_exclusions,
            is_sinking=matcher,
        )
        # Una spesa senza nome non riceve tag: se puo contare in una regola a tag toccata, lo
        # stato non e affidabile finche non le si da un nome (come nel report).
        if any(
            not other.name.strip()
            and classify(other, cfg.ledger, matcher) == "expense"
            and any(depends_on_name(rule, other, cfg.budget_exclusions) for rule in touched)
            for other in rows
        ):
            raise InvalidDataError("movimenti del mese senza nome")
        results = status_results(
            current,
            rows,
            rules,
            ledger_config=cfg.ledger,
            tags=cfg.tags,
            exclusions=cfg.budget_exclusions,
            is_sinking=matcher,
        )
        return render_status_line(results)
    except Exception as exc:  # noqa: BLE001 - la conferma non deve mai rompersi
        if on_error is not None:
            on_error(exc)
        return None
