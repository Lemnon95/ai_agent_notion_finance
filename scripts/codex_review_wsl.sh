#!/usr/bin/env bash
# Review indipendente con Codex Sol 6.2 High in sola lettura, tutta dentro WSL (CLI Linux di
# Codex, quella dell'estensione VS Code). Alternativa a scripts/codex_review.sh quando
# powershell.exe non e disponibile (es. dentro il sandbox di un orchestratore Codex).
# Uso: scripts/codex_review_wsl.sh <blocco>   (brief in .tmp/review-<blocco>.md)
# Vedi docs/codex-review.md.
#
# Come lo script Windows, Codex lavora su una copia: solo file tracciati e nuovi non ignorati da
# git, quindi .env, docs/private/, config/finance_rules.toml e .tmp/ restano fuori. Rapporto ed
# eventi tornano in .tmp/ del repo.
set -euo pipefail

name="${1:?uso: scripts/codex_review_wsl.sh <blocco>}"
root="$(git rev-parse --show-toplevel)"
brief="$root/.tmp/review-$name.md"
[[ -f "$brief" ]] || { echo "Brief mancante: $brief" >&2; exit 1; }

codex="${CODEX_BIN:-}"
if [[ -z "$codex" ]]; then
    codex="$(ls -d "$HOME"/.vscode-server/extensions/openai.chatgpt-*-linux-x64/bin/linux-x86_64/codex \
        2>/dev/null | sort -V | tail -1)"
fi
[[ -x "$codex" ]] || { echo "Codex CLI non trovata (imposta CODEX_BIN)" >&2; exit 1; }

snap="$root/.tmp/codex-review-$name"
rm -rf "$snap"
# Un rapporto di un lancio precedente sembrerebbe nuovo se questo lancio fallisce.
rm -f "$root/.tmp/review-$name-report.md" "$root/.tmp/review-$name.jsonl" "$root/.tmp/review-$name.err"
git clone -q --no-hardlinks "$root" "$snap"
(cd "$root" && git ls-files -m -o --exclude-standard -z |
    xargs -0 -r -I{} sh -c '[ -f "$1" ] && cp --parents "$1" "$2" || true' _ {} "$snap")
mkdir -p "$snap/.tmp"
cp "$brief" "$snap/.tmp/"

status=0
"$codex" exec -C "$snap" -m gpt-6.2-sol -c model_reasoning_effort="high" -s read-only \
    --json -o "$root/.tmp/review-$name-report.md" \
    "Leggi ed esegui il brief in .tmp/review-$name.md. Il rapporto finale e la tua risposta." \
    < /dev/null > "$root/.tmp/review-$name.jsonl" 2> "$root/.tmp/review-$name.err" || status=$?
rm -rf "$snap"
[[ -f "$root/.tmp/review-$name-report.md" ]] && echo "Rapporto: .tmp/review-$name-report.md"
exit "$status"
