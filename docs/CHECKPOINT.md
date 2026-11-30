# Checkpoint Di Lavoro

File di passaggio tra sessioni: **da qui si riparte**. Va aggiornato a fine sessione (stato,
prossimi passi, cosa aspetta l'utente). Le decisioni di dettaglio stanno in
[`financeguardian-design.md`](financeguardian-design.md) (prevalgono le sezioni "Architettura Del
Motore" e "Decisioni Del 2026-11-30"); lo schema Notion in [`notion-schema.md`](notion-schema.md).

**Ultimo aggiornamento:** 2026-11-30 (dopo la review Codex dei documenti)

## Dove Siamo

Progetto attivo: **FinanceGuardian**, motore deterministico di budget e regole dentro il bot
esistente. Phase 1: passo 1 fatto, nessuna domanda aperta blocca i passi successivi.

Fatto il 2026-11-30:

- `NotionGateway.query_transactions(start, end, *, include_undated=False) -> list[StoredTx]`
  (commit `0630c33`): lettura paginata, ordinamento deterministico, `Decimal`, date
  `Europe/Rome`, relation risolte in titoli, id non risolti in `unresolved_relations`.
- Design rivisto (budget da Notion, buste virtuali, categorie `Poker` e `Apparamento`, tabella di
  precedenza dei tipi, vecchio sistema `Risparmio` legacy). Per i commit: `git log -- docs/`.
- Creati in Notion (dall'agente, su richiesta dell'utente): categorie `Poker` e `Apparamento` sia
  in `Outcome` sia in `Income`.
- Procedura di review indipendente con Codex: [`codex-review.md`](codex-review.md).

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
5. **Buste virtuali** per accantonamenti e bankroll poker: DB Notion `Accantonamenti` non ancora
   creato; si implementano per ultime nella Phase 1.
6. **Configurazione personale fuori da git**: `config/finance_rules.toml` ignorato, committato solo
   `config/finance_rules.example.toml` con valori inventati.
7. **`StoredTx` va in `app/analysis/records.py`** al passo 4: il gateway importa da `analysis`,
   mai il contrario.

## Prossimi Passi (In Ordine)

Numerazione del "Piano Incrementale" nel design.

**Passo 2 – Etichettatura al salvataggio** (si fa offline, senza Notion reale e senza file
privato):

- `app/llm.py`, `_build_system_prompt()`: `Poker` per depositi e prelievi sui siti di poker e
  tornei (in uscita `Outcome = Poker`, in entrata `Income = Poker`); `Apparamento` per
  l'allineamento di Notion al saldo reale di un conto, mai `Casa`/`Needs`.
- `app/rule_parser.py`: oggi un testo come "prelievo dal sito di poker 20 euro hype" viene
  riconosciuto come prelievo contanti (trasferimento verso `Contanti`, `_parse_transfer`) e non
  arriva mai all'LLM. Il parser deve astenersi (restituire `None`) quando il testo contiene "poker"
  o "apparament", e quando contiene le parole di `[checks] poker_hints` se il TOML esiste.
- Apparamento senza direzione ("apparamento hype 5 euro"): non salvare, chiedere se i soldi sono
  entrati o usciti, come gia succede quando manca l'account. "+5", "-5", "entrati", "usciti"
  bastano.
- Test con tassonomia finta su `FinanceService.process_text()` (non solo sul prompt), in entrambe
  le modalita `RULE_PARSER_MODE` (`conservative`, `balanced`), per: deposito poker, prelievo dal
  sito, apparamento in entrata, in uscita e senza direzione.

**Passo 3 – Script di revisione delle righe storiche** (legge Notion reale; il file privato aiuta
a riconoscere i casi):

- Candidate: righe con "poker"/"apparament" o parole di `[checks]` nel `Name` e senza la categoria
  corrispondente, piu le righe senza categoria.
- Anteprima per `page_id`: `Name`, data, lato (uscita/entrata), categorie prima e dopo, esito
  `proposta` o `incerto`. Proposta dell'LLM sulla sola riga, nessun importo nel prompt se non serve.
- Regola di sostituzione: `Poker`/`Apparamento` **sostituiscono tutte** le categorie dello stesso
  lato; l'altro lato resta vuoto (XOR). Le righe senza categoria ricevono la proposta sul lato
  indicato dall'LLM.
- Scrittura con un nuovo `NotionGateway.update_categories(page_id, ...)` (non `save_transaction`,
  che crea pagine), solo per le righe **approvate dall'utente** e ancora uguali all'anteprima
  (confronto di `last_edited_time`).
- Target `make` e formato dell'anteprima: scelta implementativa.

**Passo 4 – `app/analysis/`**: `records.py` (`StoredTx` spostato), `ledger.py` con la tabella di
precedenza, anomalie, test di partizione con fixture sintetica (invarianti nel design).

**Passi 5–9**: regole e TOML, `scripts/month_check.py`, `/budget` e `/report`, riga di stato dopo
ogni salvataggio, buste virtuali.

## File Locale Privato

[`private/user-finance-context.md`](private/user-finance-context.md) (`docs/private/` e in
`.gitignore`) contiene le abitudini reali dell'utente, le osservazioni sui dati e i valori reali
delle regole. **Non serve per il passo 2 ne per il codice del passo 4.** Serve per: verificare i
casi storici (passo 3), scrivere il TOML reale (passo 5), confrontare `month_check` (passo 6) e
inizializzare le buste (passo 9). Se manca (altro clone), procedere con i passi che non lo
richiedono e chiedere all'utente solo quando si arriva a uno di quelli.

## In Attesa Dall'Utente

- Impostare in Notion il `Budget` di `Casa`, `Vestiario`, `Subscriptions` (serve al passo 5).
- Riavviare il bot se acceso, per caricare `Poker` e `Apparamento` (serve prima di usarlo con il
  passo 2).
- Decidere come sistemare le fixture `tests/fixtures/transaction_regressions.json`: molte
  derivano da righe Notion reali (vedi sotto).
- Verificare un dato mancante sugli interessi (dettaglio nel file locale; serve al passo 6).
- Creare (o far creare con conferma) il DB `Accantonamenti` (serve al passo 9).

## Problemi Noti

- **Fixture con dati reali**: in `tests/fixtures/transaction_regressions.json` (dal commit
  `e224745`, luglio 2026) 20 casi su 50 hanno il testo identico a un `Name` Notion reale e 9
  coincidono per importo e conto. Vanno resi sintetici preservando cio che testano (formati di
  importo, date, refusi, trasferimenti). Decisione dell'utente in attesa.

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
