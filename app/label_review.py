# app/label_review.py
"""
Revisione delle etichette storiche di poker e apparamento.

Logica pura e deterministica: legge righe ``StoredTx`` gia lette da Notion, propone la categoria
``Poker`` o ``Apparamento`` in sostituzione di tutte le categorie dello stesso lato, scrive e
rilegge un'anteprima CSV e applica solo le righe approvate tramite un ``CategoryUpdater``.
Nessuna chiamata a LLM o a Notion avviene qui.
"""
from __future__ import annotations

import csv
import datetime as dt
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from .analysis.records import StoredTx
from .notion_gateway import StalePageError
from .taxonomy import Taxonomy

Side = Literal["outcome", "income"]
Verdict = Literal["proposta", "incerto"]

CSV_HEADER = (
    "approva",
    "esito",
    "data",
    "lato",
    "nome",
    "prima",
    "dopo",
    "motivo",
    "page_id",
    "last_edited_time",
)

_APPROVAL_VALUES = {"s", "si", "sì", "y", "yes", "x"}
_VALID_AFTER = (("Poker",), ("Apparamento",))

_INCOME_DIRECTION = re.compile(
    r"(?<!\w)(?:vint|vinc|preliev|prelevat|entrat|incass)\w*|(?<![\w+-])\+\s*\d", re.IGNORECASE
)
_OUTCOME_DIRECTION = re.compile(
    r"(?<!\w)(?:(?:deposit|ricaric|caricat|uscit)\w*|speso|spesa)(?!\w)|(?<![\w+-])-\s*\d",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ReviewRow:
    """Una riga storica da rivedere, con proposta e verdetto deterministico."""

    page_id: str
    last_edited_time: str
    date: dt.date | None
    name: str
    side: Side | None
    before: tuple[str, ...]
    after: tuple[str, ...]
    verdict: Verdict
    reason: str


@dataclass
class ApplyReport:
    """Esito dell'applicazione: righe pianificate, aggiornate, cambiate nel frattempo, fallite."""

    planned: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


class CategoryUpdater(Protocol):
    """Sostituisce le categorie di una pagina controllando che non sia cambiata."""

    def update_categories(
        self,
        page_id: str,
        *,
        outcome: Sequence[str] | None,
        income: Sequence[str] | None,
        expected_last_edited_time: str,
        expected_outcome: Sequence[str],
        expected_income: Sequence[str],
    ) -> None: ...


def find_candidates(
    rows: Sequence[StoredTx],
    taxonomy: Taxonomy,
    poker_hints: Sequence[str] = (),
    review_excludes: Sequence[str] = (),
) -> list[ReviewRow]:
    """
    Propone ``Poker`` o ``Apparamento`` per le righe storiche che ne hanno bisogno.

    Sono candidate le righe con "poker" (sottostringa o una parola di ``poker_hints``) o
    "apparament" nel nome, piu le righe senza alcuna categoria. Le proposte sostituiscono tutte
    le categorie del lato della riga; le righe dubbie restano ``incerto`` con un motivo in
    italiano. L'ordine e per data (senza data in fondo), poi per ``page_id``.
    """
    found: list[ReviewRow] = []
    for row in rows:
        candidate = _review_row(row, taxonomy, poker_hints, review_excludes)
        if candidate is not None:
            found.append(candidate)
    found.sort(key=_sort_key)
    return found


def write_preview(rows: Sequence[ReviewRow], path: Path) -> None:
    """Scrive l'anteprima CSV UTF-8 (creando la cartella se manca)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow(
                [
                    "",
                    row.verdict,
                    row.date.isoformat() if row.date else "",
                    row.side or "",
                    row.name,
                    " | ".join(row.before),
                    " | ".join(row.after),
                    row.reason,
                    row.page_id,
                    row.last_edited_time,
                ]
            )


def read_approved(path: Path) -> list[ReviewRow]:
    """
    Rilegge l'anteprima e restituisce solo le righe approvate con una proposta ``dopo``.

    Rifiuta con ``ValueError`` (citando i ``page_id`` coinvolti) un CSV incoerente, prima di
    restituire qualunque riga: ``page_id`` duplicati in tutto il file e, fra le righe approvate
    con ``dopo`` non vuoto, un ``lato`` diverso da ``outcome``/``income`` o un ``dopo`` che non
    sia esattamente ``Poker`` o ``Apparamento``.
    """
    with path.open("r", encoding="utf-8", newline="") as fh:
        raw_rows = list(csv.DictReader(fh))

    page_ids = [_field(raw, "page_id") for raw in raw_rows]
    duplicates = sorted({pid for pid in page_ids if pid and page_ids.count(pid) > 1})
    if duplicates:
        raise ValueError(
            "page_id duplicati nel CSV: " + ", ".join(duplicates) + ". Nessuna riga applicata."
        )

    approved: list[ReviewRow] = []
    invalid: list[str] = []
    for raw in raw_rows:
        if not _is_approved(_field(raw, "approva")):
            continue
        after = _parse_list(_field(raw, "dopo"))
        if not after:
            continue
        page_id = _field(raw, "page_id")
        side = _parse_side(_field(raw, "lato"))
        if side is None:
            invalid.append(f"{page_id} (lato={_field(raw, 'lato')!r})")
            continue
        if after not in _VALID_AFTER:
            invalid.append(f"{page_id} (dopo={_field(raw, 'dopo')!r})")
            continue
        approved.append(
            ReviewRow(
                page_id=page_id,
                last_edited_time=_field(raw, "last_edited_time"),
                date=_parse_date(_field(raw, "data")),
                name=_field(raw, "nome"),
                side=side,
                before=_parse_list(_field(raw, "prima")),
                after=after,
                verdict=_parse_verdict(_field(raw, "esito")),
                reason=_field(raw, "motivo"),
            )
        )
    if invalid:
        raise ValueError(
            "Righe approvate incoerenti: " + "; ".join(invalid) + ". Nessuna scrittura."
        )
    return approved


def apply_approved(
    rows: Sequence[ReviewRow],
    updater: CategoryUpdater,
    *,
    confirm: bool,
    pause_seconds: float = 0.0,
) -> ApplyReport:
    """
    Applica le righe con una proposta su un lato; senza ``confirm`` non chiama l'updater.

    Un errore su una riga (pagina cambiata, valore non valido o errore dell'API) non ferma le
    righe successive. Con ``confirm`` atteso, aspetta ``pause_seconds`` dopo ogni chiamata
    all'updater per non superare i limiti di frequenza di Notion.
    """
    report = ApplyReport()
    for row in rows:
        if not row.after or row.side is None:
            continue
        report.planned.append(row.page_id)
        if not confirm:
            continue
        outcome = list(row.after) if row.side == "outcome" else None
        income = list(row.after) if row.side == "income" else None
        expected_outcome = list(row.before) if row.side == "outcome" else []
        expected_income = list(row.before) if row.side == "income" else []
        try:
            updater.update_categories(
                row.page_id,
                outcome=outcome,
                income=income,
                expected_last_edited_time=row.last_edited_time,
                expected_outcome=expected_outcome,
                expected_income=expected_income,
            )
        except StalePageError:
            report.stale.append(row.page_id)
        except ValueError as exc:
            report.failed.append((row.page_id, str(exc)))
        except Exception as exc:
            report.failed.append((row.page_id, f"{type(exc).__name__}: {exc}"))
        else:
            report.updated.append(row.page_id)
        if pause_seconds:
            time.sleep(pause_seconds)
    return report


def _review_row(
    tx: StoredTx,
    taxonomy: Taxonomy,
    poker_hints: Sequence[str],
    review_excludes: Sequence[str],
) -> ReviewRow | None:
    if not tx.outcome_categories and not tx.income_categories:
        return _row(tx, None, (), (), "incerto", "senza categoria")

    poker = _mentions(tx.name, "poker", poker_hints)
    apparamento = _mentions(tx.name, "apparament", ())
    if not poker and not apparamento:
        return None

    if tx.unresolved_relations:
        return _row(tx, None, (), (), "incerto", "relation non risolte")

    if poker and apparamento:
        return _row(tx, None, (), (), "incerto", "nome con poker e apparamento")

    label = "Poker" if poker else "Apparamento"
    has_outcome = bool(tx.outcome_categories)
    has_income = bool(tx.income_categories)
    if has_outcome == has_income:
        return _row(tx, None, (), (), "incerto", "lato non determinabile")

    side: Side = "outcome" if has_outcome else "income"
    before = tx.outcome_categories if side == "outcome" else tx.income_categories
    if before == (label,):
        return None

    income_direction = _INCOME_DIRECTION.search(_normalize(tx.name)) is not None
    outcome_direction = _OUTCOME_DIRECTION.search(_normalize(tx.name)) is not None
    if income_direction and outcome_direction:
        return _row(tx, side, before, (), "incerto", "nome con parole di entrata e uscita")
    opposite = income_direction if side == "outcome" else outcome_direction
    if opposite:
        return _row(tx, side, before, (), "incerto", "nome che indica la direzione opposta al lato")

    allowed = taxonomy.outcome_categories if side == "outcome" else taxonomy.income_categories
    if label not in allowed:
        return _row(
            tx,
            side,
            before,
            (),
            "incerto",
            f"{label} non presente tra le categorie {side}",
        )

    excluded = next(
        (word for word in review_excludes if word.strip() and _contains_word(tx.name, word)),
        None,
    )
    if excluded is not None:
        return _row(tx, side, before, (label,), "incerto", f"parola esclusa nel nome: {excluded}")

    return _row(tx, side, before, (label,), "proposta", "proposta")


def _row(
    tx: StoredTx,
    side: Side | None,
    before: tuple[str, ...],
    after: tuple[str, ...],
    verdict: Verdict,
    reason: str,
) -> ReviewRow:
    return ReviewRow(
        page_id=tx.page_id,
        last_edited_time=tx.last_edited_time or "",
        date=tx.date,
        name=tx.name,
        side=side,
        before=before,
        after=after,
        verdict=verdict,
        reason=reason,
    )


def _sort_key(row: ReviewRow) -> tuple[bool, dt.date, str]:
    return (row.date is None, row.date or dt.date.max, row.page_id)


def _mentions(name: str, root: str, hints: Sequence[str]) -> bool:
    normalized = _normalize(name)
    if root in normalized:
        return True
    return any(hint.strip() and _contains_word(normalized, hint) for hint in hints)


def _contains_word(text: str, word: str) -> bool:
    normalized = _normalize(text)
    return re.search(rf"(?<!\w){re.escape(_normalize(word))}(?!\w)", normalized) is not None


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def _field(row: dict[str, str | None], key: str) -> str:
    return row.get(key) or ""


def _is_approved(value: str) -> bool:
    return "".join(value.split()).casefold() in _APPROVAL_VALUES


def _parse_list(value: str) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(part for part in value.split(" | ") if part)


def _parse_date(value: str) -> dt.date | None:
    return dt.date.fromisoformat(value) if value else None


def _parse_side(value: str) -> Side | None:
    if value == "outcome":
        return "outcome"
    if value == "income":
        return "income"
    return None


def _parse_verdict(value: str) -> Verdict:
    return "proposta" if value == "proposta" else "incerto"
