# Orchestrazione Degli Agenti

Come si divide il lavoro fra Claude Code, il worker DeepSeek e Codex, con il minimo costo.
Concordato con l'utente il 2026-11-30, sul modello di un altro progetto dell'utente, alleggerito
perche questo e un bot personale.

## Ruoli E Costi

| Ruolo | Strumento | Costo | Fa |
|---|---|---|---|
| Orchestratore | Claude Code | abbonamento (quota) | specifiche, brief, test, verifiche, documenti, operazioni Notion, fix fino a circa 30 righe |
| Worker | DeepSeek Flash via OpenCode, agente `nf-implementer` | API a consumo (centesimi per run) | blocchi di codice piu ampi, su brief |
| Revisore | Codex Sol 6.2 High | abbonamento (quota separata) | review indipendente in sola lettura, solo per blocchi a rischio |

Principio: la quota Claude e la risorsa scarsa. Claude ragiona e verifica; il codice lungo lo
scrive DeepSeek; Codex controlla solo dove un errore costa caro.

## Quando Delegare

- **Claude fa da se**: documentazione, prompt, fix e funzioni piccole (circa 30 righe), correzioni
  dopo un run del worker o una review, operazioni Notion su richiesta dell'utente.
- **Worker DeepSeek**: tutto il resto. Un risultato verificabile per run, circa quattro file
  modificabili, file e simboli da leggere indicati nel brief. Escalation a `deepseek/deepseek-v4-pro`
  solo motivata e approvata dall'utente.
- **Review Codex** ([procedura](codex-review.md)): blocchi che scrivono su Notion (script di
  revisione storica, `update_categories`) o che calcolano i conti (ledger, regole, buste,
  `month_check`). Una passata; ricontrollo solo per finding gravi. Niente review per prompt, UX e
  documenti, salvo richiesta dell'utente.
- **Regola di arresto**: dopo due cicli falliti sullo stesso problema (worker o Claude) fermarsi
  e avvisare l'utente.

## Test Prima Del Codice

- I test si scrivono **prima** dell'implementazione e devono fallire sul codice attuale per il
  motivo atteso. Commit separato "... (red)".
- Codice del worker: i test li scrive Claude; il worker non crea ne modifica file in `tests/`
  (divieto tecnico nella definizione dell'agente). Se un test gli sembra sbagliato lo segnala.
- Codice di Claude: per i fix piccoli i test li scrive Claude stesso (scelta dell'utente del
  2026-11-30, per costo); per i blocchi a rischio la review Codex fa da controllo indipendente.
- Dopo il worker: `git diff --name-only <HEAD prima del worker> -- tests` (con il worker non
  ancora committato: `git diff --name-only -- tests` e `git status --short -- tests`) deve essere
  vuoto. Se l'orchestratore corregge i propri test, lo fa in un commit separato, cosi la
  provenienza resta chiara.

## Ciclo Di Un Blocco

1. Branch `feat/<blocco>` da `main`.
2. Test red (commit), poi la parte di Claude se c'e (commit).
3. Brief in `.tmp/<blocco>-brief.md` dal modello sotto.
4. Run del worker, in background:

   ```bash
   opencode run --agent nf-implementer --model deepseek/deepseek-flash --format json \
     --file .tmp/<blocco>-brief.md "Esegui il brief allegato." \
     > .tmp/<blocco>-worker.jsonl 2> .tmp/<blocco>-worker.err
   ```

5. Controllo: niente test toccati, lettura del diff e del rapporto `.tmp/<blocco>-report.md`,
   `make check`. Per ogni run annotare nel checkpoint passi, file toccati ed esito, finche il
   worker non e collaudato.
6. Review Codex se il blocco e a rischio.
7. Commit, aggiornamento di [`CHECKPOINT.md`](CHECKPOINT.md). Merge in `main` e push solo su
   richiesta dell'utente.

`.tmp/` e ignorato da git ed e solo area di lavoro: nessun documento committato lo cita come
prova.

## Worker: Installazione E Agente

- OpenCode 2.x **dentro WSL** (`~/.opencode/bin/opencode`), non quello di Windows: lavora
  direttamente sul repository e sulla sua `.venv`. Installazione e chiave DeepSeek le fa
  l'utente:

  ```bash
  curl -fsSL https://opencode.ai/v2/install | bash -s -- --version 2.2.5
  ~/.opencode/bin/opencode auth login   # provider DeepSeek, incollare la chiave API
  ```
- Agente `nf-implementer` in `~/.config/opencode/agents/nf-implementer.md` (fuori dal repository,
  si modifica solo con l'ok dell'utente; deve iniziare con `---` senza BOM). Permessi: lettura e
  modifica nel progetto; vietati `.env`, `docs/private/`, `config/finance_rules.toml`, `.git/`,
  `tests/`, `requirements*`, file degli agenti; nessuna rete, subagente o cartella esterna; 80
  passi.
- Comandi consentiti, uno alla volta: `.venv/bin/python -m pytest`, `-m ruff check`, `-m black`,
  `-m mypy`. Diversamente dall'altro progetto il worker puo lanciare i test: corregge da solo i
  propri errori e risparmia iterazioni di Claude.
- Prima del primo run di una sessione: `opencode debug agents` per verificare che i permessi
  siano caricati.

## Modello: Brief Per Il Worker

```markdown
# Brief <blocco> — <risultato in una riga>

Repository ai_agent_notion_finance, branch `feat/<blocco>` (HEAD `<sha>`). Non sei solo nel
repository: preserva le modifiche altrui, niente reset, checkout o riscritture estese.

## Regola di prodotto
<2–5 frasi e riferimento a docs/financeguardian-design.md, sezione.>

## Situazione attuale
<Cosa fa oggi il codice: file, funzione, circa riga.>

## Compito
1. <Passo verificabile, con file e tipi coinvolti.>

## Test
<Test gia scritti, in sola lettura: file e nomi. Oggi falliscono; devono passare.>

## File
<Elenco esplicito. Altri file solo se servono: elencali nel rapporto.>

## Esclusioni
<Aree da non toccare.> Nessuna dipendenza nuova. Nessuna chiamata reale a Notion, Telegram o LLM.
Nessun test creato o modificato. Nessun commit.

## Rapporto
Crea `.tmp/<blocco>-report.md` all'avvio e aggiornalo dopo ogni modifica coerente. Alla fine: file
modificati, scelte, ambiguita, rischi, test che ritieni sbagliati. Comandi consentiti, esattamente:
<elenco>. Se serve allargare il perimetro o lo stesso errore si ripete, aggiorna il rapporto e
fermati.
```

## Sotto-Orchestratori Per Passo

Per lavori lunghi l'orchestratore principale puo delegare un passo intero a un sotto-agente
Claude che ripete questo ciclo (test, worker, review, correzioni) e riporta. Regole e formato del
rapporto: [`suborchestration.md`](suborchestration.md). I passi si lanciano **uno alla volta**
(toccano gli stessi file); il merge lo fa l'orchestratore principale dopo la sua verifica.

Quando la quota Claude scarseggia, il sotto-orchestratore puo essere Codex Sol 6.2 Medium (CLI
Linux in WSL), con la review High lanciata dall'orchestratore principale fra due fasi:
[`codex-suborchestration.md`](codex-suborchestration.md). La review tutta in WSL
(`scripts/codex_review_wsl.sh`, stessa copia senza file ignorati) e un'alternativa piu veloce a
`scripts/codex_review.sh` anche per i sotto-agenti Claude.

## Lezioni Apprese (Phase 1, 2026-11-30/12-01)

- **Costi**: 14 run del worker, circa 0,25 $ in tutto (0,01–0,03 $ per run, 14–42 passi). Il
  costo vero e la quota Claude e Codex: brief precisi e un risultato verificabile per run.
- **`make check` in pipeline**: con `| grep` serve `set -o pipefail` e controllare
  `${PIPESTATUS[0]}`, altrimenti un fallimento sembra un successo.
- **mypy strict sui test**: un `# type: ignore` inutile e un errore; i test scritti
  dall'orchestratore vanno passati a `mypy` prima del commit red.
- **Test toccati nel commit del worker**: capita che l'orchestratore corregga la tipizzazione dei
  propri test prima del commit; si controlla sempre il diff (`git diff <red> <feat> -- tests`) e si
  accettano solo annotazioni, mai asserzioni.
- **Review Codex**: in media 2–7 P1 al primo giro su blocchi che toccano soldi o Notion, quasi
  sempre fondati (letture parziali → `OK`, privacy, doppi conteggi, contesto `Decimal`). Dopo il
  ricontrollo ci si ferma: le correzioni residue banali le fa l'orchestratore, il resto diventa
  punto aperto nel checkpoint.
- **`scripts/codex_review.sh`**: la copia del `.jsonl` dal disco Windows puo fallire (permessi):
  se il rapporto `.md` esiste, copiarlo a mano; l'uscita 1 dello script non implica review fallita.
- **Limite d'uso di Claude**: un sotto-agente fermato dal limite riprende col suo contesto
  (messaggio all'agente) dopo il reset; prima di riprenderlo verificare lo stato del repository.
- **File per l'utente**: proposte da approvare in linguaggio semplice, raggruppate, con le sole
  decisioni da prendere in evidenza (un primo elenco tecnico non era comprensibile).

## Lezioni Apprese (Punti Aperti, 2026-12-02)

- Sette blocchi in sequenza, un sotto-agente Claude ciascuno: 9 run del worker, circa 0,24 $.
  Le review Codex al primo giro hanno trovato da 0 a 4 P1 (zero solo per `allowlist-all`), quasi
  tutti fondati.
- **Limite d'uso di Codex**: se la review non parte, il blocco puo andare in `main` con
  `make check` verde e la review si fa dopo, sull'intervallo di commit; le correzioni si fanno in
  un worktree separato (`git worktree add .tmp/wt-main main`, symlink `.venv` verso quello del
  repo) mentre il blocco successivo lavora nella cartella principale. Il finding che tocca la
  stessa zona del blocco in corso va a quel blocco.
- La review tutta in WSL (`scripts/codex_review_wsl.sh`) e piu veloce di quella con la copia su
  Windows: usata per tutti i blocchi del 2026-12-02.


## Lezioni Apprese (Risparmi Liberi, 2026-12-03)

- Un run del worker e rimasto fermo 80 minuti senza un solo evento (`.jsonl` vuoto, nessun file
  toccato); rilanciato identico e finito in pochi minuti. Lanciare il worker con un limite,
  `timeout 1500 opencode run ...`, e controllare dopo pochi minuti che il `.jsonl` cresca.
- Limite d'uso di Codex esaurito a meta giornata: il blocco e andato in `main` con `make check`
  verde e una prova in sola lettura su Notion; la review si fa dopo, sull'intervallo di commit.
