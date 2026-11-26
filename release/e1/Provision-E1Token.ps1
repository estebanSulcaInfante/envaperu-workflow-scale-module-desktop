[CmdletBinding()]
param([string]$Directorio = (Join-Path $env:LOCALAPPDATA 'EnvaPeru\E1Inventario'))
$ErrorActionPreference = 'Stop'
$path = Join-Path $Directorio 'secrets\central-token.dpapi'
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
$secure = Read-Host 'Bearer dedicado de MESA-ESTACION-1' -AsSecureString
if (-not $secure) { throw 'Token requerido.' }
$encrypted = ConvertFrom-SecureString -SecureString $secure
Set-Content -LiteralPath $path -Value $encrypted -Encoding UTF8
Write-Output 'E1_TOKEN_PROVISIONED storage=DPAPI_CURRENT_USER'
