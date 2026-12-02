# Claude Project Notes

Questo repository e un bot Telegram per registrare spese personali in Notion usando estrazione LLM.
Leggi anche [`AGENTS.md`](AGENTS.md) e [`docs/AI_PROJECT_CONTEXT.md`](docs/AI_PROJECT_CONTEXT.md):
sono la documentazione operativa condivisa per agenti AI.

**Per riprendere il lavoro parti da [`docs/CHECKPOINT.md`](docs/CHECKPOINT.md)** (stato, prossimi
passi, cosa aspetta l'utente) e aggiornalo a fine sessione.

## Priorita

- Mantieni il comportamento utente in italiano.
- Non leggere, stampare o committare segreti da `.env`.
- Non hardcodare tassonomie come fonte di verita: account e categorie arrivano dalle relation Notion.
- Preserva la regola XOR: una transazione e `Outcome` oppure `Income`, mai entrambe.
- Il runtime usa `RULE_PARSER_MODE=conservative` di default: non assumere che ogni risultato del
  parser regolistico venga salvato senza passare dall'LLM.
- Ricorda che Notion e sincrono; dentro handler async usa `asyncio.to_thread()` per scritture/chiamate
  bloccanti.

## File Da Guardare Per Primi

- `app/telegram_bot.py`: orchestrazione end-to-end del messaggio Telegram.
- `app/finance_service.py`: servizio applicativo, idempotenza e salvataggio.
- `app/rule_parser.py`: parser deterministico per casi semplici e trasferimenti chiari.
- `app/llm.py`: prompt runtime, schema JSON dinamico e chiamata LiteLLM.
- `app/models.py`: contratto Pydantic finale della transazione.
- `app/normalizer.py`: fallback e correzioni prima della validazione.
- `app/notion_gateway.py`: schema Notion, tassonomia e salvataggio pagine.
- `app/taxonomy.py`: singleton mutabile; usare `set_taxonomy()`, non riassegnare `taxonomy`.

## Comandi

- Setup: `make venv`
- Avvio bot con `.env`: `make bot-env`
- Schema Notion: `make schema-verify`
- Tassonomia Notion: `make taxonomy-dump`
- Smoke singolo LLM: `make smoke-llm`
- Smoke batch LLM: `make smoke-llm-batch`
- Qualita: `make lint`, `make type`, `make test`, `make check`

Gli smoke test usano Notion e LLM reali ma non scrivono pagine; il bot puo scrivere nel database Notion.

## Schema Minimo Notion

Il DB principale deve avere `Name` title, `Amount` number, `Date` date e relation `Account`,
`Outcome`, `Income`. I database relazionati devono avere una title property `Name`; quei titoli
sono i valori ammessi a runtime.

## Note Di Implementazione

- Il prompt LLM attivo e generato in `app/llm.py` (`_build_system_prompt()`).
- `build_application()` esegue il bootstrap del `FinanceService`; per testare handler o UX conviene
  iniettare un servizio finto.
- Dipendenze: modifica `requirements.in`/`requirements-dev.in` e lancia `make lock`; i
  `requirements*.txt` sono lockfile generati da pip-tools, non editarli a mano.
- `.claude/settings.json` nega la lettura di `.env` e chiede conferma per alcuni target con
  servizi reali (`bot`, `bot-env`, `run`, `smoke-llm*`, `schema-verify`, `taxonomy-dump`, `clean`).
  Non coperti: `month-check`, `review-labels` (leggono Notion) e `review-labels-apply` (scrive su
  Notion solo con `CONFIRM=1`, flag dello script, non conferma di Claude).
- Hosting: studio di fattibilita del 2026-11-11 in `docs/hosting-feasibility.md`. Scelta AWS Lambda
  (webhook), non implementata; il pacchetto supera i 250 MB per colpa di litellm. Leggilo prima di
  toccare deploy o webhook.
- FinanceGuardian (regole di budget, report, consigli AI, Mini App): design concordato il
  2026-11-27 e rivisto il 2026-11-30 (budget dalla property Notion `Budget`, buste virtuali,
  categorie `Poker`/`Apparamento`). Stato e prossimi passi in `docs/CHECKPOINT.md`; motore puro in
  `app/analysis/` (ledger, regole), configurazione in `app/finance_rules.py` +
  `config/finance_rules.example.toml`. Vedi `docs/financeguardian-design.md`.
- Orchestrazione (concordata il 2026-11-30): Claude orchestra e fa i fix piccoli, il codice piu
  ampio va al worker DeepSeek Flash (OpenCode in WSL, agente `nf-implementer`), Codex solo per
  review dei blocchi a rischio; test prima del codice. Procedura in `docs/orchestration.md`.
- Review indipendente con Codex Sol 6.2 High ("fai fare un check a Codex"): procedura in
  `docs/codex-review.md`; da WSL si lancia `scripts/codex_review_wsl.sh <blocco>` (CLI Linux di
  Codex, copia senza file ignorati in `.tmp/`; usata dal 2026-12-02) oppure
  `scripts/codex_review.sh <blocco>` (copia su disco Windows per `codex.exe`). Se Codex ha esaurito
  la quota, il blocco puo andare in `main` e la review si fa dopo sull'intervallo di commit.
- Con poca quota Claude un blocco puo essere orchestrato da Codex Sol 6.2 Medium
  (`scripts/codex_orchestrate.sh`, `docs/codex-suborchestration.md`): la review High la lancia
  l'orchestratore principale fra le fasi, perche un Codex dentro il sandbox di Codex non parte.
- Accesso al bot: un solo controllo `access_guard` (gruppo `-1` in `app/telegram_bot.py`) applica
  `TELEGRAM_ALLOWED_USER_IDS` a ogni update; lista vuota = bot chiuso. Nuovi handler vanno in gruppi
  >= 0, mai prima della guardia.
- Buste: ribasare = chiudere la riga con `Chiusa il` e crearne una nuova (la storia resta ferma);
  non modificare saldo o data saldo di una riga gia usata. Vedi `docs/notion-schema.md`.
- Principio: l'LLM etichetta le transazioni al salvataggio; il motore di analisi legge solo le
  etichette salvate e non chiama mai l'LLM.
- Abitudini reali di registrazione dell'utente e osservazioni sui dati: file locale non committato
  `docs/private/user-finance-context.md` (gitignored). Dettagli personali vanno li, non nei file
  committati.
