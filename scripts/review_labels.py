#!/usr/bin/env python3
"""
Revisione delle etichette storiche di poker e apparamento.

``preview`` legge Notion e scrive un CSV di proposte da approvare riga per riga; ``apply``
scrive solo le righe approvate e ancora uguali all'anteprima (stesso ``last_edited_time``).
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from app.finance_rules import load_poker_hints, load_review_excludes
from app.label_review import apply_approved, find_candidates, read_approved, write_preview
from app.notion_gateway import NotionGateway

DEFAULT_PREVIEW_PATH = Path(".tmp/label-review.csv")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Revisione delle etichette storiche di poker e apparamento."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    preview = sub.add_parser("preview", help="Scrivi l'anteprima CSV delle righe candidate.")
    preview.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_PREVIEW_PATH,
        metavar="PATH",
        help=f"File CSV di anteprima (default: {DEFAULT_PREVIEW_PATH})",
    )

    apply_cmd = sub.add_parser("apply", help="Applica le righe approvate nel CSV.")
    apply_cmd.add_argument(
        "--in",
        dest="input",
        type=Path,
        default=DEFAULT_PREVIEW_PATH,
        metavar="PATH",
        help=f"CSV di anteprima approvato (default: {DEFAULT_PREVIEW_PATH})",
    )
    apply_cmd.add_argument(
        "--confirm",
        action="store_true",
        help="Scrive davvero su Notion; senza questa opzione mostra solo le righe pianificate.",
    )
    return parser


def _preview(args: argparse.Namespace) -> int:
    gateway = NotionGateway()
    taxonomy = gateway.read_taxonomy()
    rows = gateway.query_transactions(dt.date(2000, 1, 1), dt.date.today(), include_undated=True)
    candidates = find_candidates(rows, taxonomy, load_poker_hints(), load_review_excludes())
    out = Path(args.out)
    write_preview(candidates, out)

    proposals = sum(1 for row in candidates if row.verdict == "proposta")
    uncertain = len(candidates) - proposals
    print(f"Anteprima scritta in {out}")
    print(f"Righe candidate: {len(candidates)} (proposta: {proposals}, incerto: {uncertain})")
    print('Compila a mano la colonna "approva" ("s" per approvare) prima di lanciare apply.')
    return 0


def _apply(args: argparse.Namespace) -> int:
    path = Path(args.input)
    try:
        rows = read_approved(path)
    except ValueError as exc:
        print(f"CSV non valido: {exc}")
        print("Nessuna scrittura.")
        return 1
    report = apply_approved(rows, NotionGateway(), confirm=bool(args.confirm), pause_seconds=0.4)

    if report.planned:
        print("Righe pianificate:")
        for page_id in report.planned:
            print(f"  - {page_id}")
    else:
        print("Nessuna riga approvata con una proposta da applicare.")

    if not args.confirm:
        print("Nessuna scrittura: usa --confirm per applicare.")
        return 0

    print(f"Aggiornate: {len(report.updated)}")
    print(f"Cambiate nel frattempo: {len(report.stale)}")
    for page_id in report.stale:
        print(f"  - {page_id}")
    for page_id, message in report.failed:
        print(f"Errore su {page_id}: {message}")
    return 1 if report.failed else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "preview":
        return _preview(args)
    if args.command == "apply":
        return _apply(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
