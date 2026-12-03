# app/analysis/free_savings.py
"""
Risparmi liberi: saldo del conto centrale meno buste e bankroll.

Logica pura e deterministica: legge ``StoredTx`` gia estratte e ``EnvelopeReport`` gia calcolati,
non fa I/O e non chiama LLM. Il saldo del conto segue la stessa regola della formula Notion
``Current Balance`` del database ``Accounts`` (saldo iniziale meno le righe di sola uscita piu le
righe di sola entrata), ma solo fino a oggi: le righe con data futura non contano, quelle senza
data contano come in Notion. Niente float: solo ``Decimal``.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from .envelopes import EnvelopeReport
from .records import StoredTx
from .report import AnomalyRow


@dataclass(frozen=True)
class AccountRows:
    """Saldo iniziale e righe di un conto lette da Notion (sola lettura)."""

    starting_balance: Decimal
    rows: tuple[StoredTx, ...]


@dataclass(frozen=True)
class AccountBalance:
    """Saldo del conto fino a oggi, con le righe che non entrano nel conto e i loro problemi."""

    balance: Decimal
    future_rows: int
    undated_rows: int
    problems: tuple[AnomalyRow, ...]


@dataclass(frozen=True)
class FreeSavings:
    """Risparmi liberi: saldo del conto meno buste di accantonamento e bankroll."""

    account: str
    account_balance: Decimal
    envelopes: Decimal
    bankroll: Decimal
    free: Decimal
    uncovered: tuple[str, ...]
    future_rows: int
    undated_rows: int


def _has_unresolved(row: StoredTx) -> bool:
    """Vero se la riga ha almeno una relation non risolta."""
    return any(row.unresolved_relations.values())


def _problem_codes(row: StoredTx) -> tuple[str, ...]:
    """Codici di anomalia della riga, nell'ordine stabilito dal report."""
    codes: list[str] = []
    if _has_unresolved(row):
        codes.append("unresolved_relations")
    if len(set(row.accounts)) > 1:
        codes.append("multiple_accounts")
    if row.outcome_categories and row.income_categories:
        codes.append("xor_violation")
    if not row.outcome_categories and not row.income_categories:
        codes.append("no_category")
    if row.amount is None:
        codes.append("missing_amount")
    elif not row.amount.is_finite():
        codes.append("invalid_amount")
    return tuple(codes)


def account_balance(account: str, data: AccountRows, today: dt.date) -> AccountBalance:
    """
    Saldo del conto fino a ``today`` con la regola di ``Current Balance`` di Notion.

    Le righe con data dopo oggi non contano (e sono contate in ``future_rows``). Una riga di un
    altro conto senza relation non risolte e ignorata; una riga con problemi (relation non risolte,
    piu conti, XOR violato, nessuna categoria, importo mancante o non valido) finisce in
    ``problems`` e non entra nel saldo. Le righe senza data contano come in Notion e sono contate
    in ``undated_rows``.
    """
    balance = data.starting_balance
    future_rows = 0
    undated_rows = 0
    problems: list[AnomalyRow] = []
    for row in data.rows:
        if row.date is not None and row.date > today:
            future_rows += 1
            continue
        if account not in row.accounts and not _has_unresolved(row):
            continue
        codes = _problem_codes(row)
        if codes:
            problems.append(
                AnomalyRow(page_id=row.page_id, date=row.date, name=row.name, codes=codes)
            )
            continue
        amount = row.amount
        if amount is None:  # pragma: no cover - ``missing_amount`` copre questo caso
            continue
        if row.income_categories:
            balance += amount
        else:
            balance -= amount
        if row.date is None:
            undated_rows += 1
    problems.sort(key=lambda row: (row.date or dt.date.min, row.page_id))
    return AccountBalance(
        balance=balance,
        future_rows=future_rows,
        undated_rows=undated_rows,
        problems=tuple(problems),
    )


def free_savings(
    account: str, balance: AccountBalance, reports: Sequence[EnvelopeReport]
) -> FreeSavings:
    """
    Risparmi liberi: saldo del conto meno buste e bankroll, con i saldi negativi contati zero.

    ``envelopes`` somma i saldi non negativi dei cicli ``accantonamento``; ``bankroll`` fa lo
    stesso per i cicli ``bankroll``. ``uncovered`` elenca i nomi dei report con saldo negativo
    nell'ordine ricevuto. Un saldo incompleto (``balance.problems`` non vuoto) non puo produrre
    risparmi liberi: ``ValueError``.
    """
    if balance.problems:
        raise ValueError("saldo del conto incompleto: correggi le righe segnalate")
    envelopes = Decimal(0)
    bankroll = Decimal(0)
    uncovered: list[str] = []
    for report in reports:
        if report.balance < 0:
            uncovered.append(report.name)
        if report.kind == "bankroll":
            bankroll += max(Decimal(0), report.balance)
        else:
            envelopes += max(Decimal(0), report.balance)
    return FreeSavings(
        account=account,
        account_balance=balance.balance,
        envelopes=envelopes,
        bankroll=bankroll,
        free=balance.balance - envelopes - bankroll,
        uncovered=tuple(uncovered),
        future_rows=balance.future_rows,
        undated_rows=balance.undated_rows,
    )
