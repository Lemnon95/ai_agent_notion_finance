# Review indipendente con Codex (Sol 6.2, ragionamento alto), in sola lettura.
# Non lanciarlo direttamente: usare scripts/codex_review.sh <blocco> (vedi docs/codex-review.md),
# che prepara la copia del repo su disco Windows e riporta i risultati in .tmp/.
# Nella copia: legge .tmp/review-<blocco>.md, scrive .tmp/review-<blocco>.jsonl (eventi) e
# .tmp/review-<blocco>-report.md (rapporto finale).
param(
    [Parameter(Mandatory = $true)][string]$Name,
    # Cartella su disco Windows con la copia del repo (la prepara scripts/codex_review.sh):
    # il sandbox di codex.exe non puo leggere il filesystem WSL (\\wsl.localhost\...).
    [Parameter(Mandatory = $true)][string]$Repo,
    [string]$Model = 'gpt-6.2-sol',
    [string]$Effort = 'high'
)

$ErrorActionPreference = 'Stop'
$pkg = Get-AppxPackage OpenAI.Codex
if (-not $pkg) { throw "App Codex non installata (pacchetto OpenAI.Codex non trovato)." }
# Il percorso cambia a ogni aggiornamento dell'app: va ricavato ogni volta.
$codex = Join-Path $pkg.InstallLocation 'app\resources\codex.exe'

$repo = [System.IO.Path]::GetFullPath($Repo)
$brief = Join-Path $repo ".tmp\review-$Name.md"
$out = Join-Path $repo ".tmp\review-$Name.jsonl"
$report = Join-Path $repo ".tmp\review-$Name-report.md"
if (-not (Test-Path $brief)) { throw "Brief mancante: $brief" }

# $null in ingresso chiude stdin: altrimenti `codex exec` resta in attesa di input
# ("Reading additional input from stdin...") anche con il prompt passato come argomento.
# Out-File UTF-8: la redirezione `>` di Windows PowerShell scriverebbe UTF-16.
# -o scrive il messaggio finale (il rapporto).
# 'Continue': in Windows PowerShell lo stderr di codex con 2>&1 diventa ErrorRecord e con 'Stop'
# interromperebbe lo script alla prima riga di log.
$ErrorActionPreference = 'Continue'
$null | & $codex exec -C $repo -m $Model -c "model_reasoning_effort=`"$Effort`"" -s read-only `
    --json -o $report "Esegui la review descritta nel file $brief (leggilo per primo)." 2>&1 |
    Out-File -FilePath $out -Encoding utf8

if (Test-Path $report) {
    Write-Output "Rapporto: $report"
} else {
    Write-Output "Nessun rapporto finale: controllare $out"
    exit 1
}
