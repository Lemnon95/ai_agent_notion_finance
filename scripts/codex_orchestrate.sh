#!/usr/bin/env bash
# Lancia una fase di un blocco con un sotto-orchestratore Codex Sol 6.2 Medium (CLI Linux in WSL).
# Uso: scripts/codex_orchestrate.sh <blocco> <fase>   (incarico in .tmp/<blocco>-<fase>-incarico.md)
# Vedi docs/codex-suborchestration.md.
set -euo pipefail

name="${1:?uso: scripts/codex_orchestrate.sh <blocco> <fase>}"
phase="${2:?uso: scripts/codex_orchestrate.sh <blocco> <fase>}"
root="$(git rev-parse --show-toplevel)"
task="$root/.tmp/$name-$phase-incarico.md"
[[ -f "$task" ]] || { echo "Incarico mancante: $task" >&2; exit 1; }

codex="${CODEX_BIN:-}"
if [[ -z "$codex" ]]; then
    codex="$(ls -d "$HOME"/.vscode-server/extensions/openai.chatgpt-*-linux-x64/bin/linux-x86_64/codex \
        2>/dev/null | sort -V | tail -1)"
fi
[[ -x "$codex" ]] || { echo "Codex CLI non trovata (imposta CODEX_BIN)" >&2; exit 1; }

# Cartelle di stato di OpenCode (il worker DeepSeek ci scrive log e sessioni).
oc_dirs=("$HOME/.local/share/opencode" "$HOME/.cache/opencode" "$HOME/.local/state/opencode")
mkdir -p "${oc_dirs[@]}"
add_dirs=(--add-dir "$root/.git")
for d in "${oc_dirs[@]}"; do add_dirs+=(--add-dir "$d"); done

cd "$root"
status=0
"$codex" exec -C "$root" -m gpt-6.2-sol -c model_reasoning_effort="medium" \
    -s workspace-write -c sandbox_workspace_write.network_access=true "${add_dirs[@]}" \
    --json -o "$root/.tmp/$name-$phase-report.md" \
    "Leggi ed esegui l'incarico in .tmp/$name-$phase-incarico.md. La tua risposta finale e il rapporto." \
    < /dev/null > "$root/.tmp/$name-$phase.jsonl" 2> "$root/.tmp/$name-$phase.err" || status=$?
[[ -f "$root/.tmp/$name-$phase-report.md" ]] && echo "Rapporto: .tmp/$name-$phase-report.md"
exit "$status"
