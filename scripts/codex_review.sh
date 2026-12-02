#!/usr/bin/env bash
# Review indipendente con Codex Sol 6.2 High, in sola lettura, lanciata da WSL.
# Uso: scripts/codex_review.sh <blocco>   (brief in .tmp/review-<blocco>.md)
# Vedi docs/codex-review.md.
#
# Il sandbox di codex.exe (app Windows) non puo leggere il filesystem WSL, quindi si prepara una
# copia del repo su disco Windows: solo file tracciati e nuovi non ignorati da git. .env,
# docs/private/ e .tmp/ restano fuori per costruzione (sono in .gitignore); il brief si aggiunge
# a parte. Rapporto ed eventi tornano in .tmp/ del repo.
set -euo pipefail

name="${1:?uso: scripts/codex_review.sh <blocco>}"
root="$(git rev-parse --show-toplevel)"
brief="$root/.tmp/review-$name.md"
[[ -f "$brief" ]] || { echo "Brief mancante: $brief" >&2; exit 1; }

win_temp="$(cmd.exe /c 'echo %TEMP%' 2>/dev/null | tr -d '\r')"
snap="$(wslpath "$win_temp")/codex-review-$name"

rm -rf "$snap"
# Un rapporto di un lancio precedente sembrerebbe nuovo se questo lancio fallisce.
rm -f "$root/.tmp/review-$name-report.md" "$root/.tmp/review-$name.jsonl"
git clone -q --no-hardlinks "$root" "$snap"
# Modifiche non ancora committate: file modificati e nuovi, esclusi gli ignorati.
(cd "$root" && git ls-files -m -o --exclude-standard -z |
    xargs -0 -r -I{} sh -c '[ -f "$1" ] && cp --parents "$1" "$2" || true' _ {} "$snap")
mkdir -p "$snap/.tmp"
cp "$brief" "$snap/.tmp/"

powershell.exe -NoProfile -ExecutionPolicy Bypass \
    -File "$(wslpath -w "$root/scripts/codex_review.ps1")" \
    -Name "$name" -Repo "$(wslpath -w "$snap")" | tr -d '\r'
status=${PIPESTATUS[0]}

for f in "review-$name.jsonl" "review-$name-report.md"; do
    [[ -f "$snap/.tmp/$f" ]] && cp "$snap/.tmp/$f" "$root/.tmp/$f"
done
[[ -f "$root/.tmp/review-$name-report.md" ]] && echo "Rapporto: .tmp/review-$name-report.md"
exit "$status"
