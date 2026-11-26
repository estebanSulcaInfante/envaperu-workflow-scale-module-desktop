[CmdletBinding()]
param(
    [string]$Directorio = (Join-Path $env:LOCALAPPDATA 'EnvaPeru\E1Inventario'),
    [string]$ProductionUrl = 'http://127.0.0.1:5050',
    [int]$Port = 5196,
    [string]$CentralUrl = 'https://api-scm.envaperu.pe/api/integration/v1/mesa',
    [switch]$Background
)
$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'E1Inventario.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw 'No se encuentra E1Inventario.exe.' }
$existing = $null
try { $existing = Invoke-WebRequest -UseBasicParsing -Uri ("http://127.0.0.1:{0}/inventario/mesa" -f $Port) -TimeoutSec 2 } catch { $existing = $null }
if ($existing -and $existing.StatusCode -ge 200 -and $existing.StatusCode -lt 400) {
    if (-not $Background) { Start-Process ("http://127.0.0.1:{0}/inventario/mesa" -f $Port) }
    exit 0
}
$db = Join-Path $Directorio 'datos\e1-inventory.sqlite3'
$tokenPath = Join-Path $Directorio 'secrets\central-token.dpapi'
$args = @('--production-station-url', $ProductionUrl, '--port', $Port, '--db', $db)
if (-not $Background) { $args += '--open-browser' }
if ($CentralUrl) { $args += @('--central', $CentralUrl) }
# MESA_CENTRAL_TOKEN se descifra solo en memoria mediante DPAPI del usuario;
# este launcher no lo imprime ni persiste en claro.
if ($CentralUrl -and (Test-Path -LiteralPath $tokenPath)) {
    $secure = ConvertTo-SecureString -String (Get-Content -Raw -LiteralPath $tokenPath)
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $env:MESA_CENTRAL_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}
try { & $exe @args; exit $LASTEXITCODE }
finally { Remove-Item Env:MESA_CENTRAL_TOKEN -ErrorAction SilentlyContinue }
