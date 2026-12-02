# Sotto-Orchestratori Codex Per Un Blocco

Variante di [`suborchestration.md`](suborchestration.md) introdotta il 2026-12-02 per risparmiare la
quota Claude: il sotto-orchestratore di un blocco e **Codex Sol 6.2 Medium** (CLI Linux di Codex in
WSL, `scripts/codex_orchestrate.sh`), non un sotto-agente Claude. Claude resta orchestratore
principale: scrive l'incarico, lancia le fasi e la review, verifica e fa il merge.

## Perche Tre Fasi

Dentro il sandbox di Codex un secondo Codex (la review indipendente High) non parte (bubblewrap
annidato). Per questo la review la lancia Claude dalla propria shell, fra due fasi:

| Fase | Chi | Cosa |
|---|---|---|
| `impl` | Codex Medium | branch, test red, worker DeepSeek, `make check`, commit, brief della review |
| review | Claude | `scripts/codex_review_wsl.sh <blocco>` (Codex Sol 6.2 High, sola lettura, su una copia senza file ignorati) |
| `fix` | Codex Medium | valuta i finding, corregge (test prima), documenti, rapporto finale |
| ricontrollo | Claude | solo se c'erano P1: `scripts/codex_review_wsl.sh <blocco>fix`, poi una fase `fix2` breve |

Blocchi senza review: solo la fase `impl`, che in quel caso fa anche i documenti e il rapporto
finale.

## Lancio

```bash
scripts/codex_orchestrate.sh <blocco> <fase>   # incarico in .tmp/<blocco>-<fase>-incarico.md
```

Il lanciatore usa `gpt-6.2-sol` con ragionamento `medium`, sandbox `workspace-write` con rete (serve
al worker DeepSeek), scrittura aggiuntiva solo su `.git` e sulle cartelle di stato di OpenCode.
Uscita finale in `.tmp/<blocco>-<fase>-report.md`, eventi in `.tmp/<blocco>-<fase>.jsonl`.

## Regole Per Il Sotto-Orchestratore Codex

Valgono tutte le regole di [`suborchestration.md`](suborchestration.md) (letture iniziali, test
prima del codice, worker DeepSeek con il comando indicato li, controllo che il worker non tocchi
`tests/`, `set -o pipefail` con `make check`, commit in inglese con la riga `Co-Authored-By`,
divieti, regola di arresto), con queste differenze:

- **Niente review Codex dalla tua sessione**: non lanciare `scripts/codex_review*.sh`. Alla fine
  della fase `impl` scrivi il brief della review in `.tmp/review-<blocco>.md` (modello in
  [`codex-review.md`](codex-review.md)) e fermati.
- Il worker lo lanci **in primo piano** (non hai processi in background), con il `timeout 1800`
  gia presente nel comando.
- Nella riga `Co-Authored-By` dei commit che scrivi tu usa
  `Co-Authored-By: Codex Sol 6.2 <noreply@openai.com>`.
- Non leggere `.env` ne `config/finance_rules.toml`; `docs/private/` solo se l'incarico lo chiede.
- Nessuna scrittura su Notion, nessuna chiamata a Telegram o all'LLM del bot. Letture reali di
  Notion solo se l'incarico le chiede esplicitamente (in genere le fa Claude dopo).
- Niente merge in `main`, niente push, niente checkout di altri branch oltre al tuo.
- La tua risposta finale (che finisce in `.tmp/<blocco>-<fase>-report.md`) segue il formato del
  rapporto di [`suborchestration.md`](suborchestration.md), in italiano, massimo circa 60 righe.
