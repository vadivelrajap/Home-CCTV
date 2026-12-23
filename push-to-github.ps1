# ============================================================
#  Home-CCTV  ->  GitHub one-shot publisher  (Windows)
#  Repo: https://github.com/vadivelrajap/Home-CCTV.git
#
#  PREREQUISITE: Git for Windows must be installed.
#  This script auto-installs it via winget if missing.
#
#  USAGE (PowerShell, from this folder):
#     Right-click -> "Run with PowerShell"
#   or:
#     powershell -ExecutionPolicy Bypass -File .\push-to-github.ps1
# ============================================================

$RepoUrl = "https://github.com/vadivelrajap/Home-CCTV.git"

Write-Host "`n=== Home-CCTV -> GitHub ===" -ForegroundColor Cyan

# ---- 1. Ensure git exists --------------------------------------------------
$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) {
    Write-Host "`n[!] git not found. Attempting install via winget..." -ForegroundColor Yellow
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
        # refresh PATH for this session
        $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
                    [Environment]::GetEnvironmentVariable("Path","User")
        $git = Get-Command git -ErrorAction SilentlyContinue
    }
    if (-not $git) {
        Write-Host "`n[X] Could not auto-install git." -ForegroundColor Red
        Write-Host "    Download it manually: https://git-scm.com/download/win"
        Write-Host "    Then re-run this script.`n"
        pause
        exit 1
    }
}
Write-Host "[OK] git found: $(git --version)" -ForegroundColor Green

# ---- 2. Identity (needed for a commit) ------------------------------------
$name  = git config user.name  2>$null
$email = git config user.email 2>$null
if (-not $name)  { $n = Read-Host "Enter your name for git commits";  git config --global user.name  "$n" }
if (-not $email) { $e = Read-Host "Enter your email for git commits"; git config --global user.email "$e" }

# ---- 3. Init repo + remote -------------------------------------------------
if (-not (Test-Path ".git")) {
    git init | Out-Null
    Write-Host "[OK] git repository initialised" -ForegroundColor Green
}
$remote = git remote get-url origin 2>$null
if (-not $remote) {
    git remote add origin $RepoUrl
    Write-Host "[OK] remote 'origin' -> $RepoUrl" -ForegroundColor Green
} elseif ($remote -ne $RepoUrl) {
    git remote set-url origin $RepoUrl
}

# ---- 4. Stage + commit -----------------------------------------------------
git add -A
$msg = Read-Host "Commit message (Enter = default)"
if ([string]::IsNullOrWhiteSpace($msg)) {
    $msg = "CCTV: motion tuning, camera autodetect, telegram photo+multicast, config editor, UI fixes"
}
git commit -m "$msg"

# ---- 5. Push ---------------------------------------------------------------
git branch -M main
Write-Host "`n[*] Pushing to GitHub... (sign in when prompted)" -ForegroundColor Cyan
git push -u origin main

if ($LASTEXITCODE -eq 0) {
    Write-Host "`n[SUCCESS] Code is live at $RepoUrl" -ForegroundColor Green
} else {
    Write-Host "`n[!] Push failed. If the remote already has commits, run:" -ForegroundColor Yellow
    Write-Host "      git push -u origin main --force" -ForegroundColor Yellow
}
pause
