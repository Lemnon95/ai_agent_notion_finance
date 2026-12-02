# app/analysis/report.py
"""
Report mensile strutturato e serializzabile.

Logica pura e deterministica: legge il ``Ledger`` gia costruito e non fa I/O ne chiama LLM. Il
report e l'unico contratto verso Telegram, l'LLM e la futura Mini App: nessun testo gia formattato,
solo dati (``to_dict`` e serializzabile con ``json.dumps``). Niente float: solo ``Decimal``.

Il report non e mai ``OK`` con dati mancanti in silenzio: quando non puo dare lo stato e
``UNKNOWN`` e porta un ``ReportProblem`` con il motivo (Notion irraggiungibile, dati non validi,
relation non risolte o errore del motore), cosi l'utente sa cosa correggere.
"""
from __future__ import annotations

import calendar
import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import (
    ROUND_HALF_UP,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import Any, Literal

from .envelopes import (
    AMBIGUOUS_ENVELOPE,
    Envelope,
    EnvelopeReport,
    cycles_in_period,
    envelope_reports,
    matching_envelopes,
    quotas_in_months,
    sinking_matcher,
)
from .ledger import (
    Ledger,
    LedgerConfig,
    LedgerTotals,
    build_ledger,
    cents,
    classify,
    invalid_codes,
    valid_amount,
)
from .records import StoredTx
from .rules import (
    BudgetExclusion,
    Rule,
    RuleResult,
    contains_word,
    depends_on_name,
    evaluate,
)

# Stesso contesto del ledger: i conti non dipendono dalla configurazione di chi chiama.
_CONTEXT = Context(
    prec=100, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow]
)
ZERO = Decimal("0.00")
POKER_ANOMALY = "probable_unlabeled_poker"

ProblemKind = Literal["unreachable", "invalid_data", "incomplete_data", "engine_error"]


@dataclass(frozen=True)
class AnomalyRow:
    """Una riga del mese con almeno un codice di anomalia."""

    page_id: str
    date: dt.date | None
    name: str
    codes: tuple[str, ...]


@dataclass(frozen=True)
class ReportProblem:
    """
    Perche un report e ``UNKNOWN``: mai ``OK`` con dati mancanti in silenzio.

    ``detail`` e il messaggio mostrabile all'utente quando i dati Notion non sono validi (nomina
    solo busta o categoria e property, mai importi). ``rows`` elenca i movimenti da correggere
    quando la relation di categoria o conto non e risolta.
    """

    kind: ProblemKind
    detail: str | None = None
    rows: tuple[AnomalyRow, ...] = ()


@dataclass(frozen=True)
class MonthReport:
    """Conti e controlli di un mese, pronti per essere serializzati."""

    month: str
    start: dt.date
    end: dt.date
    today: dt.date
    status: Literal["OK", "UNKNOWN"]
    totals: LedgerTotals | None
    effective_income: Decimal | None
    effective_expense: Decimal | None
    free_savings: Decimal | None
    adjustments_out: Decimal | None
    adjustments_in: Decimal | None
    poker_out: Decimal | None
    poker_in: Decimal | None
    expense_by_category: tuple[tuple[str, Decimal], ...]
    rules: tuple[RuleResult, ...]
    anomalies: tuple[AnomalyRow, ...]
    undated_count: int | None
    envelope_quotas: Decimal | None = None
    envelopes: tuple[EnvelopeReport, ...] = ()
    problem: ReportProblem | None = None

    def to_dict(self) -> dict[str, Any]:
        """Rappresentazione JSON-friendly: date ISO, ``Decimal`` come stringhe, tuple come liste."""
        return {
            "month": self.month,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "today": self.today.isoformat(),
            "status": self.status,
            "totals": _totals_dict(self.totals),
            "effective_income": _decimal_text(self.effective_income),
            "effective_expense": _decimal_text(self.effective_expense),
            "free_savings": _decimal_text(self.free_savings),
            "adjustments_out": _decimal_text(self.adjustments_out),
            "adjustments_in": _decimal_text(self.adjustments_in),
            "poker_out": _decimal_text(self.poker_out),
            "poker_in": _decimal_text(self.poker_in),
            "expense_by_category": [
                [category, str(amount)] for category, amount in self.expense_by_category
            ],
            "rules": [_rule_dict(result) for result in self.rules],
            "anomalies": [
                {
                    "page_id": anomaly.page_id,
                    "date": None if anomaly.date is None else anomaly.date.isoformat(),
                    "name": anomaly.name,
                    "codes": list(anomaly.codes),
                }
                for anomaly in self.anomalies
            ],
            "undated_count": self.undated_count,
            "envelope_quotas": _decimal_text(self.envelope_quotas),
            "envelopes": [envelope.to_dict() for envelope in self.envelopes],
            "problem": _problem_dict(self.problem),
        }


def _problem_dict(problem: ReportProblem | None) -> dict[str, Any] | None:
    """Motivo ``UNKNOWN`` in forma serializzabile: niente codici e niente importi."""
    if problem is None:
        return None
    return {
        "kind": problem.kind,
        "detail": problem.detail,
        "rows": [
            {
                "page_id": row.page_id,
                "date": None if row.date is None else row.date.isoformat(),
                "name": row.name,
            }
            for row in problem.rows
        ],
    }


def _decimal_text(value: Decimal | None) -> str | None:
    """``Decimal`` come stringa, ``None`` invariato."""
    return None if value is None else str(value)


def _totals_dict(totals: LedgerTotals | None) -> dict[str, Any] | None:
    """Totali lordi con le mappe per tipo, oppure ``None`` quando Notion non e disponibile."""
    if totals is None:
        return None
    return {
        "gross_out": str(totals.gross_out),
        "gross_in": str(totals.gross_in),
        "out_by_type": {tx_type: str(amount) for tx_type, amount in totals.out_by_type.items()},
        "in_by_type": {tx_type: str(amount) for tx_type, amount in totals.in_by_type.items()},
    }


def _rule_dict(result: RuleResult) -> dict[str, Any]:
    """Tutti i campi di ``RuleResult`` in forma serializzabile."""
    return {
        "rule_id": result.rule_id,
        "name": result.name,
        "type": result.type,
        "state": result.state,
        "value": _decimal_text(result.value),
        "limit": str(result.limit),
        "page_ids": list(result.page_ids),
    }


def _expense_by_category(
    ledger: Ledger, ignore_categories: frozenset[str]
) -> tuple[tuple[str, Decimal], ...]:
    """
    Spese effettive per categoria Outcome, in ordine decrescente di importo e poi per nome.

    Per ogni riga conta la prima categoria Outcome non ignorata; se sono tutte ignorate vale la
    prima. Ogni riga e arrotondata al centesimo e le righe senza data o con importo invalido sono
    escluse, cosi la somma coincide con ``effective_expense``.
    """
    sums: dict[str, Decimal] = {}
    with localcontext(_CONTEXT):
        for entry in ledger.entries:
            tx = entry.tx
            if entry.type != "expense" or tx.date is None or not tx.outcome_categories:
                continue
            amount = tx.amount
            if amount is None or not valid_amount(amount):
                continue
            category = next(
                (name for name in tx.outcome_categories if name not in ignore_categories),
                tx.outcome_categories[0],
            )
            sums[category] = sums.get(category, ZERO) + cents(amount)
    return tuple(sorted(sums.items(), key=lambda item: (item[1].copy_negate(), item[0])))


def _likely_poker(tx: StoredTx, poker_hints: Sequence[str], review_exclude: Sequence[str]) -> bool:
    """Vero se il nome suggerisce poker e nessuna parola di esclusione lo toglie."""
    if any(contains_word(tx.name, word) for word in review_exclude):
        return False
    if "poker" in tx.name.casefold():
        return True
    return any(contains_word(tx.name, hint) for hint in poker_hints)


def _unknown_report(
    *,
    month_text: str,
    start: dt.date,
    end: dt.date,
    today: dt.date,
    rules: Sequence[Rule],
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion],
    problem: ReportProblem | None,
    undated_count: int | None,
) -> MonthReport:
    """Report ``UNKNOWN`` quando i dati necessari non sono disponibili: quote delle buste a zero."""
    unknown_rules = tuple(
        evaluate(
            rule,
            None,
            period_end=end,
            today=today,
            tags=tags,
            exclusions=exclusions,
            sinking_quotas=ZERO,
        )
        for rule in rules
    )
    return MonthReport(
        month=month_text,
        start=start,
        end=end,
        today=today,
        status="UNKNOWN",
        totals=None,
        effective_income=None,
        effective_expense=None,
        free_savings=None,
        adjustments_out=None,
        adjustments_in=None,
        poker_out=None,
        poker_in=None,
        expense_by_category=(),
        rules=unknown_rules,
        anomalies=(),
        undated_count=undated_count,
        problem=problem,
    )


def unknown_month_report(
    *,
    year: int,
    month: int,
    today: dt.date,
    rules: Sequence[Rule],
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion],
    problem: ReportProblem | None,
    undated_count: int | None = None,
) -> MonthReport:
    """
    Report ``UNKNOWN`` per il mese richiesto, con il motivo e tutte le regole in stato ``UNKNOWN``.

    Calcola inizio, fine e etichetta del mese come ``build_month_report`` e delega a
    ``_unknown_report``: nessun totale ne anomalia, quote delle buste a zero.
    """
    start = dt.date(year, month, 1)
    end = dt.date(year, month, calendar.monthrange(year, month)[1])
    return _unknown_report(
        month_text=f"{year:04d}-{month:02d}",
        start=start,
        end=end,
        today=today,
        rules=rules,
        tags=tags,
        exclusions=exclusions,
        problem=problem,
        undated_count=undated_count,
    )


def build_month_report(
    *,
    year: int,
    month: int,
    rows: Sequence[StoredTx] | None,
    ytd_rows: Sequence[StoredTx] | None,
    undated_count: int | None,
    ledger_config: LedgerConfig,
    rules: Sequence[Rule],
    tags: Mapping[str, Sequence[str]],
    exclusions: Sequence[BudgetExclusion],
    poker_hints: Sequence[str],
    review_exclude: Sequence[str],
    ignore_categories: frozenset[str],
    today: dt.date,
    envelopes: Sequence[Envelope] = (),
    envelope_rows: Sequence[StoredTx] | None = None,
) -> MonthReport:
    """
    Costruisce il report del mese richiesto.

    ``rows`` puo contenere anche le righe dei giorni a cavallo del mese: servono solo ad abbinare i
    trasferimenti (anomalia ``one_leg_transfer``), mentre totali, categorie, regole mensili e
    anomalie esposte usano solo le righe del mese (piu quelle senza data). Con ``rows`` a ``None``,
    ``undated_count`` a ``None`` o senza ``ytd_rows`` quando serve una regola annuale attiva il
    report e ``UNKNOWN`` con ``problem.kind == "unreachable"``: nessun valore, nessuna anomalia e
    ogni regola in stato ``UNKNOWN``. Se una riga usata dal calcolo (mese, anno della regola
    annuale o periodo delle buste) ha relation non risolte, oppure e non valida fuori dal mese, il
    report e ``UNKNOWN`` con ``problem.kind == "incomplete_data"`` e le righe da correggere, mai
    ``OK`` con dati parziali; lo stesso vale per una riga senza nome che puo contare in una regola
    a tag attiva (il nome decide i tag). Le righe non valide del mese restano invece anomalie
    visibili con report ``OK``. Le regole di periodo ``year`` usano il ledger da inizio anno
    filtrato fino a fine mese e restano ``PENDING`` finche il mese non e dicembre, cosi un mese
    passato non dichiara definitivo un obiettivo annuale; un anno incompleto (relation non risolte
    o righe non valide fuori dal mese) lascia comunque la regola annuale senza valore. Stesso input
    in qualunque ordine produce un report uguale.

    Con delle ``envelopes`` configurate serve anche ``envelope_rows`` (le righe dai cicli mostrati
    nel mese, dalla data saldo piu vecchia a fine mese, anche fuori dai due insiemi precedenti): se
    manca il report e ``UNKNOWN``, mai ``OK`` con buste parziali. Un ciclo chiuso prima del mese non
    entra nel periodo delle buste e non puo bloccare il report. Le righe collegate a un
    accantonamento diventano ``sinking`` in tutti i ledger: restano fuori da spese effettive,
    budget e risparmio, e il risparmio libero sottrae le quote maturate nel mese. Le regole annuali
    sottraggono le quote da gennaio al mese del report; le buste esposte arrivano da un ledger
    dedicato al loro periodo.
    """
    start = dt.date(year, month, 1)
    end = dt.date(year, month, calendar.monthrange(year, month)[1])
    year_start = dt.date(year, 1, 1)
    year_end = dt.date(year, 12, 31)
    month_text = f"{year:04d}-{month:02d}"
    matcher = sinking_matcher(envelopes) if envelopes else None

    # Notion e considerato non disponibile se mancano le righe del mese o il conteggio delle righe
    # senza data, oppure se una regola annuale attiva non ha i dati da inizio anno, oppure se ci
    # sono buste configurate ma non le loro righe.
    needs_year_data = any(rule.period == "year" and rule.enabled for rule in rules)
    if (
        rows is None
        or undated_count is None
        or (needs_year_data and ytd_rows is None)
        or (envelopes and envelope_rows is None)
    ):
        return unknown_month_report(
            year=year,
            month=month,
            today=today,
            rules=rules,
            tags=tags,
            exclusions=exclusions,
            problem=ReportProblem(kind="unreachable"),
            undated_count=undated_count,
        )

    # Righe usate dal calcolo: il report non puo dirsi OK se una di queste ha relation non risolte
    # o e non valida fuori dal mese, perche la riga potrebbe sparire dai totali o finire nella
    # regola sbagliata. Si guardano solo le righe che contano davvero (mese, anno della regola
    # annuale, periodo delle buste), mai i giorni di margine usati solo per abbinare i
    # trasferimenti.
    used_rows: list[StoredTx] = [
        tx for tx in rows if tx.date is not None and start <= tx.date <= end
    ]
    if needs_year_data:
        assert ytd_rows is not None  # garantito dal ramo UNKNOWN qui sopra
        used_rows.extend(
            tx for tx in ytd_rows if tx.date is not None and year_start <= tx.date <= end
        )
    envelope_oldest: dt.date | None = None
    if envelopes:
        assert envelope_rows is not None  # garantito dal ramo UNKNOWN qui sopra
        # Solo i cicli mostrati nel mese (nel mese di chiusura compaiono entrambi): le righe di un
        # ciclo gia chiuso prima del mese non devono bloccare il report.
        shown_cycles = cycles_in_period(envelopes, start, end)
        if shown_cycles:
            envelope_oldest = min(envelope.initial_date for envelope in shown_cycles)
            used_rows.extend(
                tx
                for tx in envelope_rows
                if tx.date is not None and envelope_oldest < tx.date <= end
            )

    problem_txs: dict[str, StoredTx] = {}
    problem_codes: dict[str, list[str]] = {}

    def add_problem(tx: StoredTx, codes: tuple[str, ...]) -> None:
        """Aggiunge la riga al problema, unita ai codici gia trovati senza duplicati."""
        if not codes:
            return
        problem_txs.setdefault(tx.page_id, tx)
        known = problem_codes.setdefault(tx.page_id, [])
        for code in codes:
            if code not in known:
                known.append(code)

    # Relation non risolte: la riga potrebbe sparire dai totali o finire nella regola sbagliata.
    for tx in used_rows:
        if any(tx.unresolved_relations.values()):
            add_problem(tx, ("unresolved_relations",))

    # Righe non valide fuori dal mese ma usate dal calcolo: nell'anno della regola annuale e nel
    # periodo delle buste mostrate. Le righe non valide del mese restano anomalie con report OK.
    if needs_year_data:
        assert ytd_rows is not None
        for tx in ytd_rows:
            if tx.date is None or not (year_start <= tx.date < start):
                continue
            if any(tx.unresolved_relations.values()):
                continue
            if classify(tx, ledger_config, matcher) == "unclassified":
                add_problem(tx, invalid_codes(tx))
    if envelope_oldest is not None:
        assert envelope_rows is not None
        for tx in envelope_rows:
            if tx.date is None or not (envelope_oldest < tx.date < start):
                continue
            if any(tx.unresolved_relations.values()):
                continue
            if classify(tx, ledger_config, matcher) == "unclassified":
                add_problem(tx, invalid_codes(tx))

    # Righe senza nome: il nome decide i tag, quindi una spesa senza nome puo contare in una regola
    # a tag attiva in modo imprevedibile. Si guarda il periodo della regola (mese o anno).
    def touches_tag_rule(tx: StoredTx, period: Literal["month", "year"]) -> bool:
        if classify(tx, ledger_config, matcher) != "expense":
            return False
        return any(
            rule.period == period and depends_on_name(rule, tx, exclusions) for rule in rules
        )

    for tx in rows:
        if tx.date is None or not (start <= tx.date <= end) or tx.name.strip():
            continue
        if touches_tag_rule(tx, "month"):
            add_problem(tx, ("missing_name",))
    if ytd_rows is not None:
        for tx in ytd_rows:
            if tx.date is None or not (year_start <= tx.date <= end) or tx.name.strip():
                continue
            if touches_tag_rule(tx, "year"):
                add_problem(tx, ("missing_name",))

    if problem_codes:
        problem_rows = tuple(
            sorted(
                (
                    AnomalyRow(
                        page_id=page_id,
                        date=problem_txs[page_id].date,
                        name=problem_txs[page_id].name,
                        codes=tuple(codes),
                    )
                    for page_id, codes in problem_codes.items()
                ),
                key=lambda row: (row.date or dt.date.min, row.page_id),
            )
        )
        return unknown_month_report(
            year=year,
            month=month,
            today=today,
            rules=rules,
            tags=tags,
            exclusions=exclusions,
            problem=ReportProblem(kind="incomplete_data", rows=problem_rows),
            undated_count=undated_count,
        )

    # Ledger "del mese": le righe datate nel mese piu quelle senza data (se presenti).
    month_rows = [tx for tx in rows if tx.date is None or start <= tx.date <= end]
    # Ledger "esteso": tutte le righe, anche quelle dei giorni a cavallo, solo per abbinare i
    # trasferimenti; l'anomalia one_leg_transfer esposta viene da qui. Il periodo di interesse e il
    # mese del report: le righe di margine non devono rubare la contropartita a una riga del mese.
    extended_ledger = build_ledger(rows, ledger_config, matcher, period=(start, end))
    one_leg_ids = {
        entry.tx.page_id
        for entry in extended_ledger.entries
        if "one_leg_transfer" in entry.anomalies
    }
    ledger = build_ledger(month_rows, ledger_config, matcher)
    totals = ledger.totals()
    effective_income = totals.in_by_type["income"]
    effective_expense = totals.out_by_type["expense"]
    month_quotas = quotas_in_months(envelopes, year, month, month)
    ytd_quotas = quotas_in_months(envelopes, year, 1, month)
    with localcontext(_CONTEXT):
        free_savings = cents(effective_income - effective_expense - month_quotas)

    if ytd_rows is None:
        year_ledger: Ledger | None = None
    else:
        year_ledger = build_ledger(
            [tx for tx in ytd_rows if tx.date is None or year_start <= tx.date <= end],
            ledger_config,
            matcher,
        )
    # Con regole annuali solo disattivate i dati da gennaio non bloccano il mese, ma un valore
    # calcolato su righe incomplete non si mostra: la regola resta DISABLED senza valore. Una riga
    # non valida dell'anno fuori dal mese rende incompleto il valore annuale come una relation non
    # risolta.
    year_incomplete = False
    if year_ledger is not None:
        assert ytd_rows is not None
        year_incomplete = any(
            any(entry.tx.unresolved_relations.values())
            for entry in year_ledger.entries
            if entry.tx.date is not None
        ) or any(
            tx.date is not None
            and year_start <= tx.date < start
            and classify(tx, ledger_config, matcher) == "unclassified"
            for tx in ytd_rows
        )
    results: list[RuleResult] = []
    for rule in rules:
        if rule.period == "year":
            rule_ledger = None if year_incomplete else year_ledger
            period_end = year_end
            rule_quotas = ytd_quotas
            # Un mese passato non e la fine dell'anno: l'obiettivo annuale resta in attesa.
            rule_today = today if end == year_end else min(today, end)
        else:
            rule_ledger = ledger
            period_end = end
            rule_quotas = month_quotas
            rule_today = today
        result = evaluate(
            rule,
            rule_ledger,
            period_end=period_end,
            today=rule_today,
            tags=tags,
            exclusions=exclusions,
            sinking_quotas=rule_quotas,
        )
        if rule_ledger is None and year_incomplete and not rule.enabled:
            result = replace(result, state="DISABLED")
        results.append(result)

    envelope_report_list: tuple[EnvelopeReport, ...] = ()
    if envelopes:
        assert envelope_rows is not None  # garantito dal ramo UNKNOWN qui sopra
        envelope_ledger = build_ledger(
            [tx for tx in envelope_rows if tx.date is not None and tx.date <= end],
            ledger_config,
            matcher,
        )
        envelope_report_list = envelope_reports(envelopes, envelope_ledger, start=start, end=end)

    poker_category = ledger_config.poker_category
    anomalies: list[AnomalyRow] = []
    for entry in ledger.entries:
        codes = tuple(code for code in entry.anomalies if code != "one_leg_transfer")
        if entry.tx.page_id in one_leg_ids:
            codes = (*codes, "one_leg_transfer")
        if entry.type == "sinking" and len(matching_envelopes(entry.tx, envelopes)) > 1:
            codes = (*codes, AMBIGUOUS_ENVELOPE)
        has_poker = poker_category in (entry.tx.outcome_categories + entry.tx.income_categories)
        if (
            entry.type != "poker"
            and not has_poker
            and _likely_poker(entry.tx, poker_hints, review_exclude)
        ):
            codes = (*codes, POKER_ANOMALY)
        if codes:
            anomalies.append(
                AnomalyRow(
                    page_id=entry.tx.page_id,
                    date=entry.tx.date,
                    name=entry.tx.name,
                    codes=codes,
                )
            )

    return MonthReport(
        month=month_text,
        start=start,
        end=end,
        today=today,
        status="OK",
        totals=totals,
        effective_income=effective_income,
        effective_expense=effective_expense,
        free_savings=free_savings,
        adjustments_out=totals.out_by_type["adjustment"],
        adjustments_in=totals.in_by_type["adjustment"],
        poker_out=totals.out_by_type["poker"],
        poker_in=totals.in_by_type["poker"],
        expense_by_category=_expense_by_category(ledger, ignore_categories),
        rules=tuple(results),
        anomalies=tuple(anomalies),
        undated_count=undated_count,
        envelope_quotas=month_quotas,
        envelopes=envelope_report_list,
    )
