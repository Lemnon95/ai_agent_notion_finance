# Checkpoint Di Lavoro

File di passaggio tra sessioni: **da qui si riparte**. Va aggiornato a fine sessione (stato,
prossimi passi, cosa aspetta l'utente). Le decisioni di dettaglio non stanno qui ma in
[`financeguardian-design.md`](financeguardian-design.md); lo schema e le convenzioni dei dati
Notion in [`notion-schema.md`](notion-schema.md).

**Ultimo aggiornamento:** 2026-11-30

Le abitudini reali dell'utente e le osservazioni sui dati Notion stanno nel file **locale, non
committato** [`private/user-finance-context.md`](private/user-finance-context.md) (`docs/private/`
e in `.gitignore`). Leggilo se esiste; se manca (altro clone), chiedi all'utente.

## Dove Siamo

Progetto attivo: **FinanceGuardian**, motore deterministico di budget e regole dentro il bot
esistente. Phase 1, task 1 fatto; le domande che bloccavano il task 2 sono chiuse.

Fatto il 2026-11-30:

- `NotionGateway.query_transactions(start, end, *, include_undated=False) -> list[StoredTx]`
  (commit `9752739`): lettura paginata, ordinamento deterministico, `Decimal`, date
  `Europe/Rome`, relation risolte in titoli, id non risolti in `unresolved_relations`.
- Design rivisto e committato (`579918d`, `acf616b`): budget da Notion, buste virtuali, categorie
  `Poker` e `Apparamento`, vecchio sistema `Risparmio` legacy.
- Creati in Notion (dall'agente, su richiesta dell'utente): categorie `Poker` e `Apparamento` sia
  in `Outcome` sia in `Income`.
- Pulizia: rimosse branch gia unite, worktree agente rimosso, `.claude/worktrees/` in
  `.gitignore`.

## Decisioni Chiave (Sintesi)

Dettagli e motivazioni in [`financeguardian-design.md`](financeguardian-design.md).

1. **L'LLM etichetta al salvataggio, il motore legge le etichette.** Nessun LLM durante il
   calcolo del report. Le parole chiave sul `Name` servono solo come controllo ("probabile poker
   non etichettato"), non come classificazione.
2. **Limiti di spesa = property `Budget` sulle categorie `Outcome` in Notion.** Il TOML aggiunge
   solo conteggi (delivery, barbiere), tag (DeepSeek, delivery), esclusioni (piano telefonico da
   `Subscriptions`). Niente regole su piu categorie. `Wants`/`Needs` ignorate.
3. **Buste virtuali** per accantonamenti e bankroll poker dentro il conto centrale: nuovo DB Notion
   `Accantonamenti` (non ancora creato), quote maturate dal motore senza righe finte, pagamenti
   collegati di tipo `sinking`, ribasamento come unica operazione di ciclo di vita.
4. **Obiettivo di risparmio (420 €/mese) = flusso dei risparmi liberi**: entrate effettive − spese
   effettive − quote delle buste. Stipendio nel mese in cui arriva; interessi inclusi.
5. **Tipi del ledger**: `expense`, `income`, `transfer`, `poker`, `adjustment` (categoria
   `Apparamento`), `sinking`, `legacy` (vecchio `Risparmio`), `unclassified`. Ogni riga ha un solo
   tipo.
6. **`StoredTx` va spostato in `app/analysis/`** (es. `records.py`) al task 2: il motore resta puro,
   il gateway importa da `analysis` e mai il contrario.
7. Righe senza data: anomalia nel report, mai scartate.

## Prossimi Passi (In Ordine)

1. **Prompt LLM** (`app/llm.py`, `_build_system_prompt()`): istruzioni per `Poker` (depositi e
   prelievi dai siti di poker, tornei) e `Apparamento` (allineamento di Notion al saldo reale di
   un conto; mai `Casa`/`Needs`). Aggiungere casi ai test in `tests/test_llm.py` e, se serve, a
   `smoke_llm_batch`. Le categorie sono gia nella tassonomia dinamica: niente enum da toccare.
2. **Script di revisione delle righe storiche** (`scripts/`, target `make`): l'LLM propone
   l'etichetta per righe poker, apparamenti e senza categoria; output come lista da rivedere;
   scrittura in Notion **solo dopo conferma esplicita dell'utente** e solo per le righe approvate.
3. **Task 2 – `app/analysis/`**: spostare `StoredTx`, scrivere l'assegnazione del tipo
   (`ledger.py`) con fixture sintetica e test di partizione (invarianti nel design).
4. Task 3–6 del piano: regole + TOML, `scripts/month_check.py`, `/budget` e `/report`, riga di
   stato dopo ogni salvataggio. Poi il modello delle buste.

## In Attesa Dall'Utente

- Impostare in Notion il `Budget` di `Casa`, `Vestiario`, `Subscriptions` (opzione "a": limiti per
  singola categoria).
- Riavviare il bot se acceso, per caricare le nuove categorie `Poker` e `Apparamento`.
- Creare (o far creare con conferma) il DB `Accantonamenti` quando si arriva alle buste; da dove
  copiare i saldi iniziali e indicato nel file locale.
- Verificare un dato mancante sugli interessi (dettaglio nel file locale).

## Domande Ancora Aperte

Elenco completo in [`financeguardian-design.md`](financeguardian-design.md#domande-aperte):
rimborsi (riducono la categoria o restano entrate), hosting, storage per Phase 2–3, schema del DB
`Subscriptions`, eventuali nuove categorie Notion.

## Note Operative Per Agenti

- **Niente importi reali** in repo, commit o fixture (vedi memoria utente). Anche le abitudini
  finanziarie reali (conti usati, siti, nomi di righe) vanno in `docs/private/`, non nei file
  committati. Gli esempi usano numeri inventati.
- **Lettura Notion per analisi**: si puo usare `NotionGateway` da uno snippet Python lanciato con
  `.venv/bin/python` dalla root del repo (carica `.env` senza leggerlo a mano). Solo letture salvo
  richiesta esplicita; non stampare importi se non servono.
- **Scritture Notion** (creare categorie, correggere righe): solo su richiesta esplicita. Prima
  controllare che la pagina non esista gia (query `title equals`).
- **Worktree degli agenti** (`.claude/worktrees/`): non hanno `.venv`; i controlli si lanciano con
  il Python della `.venv` del repo principale (dal worktree: `../../../.venv/bin/python -m pytest`,
  idem `mypy`, `ruff`, `black`).
- Il bot carica la tassonomia all'avvio: nuove categorie Notion richiedono un riavvio.
