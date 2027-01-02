<#
.SYNOPSIS
    Zero-cost local (Taiwan IP) sync for data/taifex_openapi_snapshot.json.gz.

.DESCRIPTION
    Fetches official TAIFEX OpenAPI data with --skip-unchanged. If the snapshot
    content changed, commits ONLY data/taifex_openapi_snapshot.json.gz and pushes
    to the current branch (or creates/updates a PR when -CreatePR is specified).

.EXAMPLE
    # Manual run (push directly to current branch)
    powershell -ExecutionPolicy Bypass -File scripts\sync_taifex_snapshot_local.ps1

.EXAMPLE
    # Register a weekday 17:30 Windows Task Scheduler job (Taiwan time)
    schtasks /Create /SC WEEKLY /D MON,TUE,WED,THU,FRI /TN "StockApp-TaifexSnapshot" /TR "powershell -NoProfile -ExecutionPolicy Bypass -File \"<REPO_ROOT>\scripts\sync_taifex_snapshot_local.ps1\"" /ST 17:30 /F
#>
[CmdletBinding()]
param(
    [switch]$CreatePR
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
$SnapshotRel = 'data/taifex_openapi_snapshot.json.gz'
$Today = (Get-Date).ToString('yyyy-MM-dd')

Push-Location $RepoRoot
try {
    python scripts/update_taifex_snapshot.py --skip-unchanged
    if ($LASTEXITCODE -ne 0) {
        throw "update_taifex_snapshot.py failed with exit code $LASTEXITCODE"
    }

    git diff --quiet -- $SnapshotRel
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[sync_taifex_snapshot_local] No snapshot change detected; skipping commit/push."
        exit 0
    }

    if ($CreatePR) {
        $Branch = 'chore/auto-update-taifex-snapshot'
        $PrevBranch = (git rev-parse --abbrev-ref HEAD).Trim()
        try {
            git checkout -B $Branch
            if ($LASTEXITCODE -ne 0) { throw "git checkout -B $Branch failed" }
            git add -- $SnapshotRel
            if ($LASTEXITCODE -ne 0) { throw "git add failed" }
            git commit -m "chore: 更新期交所 OpenAPI 官方備援快照 ($Today)"
            if ($LASTEXITCODE -ne 0) { throw "git commit failed" }
            git push --force-with-lease origin $Branch
            if ($LASTEXITCODE -ne 0) { throw "git push failed" }
            $Existing = gh pr list --head $Branch --base main --state open --json number --jq '.[0].number // empty'
            if (-not $Existing) {
                gh pr create --base main --head $Branch `
                    --title "chore: 自動更新期交所 OpenAPI 官方備援快照 ($Today)" `
                    --body "由本機台灣 IP 排程同步期交所 OpenAPI 官方保證金與每日行情備援快照；CI 通過後即可合併。"
                if ($LASTEXITCODE -ne 0) { throw "gh pr create failed" }
            } else {
                Write-Host "[sync_taifex_snapshot_local] Updated existing PR #$Existing"
            }
        } finally {
            if ($PrevBranch -and $PrevBranch -ne $Branch) {
                git checkout $PrevBranch | Out-Null
            }
        }
    } else {
        git add -- $SnapshotRel
        if ($LASTEXITCODE -ne 0) { throw "git add failed" }
        git commit -m "chore: 更新期交所 OpenAPI 官方備援快照 ($Today)"
        if ($LASTEXITCODE -ne 0) { throw "git commit failed" }
        git push origin HEAD
        if ($LASTEXITCODE -ne 0) { throw "git push failed" }
        Write-Host "[sync_taifex_snapshot_local] Snapshot updated and pushed."
    }
} finally {
    Pop-Location
}
