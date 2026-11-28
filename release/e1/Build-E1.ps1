[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$OutputDirectory
)
$ErrorActionPreference = 'Stop'
$Python = (Resolve-Path -LiteralPath $Python).Path
& $Python -c 'import win32print, waitress, resvg_py, PIL'
if ($LASTEXITCODE -ne 0) { throw 'Faltan dependencias del renderer E1. Instale backend/requirements.txt antes de construir el paquete.' }
$module = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$output = (New-Item -ItemType Directory -Force -Path $OutputDirectory).FullName
$work = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('e1-build-' + [guid]::NewGuid()))).FullName
$frontend = Join-Path $module 'frontend'
$ui = Join-Path $work 'e1-inventory-frontend'
Push-Location $frontend
try {
    & node node_modules/vite/bin/vite.js build --config vite.e1.mesa.config.js --outDir $ui
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo construir la interfaz E1.' }
} finally { Pop-Location }
$entry = Join-Path $module 'backend\run_e1_inventory.py'
& $Python -m PyInstaller --noconfirm --onefile --console --noupx --name E1Inventario --hidden-import win32print --log-level WARN --specpath $work --workpath (Join-Path $work 'build') --distpath (Join-Path $work 'dist') --add-data "${ui}:build/mesa-frontend" $entry
if ($LASTEXITCODE -ne 0) { throw 'No se pudo construir E1Inventario.exe.' }
$dist = Join-Path $work 'dist'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Start-E1.ps1') -Destination $dist
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Provision-E1Token.ps1') -Destination $dist
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Install-E1.ps1') -Destination $dist
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'README.md') -Destination $dist
$manifest = [ordered]@{}
foreach ($name in @('E1Inventario.exe', 'Start-E1.ps1', 'Provision-E1Token.ps1', 'Install-E1.ps1', 'README.md')) {
    $manifest[$name] = (Get-FileHash -LiteralPath (Join-Path $dist $name)).Hash
}
$manifest | ConvertTo-Json | Set-Content -Encoding ASCII -LiteralPath (Join-Path $dist 'paquete.json')
$archive = Join-Path $output 'E1Inventario-win-x64.zip'
Compress-Archive -Path (Join-Path $dist '*') -DestinationPath $archive -Force
Get-FileHash -LiteralPath $archive
