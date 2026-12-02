# Checkpoint Di Lavoro

File di passaggio tra sessioni: **da qui si riparte**. Va aggiornato a fine sessione (stato,
prossimi passi, cosa aspetta l'utente). Le decisioni di dettaglio stanno in
[`financeguardian-design.md`](financeguardian-design.md) (prevalgono le sezioni "Architettura Del
Motore" e "Decisioni Del 2026-11-30"); lo schema Notion in [`notion-schema.md`](notion-schema.md).

**Ultimo aggiornamento:** 2026-12-02 (blocco `report-edge-cases` su branch, review e ricontrollo Codex chiusi, da mergiare)

## Dove Siamo

Progetto attivo: **FinanceGuardian**, motore deterministico di budget e regole dentro il bot
esistente. **Phase 1 completa al 2026-12-01: passi 1–9 in `main`** (pushati dall'utente),
`make check` verde (648 test). Punti aperti in ordine di priorita nella sezione "Punti Aperti";
la Phase 2 dipende dalla decisione sull'hosting. Dopo la Phase 1: blocco `allowlist-all` (punto
aperto 1) e blocco `report-integrity` (punto aperto 2) in `main` locale (non ancora pushati al
2026-12-02); blocco `transfer-atomic` (punti aperti 1 e 3) e blocco `status-speed` (punti aperti
4, 5 e 7) in `main` locale; blocco `envelope-cycles` (ribasamento del punto aperto 6) in `main`
locale (property `Chiusa il` creata in Notion, vuota); blocco `envelope-command` (punto aperto 8)
sul branch `feat/envelope-command`, `make check` verde (1043 test), non ancora in `main`; blocco
`report-edge-cases` (punto aperto 6) sul branch `feat/report-edge-cases` (con `main` mergiato),
`make check` verde (1142 test), review e ricontrollo Codex chiusi, non ancora in `main`.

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
7. **`StoredTx` sta in `app/analysis/records.py`** (re-export in `app/models.py`): il gateway
   importa da `analysis`, mai il contrario.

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
  righe approvate, e solo se al controllo la pagina ha ancora lo stesso `last_edited_time` e le
  stesse categorie dell'anteprima (`NotionGateway.update_categories`): controllo e scrittura sono
  due chiamate separate, non una scrittura atomica. Eccezioni locali in `[checks] review_exclude`.
- Review Codex: 3 P1 + 2 P2 corretti dal worker; il ricontrollo segnala rischi residui accettati
  dall'utente (modifica manuale del CSV, modifiche concorrenti in Notion nello stesso minuto:
  Notion non ha scritture condizionali). Regola d'uso: anteprima, approvazione e applicazione
  senza toccare Notion nel frattempo; la colonna `prima` serve al ripristino **manuale** (lo
  script applica solo `Poker`/`Apparamento`).
- **Applicato il 2026-11-30**: 42 righe aggiornate su 44 proposte (2 righe del 2023 escluse
  dall'utente, probabile trasferimento; dettagli nel file locale), nessuna cambiata nel frattempo.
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
categorie precedenti in `.tmp/setaside-applied-2026-11-30.json`. Per scelta dell'utente 4 righe
di primavera 2026 restano spese (unica traccia di un pagamento non registrato; dettagli nel file
locale). Prova del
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
`make month-check MONTH=YYYY-MM` (sola lettura; il JSON con
`PYTHONPATH=. .venv/bin/python scripts/month_check.py --month YYYY-MM --json`; uscita 2 se
`UNKNOWN`). Report di novembre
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

- Solo se almeno una regola e toccata, e se il calcolo e l'invio riescono: dopo la conferma di una
  **spesa effettiva** salvata (non duplicati, trasferimenti, entrate,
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
- Punti aperti: il ribasamento (o la disattivazione di una busta) riscrive la classificazione dei
  mesi passati: le quote del ciclo chiuso spariscono e i suoi pagamenti tornano spese, cambiando
  budget e risparmio storici, anche nel progressivo annuale; la riga di stato non mostra il saldo della busta
  dopo un pagamento collegato (si potrebbe aggiungere: servirebbe la finestra dalla data saldo);
  comando `/accantonamenti` e relation `Accantonamento` rinviati dal design; il JSON di
  `month_check` ha due chiavi in piu anche senza buste.
- **Per l'utente**: dopo il merge **riavviare il bot** (report, `/budget` e riga di stato leggono
  le buste); dal mese **successivo** a quello di scadenza il report segna la busta "da
  ribasare": aggiornare in Notion `Saldo iniziale`, `Data saldo iniziale` (a fine
  giornata, dopo i pagamenti) e la nuova `Scadenza`/`Importo previsto` (procedura **superata** dal
  blocco `envelope-cycles`: ora si chiude la riga con `Chiusa il` e se ne crea una nuova).

## Dopo Phase 1 – Blocco allowlist-all

Fatto il 2026-12-02, in `main` locale.

- **Regola**: `TELEGRAM_ALLOWED_USER_IDS` vale per **tutto** il bot (spese, `/start`, `/annulla`,
  `/budget`, `/report`, callback, messaggi modificati): solo id in lista, solo chat private, mai
  chat Telegram Business o guest (modalita guest: il bot citato in una chat fra due persone). Un
  update rifiutato non raggiunge servizio, Notion o LLM.
- **Un solo punto di controllo**: `access_guard` in `app/telegram_bot.py`, `TypeHandler(Update)`
  bloccante nel gruppo `-1`; se rifiuta solleva sempre `ApplicationHandlerStop`, anche se il
  controllo stesso fallisce (fail closed: in PTB un'altra eccezione farebbe proseguire ai gruppi
  successivi). Passano solo `message`, `edited_message` e `callback_query`; gli altri tipi si
  fermano in silenzio. Gli handler del gruppo 0 sono invariati (`/budget` e `/report` restano
  `block=False`); i controlli `_refusal` di `/budget`, `/report` e riga di stato restano come
  difesa in profondita. Un nuovo handler non va messo in un gruppo minore di `-1`.
- **Risposte** (decisione): in chat privata non condivisa un rifiuto breve e generico
  (`UNAUTHORIZED_TEXT`); lista vuota o assente = bot chiuso per tutti (`BOT_CLOSED_TEXT` con l'id
  di chi scrive) e un WARNING all'avvio. In gruppi, canali e chat Business o guest **silenzio**
  (in Business una risposta partirebbe a nome dell'utente verso l'altra persona). Callback
  rifiutate chiuse con `answer()` senza testo. Il rifiuto parte in un task, al massimo
  `MAX_PENDING_REFUSALS` (20) alla volta, cosi un estraneo non rallenta la coda del proprietario.
- Test: `tests/test_access_guard.py` (68 test con update veri `Update.de_json` passati
  all'`Application` reale, bot finto, servizio e gateway spia, spia dopo tutti gli handler).
- Worker DeepSeek: 1 run, 43 passi, circa 0,020 $, nessun test toccato. Review Codex: 0 P1, 2 P2
  (messaggi guest accettati come chat privata; rifiuto lento che trattiene la coda), 2 P3
  (callback con messaggio inaccessibile che poteva saltare `answer()`; test che non provavano
  l'arresto del dispatch). Tutti accettati e corretti dall'orchestratore, test prima; nessun
  ricontrollo (nessun P1).
- **Per l'utente**: prima di riavviare il bot verificare che `TELEGRAM_ALLOWED_USER_IDS=<proprio
  id>` sia nel `.env`: senza, il bot ora rifiuta **anche la registrazione delle spese** (risponde
  con l'id da aggiungere). Poi riavviare il bot.

## Dopo Phase 1 – Blocco report-integrity

Fatto il 2026-12-02 sul branch `feat/report-integrity` (merge dall'orchestratore principale).
Chiude il punto aperto 2 e la prima voce del 7.

- **Regola**: il report (`/report`, `/budget`, `month_check`) non dice mai `OK` con dati mancanti
  in silenzio. Meccanismo: report `UNKNOWN` + motivo in `MonthReport.problem` (`unreachable`,
  `invalid_data`, `incomplete_data`, `engine_error`; chiave `problem` nel JSON, `null` con dati
  completi). Dettagli e tabella dei testi nel design, sezione "Integrita Del Report".
- **Casi chiusi**: riga usata dai conti con categoria o conto non risolti → "Dati incompleti: N
  movimenti ..." con l'elenco in `/report`; colonna `Budget` (o `Name`) del DB `Outcome` mancante o
  di altro tipo, colonne del DB transazioni rinominate → "Dati in Notion non validi: ..."; errori
  del motore dentro il servizio → "Errore nel calcolo del report", log col solo tipo; busta
  malformata → "Dati in Notion non validi" con nome della busta e della property (mai importi:
  `InvalidDataError` in `app/analysis/errors.py`). "Notion non raggiungibile" resta solo per le
  letture fallite.
- **Riga di stato**: nessun messaggio anche con righe del mese non risolte o non valide (importo
  mancante, XOR, senza categoria). **`/budget`** mostra ora "N righe senza data" (oggi 4 righe senza
  data in tutto il DB: la riga comparira finche non vengono datate).
- Verifica reale in sola lettura: `month_check` di novembre 2026 identico a `main` (totali, regole,
  stati, buste, anomalie) salvo la nuova chiave `problem: null`.
- Worker DeepSeek: 1 run, 36 passi, circa 0,022 $, nessun test toccato. Review Codex: 3 P1, 3 P2,
  1 P3. Corretti dall'orchestratore (test prima): schema del DB transazioni e `Name` di `Outcome`,
  `Tipo` della busta senza valore nel messaggio, riga di stato su righe non valide, regola annuale
  disattivata senza valore parziale, righe senza data in `/budget`, nome della busta nell'errore
  di `Attivo`. Non corretti (punti aperti 6): righe non valide fuori dal mese usate da regole
  annuali o buste; falsa anomalia di trasferimento con relation non risolta nel giorno di margine.
  Ricontrollo Codex: 2 P1, 2 P2, 1 P3; chiusi dall'orchestratore senza terzo ricontrollo (test
  prima) lo schema delle transazioni verificato anche prima dei budget, la riga di stato con un
  giorno di margine e confini locali, il nome di una busta inattiva con titolo malformato. Restano
  aperti (punto 6): riga con `Name` vuoto che sfugge alle regole a tag (report `OK`); confini UTC del
  filtro Notion per righe con orario inserite a mano (inizio anno del progressivo); conteggio delle
  righe senza data non mostrato quando il report e `UNKNOWN`.
- **Per l'utente**: dopo il merge **riavviare il bot**.

## Dopo Phase 1 – Blocco transfer-atomic

Fatto il 2026-12-02 sul branch `feat/transfer-atomic` (merge dall'orchestratore principale).
Chiude i punti aperti 1 (messaggi modificati) e 3 (trasferimenti a due righe).

- **Trasferimenti** (`FinanceService.process_text`): se una scrittura dopo la prima fallisce, il
  servizio archivia (cestino Notion) solo le pagine create da quel piano, in ordine inverso,
  tentandole tutte. Riuscito → "Non sono riuscito a salvare il trasferimento: non ho salvato niente,
  riprova." e nessun ricordo del tentativo. Archiviazione fallita → messaggio con i link delle
  pagine rimaste da cancellare a mano (o con `/annulla` subito dopo).
- **Idempotenza dopo un fallimento** (scelta semplice, in memoria): il piano incompleto resta
  nell'`IdempotencyStore` **senza scadenza** e in un indice per chat + testo normalizzato (cosi la
  stessa frase resta bloccata anche dopo mezzanotte, quando la data del piano cambia). Un nuovo
  tentativo non scrive niente e dice che il trasferimento e incompleto, con i link. Si sblocca con
  `/annulla` (archivia le pagine rimaste) oppure cestinando a mano tutte le pagine rimaste: al
  tentativo successivo il bot le rilegge (`NotionGateway.is_page_trashed`, solo `archived`/`in_trash`
  booleani veri) e, se sono tutte nel cestino, salva il trasferimento per intero. Un tentativo
  respinto non sposta il bersaglio di `/annulla`. Tutto si perde al riavvio del bot.
- **Esito incerto** (`UncertainWriteError` in `NotionGateway.save_transaction`): timeout, 5xx, errori
  di protocollo o risposta senza riferimento valido alla pagina. I 4xx e `httpx.ConnectError`
  restano esiti certi (nessuna pagina). Se e incerta una scrittura dopo la prima, il rollback avviene
  e il messaggio nomina la riga da controllare in Notion (anche nei tentativi successivi); se e
  incerta la prima (anche per una spesa singola) il bot dice di controllare Notion prima di
  riscrivere, non piu "Riprova riformulando". Dopo un esito incerto il nuovo tentativo **non** e
  bloccato: senza un id scritto nella pagina non si puo riconciliare (l'utente e avvisato).
- **Messaggi modificati**: `handle_edited_message`, primo handler del gruppo 0, ferma il gruppo con
  `ApplicationHandlerStop`: nessun salvataggio, LLM, Notion o riga di stato. Testo → risposta citata
  "Ho visto la modifica, ma non cambio le spese già salvate. Per correggere usa /annulla e riscrivi
  la spesa." solo se il messaggio e l'ultima registrazione annullabile della chat
  (`bot_data["last_saved_message_ids"]`); altrimenti un testo che chiede di cancellare a mano in
  Notion (cosi `/annulla` non annulla la spesa sbagliata). Comandi e media modificati: silenzio.
  `access_guard` invariato.
- Test: `tests/test_transfer_atomic.py` (servizio, gateway, testi) e sezioni finali di
  `tests/test_access_guard.py` (update veri passati all'`Application`).
- Worker DeepSeek: 2 run (implementazione: 42 passi, circa 0,022 $; correzioni della review: 51
  passi, circa 0,030 $), nessun test toccato. Review Codex: 3 P1, 3 P2, 1 P3; accettati i P1 su
  mezzanotte e su `/annulla` suggerito per un messaggio vecchio, in parte quello sul timeout (avviso,
  niente blocco), i P2 sul bersaglio di `/annulla` e sul cestino a mano; non corretti il P2 sulla
  cancellazione del task e il P3 su caption e media (mai registrati). Ricontrollo: 3 P1, 2 P2;
  chiusi dall'orchestratore senza terzo ricontrollo (test prima) risposte di creazione malformate,
  booleani del cestino, prima scrittura incerta, riga incerta ricordata nei nuovi tentativi.
- Punti aperti (rischi residui accettati): arresto del bot durante una scrittura (task cancellato)
  puo lasciare una pagina senza rollback; nessun blocco dopo un esito incerto; la conferma di
  `/annulla` su un piano incompleto non ricorda la riga incerta; dopo lo sblocco per cestino a mano,
  se il nuovo salvataggio fallisce, la modifica del messaggio originale puo ancora suggerire
  `/annulla` (che risponde che non c'e nulla); `/annulla` di pagine gia cestinate a mano non
  verificato su Notion reale (se fallisce, resta lo sblocco per cestino); un ripristino manuale fra
  il controllo del cestino e il nuovo salvataggio non e visto.
- **Per l'utente**: dopo il merge **riavviare il bot**.

## Dopo Phase 1 – Blocco status-speed

Fatto il 2026-12-02 sul branch `feat/status-speed` (merge dall'orchestratore principale). Chiude i
punti aperti 4, 5 e 7.

- **Velocita** (punto 4): la riga di stato usa una sola `CachedReportGateway`
  (`app/report_cache.py`, `bot_data["status_gateway"]`) con scadenza `STATUS_CACHE_TTL_SECONDS`
  (600 s): gateway (schema e titoli delle relation), budget delle categorie e buste; le transazioni
  del mese mai in cache. Lock per tutta la durata di ogni lettura (thread di `asyncio.to_thread`);
  un errore scarta tutto; chiusa allo spegnimento del bot (`_post_shutdown`). Nel gateway: letture
  dei DB relazionati con `filter_properties` (solo titolo; per i budget `Name` e `Budget`, con
  rilettura completa se Notion ne omette uno), titoli `Outcome` presi dalla lettura dei budget, un
  id di relation sconosciuto fa rileggere i titoli del DB una volta per query (poi tutte le righe si
  riconvertono con i titoli nuovi); se la rilettura mostra un titolo **cambiato** per un id gia noto
  (categoria o conto rinominati) la lettura fallisce con `InvalidDataError` ("riprova"): riga di
  stato muta e cache scartata, `/report` dice "Dati in Notion non validi"; il tentativo dopo e
  coerente. Misura reale in sola lettura (spesa inventata in memoria, nessuna
  scrittura): **prima circa 11 s** (10 chiamate Notion); **dopo circa 3,2–3,8 s a cache fredda**
  (9 chiamate, le letture filtrate sono molto piu rapide) e **circa 0,8–1,1 s a cache calda** (solo la
  query del mese, 2 pagine). Testi della riga di stato (15 spese inventate) e JSON di `month_check`
  (novembre e dicembre 2026) identici a `main`.
- **`/budget` e `/report`** (scelta): restano con un gateway nuovo a ogni comando, perche devono
  vedere subito budget, colonne e categorie cambiati; beneficiano comunque delle letture filtrate.
  `load_month_report` ora chiude il gateway che apre (`close_gateway`), anche per `month_check`.
- **Spese ravvicinate** (punto 5): `app/recent_saves.py` (`RecentSaves`, 300 s, massimo 50 per
  chat, `bot_data["recent_saves"]`) ricorda ogni riga salvata da un messaggio non duplicato (anche
  entrate e le due righe di un trasferimento); la riga di stato le aggiunge alle righe lette da
  Notion se mancano (deduplica per id pagina; vale la versione di Notion, anche se letta nel giorno
  di margine fuori dal mese). `/annulla` le toglie; un `/annulla` fallito (esito incerto) svuota le
  spese recenti della chat. Se Notion mostra gia la spesa appena salvata con una data fuori dal mese
  (o senza data), niente stato.
- **Garanzia di `/annulla`**: nessuna riga di stato che conta una spesa annullata. Lo stato non parte
  se la spesa o una delle righe recenti contate e stata annullata, se un `/annulla` e in corso in
  **qualunque** chat, o se un **qualunque** tentativo di `/annulla` (riuscito o fallito,
  `bot_data["last_undo_at"]`) e avvenuto dopo la sua programmazione (il calcolo puo aver letto da
  Notion una spesa salvata dopo: scelta prudente, puo tacere uno stato giusto). Memoria limitata: `undone_urls` e ora URL ->
  istante, potato a `UNDONE_URLS_TTL_SECONDS` (600 s); uno stato programmato da piu di
  `STATUS_MAX_AGE_SECONDS` (180 s) non si invia piu (invariante TTL > eta massima). Le altre strutture
  in `bot_data` sono limitate per costruzione (una voce per chat autorizzata).
- **Minori** (punto 7): errori di validazione del TOML senza il valore respinto (importi, `type`,
  tag sconosciuti: si nomina la chiave o la lista); client HTTP chiuso per report, cache e anche se
  fallisce la lettura dello schema nel costruttore. Il JSON di `month_check` con le chiavi delle
  buste sempre presenti resta cosi: **chiuso per decisione** (schema stabile).
- Test: `tests/test_status_speed.py` (73 test).
- Worker DeepSeek: 2 run (gateway, cache, memoria recente, servizi: 33 passi, circa 0,025 $; bot:
  23 passi, circa 0,019 $), nessun test toccato. Review Codex: 3 P1, 3 P2, 1 P3. Corretti
  dall'orchestratore (test prima): annullamento di una spesa successiva durante il calcolo, spesa
  recente spostata fuori dal mese, titoli misti dopo una rilettura, letture filtrate senza `Name`,
  tag ripetuti negli errori TOML, client non chiuso nel costruttore. Non corretto per scelta (P1):
  la cache puo mostrare per al massimo 10 minuti schema, budget o titoli vecchi. Ricontrollo: 3 P1,
  2 P2; chiusi dall'orchestratore senza terzo ricontrollo (test prima) `/annulla` fallito o in
  un'altra chat, spesa appena salvata spostata fuori dal mese in Notion, categoria rinominata vista
  durante la rilettura dei titoli (ora errore di dati, non conti misti). Non corretto il P2 sull'id
  di una regola con prefisso riservato ripetuto nell'errore TOML (e il nome della regola, serve per
  trovarla; non e un valore).
- Rischi residui accettati: dopo una modifica della struttura in Notion (colonna rinominata,
  categoria o conto rinominati o cestinati, budget cambiato) la riga di stato puo usare la versione
  precedente per al massimo 10 minuti (`/budget` e `/report` vedono subito); una spesa recente
  cestinata a mano, o spostata oltre il giorno di margine, entro 5 minuti puo ancora essere contata;
  la scadenza della cache fra la lettura dei budget e la query del mese puo mescolare budget vecchi e
  titoli nuovi (millisecondi, una volta ogni 10 minuti); una categoria rinominata **senza** che
  compaiano id nuovi resta col vecchio nome (coerente coi budget in cache) fino alla scadenza;
  modifica manuale nei secondi del calcolo (gia accettata). Le correzioni del ricontrollo non sono
  state riviste da Codex.
- **Per l'utente**: dopo il merge **riavviare il bot**. Nessuna nuova voce di configurazione.

## Dopo Phase 1 – Blocco envelope-cycles

Fatto il 2026-12-02 sul branch `feat/envelope-cycles` (merge dall'orchestratore principale). Chiude
la parte del punto aperto 6 sul ribasamento.

- **Regola** (decisione dell'utente): ribasare una busta = **chiudere la riga attuale** con la nuova
  property facoltativa `Chiusa il` (date) del DB `Accantonamenti` e **crearne una nuova** con lo
  stesso nome, saldo e data del ribasamento. Ogni riga e un ciclo; il motore usa per ogni
  transazione e mese il ciclo valido allora, quindi i report passati (budget, risparmio libero,
  progressivo annuale, anomalie) non cambiano. Dettagli nel design, sezione "Cicli Delle Buste
  (2026-12-02)"; procedura in `notion-schema.md`.
- **Confine**: righe del ciclo con data > data saldo e <= `Chiusa il` (il giorno di chiusura e del
  ciclo vecchio); quote fino al mese di chiusura incluso, il ciclo nuovo matura dal mese dopo: nel
  mese di chiusura quota e pagamenti contati una volta. Nel report di quel mese compaiono entrambi
  i cicli (il vecchio con 🔒 "chiusa il ...", mai "da ribasare").
- **Validazione**: stesso nome ammesso solo per cicli senza sovrapposizioni (al massimo uno in
  corso), stesso `Tipo`; bankroll: al massimo uno in corso e cicli senza sovrapposizioni anche con
  nomi diversi; `Chiusa il` prima della data saldo non valida. Errori → "Dati in Notion non validi"
  col nome della busta. `Attivo` falso resta per le righe create per errore; per chiudere una busta
  si usa `Chiusa il`.
- **Retrocompatibile**: senza la property `Chiusa il` tutto come prima; se c'e deve essere `date`.
  JSON di `month_check`: nessuna chiave nuova (il ciclo chiuso ha il flag `closed`). La query parte
  dalla data saldo piu vecchia dei soli cicli mostrati nel mese. Testo: quando una busta e "da
  ribasare" una riga spiega la procedura.
- Verifica reale in sola lettura: JSON di `month_check` di novembre e dicembre 2026 **identico a
  quello del codice di `main`** letto sugli stessi dati (la property non esiste ancora nel DB
  reale); anche il testo identico prima delle correzioni della review.
- Test: `tests/test_envelope_cycles.py` (66 test); `make check` verde (990 test).
- Worker DeepSeek: 1 run (motore, report, servizio: 40 passi, circa 0,029 $), nessun test toccato;
  gateway e testo dall'orchestratore.
- Review Codex: 1 P1, 1 P2, 2 P3. Non corretto il P1 (righe con orario del 1 gennaio perse dal
  filtro UTC di Notion quando un ciclo chiuso non allarga piu la query): e il limite gia noto del
  punto aperto 6 ("confini UTC ... inizio anno"), presente anche senza buste; correzione possibile
  in un blocco a parte (query dal 31 dicembre). Corretti dall'orchestratore, test prima: property
  di una busta che non e un oggetto (anche `Attivo` e `Tipo`) → dati non validi col nome della
  busta invece di "Notion non raggiungibile"; a parita di data saldo il ciclo chiuso precede quello
  in corso; test della riga di stato dopo una chiusura e dell'ambiguita storica fra buste diverse.
  Nessun ricontrollo (nessun P1 accettato).
- **Per l'utente**: dopo il merge **riavviare il bot**; poi creare in Notion la property `Chiusa il`
  (date) nel DB `Accantonamenti` (lo fa l'orchestratore principale, su richiesta) e da li ribasare
  con la nuova procedura (sezione "In Attesa Dall'Utente").

## Dopo Phase 1 – Blocco envelope-command

Fatto il 2026-12-02 sul branch `feat/envelope-command` (merge dall'orchestratore principale). Chiude
il punto aperto 8 salvo la relation `Accantonamento`.

- **`/accantonamenti`**: saldo a oggi di ogni busta in corso (accantonamenti per nome, poi il
  bankroll; cicli chiusi mai), quota del ciclo, scadenza con importo previsto, stato (scoperta, da
  ribasare con la riga della procedura). Testo semplice diviso con `split_message`; stesse regole di
  `/report` (gateway nuovo, `block=False`, `asyncio.to_thread`, testi di errore per motivo); senza
  `[envelopes]` dice che le buste non sono configurate. Registrato in menu e `/start`.
- **Saldo a oggi** (decisione): `envelope_report` del motore con fine = oggi, quindi la quota del
  mese corrente e inclusa dal primo giorno come nel report del mese; contano i movimenti fino a oggi
  (unica differenza dal report del mese corrente: righe datate dopo oggi). Dettagli nel design,
  sezione "Comando /accantonamenti E Saldo Nella Riga Di Stato".
- **Riga di stato** dopo un pagamento collegato a una busta: `✉️ <busta>: saldo X€ dopo questo
  pagamento` (+ avviso se scoperta), al posto del silenzio; solo per cicli in corso oggi; una query
  dalla data saldo del ciclo, niente budget; stesse garanzie di `status-speed` (cache, spese
  recenti, `/annulla`, silenzio con righe non risolte o non valide nella finestra).
- File: `app/envelope_service.py`, `app/envelope_text.py`, `app/status_line_service.py`,
  `app/telegram_bot.py`, `current_cycles`/`envelope_report` in `app/analysis/envelopes.py`. Test:
  `tests/test_envelope_command.py` (53 test); in `tests/test_status_line.py` il test "nessuno stato
  per un pagamento di busta" ora si aspetta il saldo (regola cambiata).
- Verifica reale in sola lettura (2026-12-02): saldi, stati e quote di `/accantonamenti` calcolati in
  memoria **identici** alla sezione "Buste:" del report di dicembre 2026 per tutte le 5 buste in
  corso; un messaggio; circa 3 s. Riga di stato di un pagamento inventato da 1 € in memoria: saldo =
  saldo a oggi − 1 €, circa 2,5 s a cache fredda e 0,4 s a cache calda.
- Worker DeepSeek: 1 run, 44 passi, circa 0,037 $, nessun test toccato; piccole correzioni
  dall'orchestratore (relation vuote, parole degli stati riusate, firma tipizzata dell'handler).
- Review Codex: il primo lancio si e interrotto per il limite d'uso; dal messaggio intermedio
  (stato modificato a mano in Notion) corretti, test prima: nessuna riga se la versione Notion della
  pagina non e piu un pagamento in uscita della busta (poker, rettifica, entrata) e solo per cicli
  in corso oggi (anche con chiusura futura). Review completa dopo il merge: 1 P1, 3 P2, tutti
  accettati; corretti dall'orchestratore sul branch `fix/envelope-command-review` (test prima),
  nessun ricontrollo:
  - **P1** spesa appena salvata o spesa recente assente dalla query per data (data cambiata o
    cancellata a mano, pagina cestinata) contata con la copia locale: ora la riga di stato della
    busta la legge per id (`NotionGateway.read_transaction`, mai in cache in
    `CachedReportGateway`): vale la versione Notion; cestinata o fuori dalla finestra → la spesa
    salvata non da stato, una recente non conta; senza lettura per id nessuno stato. Verificato in
    sola lettura su 5 pagine reali: stessa riga della query.
  - **P2** `/accantonamenti` con una riga non valida (importo mancante o non valido, XOR, senza
    categoria) che puo toccare una busta in corso (parola chiave dopo la data saldo, o `Poker` per il
    bankroll) mostrava saldi con ✅: ora "Dati incompleti" con l'elenco e il motivo di ogni riga.
  - **P2** versione Notion della spesa ricategorizzata in trasferimento o legacy (parola chiave
    rimasta) dava ancora "dopo questo pagamento": ora serve anche `expense` senza matcher; il saldo
    usa sempre la precedenza del motore.
  - **Non corretto qui** il P2 sulla relation troncata nel giorno di margine
    (`notion_gateway.py`, conversione prima del filtro per data): lo prende il blocco
    `report-edge-cases`.
- Rischi residui: come la riga delle regole, la cache puo usare per al massimo 10 minuti buste
  vecchie; la riga di stato della busta tace se c'e una riga non valida o non risolta in tutto il
  ciclo della busta (non solo nel mese); la riga di stato della busta fa una lettura per id in piu
  per la spesa salvata (e per ogni spesa recente) se la query non la mostra ancora. La riga di stato
  delle regole conserva il rischio gia accettato in `status-speed` (spesa recente spostata o
  cestinata a mano entro 5 minuti).
- **Per l'utente**: dopo il merge **riavviare il bot** (nuovo comando nel menu).

## Dopo Phase 1 – Blocco report-edge-cases

Fatto il 2026-12-02 sul branch `feat/report-edge-cases` (merge dall'orchestratore principale). Chiude
il punto aperto 6. Review Codex fatta (4 P1, 1 P2, 1 P3) e ricontrollo fatto (1 P1, 1 P2): tutti
corretti, vedi sotto. **Review del blocco completa** (niente terzo ricontrollo).
Dettagli nel design, sezione "Casi Rari Del Report (2026-12-02)".

- **Trasferimenti**: abbinamento deterministico non piu greedy (prima le righe del mese, poi il
  numero di coppie, poi la data piu vicina, poi data e `page_id`), anche con piu categorie di
  trasferimento sulla stessa riga; una riga del giorno di margine non ruba la coppia a una del mese.
  Una riga con categoria non riconosciuta, stesso importo e data ±1 giorno vale come possibile
  contropartita: niente piu falsa anomalia dal giorno di margine.
- **Righe non valide fuori dal mese** (importo, XOR, senza categoria) nel periodo di una regola
  annuale attiva o di un ciclo di busta mostrato: report `UNKNOWN` "Dati incompleti: N movimenti
  da correggere in Notion" con motivo per riga; regola annuale disattivata senza valore. Quelle
  del mese restano anomalie con report `OK`. Per `/accantonamenti` vale la regola di `main` (review
  `envelope-command`): solo righe non valide che possono toccare una busta in corso.
- **`Name` vuoto**: anomalia "nome mancante" (nome mostrato "(senza nome)"); report `UNKNOWN` solo
  se una spesa senza nome puo toccare una regola a tag attiva (filtro a tag, o budget Notion con
  esclusione a tag sulla stessa categoria); la riga di stato tace nello stesso caso.
- **Confini UTC**: `query_transactions` chiede a Notion dal giorno prima e applica i confini esatti
  sulla data locale, per tutte le letture di periodo (anche righe senza data solo se richieste).
- **Relation troncata** (finding della review `envelope-command` passato dall'orchestratore): non fa
  piu fallire la lettura; la riga e marcata non risolta (dati incompleti nella finestra, ignorata
  nel margine), quindi una riga di domani non rende piu `/accantonamenti` irraggiungibile.
- **Righe senza data**: conteggio anche con report `UNKNOWN` in `/report`, `month_check`, `/budget`.
- Test: `tests/test_report_edge_cases.py` (49 test) piu 19 in `tests/test_notion_gateway.py`; due
  test esistenti aggiornati in commit separati e motivati (filtro dal giorno prima; relation
  troncata non piu errore); dopo il merge di `main` il test di `/accantonamenti` segue la regola di
  `main` (riga con parola chiave). `make check` verde (1142 test).
- Worker DeepSeek: 1 run (ledger e report: 34 passi, circa 0,038 $), nessun test toccato; gateway,
  testi, `/accantonamenti`, riga di stato e helper delle regole dall'orchestratore.
- Verifica reale in sola lettura (2026-12-02, `--today 2026-12-02`): JSON di `month_check` per
  ottobre, novembre e dicembre 2026 **identico** a quello del codice di `main` letto sugli stessi
  dati a pochi secondi di distanza, sia prima della review (contro `c14783b`, piu `/accantonamenti`
  in memoria identico) sia dopo le correzioni della review e del ricontrollo (contro `161e45d`);
  worktree temporanei rimossi. Nei
  dati reali nessun caso raro presente oggi.
- **Merge di `main`** (correzioni di `envelope-command` fino a `161e45d`): conflitti in
  `app/envelope_service.py` e `app/envelope_text.py` risolti con la versione di `main` (regola gia
  rivista); la riga di stato mantiene la lettura per id di `main` e il controllo delle righe senza
  nome di questo blocco.
- **Review Codex** (tutti accettati, test prima, corretti dall'orchestratore):
  - P1 jolly che nascondeva una contropartita mancante: ora solo una riga con la sola categoria del
    lato opposto non risolta (e niente sull'altro lato), mai una gamba di trasferimento, una sola
    volta, con precedenza alle gambe del mese.
  - P1 fuso `time_zone` dell'oggetto `Date` di Notion ignorato: ora un orario senza offset usa quel
    fuso, per il filtro, per le righe e per le date delle buste (fuso sconosciuto = dato non
    valido).
  - P1 `review_labels apply` con relation troncata: il controllo prima della scrittura rifiuta la
    pagina (`StalePageError`).
  - P1 riga di stato "ok" con report `UNKNOWN`: la versione della riga si sceglie una volta dopo la
    lettura (quella di Notion se c'e) e le regole toccate si ricalcolano su quella.
  - P2 componenti oltre il limite della ricerca esatta: si tiene il migliore fra l'abbinamento di
    prima e il greedy per distanza, con le stesse priorita, quindi mai peggio di prima; limite
    abbassato a 10x10 (circa 0,1 s; 12x12 era circa 0,7 s per ledger).
  - P3 "1 riga senza data (non attribuita al mese)".
- **Ricontrollo Codex** (corretti dall'orchestratore, test prima):
  - P1 una riga di tipo che precede il trasferimento (poker, rettifica, legacy) con un id non
    risolto faceva da jolly: ora solo righe `expense`, `income` o `unclassified` possono esserlo.
  - P2 una data malformata (`start` numerico o non ISO, oggetto senza `start`) diventava una riga
    senza data e spariva dai totali: ora e "dati non validi"; lo stesso per un `time_zone` vuoto o
    non testuale quando serve a un orario senza offset, anche nelle date delle buste.
  - Aggiunti i test permanenti suggeriti: precedenza dell'offset, `time_zone` nullo, date senza
    orario, query e `read_transaction` concordi sul giorno locale.
- Rischi residui: con coppie uguali ai bordi l'abbinamento favorisce l'assenza di anomalie nel mese
  (una gamba davvero mancante coperta da una riga uguale del margine resta nascosta); oltre 10x10
  gambe collegate l'abbinamento non e ottimo (mai peggio di prima); una relation troncata nella
  finestra compare come "categoria o conto non riconosciuti"; righe senza nome che toccano solo una
  regola a tag disattivata restano solo anomalie; una data o un fuso malformati in Notion rendono
  il report "dati non validi" finche non si correggono.
- **Per l'utente**: dopo il merge **riavviare il bot**. Possibile effetto visibile: un report
  `UNKNOWN` se in Notion compare una riga non valida da gennaio (con la regola annuale attiva) o nel
  periodo delle buste, oppure una spesa senza nome con regole a tag.

## Punti Aperti (Dopo La Phase 1, In Ordine Di Priorita)

Nessuno blocca l'uso. Dettagli nelle sezioni dei passi qui sopra. Verificati sul codice dalla
review Codex della documentazione del 2026-12-01.

1. ~~Registrazione spese e `/annulla` aperti a chiunque scriva al bot~~: **chiuso** dal blocco
   `allowlist-all` (sezione sopra). ~~Messaggio modificato rielaborato come nuova spesa~~:
   **chiuso** dal blocco `transfer-atomic`.
2. ~~Report `OK` con dati incompleti~~: **chiuso** dal blocco `report-integrity` (sezione
   sopra).
3. ~~Trasferimenti a due righe non atomici~~: **chiuso** dal blocco `transfer-atomic` (sezione
   sopra), con i rischi residui elencati li (arresto del bot durante una scrittura, esito incerto
   senza blocco, stato solo in memoria).
4. ~~Riga di stato lenta~~: **chiuso** dal blocco `status-speed` (circa 1 s a cache calda, 3–4 s a
   cache fredda); resta la cache di 10 minuti per schema, budget e titoli (sezione sopra).
5. ~~Riga di stato con due spese ravvicinate~~: **chiuso** dal blocco `status-speed` (memoria delle
   spese recenti). Restano accettati: modifica manuale della pagina in Notion nei secondi del calcolo
   o, per una spesa recente, cestino a mano entro 5 minuti.
6. ~~Report, casi rari~~: **chiuso** dai blocchi `envelope-cycles` (ribasamento) e
   `report-edge-cases` (abbinamento dei trasferimenti, giorno di margine non risolto, righe non
   valide fuori dal mese, `Name` vuoto, confini UTC, righe senza data con `UNKNOWN`, relation
   troncata), con i rischi residui elencati nella sezione del blocco; review Codex completa.
7. ~~Minori~~: **chiusi** (`report-integrity` per la busta malformata; `status-speed` per i valori
   del TOML, il client HTTP del report e `undone_urls`). Il JSON di `month_check` con le chiavi delle
   buste sempre presenti resta cosi per decisione (schema stabile).
8. **Rinviati dal design**: ~~saldo della busta nella riga di stato dopo un pagamento collegato,
   comando `/accantonamenti`~~ (**chiusi** dal blocco `envelope-command`); resta rinviata **solo**
   la relation `Accantonamento` compilata dall'LLM.
9. **Dati**: una riga di interessi di ottobre 2026 non registrata (buco accettato: tocca il
   risparmio di ottobre e il progressivo annuale da ottobre); 2 righe del 2023 restano non
   etichettate per scelta dell'utente. Dettagli nel file locale.

## Prossimi Passi Possibili

- Review Codex di `envelope-command` (interrotta dal limite d'uso), poi merge di
  `feat/envelope-command` dopo la verifica dell'orchestratore principale.
- Merge di `feat/report-edge-cases` dopo la verifica dell'orchestratore principale.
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

- Aggiungere `TELEGRAM_ALLOWED_USER_IDS=<proprio id Telegram>` al `.env` (dopo il merge di
  `allowlist-all`, senza questa voce il bot rifiuta tutto, anche le spese; la risposta mostra
  l'id da aggiungere).
- Riavviare il bot per caricare passi 2–9 e la categoria `AI`.
- Da dicembre non registrare piu gli accantonamenti mensili (condominio, bollo, tagliando,
  assicurazione): le quote maturano da sole e una riga con quelle parole verrebbe letta come
  pagamento dalla busta. Registrare solo i pagamenti veri.
  Una riga diventa pagamento di una busta solo se: busta attiva, riga con categoria, parola
  chiave a parola intera nel `Name`, data strettamente successiva alla data saldo (rettifiche e
  poker hanno precedenza).
- Ribasare in Notion le buste che il report segna "da ribasare" (dal mese dopo la scadenza), dopo
  il merge di `envelope-cycles` e la creazione della property `Chiusa il` (date) nel DB
  `Accantonamenti`, con la **nuova procedura** (i mesi passati restano fermi):
  1. sulla riga attuale della busta scrivere in `Chiusa il` la data del ribasamento (a fine
     giornata, dopo aver registrato i pagamenti del giorno);
  2. creare una riga nuova con lo stesso `Name`, `Data saldo iniziale` = quella data, `Saldo
     iniziale` = saldo della busta quel giorno (dal report), nuova `Scadenza` e `Importo previsto`
     (o `Quota manuale`), stesse `Parole chiave`, `Attivo` spuntato.
  Per chiudere una busta che non serve piu basta il passo 1; non togliere `Attivo` (la riga
  sparirebbe anche dai mesi passati). Non modificare `Saldo iniziale` o `Data saldo iniziale` di una
  riga gia usata: riscriverebbe la storia.
- Push dei commit successivi a quelli gia pushati (lo fa l'utente).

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
- Il bot carica la tassonomia all'avvio: nuove categorie Notion richiedono un riavvio per il
  salvataggio delle spese (i report aprono un gateway nuovo e le vedono subito; la riga di stato
  usa una cache di 10 minuti ma rilegge i titoli quando incontra un id sconosciuto).
- `StoredTx`, campi mancanti: `amount`/`date`/`url` `None`, `name` stringa vuota, relation tuple
  vuote, `unresolved_relations` dict vuoto.
