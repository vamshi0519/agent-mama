# Agent MAMA - safe GitHub upload script
# Target folder: C:\Users\NEELI\Desktop\agent_mama
# Repository: https://github.com/vamshi0519/agent-mama.git
#
# This script stages the whole project, commits local changes, fetches GitHub,
# merges remote history without force-pushing, and pushes to origin/main.
# It creates a local backup branch before attempting any merge.
# If Git reports conflicts, it stops and leaves the merge state intact.

$ErrorActionPreference = "Stop"

$ProjectPath = "C:\Users\NEELI\Desktop\agent_mama"
$ExpectedRemote = "https://github.com/vamshi0519/agent-mama.git"
$Branch = "main"

function Invoke-Git {
    param([Parameter(Mandatory = $true)][string[]]$GitArgs)

    & git @GitArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Git command failed: git $($GitArgs -join ' ')"
    }
}

try {
    Write-Host "`n=== Agent MAMA GitHub upload ===" -ForegroundColor Cyan

    if (-not (Test-Path -LiteralPath $ProjectPath)) {
        throw "Project folder not found: $ProjectPath"
    }

    Set-Location -LiteralPath $ProjectPath

    if (-not (Test-Path -LiteralPath (Join-Path $ProjectPath ".git"))) {
        throw "No .git repository found in $ProjectPath"
    }

    $CurrentBranch = (& git branch --show-current).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Could not determine the current Git branch."
    }
    if ($CurrentBranch -ne $Branch) {
        throw "Current branch is '$CurrentBranch', not '$Branch'. Stop here rather than changing branches automatically."
    }

    $RemoteUrl = (& git remote get-url origin 2>$null)
    if ($LASTEXITCODE -ne 0) {
        throw "Git remote 'origin' is not configured."
    }
    $RemoteUrl = $RemoteUrl.Trim()
    if ($RemoteUrl.TrimEnd('/') -ne $ExpectedRemote.TrimEnd('/')) {
        throw "The origin URL is '$RemoteUrl', but the expected GitHub URL is '$ExpectedRemote'. No changes were pushed."
    }

    # Refuse to proceed if a previous merge/rebase is unfinished.
    $GitState = (& git status --porcelain=v1)
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read Git status."
    }
    $MergeHead = (& git rev-parse -q --verify MERGE_HEAD 2>$null)
    if ($LASTEXITCODE -eq 0) {
        throw "An unfinished merge already exists. Resolve or abort it manually before running this script."
    }
    $RebaseHead = (& git rev-parse -q --verify REBASE_HEAD 2>$null)
    if ($LASTEXITCODE -eq 0) {
        throw "An unfinished rebase already exists. Resolve or abort it manually before running this script."
    }

    # Preserve the current commit in a timestamped local backup branch.
    $HeadCommit = (& git rev-parse --verify HEAD).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Could not identify the current commit."
    }
    $BackupBranch = "backup/pre-upload-" + (Get-Date -Format "yyyyMMdd-HHmmss")
    Invoke-Git -GitArgs @("branch", $BackupBranch, $HeadCommit)
    Write-Host "Created safety branch: $BackupBranch" -ForegroundColor Green

    # Add all files in the project folder (respecting .gitignore).
    Invoke-Git -GitArgs @("add", "-A")

    $Staged = (& git diff --cached --quiet)
    $DiffExit = $LASTEXITCODE
    if ($DiffExit -eq 1) {
        Invoke-Git -GitArgs @("commit", "-m", "Upload complete Agent MAMA project")
    } elseif ($DiffExit -ne 0) {
        throw "Could not inspect staged changes."
    } else {
        Write-Host "No new local changes to commit." -ForegroundColor Yellow
    }

    # Fetch remote branch without changing the working tree.
    Invoke-Git -GitArgs @("fetch", "origin")

    $RemoteBranch = (& git ls-remote --heads origin "refs/heads/$Branch")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not check the remote main branch."
    }

    if ([string]::IsNullOrWhiteSpace($RemoteBranch)) {
        Write-Host "GitHub has no main branch yet. Pushing local main..." -ForegroundColor Yellow
    } else {
        $MergeBase = (& git merge-base HEAD "origin/$Branch" 2>$null)
        $MergeBaseExit = $LASTEXITCODE

        if ($MergeBaseExit -eq 0) {
            # Histories share an ancestor; merge only if remote has commits not in local.
            $RemoteIsAncestor = (& git merge-base --is-ancestor "origin/$Branch" HEAD)
            $AncestorExit = $LASTEXITCODE

            if ($AncestorExit -eq 0) {
                Write-Host "Local main already contains GitHub's latest history." -ForegroundColor Green
            } else {
                $LocalIsAncestor = (& git merge-base --is-ancestor HEAD "origin/$Branch")
                $LocalAncestorExit = $LASTEXITCODE

                if ($LocalAncestorExit -eq 0) {
                    Write-Host "GitHub is ahead. Fast-forwarding local main..." -ForegroundColor Yellow
                    Invoke-Git -GitArgs @("merge", "--ff-only", "origin/$Branch")
                } else {
                    Write-Host "Both sides have new commits. Merging GitHub history..." -ForegroundColor Yellow
                    & git merge --no-edit "origin/$Branch"
                    if ($LASTEXITCODE -ne 0) {
                        throw "Merge needs manual conflict resolution. Your files and commits are preserved; do not force-push. Resolve conflicts, commit the merge, then run this script again."
                    }
                }
            }
        } else {
            Write-Host "Local and GitHub histories are unrelated. Merging with unrelated histories enabled..." -ForegroundColor Yellow
            & git merge --no-edit --allow-unrelated-histories "origin/$Branch"
            if ($LASTEXITCODE -ne 0) {
                throw "Merge needs manual conflict resolution. Your files and commits are preserved; do not force-push. Resolve conflicts, commit the merge, then run this script again."
            }
        }
    }

    # Push only after successful synchronization. Never force-push.
    Invoke-Git -GitArgs @("push", "-u", "origin", $Branch)

    Write-Host "`n=== Upload command completed ===" -ForegroundColor Green
    Invoke-Git -GitArgs @("status", "--short", "--branch")
    Write-Host "`nOpen your repository: https://github.com/vamshi0519/agent-mama" -ForegroundColor Cyan
    Write-Host "Check that agent_mama, implemention plan, tests, synthesis_outdir, and the root files are visible."
}
catch {
    Write-Host "`nSTOPPED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "No force-push or destructive reset was performed." -ForegroundColor Yellow
    Write-Host "If Git reports merge conflicts, keep this PowerShell window open and share the exact output for help."
    exit 1
}
