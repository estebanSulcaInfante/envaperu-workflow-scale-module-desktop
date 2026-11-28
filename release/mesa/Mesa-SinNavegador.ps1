[CmdletBinding()]
param(
    [ValidateSet('Instalar','Iniciar','Configurar')]
    [string]$Accion = 'Iniciar',
    [string]$Directorio = (Join-Path $env:LOCALAPPDATA 'EnvaPeru\MesaPesajePiloto'),
    [string]$Escritorio = [Environment]::GetFolderPath('DesktopDirectory'),
    [switch]$SinPausa,
    [switch]$Central
)
$ErrorActionPreference = 'Stop'
$argsChild = @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
    (Join-Path $PSScriptRoot 'Mesa.ps1'),
    '-Accion', $Accion, '-Directorio', $Directorio,
    '-Escritorio', $Escritorio, '-NoBrowser'
)
if ($SinPausa) { $argsChild += '-SinPausa' }
if ($Central) { $argsChild += '-Central' }
& (Get-Command powershell.exe).Source @argsChild
exit $LASTEXITCODE
