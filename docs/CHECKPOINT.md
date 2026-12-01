# Checkpoint Di Lavoro

File di passaggio tra sessioni: **da qui si riparte**. Va aggiornato a fine sessione (stato,
prossimi passi, cosa aspetta l'utente). Le decisioni di dettaglio stanno in
[`financeguardian-design.md`](financeguardian-design.md) (prevalgono le sezioni "Architettura Del
Motore" e "Decisioni Del 2026-11-30"); lo schema Notion in [`notion-schema.md`](notion-schema.md).

**Ultimo aggiornamento:** 2026-12-01 (Phase 1 completa: passi 1–9 in `main`)

## Dove Siamo

Progetto attivo: **FinanceGuardian**, motore deterministico di budget e regole dentro il bot
esistente. **Phase 1 completa al 2026-12-01: passi 1–9 in `main`** (pushati dall'utente),
`make check` verde (648 test). Punti aperti in ordine di priorita nella sezione "Punti Aperti";
la Phase 2 dipende dalla decisione sull'hosting.

Fatto il 2026-11-30:

- `NotionGateway.query_transactions(start, end, *, include_undated=False) -> list[StoredTx]`
  (commit `0630c33`): lettura paginata, ordinamento deterministico, `Decimal`, date
  `Europe/Rome`, relation risolte in titoli, id non risolti in `unresolved_relations`.
- Design rivisto (budget da Notion, buste virtuali, categorie `Poker` e `Apparamento`, tabella di
  precedenza dei tipi, vecchio sistema `Risparmio` legacy). Per i commit: `git log -- docs/`.
- Creati in Notion (dall'agente, su richiesta dell'utente): categorie `Poker` e `Apparamento` sia
  in `Outcome` sia in `Income`.
- Procedura di review indipendente con Codex: [`codex-review.md`](codex-review.md).
- **Orchestrazione** concordata: [`orchestration.md`](orchestration.md) (Claude orchestra, worker
  DeepSeek Flash via OpenCode in WSL, Codex per le review a rischio, test prima del codice).
  Agente `nf-implementer` creato in `~/.config/opencode/agents/`.
- Budget in Notion impostati dall'agente su richiesta dell'utente (`Casa`, `Vestiario`,
  `Subscriptions`; valori nel file locale). DB `Accantonamenti` creato vuoto.

## Decisioni Chiave (Sintesi)

1. **L'LLM etichetta al salvataggio, il motore legge le etichette.** Nessun LLM durante il
   calcolo del report. Le parole chiave in `[checks]` segnalano soltanto ("probabile poker non
   etichettato"), non cambiano il tipo.
2. **Limite di una categoria = property `Budget` della categoria `Outcome` in Notion.** Il TOML
   contiene solo conteggi, limiti su tag, esclusioni e obiettivi di risparmio.
3. **Tipi del ledger** con precedenza fissa (tabella in "Tipi Del Ledger E Precedenza"):
   `unclassified` per dati invalidi → `adjustment` → `poker` → `sinking` → `legacy` → `transfer` →
   `expense`/`income` → `unclassified`. Righe `Risparmio` sempre `legacy`, anche con account.
4. **Obiettivo di risparmio = flusso dei risparmi liberi** (entrate effettive − spese effettive −
   quote delle buste), valori nel TOML. Stipendio nel mese in cui arriva; interessi inclusi.
5. **Buste virtuali** per accantonamenti e bankroll poker: DB Notion `Accantonamenti` (schema in
   [`notion-schema.md`](notion-schema.md)), lette dal motore al passo 9 se il TOML ha
   `[envelopes] database_id`. Decisioni di dettaglio in "Decisioni Del Passo 9" del design.
6. **Configurazione personale fuori da git**: `config/finance_rules.toml` ignorato, committato solo
   `config/finance_rules.example.toml` con valori inventati.
7. **`StoredTx` va in `app/analysis/records.py`** al passo 4: il gateway importa da `analysis`,
   mai il contrario.

## Passi Della Phase 1 (Storico)

Numerazione del "Piano Incrementale" nel design.

**Passo 2 – Etichettatura al salvataggio**: fatto, in `main` (fast-forward da `feat/step2-labeling`).

- Fatto: test red (`bf38f00`); prompt `Poker`/`Apparamento` in `app/llm.py`, astensione del
  parser su "poker"/"apparament" e sulle `[checks] poker_hints`, loader `app/finance_rules.py`
  (`1adff10`).
- Fatto dal worker DeepSeek Flash (primo run, 2026-11-30): hint nel `FinanceService`, domanda
  sulla direzione dell'apparamento, `Poker`/`Apparamento` esclusive sul loro lato,
  `_user_error_message` in `telegram_bot.py`. Run: 20 passi, circa 0,013 $, 2 file, nessun test
  toccato, `make check` verde (170 test).
- Smoke con LLM e Notion reali in sola lettura (salvataggio finto, `RULE_PARSER_MODE`
  `conservative`): 11 casi su 11 come atteso (deposito, prelievo, torneo, hint di un sito, corso
  di studio che resta `Subscriptions`, apparamento in entrata/uscita/senza direzione,
  supermercato e prelievo contanti invariati).

**Passo 3 – Revisione delle righe storiche**: fatto, in `main`.

- `make review-labels` scrive `.tmp/label-review.csv` (proposte deterministiche, colonna
  `approva` vuota); `make review-labels-apply` mostra il piano, `CONFIRM=1` scrive. Scrive solo
  righe approvate, con stesso `last_edited_time` e stesse categorie dell'anteprima
  (`NotionGateway.update_categories`). Eccezioni locali in `[checks] review_exclude`.
- Review Codex: 3 P1 + 2 P2 corretti dal worker; il ricontrollo segnala rischi residui accettati
  dall'utente (modifica manuale del CSV, modifiche concorrenti in Notion nello stesso minuto:
  Notion non ha scritture condizionali). Regola d'uso: anteprima, approvazione e applicazione
  senza toccare Notion nel frattempo; la colonna `prima` permette di tornare indietro.
- **Applicato il 2026-11-30**: 42 righe aggiornate su 44 proposte (escluse dall'utente le 2
  "Poker Money to Siviglia" del 2023, probabile trasferimento), nessuna cambiata nel frattempo.
  Copia del CSV applicato, con le categorie precedenti, in
  `.tmp/label-review-applied-2026-11-30.csv` (locale).

**Passo 4 – `app/analysis/`**: fatto, in `main`.
`records.py` (`StoredTx`, re-export in `app/models.py`), `ledger.py` (`classify`, `build_ledger`,
`Ledger.totals`, anomalie, abbinamento dei trasferimenti). Worker DeepSeek; review Codex (2 P1 e
3 P2) corretta dall'orchestratore, ricontrollo con ultimi casi limite chiusi (tetto 1E+30 agli
importi, trap Decimal espliciti). Limite noto nel design: abbinamento greedy con piu categorie di
trasferimento sulla stessa riga. `make check` verde (264 test).

**Rietichettatura accantonamenti**: applicata il 2026-11-30, 94 righe mensili registrate come
spese → `Outcome = Risparmio` (legacy), nessuna cambiata nel frattempo. Copia locale delle
categorie precedenti in `.tmp/setaside-applied-2026-11-30.json`. Restano spese le 4 righe
assicurazione da 74 € di marzo–giugno 2026 (unico segno del premio di luglio 2026). Prova del
ledger su novembre 2026 (sola lettura): trasferimenti in pari, nessuna anomalia.

**Passo 5 – Regole**: fatto, in `main`.
`app/analysis/rules.py` (tag, `category_budget_rules`, `evaluate`, stati), `app/finance_rules.py`
(`load_finance_rules` con validazione), `config/finance_rules.example.toml` (valori inventati),
`NotionGateway.read_category_budgets`. Due run DeepSeek; review Codex (4 P1, 5 P2) e ricontrollo
corretti dall'orchestratore. TOML reale locale compilato con i valori concordati. Prova in sola
lettura su novembre 2026: tutte le regole valutate, stati coerenti.
Categoria Notion `AI` creata (crediti DeepSeek → `Wants, AI`, prompt aggiornato); le 5 righe
DeepSeek di novembre corrette. **Riavviare il bot** per caricare `AI`.

**Passo 6 – Report mensile**: fatto, in `main`. `app/analysis/report.py` (`MonthReport`
strutturato, `to_dict`), `app/report_text.py` (testo italiano), `scripts/month_check.py` e
`make month-check MONTH=YYYY-MM` (sola lettura, `--json`, uscita 2 se `UNKNOWN`). Report di novembre
2026 confermato dall'utente. Review Codex (4 P1, 3 P2, 1 P3) corretta dal worker, ricontrollo: due
P1 chiusi dall'orchestratore (relation troncata → errore; una sola lettura per mese e anno).
Punti aperti minori: abbinamento dei trasferimenti tra mesi adiacenti con piu coppie uguali ai
bordi; un errore di validazione del TOML puo ripetere il valore respinto su stderr.

**Passo 7 – Comandi `/budget` e `/report [AAAA-MM]`**: fatto, in `main`.

- `app/month_report_service.py` (`load_month_report`): unica lettura Notion + `MonthReport`,
  usata da `scripts/month_check.py` e dal bot (stesse letture, `UNKNOWN` su qualunque errore, solo
  il tipo dell'eccezione nei log). `month_check` su novembre 2026: JSON identico byte per byte a
  prima del passo.
- `app/budget_text.py`: testo compatto di `/budget` (mese e giorno, una riga per regola, risparmio
  libero, numero di anomalie), divisione dei messaggi in unita UTF-16 (max 5 messaggi, nota
  esplicita di troncamento), parsing del mese di `/report` (anni 2000–2100).
- Handler in `app/telegram_bot.py`: testo semplice, TOML letto a ogni comando (opzionale: senza,
  i comandi dicono che manca e la registrazione funziona), gateway Notion **nuovo a ogni report**
  (risolve le categorie create dopo l'avvio), lettura + rendering in `asyncio.to_thread`,
  `block=False` (un report lento non trattiene le spese in coda), invii protetti.
- **Accesso**: i due comandi rispondono solo in chat privata agli id in
  `TELEGRAM_ALLOWED_USER_IDS` (`.env`, separati da virgola); lista vuota = comandi disattivati,
  la risposta mostra l'id di chi scrive. Registrazione spese e `/annulla` restano aperti come prima.
- Correzioni collaterali dalla review: log di `httpx`/`httpcore` a WARNING (gli URL della Bot API
  contengono il token) con `configure_logging()`; un TOML illeggibile non blocca piu l'avvio (hint
  di poker vuoti, log col solo tipo); `month_check` rifiuta anni fuori 2000–2100.
- Worker DeepSeek: 1 run, 27 passi, circa 0,023 $. Review Codex: 7 P1 + 3 P2, corretti
  dall'orchestratore tranne i valori del TOML su stderr del CLI (punto aperto del passo 6);
  ricontrollo: 1 P1 (`block=False`) e 2 P2 corretti.
- Punti aperti: il client HTTP del gateway del report non viene chiuso esplicitamente (lo chiude il
  garbage collector); registrazione spese senza controllo dell'utente (preesistente).
- **Per l'utente**: aggiungere `TELEGRAM_ALLOWED_USER_IDS=<proprio id>` al `.env` (l'id lo mostra
  `/budget` stesso finche la lista e vuota) e **riavviare il bot**.

**Passo 8 – Riga di stato dopo ogni salvataggio**: fatto, in `main`.

- Dopo la conferma di una **spesa effettiva** salvata (non duplicati, trasferimenti, entrate,
  Poker, Apparamento, righe legacy) il bot manda un secondo messaggio di testo semplice con le sole
  regole mensili `spending_limit`/`count_limit` attive che contano la riga, es.
  `❌ Delivery: 3 / 2 — superato` (stessa riga del report: `report_text.rule_line`).
- `app/analysis/status.py` (puro): `touched_rules` riusa `build_ledger` + `evaluate` sulla sola
  riga (stessi filtri, tag, esclusioni e tipo `expense` del report); `status_results` valuta le
  regole toccate sul **mese della data della spesa**. Se Notion non restituisce ancora la pagina
  appena creata la riga si aggiunge dai dati salvati (id dall'URL); se c'e, vale la riga letta
  (per regole e valori), mai contata due volte.
- `app/status_line_service.py` (sincrono): TOML → `classify` della riga **prima** di aprire Notion
  (niente letture per entrate, trasferimenti, poker) → gateway nuovo, budget → se nessuna regola e
  toccata nessuna query → una sola query del mese (niente anno, niente righe senza data).
- Bot: la conferma parte come prima; lo stato e un task `Application.create_task` con il lavoro in
  `asyncio.to_thread` (la coda degli update non aspetta), citando il messaggio della spesa
  (`do_quote`), diviso con `split_message`. Qualunque errore → nessun messaggio, log col solo tipo.
- **Privacy**: solo utenti in `TELEGRAM_ALLOWED_USER_IDS` in chat privata (stesso `_refusal` di
  `/budget`); senza allowlist nessuna riga di stato. Le chat **Telegram Business** ora sono
  rifiutate anche da `/budget` e `/report`.
- `/annulla`: mentre aspetta Notion e dopo, nessuna riga di stato ancora in calcolo per quella
  spesa viene inviata (`bot_data["undo_pending_chats"]`, `bot_data["undone_urls"]`).
- Verifica reale in sola lettura (spesa inventata di novembre 2026 in memoria): valori = report del
  mese + la spesa; circa 11 s di calcolo (gateway nuovo e risoluzione delle relation), dopo la
  conferma.
- Worker DeepSeek: 1 run, 31 passi, circa 0,025 $. Review Codex: 2 P1 + 2 P2 + 1 P3; corretti
  dall'orchestratore i P1 (chat Business, `/annulla` durante il calcolo), il P2 sulla versione della
  riga e il P3 (stato lungo diviso). Ricontrollo: 1 P1 (annullamento ancora in attesa di Notion)
  chiuso dall'orchestratore senza terzo ricontrollo; 1 P2 aperto.
- Punti aperti (rischi residui accettati): due spese ravvicinate entrambe non ancora visibili in
  Notion possono sottostimare il conteggio della seconda; una modifica manuale della pagina in
  Notion (categoria o data) nei secondi del calcolo puo dare uno stato basato sui dati salvati; il
  set `undone_urls` cresce in memoria di un URL per annullamento (si azzera al riavvio).
- **Per l'utente**: dopo il merge **riavviare il bot**; serve `TELEGRAM_ALLOWED_USER_IDS` (passo 7)
  e `config/finance_rules.toml`, altrimenti la riga di stato non compare.

**Passo 9 – Buste virtuali**: fatto, in `main`.

- `app/analysis/envelopes.py` (puro): `Envelope` validata, quota del ciclo (quota manuale senza
  scadenza, altrimenti `max(0, ceil_cent((previsto − saldo) / mesi))`, mesi <= 0 → 0), quote per
  ogni mese dopo quello della data saldo fino alla scadenza inclusa, saldo a fine mese, stati
  "scoperta" e "da ribasare", collegamento a parole chiave (solo righe con categoria e data
  strettamente dopo la data saldo), riga ambigua alla prima busta per nome, bankroll dalle righe
  `Poker`.
- `NotionGateway.read_envelopes`: sola lettura, schema del DB verificato anche se vuoto, tipi e
  struttura dei valori verificati nelle righe attive, righe non attive ignorate.
- Configurazione: `[envelopes] database_id` in `config/finance_rules.toml` (aggiunta in locale con
  l'id reale; nell'esempio un segnaposto commentato). Senza la sezione: tutto come prima.
- Motore: tipo `sinking` in tutti i ledger del report (fuori da spese effettive, budget e
  categorie); risparmio libero del mese al netto delle quote del mese, obiettivo annuale al netto
  delle quote da gennaio; `MonthReport.envelopes` ed `envelope_quotas` (anche nel JSON); anomalia
  "collegata a più buste". `load_month_report` legge le buste una volta e fa una sola query che
  parte dalla data saldo piu vecchia se serve. Buste illeggibili o malformate → report `UNKNOWN`.
- Testo (`/report`, `month_check`): riga "Quote buste del mese" e sezione "Buste:" con saldo,
  quota, movimenti del mese e stato; senza buste il testo non cambia. `/budget` invariato salvo il
  risparmio libero, ora al netto delle quote.
- Riga di stato (passo 8): con buste configurate le legge; nessuna riga per un pagamento di una
  busta; le righe `sinking` non contano nelle regole (come nel report). Senza buste invariata.
- Verifica reale in sola lettura: novembre 2026 identico nei totali, regole, categorie e anomalie
  (JSON confrontato con e senza `[envelopes]`); le 5 buste compaiono con i saldi iniziali; quota
  del motore uguale alla formula Notion `Quota mensile` per tutte; dicembre mostra le prime quote e
  il risparmio libero al netto.
- Worker DeepSeek: 2 run (modulo + gateway + config: 29 passi, circa 0,028 $; report + servizio +
  testo + riga di stato: 42 passi, circa 0,024 $), nessun test toccato. Review Codex: 1 P1 (DB
  malformato letto come vuoto), 2 P2, 3 P3; corretti dall'orchestratore P1, P2 sul fuso della
  query, P3 su righe senza categoria e precisione decimale. Non corretti: P2 ribasamento che
  riscrive i mesi passati (limite noto, nel design), P3 chiavi JSON sempre presenti (schema
  stabile, voluto). Ricontrollo: nessun P1; 1 P2 (valori malformati del tipo giusto) e 1 P3 (test)
  chiusi dall'orchestratore senza terzo ricontrollo. `make check` verde (648 test).
- Punti aperti: il ribasamento riscrive la classificazione dei mesi passati (le quote e i pagamenti
  del ciclo chiuso spariscono dai report storici); la riga di stato non mostra il saldo della busta
  dopo un pagamento collegato (si potrebbe aggiungere: servirebbe la finestra dalla data saldo);
  comando `/accantonamenti` e relation `Accantonamento` rinviati dal design; il JSON di
  `month_check` ha due chiavi in piu anche senza buste.
- **Per l'utente**: dopo il merge **riavviare il bot** (report, `/budget` e riga di stato leggono
  le buste); quando una busta arriva oltre la scadenza (oggi la prima e a gennaio) il report la
  segna "da ribasare": aggiornare in Notion `Saldo iniziale`, `Data saldo iniziale` (a fine
  giornata, dopo i pagamenti) e la nuova `Scadenza`/`Importo previsto`.

## Punti Aperti (Dopo La Phase 1, In Ordine Di Priorita)

Nessuno blocca l'uso. Dettagli nelle sezioni dei passi qui sopra.

1. **Registrazione spese e `/annulla` aperti a chiunque scriva al bot** (preesistente): l'allowlist
   `TELEGRAM_ALLOWED_USER_IDS` protegge solo `/budget`, `/report` e la riga di stato. Proposta:
   estenderla a tutti gli handler. E il primo intervento consigliato.
2. **Riga di stato lenta** (circa 11 s dopo la conferma: gateway nuovo e risoluzione delle
   relation). Possibile cache per sessione di budget e titoli delle relation.
3. **Riga di stato con due spese ravvicinate**: se Notion non mostra ancora nessuna delle due, la
   seconda puo sottostimare il conteggio; una modifica manuale della pagina in Notion nei secondi
   del calcolo puo dare uno stato basato sui dati salvati.
4. **Report, casi rari**: abbinamento greedy dei trasferimenti (piu categorie di trasferimento
   sulla stessa riga; piu coppie uguali ai bordi di mesi adiacenti); il ribasamento di una busta
   riscrive la classificazione dei mesi passati (limite del design).
5. **Minori**: un errore di validazione del TOML puo ripetere su stderr il valore respinto (solo
   terminale locale); il client HTTP del gateway dei report non viene chiuso esplicitamente;
   `undone_urls` cresce in memoria fino al riavvio; il JSON di `month_check` ha sempre le chiavi
   delle buste.
6. **Rinviati dal design**: saldo della busta nella riga di stato dopo un pagamento collegato,
   comando `/accantonamenti`, relation `Accantonamento` compilata dall'LLM.
7. **Dati**: interessi Trade Republic del 1° ottobre 2026 non registrati (buco accettato); le
   2 righe "Poker Money to Siviglia" (2023) restano non etichettate per scelta dell'utente.

## Prossimi Passi Possibili

- Punto aperto 1 (allowlist su tutti gli handler).
- Phase 2: decisione sull'hosting (vedi `hosting-feasibility.md`), poi avvisi di rinnovo del DB
  `Subscriptions` e notifiche programmate con deduplica.
- Domande aperte del design (rimborsi, storage per Phase 2–3, schema del DB `Subscriptions`).

## File Locale Privato

[`private/user-finance-context.md`](private/user-finance-context.md) (`docs/private/` e in
`.gitignore`) contiene le abitudini reali dell'utente, le osservazioni sui dati e i valori reali
delle regole. **Non serve per il passo 2 ne per il codice del passo 4.** Serve per: verificare i
casi storici (passo 3), scrivere il TOML reale (passo 5), confrontare `month_check` (passo 6) e
inizializzare le buste (passo 9). Se manca (altro clone), procedere con i passi che non lo
richiedono e chiedere all'utente solo quando si arriva a uno di quelli.

## In Attesa Dall'Utente

- Aggiungere `TELEGRAM_ALLOWED_USER_IDS=<proprio id Telegram>` al `.env` (senza, `/budget`,
  `/report` e la riga di stato restano spenti; `/budget` mostra l'id di chi scrive).
- Riavviare il bot per caricare passi 2–9 e la categoria `AI`.
- Da dicembre non registrare piu gli accantonamenti mensili (condominio, bollo, tagliando,
  assicurazione): le quote maturano da sole e una riga con quelle parole verrebbe letta come
  pagamento dalla busta. Registrare solo i pagamenti veri.
- Ribasare in Notion le buste che il report segna "da ribasare" (il Tagliando da gennaio 2027).
- Push dei commit su GitHub (lo fa l'utente).

Buco noto accettato: interessi Trade Republic del 1° ottobre 2026 non registrati (circa 11-12 €,
toccano solo il risparmio di ottobre).

## Problemi Noti

- **Fixture esistenti con dati reali**: in `tests/fixtures/transaction_regressions.json` (dal
  commit `e224745`, luglio 2026) molti casi derivano da righe Notion reali. Il 2026-11-30 l'utente
  ha deciso di **lasciarle cosi** (niente riscrittura ne pulizia della storia). Le **nuove**
  fixture devono comunque essere sintetiche.

## Domande Ancora Aperte

Non bloccano la Phase 1. Elenco in [`financeguardian-design.md`](financeguardian-design.md#domande-aperte):
rimborsi (riducono la categoria o restano entrate), hosting, storage per Phase 2–3, schema del DB
`Subscriptions`.

## Note Operative Per Agenti

- **Niente importi reali ne abitudini personali** in repo, commit o fixture: vanno in
  `docs/private/` o nel TOML ignorato. Gli esempi usano numeri inventati.
- **Lettura Notion per analisi**: `NotionGateway` da uno snippet lanciato con `.venv/bin/python`
  dalla root (carica `.env` da solo). Solo letture salvo richiesta esplicita; non stampare importi
  se non servono.
- **Scritture Notion**: solo su richiesta esplicita. Prima controllare che la pagina non esista
  gia (query `title equals`).
- **Worktree degli agenti** (`.claude/worktrees/`): non hanno `.venv`; usare il Python della
  `.venv` del repo principale (dal worktree: `../../../.venv/bin/python -m pytest`, idem `mypy`,
  `ruff`, `black`).
- Il bot carica la tassonomia all'avvio: nuove categorie Notion richiedono un riavvio.
- `StoredTx`, campi mancanti: `amount`/`date`/`url` `None`, `name` stringa vuota, relation tuple
  vuote, `unresolved_relations` dict vuoto.
