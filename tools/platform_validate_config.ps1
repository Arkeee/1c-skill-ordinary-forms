#Requires -Version 5.1
<#
.SYNOPSIS
Validates a rebuilt ordinary Form.bin in the context of a real configuration.

.DESCRIPTION
An ordinary form can reference configuration metadata (register fields, tabular
sections, object attributes). Validating such a form inside an unrelated EPF
harness makes the platform degrade it, so this script performs a partial
configuration load into a file infobase that already contains the configuration.

It copies one object folder from the configuration source tree, replaces the
rebuilt Form.bin, and runs Designer /LoadConfigFromFiles for that folder. A
successful load proves the platform parsed the rebuilt ordinary form stream in
the correct metadata context.

.PARAMETER IbPath
File infobase directory already holding the configuration.

.PARAMETER ConfigRoot
Configuration source tree (Designer XML dump).

.PARAMETER ObjectPath
Object folder relative to ConfigRoot, for example
"AccumulationRegisters\НДСЗаписиКнигиПокупок".

.PARAMETER FormBin
Rebuilt Form.bin.

.PARAMETER FormRelative
Form payload path relative to the object folder, default
"Forms\ФормаСписка\Ext\Form.bin".

.PARAMETER PlatformPath
Directory with 1cv8.exe.

.PARAMETER WorkDir
Scratch directory; defaults to a temp folder.

.PARAMETER Keep
Keep the scratch directory.

.EXAMPLE
pwsh tools/platform_validate_config.ps1 -IbPath work/ib/test -ConfigRoot work/config `
  -ObjectPath "AccumulationRegisters\НДСЗаписиКнигиПокупок" -FormBin work/rebuilt.bin
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$IbPath,
    [Parameter(Mandatory = $true)][string]$ConfigRoot,
    [Parameter(Mandatory = $true)][string]$ObjectPath,
    [Parameter(Mandatory = $true)][string]$FormBin,
    [string]$FormRelative = 'Forms\ФормаСписка\Ext\Form.bin',
    [string]$PlatformPath,
    [string]$WorkDir,
    [switch]$Keep
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-PlatformPath {
    param([string]$ExplicitPath)
    if ($ExplicitPath) {
        return (Join-Path $ExplicitPath '1cv8.exe')
    }
    if ($env:V8_PATH) {
        return (Join-Path $env:V8_PATH '1cv8.exe')
    }
    $directory = Get-Location
    while ($directory) {
        $projectFile = Join-Path $directory '.v8-project.json'
        if (Test-Path -LiteralPath $projectFile) {
            $project = Get-Content -LiteralPath $projectFile -Raw -Encoding utf8 | ConvertFrom-Json
            return (Join-Path $project.v8path '1cv8.exe')
        }
        $directory = Split-Path $directory -Parent
    }
    throw 'Platform path is unknown: pass -PlatformPath or set V8_PATH.'
}

function Invoke-Designer {
    param([string]$Executable, [string]$Arguments, [string]$LogPath)
    if (Test-Path -LiteralPath $LogPath) { Remove-Item -LiteralPath $LogPath -Force }
    $process = Start-Process -FilePath $Executable -ArgumentList $Arguments -Wait -PassThru -WindowStyle Hidden
    if (Test-Path -LiteralPath $LogPath) { Get-Content -LiteralPath $LogPath -Raw -Encoding utf8 | Write-Host }
    if ($process.ExitCode -ne 0) {
        throw "1C Designer failed with exit code $($process.ExitCode): $Arguments"
    }
}

$executable = Resolve-PlatformPath -ExplicitPath $PlatformPath
$configRootFull = (Resolve-Path -LiteralPath $ConfigRoot).Path
$formBinFull = (Resolve-Path -LiteralPath $FormBin).Path

if (-not $WorkDir) {
    $WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ordinary-form-config-" + [guid]::NewGuid().ToString('N'))
}
$workRoot = (New-Item -ItemType Directory -Force -Path $WorkDir).FullName
$sourceCopy = Join-Path $workRoot 'src'
$targetForm = Join-Path $sourceCopy (Join-Path $ObjectPath $FormRelative)

$parent = Split-Path -Parent $targetForm
New-Item -ItemType Directory -Force -Path $parent | Out-Null
Copy-Item -LiteralPath (Join-Path $configRootFull $ObjectPath) -Destination (Join-Path $sourceCopy $ObjectPath) -Recurse -Force
$rootConfiguration = Join-Path $configRootFull 'Configuration.xml'
if (Test-Path -LiteralPath $rootConfiguration) {
    Copy-Item -LiteralPath $rootConfiguration -Destination (Join-Path $sourceCopy 'Configuration.xml') -Force
}
Copy-Item -LiteralPath $formBinFull -Destination $targetForm -Force

$logPath = Join-Path $workRoot 'load.log'
$arguments = 'DESIGNER /F "' + (Resolve-Path -LiteralPath $IbPath).Path + '" /LoadConfigFromFiles "' + $sourceCopy +
    '" /Out "' + $logPath + '" /DisableStartupDialogs /DisableStartupMessages'
Write-Host "[1/1] Partial configuration load: $sourceCopy"
Invoke-Designer -Executable $executable -Arguments $arguments -LogPath $logPath
Write-Host 'Ordinary form accepted by 1C Configuration in its metadata context.'

if ($Keep) {
    Write-Host "Scratch directory kept: $workRoot"
} else {
    Remove-Item -LiteralPath $workRoot -Recurse -Force -ErrorAction SilentlyContinue
}
