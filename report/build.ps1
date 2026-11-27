# Builds report/main.pdf with latexmk (pdflatex + bibtex, as many passes as needed).
#   .\report\build.ps1          build
#   .\report\build.ps1 -Clean   remove auxiliary files first
param([switch]$Clean)

# Not "Stop": Windows PowerShell 5.1 would turn latexmk's normal stderr output
# into a terminating error. Success is decided by the exit code instead.
$ErrorActionPreference = "Continue"

if (-not (Get-Command latexmk -ErrorAction SilentlyContinue)) {
    Write-Host "latexmk not found. Install MiKTeX (and Perl, which latexmk needs) or use Overleaf." -ForegroundColor Red
    exit 1
}

Push-Location $PSScriptRoot
try {
    if ($Clean) { cmd /c "latexmk -C main.tex >nul 2>&1" }
    # cmd /c merges stderr into stdout so PowerShell does not wrap it in error records
    cmd /c "latexmk -pdf -interaction=nonstopmode -halt-on-error -file-line-error main.tex 2>&1"
    $code = $LASTEXITCODE
}
finally {
    Pop-Location
}

if ($code -ne 0) {
    Write-Host "LaTeX build FAILED (exit code $code). See report\main.log." -ForegroundColor Red
    exit $code
}
Write-Host "OK: $(Join-Path $PSScriptRoot 'main.pdf')" -ForegroundColor Green
