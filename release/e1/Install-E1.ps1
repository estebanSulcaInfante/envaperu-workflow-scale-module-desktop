[CmdletBinding()]
param(
    [string]$Directorio = (Join-Path $env:LOCALAPPDATA 'EnvaPeru\E1Inventario'),
    [string]$Escritorio = [Environment]::GetFolderPath('DesktopDirectory'),
    [string]$CentralUrl = 'https://api-scm.envaperu.pe/api/integration/v1/mesa'
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path $PSScriptRoot).Path
$manifestPath = Join-Path $root 'paquete.json'
$manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
$manifestFiles = @('E1Inventario.exe','Start-E1.ps1','Provision-E1Token.ps1','Install-E1.ps1','README.md')
foreach ($name in $manifestFiles) {
    $entry = $manifest.PSObject.Properties[$name]
    if (-not $entry) { throw "El manifiesto no declara: $name" }
    $actual = (Get-FileHash -LiteralPath (Join-Path $root $name) -Algorithm SHA256).Hash
    if ($actual -ne [string]$entry.Value) { throw "Hash inválido: $name" }
}
$version = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant().Substring(0,16)
$target = Join-Path $Directorio "versiones\$version"
if (-not (Test-Path -LiteralPath $target)) {
    $stagingRoot = New-Item -ItemType Directory -Force -Path (Join-Path $Directorio 'versiones')
    $staging = New-Item -ItemType Directory -Path (Join-Path $stagingRoot ([guid]::NewGuid().ToString()))
    foreach ($name in $manifestFiles + @('paquete.json')) {
        if (-not (Test-Path -LiteralPath (Join-Path $root $name))) { throw "Archivo incompleto: $name" }
        Copy-Item -LiteralPath (Join-Path $root $name) -Destination $staging.FullName
    }
    Move-Item -LiteralPath $staging.FullName -Destination $target
}
foreach ($name in @('E1Inventario.exe','Start-E1.ps1','Provision-E1Token.ps1','Install-E1.ps1','README.md','paquete.json')) {
    if (-not (Test-Path -LiteralPath (Join-Path $target $name))) { throw "Instalación incompleta: $name" }
}
$active = [ordered]@{ version = $version; path = $target; installed_at_utc = [DateTime]::UtcNow.ToString('o') }
New-Item -ItemType Directory -Force -Path $Directorio | Out-Null
$active | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Directorio 'active.json') -Encoding UTF8
$ws = New-Object -ComObject WScript.Shell
$shortcut = $ws.CreateShortcut((Join-Path $Escritorio 'Inventario E1 - Estación 1.lnk'))
$shortcut.TargetPath = (Get-Command powershell.exe).Source
$shortcut.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $target 'Start-E1.ps1') + '" -Directorio "' + $Directorio + '"' + $(if ($CentralUrl) { ' -CentralUrl "' + $CentralUrl + '"' } else { '' })
$shortcut.WorkingDirectory = $target
$shortcut.Save()
Write-Output "E1_INSTALLED version=$version path=$target"
