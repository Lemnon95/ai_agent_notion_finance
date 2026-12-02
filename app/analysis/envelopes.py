# app/analysis/envelopes.py
"""
Buste virtuali (accantonamenti e bankroll), motore puro.

Logica pura e deterministica: legge ``StoredTx`` gia estratte e un ``Ledger`` gia costruito, non
fa I/O e non chiama LLM. Una busta di accantonamento matura una quota per ogni mese successivo a
quello della data saldo, fino al mese di scadenza e fino al mese di chiusura inclusi; il bankroll
si muove solo con le righe di categoria ``Poker``. Ogni riga del database e un ciclo della busta:
la data ``Chiusa il`` chiude il ciclo e la storia dei mesi passati resta ferma. Niente float: solo
``Decimal`` e l'arrotondamento per riga del ledger (``cents``) o per eccesso al centesimo
(``ceil_cent``).
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import (
    ROUND_CEILING,
    ROUND_HALF_UP,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from typing import Any, Literal, NoReturn, cast

from .errors import InvalidDataError
from .ledger import MAX_AMOUNT, Ledger, cents, valid_amount
from .records import StoredTx
from .rules import contains_word

EnvelopeKind = Literal["accantonamento", "bankroll"]
EnvelopeFlag = Literal["uncovered", "to_rebase", "closed"]

# Codice usato dal report quando una riga ricade in piu buste: la riga conta solo nella prima.
AMBIGUOUS_ENVELOPE = "ambiguous_envelope"

# Stesso contesto del ledger: i conti non dipendono dalla configurazione di chi chiama.
_CONTEXT = Context(
    prec=100, rounding=ROUND_HALF_UP, traps=[InvalidOperation, DivisionByZero, Overflow]
)
ZERO = Decimal("0.00")
CENT = Decimal("0.01")


# Al massimo 10 decimali: con il tetto MAX_AMOUNT le differenze restano esatte nella precisione del
# contesto, quindi l'arrotondamento per eccesso parte dal valore esatto.
MAX_DECIMALS = 10


def _too_many_decimals(value: Decimal) -> bool:
    """Vero se un importo finito ha piu di ``MAX_DECIMALS`` cifre decimali."""
    exponent = value.as_tuple().exponent
    return isinstance(exponent, int) and exponent < -MAX_DECIMALS


def _month_index(year: int, month: int) -> int:
    """Indice assoluto del mese, per confrontare mesi di anni diversi."""
    return year * 12 + (month - 1)


@dataclass(frozen=True)
class Envelope:
    """Una busta virtuale letta dal database Notion ``Accantonamenti``."""

    page_id: str
    name: str
    kind: EnvelopeKind
    initial_balance: Decimal
    initial_date: dt.date
    target_amount: Decimal | None = None
    due_date: dt.date | None = None
    period_months: int | None = None
    manual_quota: Decimal | None = None
    keywords: tuple[str, ...] = ()
    closed_on: dt.date | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise InvalidDataError(f"Busta senza nome (page_id {self.page_id})")
        if self.kind not in ("accantonamento", "bankroll"):
            # Mai il valore respinto: il messaggio arriva all'utente.
            self._error("Tipo", "valore non ammesso (atteso accantonamento o bankroll)")
        # copy_abs e i confronti sono esatti: non dipendono dal contesto decimale di chi chiama.
        if (
            not self.initial_balance.is_finite()
            or self.initial_balance.copy_abs() >= MAX_AMOUNT
            or _too_many_decimals(self.initial_balance)
        ):
            self._error("Saldo iniziale", "importo non valido")
        if self.target_amount is not None:
            self._check_amount("Importo previsto", self.target_amount)
        if self.manual_quota is not None:
            self._check_amount("Quota manuale", self.manual_quota)
        if self.period_months is not None and (
            isinstance(self.period_months, bool)
            or not isinstance(self.period_months, int)
            or self.period_months < 1
        ):
            self._error("Periodicita", "deve essere un intero maggiore o uguale a 1")
        if not 2000 <= self.initial_date.year <= 2100:
            self._error("Data saldo iniziale", "anno fuori dall'intervallo 2000-2100")
        if self.due_date is not None and not 2000 <= self.due_date.year <= 2100:
            self._error("Scadenza", "anno fuori dall'intervallo 2000-2100")
        if self.closed_on is not None:
            if not 2000 <= self.closed_on.year <= 2100:
                self._error("Chiusa il", "anno fuori dall'intervallo 2000-2100")
            if self.closed_on < self.initial_date:
                self._error("Chiusa il", "precede la data saldo iniziale")
        for keyword in self.keywords:
            if not keyword.strip():
                self._error("Parole chiave", "voce vuota")
        if self.kind == "bankroll":
            self._validate_bankroll()
        else:
            self._validate_sinking()

    def _error(self, prop: str, detail: str) -> NoReturn:
        raise InvalidDataError(f"Busta '{self.name}' - {prop}: {detail}")

    def _check_amount(self, prop: str, value: Decimal) -> None:
        if not value.is_finite() or value < 0 or value >= MAX_AMOUNT or _too_many_decimals(value):
            self._error(prop, "importo non valido")

    def _validate_bankroll(self) -> None:
        # Il bankroll si muove solo con la categoria Poker: nessun altro parametro e ammesso.
        if self.manual_quota is not None:
            self._error("Quota manuale", "il bankroll non ha quota manuale")
        if self.due_date is not None:
            self._error("Scadenza", "il bankroll non ha scadenza")
        if self.target_amount is not None:
            self._error("Importo previsto", "il bankroll non ha importo previsto")
        if self.keywords:
            self._error("Parole chiave", "il bankroll non ha parole chiave")

    def _validate_sinking(self) -> None:
        if self.due_date is None:
            if self.manual_quota is None:
                self._error("Quota manuale", "una busta senza scadenza richiede la quota manuale")
            return
        if self.target_amount is None:
            self._error("Importo previsto", "una busta con scadenza richiede l'importo previsto")
        if self.manual_quota is not None:
            self._error("Quota manuale", "ammessa solo senza scadenza")


def months_between(start: dt.date, end: dt.date) -> int:
    """Mesi di calendario tra due date: ``(end.year - start.year) * 12 + ...``, anche negativi."""
    return (end.year - start.year) * 12 + (end.month - start.month)


def ceil_cent(value: Decimal) -> Decimal:
    """Arrotonda per eccesso al centesimo, con il contesto locale (due decimali)."""
    with localcontext(_CONTEXT):
        return value.quantize(CENT, rounding=ROUND_CEILING)


def cycle_quota(envelope: Envelope) -> Decimal | None:
    """Quota di un ciclo: ``None`` per il bankroll, la quota manuale o la parte mancante / mesi."""
    if envelope.kind == "bankroll":
        return None
    if envelope.due_date is None:
        # ``__post_init__`` garantisce la quota manuale per una busta senza scadenza.
        return cents(cast(Decimal, envelope.manual_quota))
    months = months_between(envelope.initial_date, envelope.due_date)
    if months <= 0:
        return ZERO
    target = envelope.target_amount if envelope.target_amount is not None else ZERO
    # Differenza esatta (importi limitati in grandezza e decimali); la divisione arrotonda per
    # eccesso, quindi ceil_cent non puo scendere sotto il valore esatto.
    with localcontext(_CONTEXT) as ctx:
        ctx.rounding = ROUND_CEILING
        raw = (target - envelope.initial_balance) / Decimal(months)
    return max(ZERO, ceil_cent(raw))


def quota_in_month(envelope: Envelope, year: int, month: int) -> Decimal:
    """Quota maturata dalla busta in un mese: zero per il bankroll e fuori dal ciclo."""
    if envelope.kind == "bankroll":
        return ZERO
    quota = cycle_quota(envelope)
    if quota is None:  # pragma: no cover - coerente con il ramo precedente
        return ZERO
    current = _month_index(year, month)
    if current <= _month_index(envelope.initial_date.year, envelope.initial_date.month):
        return ZERO
    if envelope.due_date is not None and current > _month_index(
        envelope.due_date.year, envelope.due_date.month
    ):
        return ZERO
    if envelope.closed_on is not None and current > _month_index(
        envelope.closed_on.year, envelope.closed_on.month
    ):
        return ZERO
    return quota


def quotas_in_months(
    envelopes: Iterable[Envelope], year: int, first_month: int, last_month: int
) -> Decimal:
    """Somma delle quote di tutte le buste sui mesi ``first_month..last_month`` dell'anno."""
    total = ZERO
    with localcontext(_CONTEXT):
        for envelope in envelopes:
            for month in range(first_month, last_month + 1):
                total += quota_in_month(envelope, year, month)
    return total


def cycles_in_period(
    envelopes: Iterable[Envelope], start: dt.date, end: dt.date
) -> tuple[Envelope, ...]:
    """
    Cicli mostrati nel periodo ``[start, end]``, per nome, data saldo, chiusura e ``page_id``.

    Un ciclo compare se inizia entro ``end`` e non e gia chiuso prima di ``start``: nel mese di
    chiusura compaiono cosi sia il ciclo vecchio sia quello nuovo (il vecchio prima).
    """
    shown = [
        envelope
        for envelope in envelopes
        if envelope.initial_date <= end
        and (envelope.closed_on is None or envelope.closed_on >= start)
    ]
    return tuple(
        sorted(
            shown,
            # A parita di data saldo il ciclo chiuso (anche vuoto) precede quello in corso.
            key=lambda envelope: (
                envelope.name.casefold(),
                envelope.initial_date,
                envelope.closed_on or dt.date.max,
                envelope.page_id,
            ),
        )
    )


def _cycles_by_start(envelopes: Iterable[Envelope]) -> list[Envelope]:
    """Cicli ordinati per data saldo, chiusura (``None`` come infinito) e ``page_id``."""
    return sorted(
        envelopes,
        key=lambda envelope: (
            envelope.initial_date,
            envelope.closed_on or dt.date.max,
            envelope.page_id,
        ),
    )


def _validate_non_overlapping(cycles: Sequence[Envelope], *, label: str | None) -> None:
    """
    Controlla che i cicli non si sovrappongano e che al massimo uno sia aperto.

    Con ``label`` ``None`` i cicli hanno tutti lo stesso nome (casefold) e i messaggi nominano la
    busta; con ``label == "bankroll"`` valgono per tutti i bankroll, anche con nomi diversi.
    """
    opens = [cycle for cycle in cycles if cycle.closed_on is None]
    if len(opens) > 1:
        names = ", ".join(cycle.name for cycle in opens)
        if label == "bankroll":
            raise InvalidDataError(f"Piu di una busta bankroll aperta: {names}")
        raise InvalidDataError(f"Piu di un ciclo aperto per la busta '{cycles[0].name}': {names}")
    ordered = _cycles_by_start(cycles)
    for current, following in zip(ordered, ordered[1:], strict=False):
        if current.closed_on is not None and current.closed_on <= following.initial_date:
            continue
        names = f"{current.name} ({current.initial_date.isoformat()}) e {following.name}"
        if label == "bankroll":
            raise InvalidDataError(f"Cicli bankroll sovrapposti: {names}")
        raise InvalidDataError(f"Cicli sovrapposti per la busta '{cycles[0].name}': {names}")


def validate_envelopes(envelopes: Sequence[Envelope]) -> None:
    """
    Valida i cicli delle buste: nessuna sovrapposizione e al massimo un ciclo aperto.

    Cicli con lo stesso nome (casefold) sono ammessi solo se non si sovrappongono e con lo stesso
    tipo; un buco fra i cicli e ammesso. Tutti i bankroll, anche con nomi diversi, non devono
    sovrapporsi e al massimo uno puo essere aperto.
    """
    by_name: dict[str, list[Envelope]] = {}
    for envelope in envelopes:
        by_name.setdefault(envelope.name.casefold(), []).append(envelope)
    for group in by_name.values():
        if len({envelope.kind for envelope in group}) > 1:
            raise InvalidDataError(f"Buste con lo stesso nome e tipi diversi: '{group[0].name}'")
    bankrolls = [envelope for envelope in envelopes if envelope.kind == "bankroll"]
    if bankrolls:
        _validate_non_overlapping(bankrolls, label="bankroll")
    for group in by_name.values():
        if group[0].kind != "bankroll":
            _validate_non_overlapping(group, label=None)


def matching_envelopes(tx: StoredTx, envelopes: Iterable[Envelope]) -> tuple[Envelope, ...]:
    """
    Accantonamenti a cui la riga puo essere attribuita, ordinati per nome e ``page_id``.

    Serve una data strettamente dopo la data saldo (e non oltre l'eventuale chiusura) e almeno una
    parola chiave (parola intera) nel ``name``. Il bankroll non si collega per parole chiave. La
    prima voce e quella a cui la riga viene attribuita; piu di una e un'ambiguita che il report
    segnala.
    """
    # Serve una direzione (Outcome o Income): una riga senza categoria resta non classificata.
    if tx.date is None or not (tx.outcome_categories or tx.income_categories):
        return ()
    matches = [
        envelope
        for envelope in envelopes
        if envelope.kind == "accantonamento"
        and tx.date > envelope.initial_date
        and (envelope.closed_on is None or tx.date <= envelope.closed_on)
        and any(contains_word(tx.name, keyword) for keyword in envelope.keywords)
    ]
    return tuple(sorted(matches, key=lambda envelope: (envelope.name.casefold(), envelope.page_id)))


def sinking_matcher(envelopes: Sequence[Envelope]) -> Callable[[StoredTx], bool]:
    """Matcher per ``classify``: vero se la riga ricade in almeno un accantonamento."""

    def matcher(tx: StoredTx) -> bool:
        return bool(matching_envelopes(tx, envelopes))

    return matcher


@dataclass(frozen=True)
class EnvelopeReport:
    """Saldo e movimenti di una busta per un periodo, pronti per essere serializzati."""

    page_id: str
    name: str
    kind: EnvelopeKind
    initial_balance: Decimal
    initial_date: dt.date
    due_date: dt.date | None
    quota: Decimal | None
    month_quota: Decimal
    accrued: Decimal
    paid_out: Decimal
    paid_in: Decimal
    month_out: Decimal
    month_in: Decimal
    balance: Decimal
    flags: tuple[EnvelopeFlag, ...]
    page_ids: tuple[str, ...]
    closed_on: dt.date | None = None

    def to_dict(self) -> dict[str, Any]:
        """Rappresentazione JSON-friendly: date ISO, ``Decimal`` come stringhe, tuple come liste."""
        return {
            "page_id": self.page_id,
            "name": self.name,
            "kind": self.kind,
            "initial_balance": str(self.initial_balance),
            "initial_date": self.initial_date.isoformat(),
            "due_date": None if self.due_date is None else self.due_date.isoformat(),
            "quota": None if self.quota is None else str(self.quota),
            "month_quota": str(self.month_quota),
            "accrued": str(self.accrued),
            "paid_out": str(self.paid_out),
            "paid_in": str(self.paid_in),
            "month_out": str(self.month_out),
            "month_in": str(self.month_in),
            "balance": str(self.balance),
            "flags": list(self.flags),
            "page_ids": list(self.page_ids),
        }


def _accrued(envelope: Envelope, end: dt.date) -> Decimal:
    """Quote maturate dal mese dopo la data saldo fino a ``end`` (mai oltre scadenza o chiusura)."""
    if envelope.kind == "bankroll":
        return ZERO
    start_index = _month_index(envelope.initial_date.year, envelope.initial_date.month) + 1
    end_index = _month_index(end.year, end.month)
    if envelope.due_date is not None:
        end_index = min(end_index, _month_index(envelope.due_date.year, envelope.due_date.month))
    if envelope.closed_on is not None:
        end_index = min(end_index, _month_index(envelope.closed_on.year, envelope.closed_on.month))
    total = ZERO
    with localcontext(_CONTEXT):
        for index in range(start_index, end_index + 1):
            total += quota_in_month(envelope, index // 12, index % 12 + 1)
    return total


def _report_for(
    envelope: Envelope,
    envelopes: Sequence[Envelope],
    ledger: Ledger,
    start: dt.date,
    end: dt.date,
) -> EnvelopeReport:
    is_bankroll = envelope.kind == "bankroll"
    wanted_type = "poker" if is_bankroll else "sinking"
    page_ids: list[str] = []
    paid_out = ZERO
    paid_in = ZERO
    month_out = ZERO
    month_in = ZERO
    with localcontext(_CONTEXT):
        for entry in ledger.entries:
            tx = entry.tx
            if entry.type != wanted_type:
                continue
            if tx.date is None or tx.amount is None or not valid_amount(tx.amount):
                continue
            if tx.date <= envelope.initial_date or tx.date > end:
                continue
            if envelope.closed_on is not None and tx.date > envelope.closed_on:
                continue
            if not is_bankroll:
                matches = matching_envelopes(tx, envelopes)
                if not matches or matches[0].page_id != envelope.page_id:
                    continue
            page_ids.append(tx.page_id)
            amount = cents(tx.amount)
            in_month = start <= tx.date <= end
            if entry.direction == "out":
                paid_out += amount
                if in_month:
                    month_out += amount
            elif entry.direction == "in":
                paid_in += amount
                if in_month:
                    month_in += amount

        if is_bankroll:
            quota: Decimal | None = None
            month_quota = ZERO
            accrued = ZERO
        else:
            quota = cycle_quota(envelope)
            month_quota = quota_in_month(envelope, end.year, end.month)
            accrued = _accrued(envelope, end)

        balance = cents(envelope.initial_balance) + accrued - paid_out + paid_in

    flags: list[EnvelopeFlag] = []
    if balance < 0:
        flags.append("uncovered")
    closed = envelope.closed_on is not None and envelope.closed_on <= end
    if closed:
        flags.append("closed")
    elif envelope.due_date is not None and _month_index(end.year, end.month) > _month_index(
        envelope.due_date.year, envelope.due_date.month
    ):
        flags.append("to_rebase")

    return EnvelopeReport(
        page_id=envelope.page_id,
        name=envelope.name,
        kind=envelope.kind,
        initial_balance=cents(envelope.initial_balance),
        initial_date=envelope.initial_date,
        due_date=envelope.due_date,
        quota=quota,
        month_quota=month_quota,
        accrued=accrued,
        paid_out=paid_out,
        paid_in=paid_in,
        month_out=month_out,
        month_in=month_in,
        balance=balance,
        flags=tuple(flags),
        page_ids=tuple(page_ids),
        closed_on=envelope.closed_on if closed else None,
    )


def current_cycles(envelopes: Iterable[Envelope], today: dt.date) -> tuple[Envelope, ...]:
    """
    Cicli in corso a ``today``: accantonamenti per nome (casefold) e ``page_id``, poi il bankroll.

    In corso = data saldo entro oggi e ``Chiusa il`` vuota o successiva a oggi: il giorno di
    chiusura appartiene al ciclo vecchio, quindi quel giorno il ciclo non e piu in corso (lo e
    quello nuovo che parte con la stessa data saldo). Un ciclo che parte dopo oggi non e in corso.
    """
    running = [
        envelope
        for envelope in envelopes
        if envelope.initial_date <= today
        and (envelope.closed_on is None or envelope.closed_on > today)
    ]
    return tuple(
        sorted(
            running,
            key=lambda envelope: (
                envelope.kind == "bankroll",
                envelope.name.casefold(),
                envelope.page_id,
            ),
        )
    )


def envelope_report(
    envelope: Envelope,
    envelopes: Sequence[Envelope],
    ledger: Ledger,
    *,
    start: dt.date,
    end: dt.date,
) -> EnvelopeReport:
    """
    ``EnvelopeReport`` di un solo ciclo, con lo stesso calcolo di ``envelope_reports``.

    Con ``end`` = oggi e ``start`` = primo del mese corrente da il saldo a oggi: saldo iniziale,
    quote maturate fino al mese corrente incluso (la quota del mese conta dal primo giorno, come nel
    report) e movimenti collegati con data fino a ``end``. ``envelopes`` sono tutti i cicli (servono
    per attribuire le righe ambigue); ``ledger`` va costruito con ``sinking_matcher(envelopes)``.
    """
    return _report_for(envelope, envelopes, ledger, start, end)


def envelope_reports(
    envelopes: Sequence[Envelope], ledger: Ledger, *, start: dt.date, end: dt.date
) -> tuple[EnvelopeReport, ...]:
    """
    Un ``EnvelopeReport`` per ogni ciclo mostrato nel periodo, nell'ordine di ``cycles_in_period``.

    I cicli sono scelti con ``cycles_in_period``; ``ledger`` va costruito dal chiamante con
    ``sinking_matcher(envelopes)``; le righe ambigue contano una sola volta, nella prima busta per
    nome e ``page_id``.
    """
    return tuple(
        _report_for(envelope, envelopes, ledger, start, end)
        for envelope in cycles_in_period(envelopes, start, end)
    )
