# app/llm.py
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

from litellm import acompletion
from litellm.exceptions import UnsupportedParamsError

from .normalizer import enforce_xor_categories
from .settings import settings
from .taxonomy import taxonomy


def _build_schema() -> dict[str, Any]:
    """
    JSON Schema vincolato alla tassonomia runtime.
    Nota: outcome_categories permette 1–2 voci (es. ['Wants','Fun']).
    """
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "transaction_schema",
            # strict: il modello deve rispettare enum/required (altrimenti puo restituire
            # valori fuori schema).
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "description": {"type": "string"},
                    "amount": {"type": "number"},
                    "currency": {"type": "string", "enum": ["EUR"]},
                    # null = il testo non indica un account: lo sceglie il servizio
                    # (DEFAULT_ACCOUNT), il modello non deve indovinare.
                    "account": {
                        "type": ["string", "null"],
                        "enum": [*taxonomy.accounts, None],
                    },
                    "date": {"type": "string", "format": "date"},
                    "outcome_categories": {
                        "type": ["array", "null"],
                        "minItems": 1,
                        "maxItems": 2,
                        "items": {
                            "type": "string",
                            "enum": list(taxonomy.outcome_categories),
                        },
                    },
                    "income_categories": {
                        "type": ["array", "null"],
                        "minItems": 1,
                        "maxItems": 1,
                        "items": {
                            "type": "string",
                            "enum": list(taxonomy.income_categories),
                        },
                    },
                    "notes": {"type": ["string", "null"]},
                },
                "required": [
                    "description",
                    "amount",
                    "currency",
                    "account",
                    "date",
                    # strict mode richiede tutte le proprieta in required;
                    # quelle opzionali sono nullable.
                    "outcome_categories",
                    "income_categories",
                    "notes",
                ],
            },
        },
    }


def _special_label_lines(outcome: list[str], income: list[str]) -> list[str]:
    """Regole per Poker e Apparamento, solo se le categorie esistono nella tassonomia Notion."""
    lines: list[str] = []
    if "Poker" in outcome or "Poker" in income:
        lines += [
            "",
            "POKER (categoria 'Poker', senza MACRO):",
            (
                "- Deposito o ricarica su un sito di poker, iscrizione a un torneo online → "
                "SPESA con outcome_categories = ['Poker']."
            ),
            (
                "- Prelievo, incasso o vincita da un sito di poker → ENTRATA con "
                "income_categories = ['Poker']. Non è un prelievo di contanti."
            ),
            (
                "- Corsi, libri e abbonamenti per studiare il poker NON sono 'Poker': usa la "
                "categoria della spesa (es. 'Subscriptions')."
            ),
            (
                "- Partite di poker dal vivo tra amici (a casa di qualcuno, serate) e tornei dal "
                "vivo (es. in un circolo o in un'altra città) NON sono 'Poker': la spesa è "
                "['Wants', 'Fun'], la vincita è un'ENTRATA 'Other Income'."
            ),
        ]
    if "AI" in outcome:
        lines += [
            "",
            "CREDITI AI (categoria 'AI'):",
            (
                "- Ricariche di crediti o token per servizi AI a consumo (es. DeepSeek, crediti "
                "API) → SPESA con outcome_categories = ['Wants', 'AI']. Gli abbonamenti mensili "
                "(es. ChatGPT, Claude) restano 'Subscriptions'."
            ),
        ]
    if "Apparamento" in outcome or "Apparamento" in income:
        lines += [
            "",
            "APPARAMENTO (categoria 'Apparamento', senza MACRO):",
            (
                "- 'apparamento' è una rettifica che allinea Notion al saldo reale di un conto, "
                "senza causale: usa SOLO ['Apparamento'], mai 'Casa', 'Needs' o altre categorie."
            ),
            (
                "- Soldi in più sul conto ('entrati', 'in entrata', '+5') → ENTRATA con "
                "income_categories = ['Apparamento']; soldi in meno ('usciti', 'in uscita', '-5') "
                "→ SPESA con outcome_categories = ['Apparamento']. 'amount' è sempre positivo."
            ),
        ]
    return lines


def _build_system_prompt() -> str:
    """
    Outcome: preferisci DUE categorie -> [MACRO, SPECIFICA].
    MACRO ∈ {'Wants','Needs','Savings'}; SPECIFICA è una categoria Outcome.
    Se non esiste una SPECIFICA sensata (es. risparmio generico),
    puoi usare solo la MACRO.
    """
    accounts = list(taxonomy.accounts)
    outcome = list(taxonomy.outcome_categories)
    income = list(taxonomy.income_categories)

    lines = [
        (
            "Sei un estrattore di transazioni in italiano. "
            "Devi restituire SOLO JSON conforme allo schema fornito."
        ),
        "",
        "REGOLE:",
        "- 'amount' è un numero con punto decimale (es. 1.2).",
        (
            f"- 'date' in formato YYYY-MM-DD usando il fuso {settings.timezone} "
            "(interpreta 'oggi', 'ieri')."
        ),
        f"- 'account' deve essere uno fra: {accounts}.",
        "- Se il testo NON indica un account, usa null: non indovinarlo.",
        "- Se è una SPESA: scegli SOLO tra queste categorie Outcome:",
        f"  {outcome}.",
        "- Se è un'ENTRATA: scegli SOLO tra queste categorie Income:",
        f"  {income}.",
        (
            "- NON impostare contemporaneamente outcome_categories e "
            "income_categories (regola XOR)."
        ),
        (
            "- Non usare sinonimi o valori non presenti nelle liste. "
            "Non scrivere testo extra fuori dal JSON."
        ),
        "- Quando un campo non si applica, usa null (non liste vuote).",
        "",
        "CONVENZIONE PER LE SPESE (Outcome):",
        "- Preferisci due categorie nell'ordine: [MACRO, SPECIFICA].",
        "- La MACRO è una di: 'Wants', 'Needs', 'Savings'.",
        (
            "- La SPECIFICA è una categoria dettagliata (es. 'Fun', 'Supermarket', "
            "'Bollette', 'Salute', 'Travel', 'Ballo', 'Palestra', "
            "'Gifts & Donations', ...)."
        ),
        (
            "- Se non c'è una SPECIFICA sensata (es. risparmio generico), "
            "puoi usare solo la MACRO (['Savings'])."
        ),
        "",
        "SCELTA DELLA MACRO (default, salvo contesto contrario):",
        (
            "- 'Eating Out and Takeway', 'Fun', 'Subscriptions', 'Travel', 'Ballo', "
            "'Palestra', 'Vestiario' → MACRO = 'Wants'"
        ),
        (
            "- 'Supermarket', 'Bollette', 'Casa', 'Salute', 'Integratori', "
            "'Benzina', 'Car' → MACRO = 'Needs'"
        ),
        (
            "- Cibo e bevande comprati fuori casa (bar, caffè, macchinette o distributori "
            "automatici, snack, acqua o bibite comprate fuori, pranzi e cene fuori, anche a "
            "lavoro) → ['Wants', 'Eating Out and Takeway']. Unica eccezione: la mensa → "
            "['Needs', 'Eating Out and Takeway']."
        ),
        (
            "- Casi di risparmio/spostamenti verso obiettivi: 'Savings', "
            "'Risparmio', 'Salvadanaio Winnies' → "
            "MACRO = 'Savings'"
        ),
        (
            "- Trasferimenti/prelievi tra account possono essere rappresentati come "
            "singola riga del lato indicato nel testo: se è un'uscita usa Outcome, "
            "se è un'entrata usa Income."
        ),
        "",
        "ALCUNE MAPPATURE DI CONTENUTO (SPECIFICA):",
        (
            "- BAR/PASTI: 'caffè', 'cappuccino', 'bar', 'pranzo', 'cena', "
            "'pizzeria', 'ristorante', 'aperitivo' → 'Eating Out and Takeway'"
        ),
        "- SUPERMERCATO: 'supermercato', 'spesa' → 'Supermarket'",
        (
            "- GAMING: 'videogioco', 'videogame', 'gioco', 'gaming', 'steam', "
            "'epic games', 'gog', 'uplay', 'origin', 'playstation store', "
            "'ps store', 'nintendo eshop', 'xbox', 'game pass' → 'Fun'"
        ),
        (
            "- ABBONAMENTI DIGITALI: 'spotify', 'netflix', 'abbonamento' "
            "(servizi ricorrenti) → 'Subscriptions'"
        ),
        "- VIAGGI/TRASPORTO: 'taxi', 'treno', 'biglietto', 'aereo' → 'Travel'",
        ("- DONAZIONI (denaro dato/beneficenza): 'donazione', 'donare' → " "'Gifts & Donations'"),
        "",
        "ENTRATE (Income):",
        "- Non usare la convenzione macro+specifica. Metti solo una categoria.",
        "- 'regalo' come ENTRATA (denaro ricevuto) → 'Gifts' (Income).",
        "- 'stipendio' → 'Salary' (Income).",
        (
            "- RIMBORSI e denaro ricevuto ('ricevuto', 'rimborso', 'mi ha restituito', "
            "'accredito') sono ENTRATE anche se il testo cita la spesa originale "
            "(es. 'rimborso spesa Esselunga' NON è una spesa Supermarket) → "
            "'Other Income' salvo categoria Income più specifica."
        ),
        (
            "- Attenzione alla DIREZIONE: se sono IO a rimborsare/restituire/dare soldi a "
            "qualcuno ('ho rimborsato Marco', 'ho restituito 20€ a Luca') è una SPESA (Outcome)."
        ),
        (
            "- Se non si adatta ad alcuna Income e 'Other Income' è disponibile, "
            "usa 'Other Income'."
        ),
        *_special_label_lines(outcome, income),
        "",
        "ESEMPI (usa i nomi esatti delle liste):",
        "Input: 'ho comprato un videogioco su Steam con Hype 3,99€ ieri'",
        (
            "Output: {"
            '  "description": "ho comprato un videogioco su Steam con Hype 3,99€ ieri",'
            '  "amount": 3.99,'
            '  "currency": "EUR",'
            '  "account": "Hype",'
            f'  "date": "<ieri in {settings.timezone} in ISO>",'
            '  "outcome_categories": ["Wants", "Fun"],'
            '  "income_categories": null,'
            '  "notes": null'
            "}"
        ),
        "Input: 'spesa supermercato 27,90€ con Hype oggi'",
        (
            "Output: {"
            '  "description": "spesa supermercato 27,90€ con Hype oggi",'
            '  "amount": 27.90,'
            '  "currency": "EUR",'
            '  "account": "Hype",'
            '  "date": "<oggi in ISO>",'
            '  "outcome_categories": ["Needs", "Supermarket"],'
            '  "income_categories": null,'
            '  "notes": null'
            "}"
        ),
        "Input: 'bolletta luce 63,25€ poste italiane'",
        (
            "Output: {"
            '  "description": "bolletta luce 63,25€ poste italiane",'
            '  "amount": 63.25,'
            '  "currency": "EUR",'
            '  "account": "Poste Italiane",'
            '  "date": "<oggi in ISO>",'
            '  "outcome_categories": ["Needs", "Bollette"],'
            '  "income_categories": null,'
            '  "notes": null'
            "}"
        ),
        "Input: 'spostato 200€ su Risparmio'",
        (
            "Output: {"
            '  "description": "spostato 200€ su Risparmio",'
            '  "amount": 200.0,'
            '  "currency": "EUR",'
            '  "account": "Risparmio",'
            '  "date": "<oggi in ISO>",'
            '  "outcome_categories": null,'
            '  "income_categories": ["Risparmio"],'
            '  "notes": null'
            "}"
        ),
        "Input: 'ho fatto una donazione 15€ con Revolut'",
        (
            "Output: {"
            '  "description": "ho fatto una donazione 15€ con Revolut",'
            '  "amount": 15.0,'
            '  "currency": "EUR",'
            '  "account": "Revolut",'
            '  "date": "<oggi in ISO>",'
            '  "outcome_categories": ["Wants", "Gifts & Donations"],'
            '  "income_categories": null,'
            '  "notes": null'
            "}"
        ),
        "Input: 'ho ricevuto un regalo 50€ contanti'",
        (
            "Output: {"
            '  "description": "ho ricevuto un regalo 50€ contanti",'
            '  "amount": 50.0,'
            '  "currency": "EUR",'
            '  "account": "Contanti",'
            '  "date": "<oggi in ISO>",'
            '  "outcome_categories": null,'
            '  "income_categories": ["Gifts"],'
            '  "notes": null'
            "}"
        ),
        "Input: 'ricevuto 5€ su Hype da Marco per rimborso spesa supermercato'",
        (
            "Output: {"
            '  "description": "ricevuto 5€ su Hype da Marco per rimborso spesa supermercato",'
            '  "amount": 5.0,'
            '  "currency": "EUR",'
            '  "account": "Hype",'
            '  "date": "<oggi in ISO>",'
            '  "outcome_categories": null,'
            '  "income_categories": ["Other Income"],'
            '  "notes": null'
            "}"
        ),
        "Input: 'ho restituito 20€ a Luca con Revolut per la cena'",
        (
            "Output: {"
            '  "description": "ho restituito 20€ a Luca con Revolut per la cena",'
            '  "amount": 20.0,'
            '  "currency": "EUR",'
            '  "account": "Revolut",'
            '  "date": "<oggi in ISO>",'
            '  "outcome_categories": ["Wants", "Eating Out and Takeway"],'
            '  "income_categories": null,'
            '  "notes": null'
            "}"
        ),
        "",
        (
            "Se nessuna categoria SPECIFICA è adatta ma è chiaramente una SPESA, "
            "usa ['Wants'] o ['Needs'] o ['Savings'] da sola, secondo buon senso."
        ),
        "Rispondi SOLO con JSON valido.",
    ]
    return "\n".join(lines) + "\n"


def _extract_json_content(content: str) -> dict[str, Any]:
    content = content.strip()

    # Rimuovi eventuali fence ```json
    if content.startswith("```"):
        parts = content.split("```")
        if len(parts) >= 3:
            candidate = parts[1]
            if candidate.lower().startswith("json"):
                candidate = candidate[4:]
            content = candidate

    data: Any = json.loads(content.strip())
    if not isinstance(data, dict):
        raise ValueError("LLM returned non-object JSON")
    return cast(dict[str, Any], data)


def _model_specific_kwargs(model: str) -> dict[str, Any]:
    """Parametri specifici per famiglia di modello (ignora un prefisso provider tipo `openai/`)."""
    name = model.lower().rsplit("/", 1)[-1]
    if name.startswith("gpt-6"):
        # GPT-6: niente temperature; reasoning "none" ("minimal" non e supportato) per evitare
        # che il ragionamento (default "medium") consumi max_tokens e lasci il JSON vuoto.
        return {"extra_body": {"reasoning_effort": "none"}}
    if name.startswith("gpt-5"):
        # GPT-5: niente temperature/top_p; usa controlli nuovi
        return {"extra_body": {"reasoning_effort": "minimal", "verbosity": "low"}}
    # Altri modelli: forza determinismo per l'estrazione
    return {"temperature": 0.0}


async def _call_llm(
    messages: list[dict[str, str]],
    response_format: dict[str, Any],
) -> Any:
    """Chiama l'LLM gestendo differenze tra GPT-6, GPT-5 e altri modelli."""
    kwargs: dict[str, Any] = {
        "model": settings.llm_model,
        "messages": messages,
        "response_format": response_format,
        "max_tokens": 500,
    }
    kwargs.update(_model_specific_kwargs(settings.llm_model))
    try:
        return await acompletion(**kwargs)
    except UnsupportedParamsError:
        # Riprova con gli stessi parametri chiedendo a litellm di scartare solo quelli non
        # supportati, e solo per questa chiamata: non usare `litellm.drop_params = True`, che
        # resterebbe attivo per tutto il processo e scarterebbe parametri in silenzio.
        return await acompletion(**kwargs, drop_params=True)


async def extract_transaction(text: str) -> dict[str, Any]:
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz).strftime("%Y-%m-%d")

    messages: list[dict[str, str]] = [
        {"role": "system", "content": _build_system_prompt()},
        {"role": "user", "content": f"Oggi è {now}. Testo: {text}"},
    ]

    response_format = _build_schema()

    async def _request(req_messages: list[dict[str, str]]) -> dict[str, Any]:
        resp: Any = await _call_llm(req_messages, response_format)
        content: str = resp.choices[0].message.content
        return _extract_json_content(content)

    try:
        data = await _request(messages)
    except Exception:
        # Fallback: stesso prompt con reminder esplicito, anche per JSON invalido.
        resp = await _call_llm(
            [
                messages[0],
                {
                    "role": "user",
                    "content": (messages[1]["content"] + "\nRispondi SOLO con JSON valido."),
                },
            ],
            response_format,
        )
        data = _extract_json_content(resp.choices[0].message.content)

    # ---- Enforce XOR tra outcome/income (difesa centrale) ----
    out_fixed, inc_fixed = enforce_xor_categories(
        description=data.get("description", ""),
        outcome=data.get("outcome_categories"),
        income=data.get("income_categories"),
        allowed_outcome=set(taxonomy.outcome_categories),
        allowed_income=set(taxonomy.income_categories),
    )
    data["outcome_categories"] = out_fixed
    data["income_categories"] = inc_fixed

    return data
