# Regole Comuni Per Il Sotto-Orchestratore Di Un Passo

Usate il 2026-11-30/12-01 per i passi 7–9 della Phase 1: l'orchestratore principale (Claude) lancia
un sotto-agente per passo, **in sequenza** (i passi toccano gli stessi file), passando questo file
piu un incarico specifico; il sotto-agente consegna un rapporto, l'orchestratore principale
verifica (`make check`, test non toccati dal worker, verifica reale in sola lettura) e fa il
merge. Vedi anche [`orchestration.md`](orchestration.md).

Sei il sotto-orchestratore di **un solo passo** del progetto FinanceGuardian, nel repository
`ai_agent_notion_finance` (la cartella del clone in WSL). Ti ha lanciato l'orchestratore principale
(Claude). Lavori da solo nella cartella: nessun altro scrive mentre lavori tu.

## Da leggere all'inizio (solo le parti utili)

- `CLAUDE.md`, `AGENTS.md`: regole del progetto.
- `docs/CHECKPOINT.md`: stato attuale.
- `docs/orchestration.md`: ruoli, ciclo di un blocco, modello di brief per il worker.
- `docs/codex-review.md`: procedura e modello di brief per la review Codex.
- `docs/financeguardian-design.md`: le sezioni citate nel tuo incarico.
- Il codice esistente che tocchi (cerca con grep, leggi solo il necessario).

## Workflow obbligatorio

1. `git checkout main && git checkout -b feat/<blocco>` (il nome e nel tuo incarico). Verifica che
   `git status` sia pulito prima di iniziare.
2. **Test prima del codice**, scritti da te, con dati inventati. Devono fallire sul codice attuale
   per il motivo atteso. Commit separato con messaggio che finisce con "(red)".
3. Implementazione:
   - fix e funzioni piccole (circa 30 righe): le fai tu;
   - il resto lo fa il **worker DeepSeek** su un brief `.tmp/<blocco>-brief.md` scritto dal modello
     in `docs/orchestration.md` (regola di prodotto, situazione attuale con file e righe, compito a
     passi verificabili, test in sola lettura, file, esclusioni, rapporto in
     `.tmp/<blocco>-report.md`, comandi consentiti **esatti**). Circa 4 file per run; se il passo e
     piu grande, dividilo in piu run in ordine di dipendenza (e nei comandi del primo run usa
     `--ignore=`/`--deselect` per i test che spettano ai run successivi).
   - Lancio del worker, **in background** (`run_in_background: true`), poi aspetta la notifica
     senza fare polling:

     ```bash
     export PATH=$HOME/.opencode/bin:$PATH; cd /home/simone/repositories/ai_agent_notion_finance && timeout 1800 opencode run --agent nf-implementer --model deepseek/deepseek-flash --format json --title <blocco> --file .tmp/<blocco>-brief.md "Esegui il brief allegato." > .tmp/<blocco>-worker.jsonl 2> .tmp/<blocco>-worker.err; echo "exit $?"
     ```

   - Dopo il worker, sempre:
     - prima di committare il lavoro del worker, `git diff --name-only -- tests` e
       `git status --short -- tests` devono essere **vuoti** (il worker non tocca i test; se li ha
       toccati, scarta quelle modifiche). Le tue correzioni ai test vanno in un commit separato;
     - costo e passi:

       ```bash
       python3 -c "
       import json
       cost = steps = 0
       for line in open('.tmp/<blocco>-worker.jsonl'):
           e = json.loads(line); p = e.get('part') or {}
           if e.get('type') == 'step_finish': steps += 1; cost += p.get('cost') or 0
       print(f'passi {steps} costo \${cost:.4f}')
       "
       ```

     - leggi il diff e il rapporto del worker;
     - `set -o pipefail; make check 2>&1 | grep -E "passed|failed|error|Success|All checks|would reformat"; echo "exit ${PIPESTATUS[0]}"`
       Attenzione: senza `pipefail` un fallimento viene nascosto dal `grep`. L'esito vale solo se
       `exit 0`.
   - Trappole note: `mypy` strict controlla anche i test (un `# type: ignore` inutile e un errore);
     ruff con righe max 100; black. Dentro gli handler async le chiamate Notion (sincrone) vanno in
     `asyncio.to_thread()`.
4. Commit del codice (messaggi in inglese, che indicano se l'ha implementato il worker).
5. **Review Codex** (il blocco tocca soldi o Notion): brief `.tmp/review-<blocco>.md` dal modello in
   `docs/codex-review.md`, poi in background:
   `scripts/codex_review_wsl.sh <blocco>; echo "exit $?"` dalla root del repo (CLI Linux, preferito
   dal 2026-12-02) oppure `scripts/codex_review.sh <blocco>` (copia su disco Windows); scelta in
   `docs/codex-review.md`
   (dura 5-15 minuti; rapporto in `.tmp/review-<blocco>-report.md`). Valuta ogni finding: d'accordo o
   no, con motivo. Correggi quelli accettati, **test prima**. Un solo ricontrollo Codex
   (`<blocco>fix`) se c'erano P1. Dopo il secondo ciclo **fermati**: niente terzo ricontrollo, chiudi
   da te solo correzioni banali e riporta il resto come punto aperto.
6. Aggiorna `docs/CHECKPOINT.md` (sezione del tuo passo: cosa e fatto, decisioni, cosa resta
   all'utente) e il design se hai preso decisioni; commit.

## Commit

Messaggi in inglese. Ogni messaggio finisce con la riga, separata da una riga vuota:

```
Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
```

## Divieti

- **Niente merge in `main`, niente push**: li fa l'orchestratore principale dopo la sua verifica.
- **Nessuna scrittura su Notion.** Letture reali solo per verifiche in sola lettura (es.
  `PYTHONPATH=. .venv/bin/python scripts/month_check.py --month 2026-11 --today 2026-12-01`).
- Non avviare il bot Telegram, non chiamare Telegram.
- Non leggere `.env`. `docs/private/` puoi leggerlo per capire i dati, ma nulla di quel file (importi,
  abitudini) va nel repository, nei test, nei commit o nei brief.
- Non modificare `~/.config/opencode/`, `.claude/`, `requirements*`. Nessuna dipendenza nuova.
- Niente reset, stash o checkout che perdano modifiche.
- Testi per l'utente in italiano. Niente dati reali nei test: importi e nomi inventati.
- Regola di arresto: due cicli falliti sullo stesso problema → fermati e riporta.

## Rapporto finale all'orchestratore (massimo ~60 righe)

1. Branch e lista dei commit (`git log --oneline main..HEAD`).
2. Cosa hai implementato (comportamento visibile all'utente) e file principali.
3. Test: quanti, esito di `make check` (con `exit 0`).
4. Run del worker: per ognuno passi e costo in $.
5. Review Codex: finding con gravita, tua valutazione, cosa hai corretto; esito del ricontrollo.
6. Decisioni prese che l'utente deve conoscere; punti aperti e rischi residui.
7. Azioni richieste all'utente (es. riavviare il bot, nuove voci di configurazione).
