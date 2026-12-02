# app/analysis/errors.py
"""Errori dei dati letti da Notion, distinti dagli errori di rete o di lettura."""
from __future__ import annotations


class InvalidDataError(ValueError):
    """
    Notion ha risposto, ma i dati non sono validi (schema o valori di una busta o di un budget).

    Il messaggio e un testo italiano che si puo mostrare all'utente: nomina solo la busta o la
    categoria e la property da correggere, mai importi o altri valori letti. Sottoclasse di
    ``ValueError`` per compatibilita con chi gia intercetta ``ValueError``.
    """
