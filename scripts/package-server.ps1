$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Archive = Join-Path $Root "sellercheck-server.tar.gz"

if (Test-Path $Archive) {
    Remove-Item $Archive -Force
}

$Files = @(
    "app",
    "docs/deploy-vps.md",
    "docs/legal-notes.md",
    "scripts/server-deploy.sh",
    "scripts/package-server.ps1",
    "requirements.txt",
    "Dockerfile",
    ".dockerignore",
    "docker-compose.prod.yml",
    "Caddyfile",
    "deploy.env.example",
    "docs/README.md"
)

Push-Location $Root
try {
    tar.exe -czf "sellercheck-server.tar.gz" --exclude="__pycache__" --exclude="*.pyc" $Files
    if ($LASTEXITCODE -ne 0) {
        throw "Не удалось создать серверный архив"
    }
}
finally {
    Pop-Location
}

Get-Item $Archive | Select-Object FullName, Length, LastWriteTime
