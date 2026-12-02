# Guida Per Agenti AI

Queste note valgono per tutto il repository e servono a orientare strumenti come Codex,
Claude Code o agenti simili. Per una spiegazione piu ampia del progetto leggi anche
[`docs/AI_PROJECT_CONTEXT.md`](docs/AI_PROJECT_CONTEXT.md).

**Per riprendere il lavoro in corso** leggi prima [`docs/CHECKPOINT.md`](docs/CHECKPOINT.md):
stato attuale, prossimi passi e cose in attesa dall'utente. Aggiornalo a fine sessione.

## Scopo Del Progetto

`ai_agent_notion_finance` e un bot Telegram Python che registra spese personali in un database
Notion. L'utente scrive una frase naturale in italiano, l'app usa un LLM via LiteLLM per estrarre
una transazione strutturata, valida i dati con Pydantic e crea una pagina nel database Notion.

Stack principale:

- Python 3.12
- `python-telegram-bot` 22.x (22.8 nel lockfile), async handlers
- Notion API via `notion-client`
- Pydantic v2 e `pydantic-settings`
- LiteLLM per provider LLM OpenAI/Groq
- Ruff, Black, mypy strict

## Mappa Rapida

- `main.py`: entrypoint minimale; costruisce l'app Telegram e avvia il polling.
- `scripts/run_bot.py`: entrypoint pratico per polling locale via `make bot` o `make bot-env`.
- `app/settings.py`: configurazione da `.env`/variabili ambiente. Non leggere o stampare segreti.
- `app/telegram_bot.py`: handler Telegram, orchestrazione del flusso e messaggi utente.
- `app/finance_service.py`: servizio applicativo; sceglie parser regolistico o LLM, applica
  idempotenza e salva su Notion.
- `app/rule_parser.py`: parser deterministico per casi semplici e trasferimenti chiari; si
  astiene sui testi di poker e apparamento.
- `app/finance_rules.py`: legge `config/finance_rules.toml` (ignorato da git): classificazione,
  tag, controlli, obiettivi di risparmio, regole, esclusioni e buste (`load_finance_rules`).
- `app/idempotency.py`: cache TTL in-memory per evitare duplicati immediati.
- `app/observability.py`: helper di logging strutturato.
- `app/llm.py`: prompt runtime, JSON schema dinamico e chiamata LiteLLM.
- `app/models.py`: modelli Pydantic e validazioni di transazione; re-export di `StoredTx`
  (definito in `app/analysis/records.py`).
- `app/notion_gateway.py`: lettura schema/tassonomia Notion, creazione pagine e lettura delle
  transazioni di un periodo (`query_transactions`).
- `app/taxonomy.py`: singleton mutabile con account/categorie lette da Notion.
- `app/normalizer.py`: normalizzazione tollerante di account/categorie e regola XOR.
- `app/ux.py`: formattazione della risposta Telegram.
- `app/month_report_service.py`: lettura Notion + `MonthReport` del mese, condivisa da bot e
  `scripts/month_check.py`; `app/budget_text.py`: testo di `/budget`, divisione dei messaggi,
  mese di `/report`, riga di stato (`render_status_line`).
- `app/analysis/status.py` + `app/status_line_service.py`: riga di stato delle regole toccate dopo
  ogni salvataggio (logica pura e lettura Notion del mese); dopo un pagamento collegato a una busta,
  il saldo della busta.
- `app/envelope_service.py` + `app/envelope_text.py`: `/accantonamenti` (saldo a oggi delle buste in
  corso, stesso motore del report in `app/analysis/envelopes.py`).
- `app/model_lifecycle.py`: legge `shutdown_date` del modello OpenAI e prepara l'avviso.
- `docs/notion-schema.md`: schema Notion, property dei DB categorie (`Budget`), categorie con
  significato per il motore (`Poker`, `Apparamento`, legacy `Risparmio`).
- `docs/private/` (gitignored, solo locale): abitudini finanziarie reali dell'utente e osservazioni
  sui dati. Dettagli personali vanno li, mai nei file committati.
- `docs/financeguardian-design.md`: design del motore di budget (decisioni e domande aperte).
- `docs/CHECKPOINT.md`: stato del lavoro e prossimi passi.
- `docs/orchestration.md`: divisione del lavoro fra Claude Code, worker DeepSeek (OpenCode) e
  Codex; ciclo di un blocco, test prima del codice, modello del brief.
- `docs/suborchestration.md`: regole per i sotto-agenti che orchestrano un passo intero.
- `docs/codex-review.md` + `scripts/codex_review_wsl.sh` (tutta in WSL) o `scripts/codex_review.sh`
  (copia su Windows): come lanciare una review indipendente con Codex Sol 6.2 High (sola lettura).
- `docs/codex-suborchestration.md` + `scripts/codex_orchestrate.sh`: alternativa con un
  sotto-orchestratore Codex Sol 6.2 Medium quando la quota Claude scarseggia.
- `scripts/*.py`: diagnostica, smoke test LLM e dump tassonomia.

## Flusso Runtime

1. All'avvio `NotionGateway.verify_schema()` controlla le proprieta minime del database.
2. `NotionGateway.read_taxonomy()` legge account, categorie outcome e income dai DB relazionati.
3. `set_taxonomy()` muta in-place il singleton `taxonomy`; non riassegnarlo.
4. Telegram riceve testo libero tramite `handle_text()`.
5. `FinanceService.process_text()` prova prima `parse_with_rules()`.
6. In `RULE_PARSER_MODE=conservative` usa il risultato regolistico solo per categorie whitelisted
   ad alta confidenza; altrimenti passa all'LLM.
7. Se il parser regolistico non copre il caso o viene scartato dal mode, `extract_transaction()`
   usa LLM e JSON schema.
8. Il JSON LLM passa da normalizzazioni difensive in `app/normalizer.py`.
9. `ExtractedTx` valida account, importo, valuta, data e XOR outcome/income.
10. Il servizio applica idempotenza TTL e salva una o piu `NotionTx`. Un piano a piu righe
    (trasferimento) e atomico per quanto possibile: se una scrittura dopo la prima fallisce, le pagine
    gia create si archiviano in ordine inverso; se l'archiviazione fallisce il piano resta bloccato
    (stessa frase o stesso piano) finche le pagine non sono nel cestino o si usa `/annulla`.
    Dettagli in `docs/CHECKPOINT.md`, sezione "Blocco transfer-atomic".
11. `TxnView` o il messaggio transfer restituiscono conferma Markdown a Telegram; se l'account
    viene da `DEFAULT_ACCOUNT` (`NotionTx.account_is_default`) la conferma lo segnala.

Comandi Telegram: `/start`, `/annulla`, `/budget`, `/report [AAAA-MM]`, `/accantonamenti`. `/annulla` archivia
(cestino Notion) l'ultima registrazione della chat tramite `FinanceService.undo_last()` e rimuove la
sua chiave di idempotenza; la memoria dell'ultima registrazione e solo in RAM e si perde al riavvio.
Un messaggio modificato (`edited_message`) non salva mai niente: `handle_edited_message`, primo
handler del gruppo 0, risponde con una nota citata (testo) o tace (comandi, media).
`/budget` (stato compatto del mese corrente) e `/report` (report completo) sono in sola lettura:
rispondono solo in chat privata agli id in `TELEGRAM_ALLOWED_USER_IDS`, leggono il TOML delle
regole a ogni comando (opzionale: senza, rispondono che manca) e aprono un `NotionGateway` nuovo in
`asyncio.to_thread` tramite `app/month_report_service.py` (`load_month_report`, condiviso con
`scripts/month_check.py`); testo semplice diviso da `app/budget_text.py` entro i 4096 caratteri.
`/accantonamenti` segue le stesse regole (gateway nuovo, `block=False`, `asyncio.to_thread`) con
`load_envelope_overview` di `app/envelope_service.py`.

All'avvio `build_application()` chiama `FinanceService.check_model_shutdown()`: se OpenAI ha
annunciato lo spegnimento di `LLM_MODEL` entro 60 giorni, il bot lo scrive una volta per chat.
Il controllo non blocca mai l'avvio e non gira in `bootstrap()` (test e smoke non lo chiamano).

## Invarianti Da Preservare

- La tassonomia e dinamica: deriva da Notion, non da liste hardcoded nel codice.
- `taxonomy` e un singleton mutabile importato da piu moduli: aggiornalo solo con `set_taxonomy()`.
- Una transazione deve essere outcome oppure income, mai entrambe.
- La valuta ammessa oggi e solo `EUR`.
- `amount` deve essere positivo e viene arrotondato a 2 decimali con `ROUND_HALF_UP`.
- La data deve essere ragionevole: non piu di 3 giorni nel futuro, non piu di 366 giorni nel passato.
- Le relation Notion cercano pagine per titolo esatto nella proprieta `Name`.
- Le API Notion sono sincrone; dentro handler async usa thread separati per chiamate bloccanti.
- Il bot e pensato per frasi e UX in italiano.
- I trasferimenti chiari possono produrre due righe Notion: outcome su account sorgente e income
  su account destinazione.

## Schema Notion Atteso

Database principale:

- `Name`: `title`
- `Amount`: `number`
- `Date`: `date`
- `Account`: `relation`
- `Outcome`: `relation`
- `Income`: `relation`
- `Notes`: opzionale, usata come `rich_text` se presente nel payload

Le relation `Account`, `Outcome` e `Income` devono puntare a database le cui pagine hanno una
proprieta title chiamata `Name`. I titoli di quelle pagine diventano i valori ammessi.
Se `Notes` non esiste e il modello produce note non nulle, la creazione pagina puo fallire: il
prompt tende a usare `null`, ma e un punto da considerare quando si cambia schema o prompt.

## Ambiente

Variabili richieste:

- `TELEGRAM_BOT_TOKEN`
- `NOTION_TOKEN`
- `NOTION_DB_ID`
- almeno una tra `OPENAI_API_KEY` e `GROQ_API_KEY`

Variabili opzionali:

- `LLM_MODEL` default: `gpt-6-luna` (`gpt-5-mini` viene spento da OpenAI l'11/12/2026)
- `TIMEZONE` default: `Europe/Rome`
- `ENVIRONMENT` default: `local`
- `RULE_PARSER_MODE` default: `conservative`; usare `balanced` per fidarsi di piu del parser
  regolistico.
- `TELEGRAM_ALLOWED_USER_IDS`: id utente Telegram separati da virgola ammessi a **tutto** il bot
  (registrazione, `/start`, `/annulla`, `/budget`, `/report`, riga di stato), solo in chat privata
  e mai in chat Telegram Business o guest; vuoto = bot chiuso per tutti (log WARNING all'avvio), la
  risposta mostra l'id di chi scrive. Il controllo e un unico `TypeHandler` nel gruppo `-1`
  (`access_guard` in `app/telegram_bot.py`) che ferma l'update con `ApplicationHandlerStop`; passano
  solo `message`, `edited_message` e `callback_query`. Il rifiuto parte in un task (al massimo
  `MAX_PENDING_REFUSALS` alla volta); callback rifiutate chiuse senza testo; in gruppi, canali e
  chat Business o guest il bot tace. I nuovi handler vanno in gruppi `>= 0`, mai prima della
  guardia. Messaggi modificati: nessuna spesa salvata; `/annulla` suggerito solo se il messaggio e
  l'ultima registrazione annullabile, altrimenti correzione a mano in Notion; comandi e media
  modificati in silenzio.
- `DEFAULT_ACCOUNT`: account usato quando il messaggio non ne indica uno (l'LLM restituisce
  `null`). Deve esistere tra gli account Notion, altrimenti il bootstrap fallisce. Se assente, il
  bot chiede di specificare l'account.

Non committare `.env` e non includere valori segreti nelle risposte.

## Comandi Utili

- `make venv`: crea `.venv` e installa `requirements-dev.txt` (runtime + tool dev).
- `make install`: reinstalla dipendenze runtime e dev.
- `make lock`: rigenera i lockfile `requirements*.txt` dai file `.in`.
- `make bot-env`: avvia il bot caricando `.env`.
- `make bot`: avvia il bot, usando `.env` se presente e verificando `TELEGRAM_BOT_TOKEN`.
- `make schema-verify`: controlla schema e tassonomia Notion.
- `make taxonomy-dump`: stampa account/categorie lette da Notion.
- `make smoke-llm`: estrae e valida una transazione campione senza scrivere su Notion.
- `make smoke-llm-batch`: esegue piu campioni LLM senza scrivere su Notion.
- `make lint`, `make type`, `make test`, `make check`: qualita codice.

Nota: Le dipendenze sono gestite con pip-tools: si modificano solo `requirements.in` (runtime) e
`requirements-dev.in` (tool dev), poi `make lock` rigenera `requirements.txt` e
`requirements-dev.txt` con tutte le dipendenze, anche indirette, a versione fissa. Non modificare
a mano i `.txt`. Per aggiornare un pacchetto: `make lock LOCK_ARGS="--upgrade-package <nome>"`.

## Linee Guida Per Modifiche

- Prima di cambiare estrazione o categorie, leggi `app/llm.py`, `app/normalizer.py` e
  `app/models.py`: sono tre livelli difensivi dello stesso contratto.
- Se aggiungi sinonimi, mappali verso valori che potrebbero esistere nella tassonomia Notion e
  mantieni i controlli `if target in allowed`.
- Se modifichi il prompt, conserva output solo JSON e usa nomi esatti della tassonomia.
- Se tocchi il salvataggio, mantieni allineati `NotionTx` e `NotionGateway.save_transaction()`.
- Se aggiungi test unitari, preferisci isolare Pydantic/normalizer da Notion e LLM.
- Evita side effect a import time quando possibile: configurazione e accesso Notion partono dal
  bootstrap esplicito del `FinanceService`.

## Hosting (Studio Di Fattibilita)

Il bot oggi gira in polling sul PC dell'utente. Il 2026-11-11 e stato fatto uno studio di
fattibilita per farlo girare sempre acceso con budget sotto 0,50 €/mese:
[`docs/hosting-feasibility.md`](docs/hosting-feasibility.md). Esito: **AWS Lambda in modalita
webhook**, preferita dall'utente, ma **non ancora implementata**. Ostacolo principale: le
dipendenze runtime occupano 298 MB contro il limite di 250 MB dello zip Lambda; la strada
consigliata e sostituire litellm con l'SDK `openai`. Leggi il documento prima di lavorare su
deploy, webhook o stato persistente.

## FinanceGuardian (Budget E Regole, Phase 1 Implementata)

Il 2026-11-27 e stata concordata un'estensione del bot: motore deterministico di regole di budget
che legge le transazioni da Notion, feedback dopo ogni spesa, comandi `/budget` e `/report`, poi
consigli AI e una Telegram Mini App. Il 2026-11-30 il design e stato rivisto: limiti di spesa
dalla property `Budget` delle categorie Notion, buste virtuali per accantonamenti e bankroll
poker, categorie `Poker` e `Apparamento` etichettate dall'LLM al salvataggio. La Phase 1 (passi
1–9: motore, regole, report, `/budget`, `/report`, riga di stato, buste) e in `main`: stato e
punti aperti in [`docs/CHECKPOINT.md`](docs/CHECKPOINT.md). Decisioni, proposte e piano in
[`docs/financeguardian-design.md`](docs/financeguardian-design.md): leggilo prima di lavorare su
budget, regole, report o analisi.

Principio di architettura: **l'LLM classifica al salvataggio, il motore legge le etichette**. Il
codice di `app/analysis/` resta puro: niente I/O, niente LLM, `Decimal`, stesso
input → stesso output.

## Rischi E Gotcha

- `build_application()` esegue il bootstrap del `FinanceService`; test e script possono iniettare un
  servizio finto per evitare chiamate Notion reali.
- Il prompt effettivo e generato in `app/llm.py`, non esiste un file template.
- Gli smoke test chiamano Notion e LLM, quindi richiedono credenziali e possono consumare quota API.
- Il bot vero (`make bot`/`make bot-env`) puo scrivere nuove pagine Notion.
- Il bot carica la tassonomia all'avvio: categorie aggiunte in Notion richiedono un riavvio.
- Niente importi finanziari reali ne abitudini personali in documenti, fixture o commit: solo
  numeri inventati; il contesto reale sta in `docs/private/`.
- Per analizzare i dati reali si puo leggere Notion con `NotionGateway` da uno snippet lanciato con
  `.venv/bin/python` dalla root (carica `.env` da solo). Scritture in Notion solo su richiesta
  esplicita dell'utente.
