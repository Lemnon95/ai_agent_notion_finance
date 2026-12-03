# Checkpoint Di Lavoro

File di passaggio tra sessioni: **da qui si riparte**. Va aggiornato a fine sessione (stato,
prossimi passi, cosa aspetta l'utente). Le decisioni di dettaglio stanno in
[`financeguardian-design.md`](financeguardian-design.md) (prevalgono le sezioni "Architettura Del
Motore" e "Decisioni Del 2026-11-30" e quelle datate 2026-12-02); lo schema Notion in
[`notion-schema.md`](notion-schema.md).

**Ultimo aggiornamento:** 2026-12-03 (blocco `free-savings`: risparmi liberi in
`/accantonamenti`). Lo storico dettagliato di passi e blocchi fino al 2026-12-02 (run del worker,
finding di ogni review, misure) e nella versione precedente: `git show e6e24a1:docs/CHECKPOINT.md`.

## Dove Siamo

Progetto attivo: **FinanceGuardian**, motore deterministico di budget e regole dentro il bot
esistente. **Phase 1 completa** (passi 1–9, 2026-12-01) e **punti aperti 1–8 chiusi** il
2026-12-02 con sette blocchi, tutti in `main` e pushati, `make check` verde (1142 test), ognuno con
review Codex. Resta rinviata solo la relation `Accantonamento` compilata dall'LLM (punto 8); restano
i rischi residui accettati elencati sotto.

**2026-12-03, blocco `free-savings`**: `/accantonamenti` mostra dopo le buste i risparmi liberi
del conto centrale (saldo del conto fino a oggi − buste − bankroll, negativi contati zero), dal
brainstorming Sol + agente Claude approvato dall'utente. Regole in
[`financeguardian-design.md`](financeguardian-design.md#risparmi-liberi-sul-conto-centrale-2026-12-03).
Commit `2b3c054..` (test red, due run del worker DeepSeek, un fix dell'orchestratore, documenti),
`make check` verde (1204 test). Prova in sola lettura su Notion il 2026-12-03: saldo calcolato
uguale a `Current Balance`. Sezione `[free_savings]` gia aggiunta al TOML locale.
Review Codex High il 2026-12-03 pomeriggio: 6 P1 e 1 P2. Corretti tre P1 nella lettura del conto
(titoli dei conti presi dalla lettura appena fatta, non dalla cache; pagina del conto o righe con
property omesse = dati non validi; stessa riga in due pagine della paginazione = dati non validi).
Non corretti, rischi residui accettati dall'orchestratore e da rivedere con l'utente:
- un movimento registrato nei pochi secondi fra la lettura delle buste e quella del conto puo
  spostare per una volta i liberi (al comando successivo tornano giusti);
- `[free_savings]` non valida nel TOML blocca tutti i comandi come oggi ogni errore del TOML
  (stesso comportamento di `[envelopes]`);
- importi enormi (oltre ~10^28) perdono precisione; un conto con piu di due decimali puo mostrare
  la sottrazione arrotondata con 1 centesimo di differenza (P2).
La query delle buste (`query_transactions`) non controlla ancora le righe ripetute fra le pagine:
stesso rischio del P1 corretto qui, preesistente.

**Prossimo lavoro: studio della Phase 2** (sezione "Prossimi Passi").

## In Attesa Dall'Utente

- **Push di `main` e riavvio del bot**: senza riavvio mancano i risparmi liberi in
  `/accantonamenti` (2026-12-03), la correzione della macro del cibo
  fuori casa (commit `9ccc377`) e, se non gia riavviato dopo i blocchi del 2026-12-02,
  `/accantonamenti` e l'allowlist su tutti i messaggi. `TELEGRAM_ALLOWED_USER_IDS` e gia nel `.env`
  (2026-12-02).
- Da dicembre non registrare piu gli accantonamenti mensili (condominio, bollo, tagliando,
  assicurazione): le quote maturano da sole e una riga con quelle parole verrebbe letta come
  pagamento dalla busta. Registrare solo i pagamenti veri, **sempre con un nome**: una spesa senza
  nome non si collega a nessuna busta. Una riga diventa pagamento di una busta solo se: busta
  attiva, riga con categoria, parola chiave a parola intera nel `Name`, data strettamente successiva
  alla data saldo (rettifiche e poker hanno precedenza).
- **Ribasare** in Notion le buste che il report segna "da ribasare" (dal mese dopo la scadenza),
  con la procedura di [`notion-schema.md`](notion-schema.md#accantonamenti-buste-virtuali):
  1. sulla riga attuale della busta scrivere in `Chiusa il` la data del ribasamento (a fine
     giornata, dopo aver registrato i pagamenti del giorno);
  2. **dopo** il passo 1, leggere in `/report` del mese del ribasamento il saldo del ciclo vecchio
     (riga con 🔒 "chiusa il ..."). Non il saldo letto prima della chiusura (conta fino a fine mese)
     e non `/accantonamenti` (dal giorno di chiusura non mostra piu il ciclo vecchio);
  3. creare una riga nuova con lo stesso `Name`, `Data saldo iniziale` = la data di chiusura,
     `Saldo iniziale` = il saldo del passo 2, nuova `Scadenza` e `Importo previsto` (o `Quota
     manuale`), stesse `Parole chiave`, `Attivo` spuntato.
  I mesi **precedenti** a quello di chiusura non cambiano; il mese di chiusura mostra i due cicli e
  i movimenti successivi alla chiusura passano al ciclo nuovo. Per chiudere una busta che non serve
  piu basta il passo 1; non togliere `Attivo` (la riga sparirebbe anche dai mesi passati). Non
  modificare `Saldo iniziale` o `Data saldo iniziale` di una riga gia usata.

## Prossimi Passi

- Da decidere: controllo delle righe ripetute fra le pagine anche in `query_transactions` (stesso
  P1 corretto in `read_account`, preesistente).
- Proposta da decidere con l'utente: DB Notion "Istantanee" scritto dal bot su comando (data,
  saldo, buste, bankroll, liberi), per vedere i liberi in Notion e per la quadratura (design,
  sezione "Risparmi Liberi Sul Conto Centrale").

- **Studio della Phase 2** (chiesto dall'utente il 2026-12-02): aggiornare
  [`hosting-feasibility.md`](hosting-feasibility.md) (scelta AWS Lambda del 2026-11-11, pacchetto
  oltre 250 MB per litellm) e definire avvisi di rinnovo del DB `Subscriptions` e notifiche
  programmate con deduplica.
- Domande aperte del design (rimborsi, storage per Phase 2–3, schema del DB `Subscriptions`).
- Da decidere (dalla review `docs-points`): se una spesa senza nome debba sospendere il saldo delle
  buste; se aggiungere al report una riga per le riallocazioni fra buste e liberi (descritta nel
  design come proposta, non implementata).

## Decisioni Chiave (Sintesi)

1. **L'LLM etichetta al salvataggio, il motore legge le etichette.** Nessun LLM durante il
   calcolo del report. Le parole chiave in `[checks]` segnalano soltanto ("probabile poker non
   etichettato"), non cambiano il tipo.
2. **Limite di una categoria = property `Budget` della categoria `Outcome` in Notion.** Il TOML
   contiene solo conteggi, limiti su tag, esclusioni e obiettivi di risparmio.
3. **Tipi del ledger** con precedenza fissa (tabella in "Tipi Del Ledger E Precedenza" del design):
   `unclassified` per dati invalidi → `adjustment` → `poker` → `sinking` → `legacy` → `transfer` →
   `expense`/`income` → `unclassified`. Le righe `Risparmio` sono `legacy` anche con un account,
   salvo che un tipo precedente (rettifica, poker, busta) le prenda prima.
4. **Obiettivo di risparmio = flusso dei risparmi liberi** (entrate effettive − spese effettive −
   quote delle buste), valori nel TOML. Stipendio nel mese in cui arriva; interessi inclusi.
5. **Buste virtuali** per accantonamenti e bankroll poker: DB Notion `Accantonamenti`, lette se il
   TOML ha `[envelopes] database_id`. Ogni riga e un **ciclo**; ribasare = chiudere con `Chiusa il`
   e creare una riga nuova.
6. **Report onesto**: mai `OK` con dati mancanti in silenzio (`UNKNOWN` + motivo in
   `MonthReport.problem`). `OK` non vuol dire "tutte le righe nei totali": le righe del mese non
   valide restano fuori come anomalie visibili, le righe senza data hanno un conteggio separato
   (design, "Integrita Del Report").
7. **Accesso**: un solo controllo `access_guard` (gruppo `-1`) applica `TELEGRAM_ALLOWED_USER_IDS`
   a ogni update; lista vuota = bot chiuso; nuovi handler in gruppi `>= 0`.
8. **Configurazione personale fuori da git**: `config/finance_rules.toml` ignorato, committato solo
   `config/finance_rules.example.toml` con valori inventati.
9. **Cibo fuori casa** (2026-12-02): `Eating Out and Takeway` con macro `Wants`, salvo la mensa
   (`Needs`). Regola nel prompt e correzione deterministica dopo l'LLM
   (`fix_eating_out_macro` in `app/normalizer.py`). Le righe passate incoerenti restano come sono
   (scelta dell'utente).
10. **`StoredTx` sta in `app/analysis/records.py`** (re-export in `app/models.py`): il gateway
   importa da `analysis`, mai il contrario.

## Cosa C'e (Phase 1 E Blocchi Del 2026-12-02)

Una riga per parte; i dettagli nelle sezioni del design indicate e nello storico in git.

- **Passo 2, etichettatura**: categorie `Poker` e `Apparamento` nel prompt (`app/llm.py`),
  astensione del parser su poker e apparamento, hint `[checks] poker_hints`.
- **Passo 3, revisione storica**: `make review-labels` / `make review-labels-apply` (`CONFIRM=1`
  scrive). Controllo e scrittura sono due chiamate separate (Notion non ha scritture condizionali);
  regola d'uso: anteprima, approvazione e applicazione senza toccare Notion nel frattempo.
  Applicata il 2026-11-30, piu la rietichettatura degli accantonamenti in `Risparmio` (legacy);
  eccezioni scelte dall'utente nel file locale.
- **Passo 4, `app/analysis/`**: `records.py`, `ledger.py` (`classify`, `build_ledger`, anomalie,
  abbinamento dei trasferimenti).
- **Passo 5, regole**: `app/analysis/rules.py`, `app/finance_rules.py`,
  `NotionGateway.read_category_budgets`.
- **Passo 6, report**: `app/analysis/report.py` (`MonthReport`), `app/report_text.py`,
  `make month-check MONTH=YYYY-MM` (JSON con
  `PYTHONPATH=. .venv/bin/python scripts/month_check.py --month YYYY-MM --json`; uscita 2 se
  `UNKNOWN`).
- **Passo 7, `/budget` e `/report [AAAA-MM]`**: `app/month_report_service.py`, `app/budget_text.py`;
  gateway nuovo a ogni comando (chiuso alla fine), `block=False`, lavoro in `asyncio.to_thread`.
- **Passo 8, riga di stato** dopo una spesa effettiva che tocca una regola mensile
  (`app/analysis/status.py`, `app/status_line_service.py`); qualunque errore → nessun messaggio.
- **Passo 9, buste**: `app/analysis/envelopes.py`, `NotionGateway.read_envelopes`, tipo `sinking`,
  sezione "Buste:" del report.
- **`allowlist-all`**: `access_guard`, rifiuto breve in chat privata (con l'id se la lista e vuota),
  silenzio in gruppi, canali, Business e guest, callback rifiutate chiuse senza testo; rifiuti oltre
  `MAX_PENDING_REFUSALS` (20) scartati. Il bootstrap all'avvio legge comunque Notion.
- **`report-integrity`**: motivi `unreachable`, `invalid_data`, `incomplete_data`, `engine_error`;
  testi per canale nel design.
- **`transfer-atomic`**: se una scrittura dopo la prima fallisce il servizio **tenta** di cestinare
  le pagine create; se il cestino fallisce manda i link delle pagine note e blocca la stessa frase
  (in memoria) finche non si usa `/annulla` o si cestinano le pagine a mano. Esito incerto
  (`UncertainWriteError`: timeout, 5xx, risposta senza pagina) → messaggio "controlla Notion",
  nessun blocco. Messaggi modificati: nessuna spesa; `/annulla` suggerito solo se il messaggio e
  l'ultima registrazione annullabile, altrimenti correzione a mano; comandi e media in silenzio.
- **`status-speed`**: cache della riga di stato (`app/report_cache.py`, 600 s: schema, titoli,
  budget, buste; mai le transazioni), letture filtrate; misure storiche della riga delle regole
  circa 1 s a cache calda e 3–4 s a cache fredda. Spese recenti per chat (`app/recent_saves.py`, al
  massimo 50 per 5 minuti). Nessuna riga di stato che conta una spesa annullata.
- **`envelope-cycles`**: property `Chiusa il` (creata in Notion il 2026-12-02), cicli per busta.
- **`envelope-command`**: `/accantonamenti` (cicli in corso a oggi, quota del mese corrente
  inclusa, movimenti fino a oggi) e riga di stato "✉️ saldo dopo questo pagamento". Perimetri e
  differenze dal report nel design, sezione "Comando /accantonamenti E Saldo Nella Riga Di Stato".
- **`report-edge-cases`**: abbinamento dei trasferimenti con ricerca esatta fino a 10x10 gambe
  collegate (oltre, il migliore fra due greedy), righe "jolly" con relation non risolte, righe non
  valide fuori dal mese, `Name` vuoto, confini UTC, date e fusi malformati, relation troncata.

## Rischi Residui Accettati

Nessuno blocca l'uso. Raccolti dai blocchi e dalla review `docs-points` del 2026-12-02.

**Accesso e messaggi**
- Rifiuti oltre il limite di invii pendenti scartati (l'estraneo non riceve risposta).

**Salvataggio, trasferimenti e `/annulla`**
- Arresto del bot durante una scrittura puo lasciare una pagina senza rollback.
- Dopo un esito incerto nessun blocco: una riga potrebbe esistere in Notion senza che il bot ne
  abbia il link (l'utente e avvisato di controllare).
- `/annulla` di un trasferimento riuscito puo cestinare una riga e fallire sulla successiva:
  annullamento parziale finche non si riprova.
- Blocchi, spese recenti e bersagli di `/annulla` sono solo in memoria (si perdono al riavvio).
- Minori di `transfer-atomic` (conferma di `/annulla` su un piano incompleto senza la riga incerta,
  ripristino manuale fra controllo del cestino e nuovo salvataggio): storico in git.

**Riga di stato**
- Cache: dopo una modifica della struttura in Notion (colonna, categoria o conto rinominati o
  cestinati, budget, buste) la riga di stato puo usare la versione precedente fino alla scadenza
  della cache (10 minuti, rinnovata alla lettura successiva); `/budget`, `/report` e
  `/accantonamenti` vedono subito. Scadenza fra due letture: budget vecchi con titoli nuovi
  (raro).
- La riga delle **regole** usa la copia locale della spesa appena salvata (o di una recente, entro
  5 minuti) se la query del mese non la mostra: cestinata, privata della data o spostata oltre il
  giorno di margine nei secondi del calcolo. La riga delle **buste** invece rilegge per id.
- Modifica manuale della pagina in Notion nei secondi del calcolo.
- La riga della busta tace se c'e una riga non valida o non risolta in tutto il ciclo; per una
  spesa retrodatata mostra il saldo a oggi (include i movimenti successivi alla spesa).

**Report e buste**
- `OK` con righe del mese non valide (importo, XOR, categoria): fuori dai totali, come anomalie.
- Spesa **senza nome** con importo, data e categoria validi: non si collega a nessuna busta; il
  report la conta come spesa ordinaria (anomalia "nome mancante") e `/accantonamenti` mostra ✅
  senza quel pagamento. Da decidere se sospendere il saldo.
- Trasferimenti: con coppie uguali ai bordi del mese una gamba mancante puo essere coperta da una
  riga uguale del giorno di margine; oltre 10x10 gambe collegate l'abbinamento non e ottimo.
- Una relation troncata compare come "categoria o conto non riconosciuti"; righe senza nome che
  toccano solo una regola a tag disattivata restano anomalie; una data o un fuso malformati rendono
  il report "dati non validi" finche non si correggono.
- `/accantonamenti` e la sezione "Buste:" del report hanno perimetri diversi (cicli mostrati,
  controlli di integrita, righe future): vedi il design.
- `review_labels apply`: controllo e scrittura non atomici.

**Dati**
- Una riga di interessi di ottobre 2026 non registrata (buco accettato); 2 righe del 2023 non
  etichettate e alcune righe di accantonamento lasciate come spese per scelta dell'utente.
  Dettagli nel file locale.

## File Locale Privato

[`private/user-finance-context.md`](private/user-finance-context.md) (`docs/private/` e in
`.gitignore`) contiene le abitudini reali dell'utente, le osservazioni sui dati e i valori reali
delle regole. Serve per verificare casi storici, scrivere il TOML reale, confrontare `month_check` e
inizializzare o ribasare le buste. Se manca (altro clone), procedere con il resto e chiedere
all'utente solo quando serve.

## Problemi Noti

- **Fixture esistenti con dati reali**: in `tests/fixtures/transaction_regressions.json` (dal
  commit `e224745`, luglio 2026) molti casi derivano da righe Notion reali (testi, importi, date,
  conti). Il 2026-11-30 l'utente ha deciso di **lasciarle cosi** (niente riscrittura ne pulizia
  della storia); sono tracciate, quindi arrivano anche nelle copie per la review Codex. Le
  **nuove** fixture devono essere sintetiche.

## Domande Ancora Aperte

Elenco in [`financeguardian-design.md`](financeguardian-design.md#domande-aperte): rimborsi
(riducono la categoria o restano entrate), hosting, storage per Phase 2–3, schema del DB
`Subscriptions`.

## Note Operative Per Agenti

- **Niente importi reali ne abitudini personali** in repo, commit o fixture: vanno in
  `docs/private/` o nel TOML ignorato. Gli esempi usano numeri inventati.
- **Lettura Notion per analisi**: `NotionGateway` da uno snippet lanciato con `.venv/bin/python`
  dalla root (carica `.env` da solo). Solo letture salvo richiesta esplicita; non stampare importi
  se non servono.
- **Scritture Notion**: solo su richiesta esplicita. Prima controllare che la pagina non esista
  gia (query `title equals`).
- **Orchestrazione e review**: [`orchestration.md`](orchestration.md),
  [`codex-review.md`](codex-review.md) (da WSL `scripts/codex_review_wsl.sh <blocco>`; ogni lancio
  cancella prima il rapporto precedente dello stesso blocco).
- **Worktree degli agenti** (`.claude/worktrees/`): non hanno `.venv`; usare il Python della
  `.venv` del repo principale (dal worktree: `../../../.venv/bin/python -m pytest`, idem `mypy`,
  `ruff`, `black`).
- Il bot carica la tassonomia all'avvio: nuove categorie Notion richiedono un riavvio per il
  salvataggio delle spese (i report aprono un gateway nuovo e le vedono subito; la riga di stato
  usa la cache ma rilegge i titoli quando incontra un id sconosciuto).
- `StoredTx`, campi mancanti: `amount`/`date`/`url` `None`, `name` stringa vuota, relation tuple
  vuote, `unresolved_relations` dict vuoto.
