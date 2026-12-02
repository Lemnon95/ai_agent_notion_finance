# Review Indipendente Con Codex

Procedura per far rivedere un lavoro (codice, design, documenti) da **Codex Sol 6.2 High**
(`gpt-6.2-sol`, ragionamento alto), quando l'utente chiede un revisore indipendente. Codex gira in
**sola lettura**: non modifica il repository.

## Prerequisiti

- App Codex installata su Windows: la CLI e inclusa nell'app, nessuna installazione separata. Da
  WSL `codex` **non** e nel `PATH`; `scripts/codex_review.ps1` ricava ogni volta il percorso di
  `codex.exe` dal pacchetto `OpenAI.Codex` (cambia a ogni aggiornamento dell'app).
- Il sandbox di `codex.exe` **non legge il filesystem WSL** (`\\wsl.localhost\...`: "Accesso
  negato"), e `-o` rifiuta percorsi WSL ("reparse point"). Per questo `scripts/codex_review.sh`
  prepara una **copia del repo su disco Windows** (`%TEMP%\codex-review-<blocco>`): `git clone`
  piu le modifiche non committate non ignorate. `.env`, `docs/private/` e `.tmp/` restano fuori
  per costruzione.

## Passi

1. Scrivere il brief in `.tmp/review-<blocco>.md` (`.tmp/` e in `.gitignore`), con il modello
   sotto. Dire nel brief che Codex lavora su una copia senza `.env` e `docs/private/`.
2. Lanciare da WSL, dalla root del repository, **in background** (dura diversi minuti; la copia su
   `/mnt/c` e lenta):

   ```bash
   scripts/codex_review.sh <blocco>
   ```

   Il wrapper chiama `scripts/codex_review.ps1 -Name <blocco> -Repo <copia>`, che esegue
   `codex exec -C <copia> -m gpt-6.2-sol -c model_reasoning_effort="high" -s read-only --json -o
   <rapporto>` con stdin chiuso. Non lanciare il `.ps1` direttamente.
3. Risultati in `.tmp/review-<blocco>-report.md` (rapporto finale) e `.tmp/review-<blocco>.jsonl`
   (eventi, per diagnosi). Se il rapporto manca o dice che non ha potuto leggere i file, guardare
   gli eventi `command_execution` nel `.jsonl`.
4. Riportare all'utente i finding con la propria valutazione (d'accordo / non d'accordo e perche);
   correggere solo cio che l'utente approva. Ricontrollo con Codex solo per finding gravi (P1).

**Alternativa tutta in WSL** (usata dal 2026-12-02, piu veloce): `scripts/codex_review_wsl.sh
<blocco>` usa la CLI Linux di Codex inclusa nell'estensione VS Code
(`~/.vscode-server/extensions/openai.chatgpt-*/bin/linux-x86_64/codex`, o `CODEX_BIN`), copia il
repo in `.tmp/codex-review-<blocco>` (stessi file esclusi), lancia `codex exec -s read-only` con
`gpt-6.2-sol` alto e cancella la copia alla fine; rapporto ed eventi negli stessi file in `.tmp/`.
Da lanciare dalla shell dell'orchestratore, non da dentro un sandbox Codex (bubblewrap annidato non
parte). Per rivedere commit gia in `main` mentre la cartella principale e occupata da un altro
blocco: `git worktree add .tmp/wt-main main`, brief in `.tmp/wt-main/.tmp/`, script lanciato da li.

Se la review si interrompe (crediti esauriti, errore, nessuna sintesi finale): avvisare l'utente e,
se d'accordo, usare un agente indipendente Claude Opus con ragionamento alto e lo stesso brief.

Problemi gia risolti negli script (non reintrodurli): stdin non chiuso (Codex resta fermo su
"Reading additional input from stdin..."), redirezione `>` di Windows PowerShell in UTF-16,
`$ErrorActionPreference = 'Stop'` con lo stderr di codex, prefisso
`Microsoft.PowerShell.Core\FileSystem::` di `Resolve-Path` sui percorsi UNC.

## Privacy

Codex manda a OpenAI i file che legge. Entrambi i launcher clonano il repository (file tracciati e
cronologia git), copiano i file modificati o nuovi non ignorati da git e aggiungono il brief da
`.tmp/`. Restano fuori i file locali ignorati (`.env`, `docs/private/`, `config/finance_rules.toml`,
il resto di `.tmp/`); arrivano invece tutto cio che e tracciato (anche le fixture con dati derivati
da righe reali, vedi "Problemi Noti" del checkpoint), la cronologia e cio che si scrive nel brief:
niente dati personali nel brief. Nel brief vietare comunque l'esecuzione di comandi che chiamano
Notion, LLM o Telegram reali. Ogni lancio cancella prima rapporto ed eventi dello stesso blocco,
cosi un rapporto presente e sempre del lancio appena fatto.

## Modello Di Brief

```markdown
# Review Sol6.2High — <blocco>

Repository `ai_agent_notion_finance`, branch `<branch>`, commit `<sha>` (confronta con `<sha base>`).
Sola lettura: non modificare file, non eseguire comandi che scrivono nella cartella, non eseguire
`make` o script che chiamano Notion/LLM/Telegram reali, non leggere `.env` ne `docs/private/`.

## Contesto
<Problema affrontato, decisioni rilevanti con link ai documenti, review precedenti.>

## Modifica
<File e funzioni principali, test aggiunti, verifiche gia eseguite con esito.>

## Domande
1. <Domande mirate: percorsi a rischio, invarianti del progetto (XOR, tassonomia da Notion,
   Decimal, determinismo del motore), regressioni, copertura dei test.>

## Esclusioni
<Aree fuori perimetro.>

## Formato
Rispondi in italiano. Finding con gravita P1 (bug o regola violata), P2 (incoerenza o rischio
concreto), P3 (minore): file:riga, scenario concreto, correzione suggerita. Poi una riga di sintesi.
Se non trovi problemi, dillo esplicitamente.
```
