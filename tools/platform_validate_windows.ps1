#Requires -Version 5.1
<#
.SYNOPSIS
Validates a rebuilt ordinary Form.bin through 1C Designer batch mode.

.DESCRIPTION
Builds a temporary EPF source tree from a platform export, replaces the ordinary
form payload with the rebuilt Form.bin, loads the EPF with Designer, then dumps
it back. Designer deserializes ordinary form streams deeply enough to reject
malformed list-stream payloads, so a successful load/dump pair is the strict
check for ordinary form writer changes.

.PARAMETER SourceRoot
Directory that contains <EpfName>.xml plus the platform export folders.

.PARAMETER EpfName
Base name of the root metadata XML (without extension).

.PARAMETER FormName
Ordinary form folder name under Forms (for example "Форма").

.PARAMETER FormBin
Rebuilt Form.bin to validate.

.PARAMETER WorkDir
Scratch directory. Defaults to a new directory under the system temp path.

.PARAMETER PlatformPath
Directory with 1cv8.exe. When omitted, the script reads v8path from
.v8-project.json found upwards from the current directory.

.PARAMETER Keep
Keep the scratch directory and print its path.

.EXAMPLE
pwsh tools/platform_validate_windows.ps1 -SourceRoot work/src -EpfName Обработка `
  -FormName Форма -FormBin work/rebuilt/Form.bin
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$SourceRoot,
    [Parameter(Mandatory = $true)][string]$EpfName,
    [Parameter(Mandatory = $true)][string]$FormName,
    [Parameter(Mandatory = $true)][string]$FormBin,
    [string]$WorkDir,
    [string]$PlatformPath,
    [switch]$Keep
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-PlatformPath {
    param([string]$ExplicitPath)
    if ($ExplicitPath) {
        $candidate = $ExplicitPath
    } else {
        $candidate = $env:V8_PATH
        if (-not $candidate) {
            $directory = Get-Location
            while ($directory) {
                $projectFile = Join-Path $directory '.v8-project.json'
                if (Test-Path -LiteralPath $projectFile) {
                    $project = Get-Content -LiteralPath $projectFile -Raw -Encoding utf8 | ConvertFrom-Json
                    $candidate = $project.v8path
                    break
                }
                $directory = Split-Path $directory -Parent
            }
        }
    }
    if (-not $candidate) {
        throw 'Platform path is unknown: pass -PlatformPath or set V8_PATH.'
    }
    $executable = Join-Path $candidate '1cv8.exe'
    if (-not (Test-Path -LiteralPath $executable)) {
        throw "1cv8.exe not found in $candidate"
    }
    return $executable
}

function Invoke-Designer {
    param(
        [string]$Executable,
        [string]$Arguments,
        [string]$LogPath
    )
    if (Test-Path -LiteralPath $LogPath) {
        Remove-Item -LiteralPath $LogPath -Force
    }
    $startInfo = @{
        FilePath     = $Executable
        ArgumentList = $Arguments
        Wait         = $true
        PassThru     = $true
        WindowStyle  = 'Hidden'
    }
    $process = Start-Process @startInfo
    if (Test-Path -LiteralPath $LogPath) {
        Get-Content -LiteralPath $LogPath -Raw -Encoding utf8 | Write-Host
    }
    if ($process.ExitCode -ne 0) {
        throw "1C Designer failed with exit code $($process.ExitCode): $Arguments"
    }
}

$sourceRootFull = (Resolve-Path -LiteralPath $SourceRoot).Path
$formBinFull = (Resolve-Path -LiteralPath $FormBin).Path
$executable = Resolve-PlatformPath -ExplicitPath $PlatformPath

if (-not $WorkDir) {
    $WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ordinary-form-validate-" + [guid]::NewGuid().ToString('N'))
}
$workRoot = (New-Item -ItemType Directory -Force -Path $WorkDir).FullName
$sourceCopy = Join-Path $workRoot 'src'
$dumpDir = Join-Path $workRoot 'dump'
$epfPath = Join-Path $workRoot 'rebuilt.epf'
$loadLog = Join-Path $workRoot 'load.log'
$dumpLog = Join-Path $workRoot 'dump.log'

if (Test-Path -LiteralPath $sourceCopy) {
    Remove-Item -LiteralPath $sourceCopy -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $sourceCopy | Out-Null
Copy-Item -Path (Join-Path $sourceRootFull '*') -Destination $sourceCopy -Recurse -Force
New-Item -ItemType Directory -Force -Path $dumpDir | Out-Null

$targetBin = Join-Path $sourceCopy (Join-Path $EpfName (Join-Path 'Forms' (Join-Path $FormName (Join-Path 'Ext' 'Form.bin'))))
if (-not (Test-Path -LiteralPath (Split-Path -Parent $targetBin))) {
    throw "Ordinary form folder not found: $targetBin"
}
Copy-Item -LiteralPath $formBinFull -Destination $targetBin -Force

# Ordinary forms keep only Form.bin in the platform source layout.
$publicXml = Join-Path (Split-Path -Parent $targetBin) 'Form.xml'
$publicAssets = Join-Path (Split-Path -Parent $targetBin) 'Form'
if (Test-Path -LiteralPath $publicXml) { Remove-Item -LiteralPath $publicXml -Force }
if (Test-Path -LiteralPath $publicAssets) { Remove-Item -LiteralPath $publicAssets -Recurse -Force }

$rootXml = Join-Path $sourceCopy ($EpfName + '.xml')
if (-not (Test-Path -LiteralPath $rootXml)) {
    throw "Root metadata XML not found: $rootXml"
}

Write-Host "[1/2] Designer load: $sourceCopy -> $epfPath"
$loadArguments = 'DESIGNER /LoadExternalDataProcessorOrReportFromFiles "' + $rootXml + '" "' + $epfPath +
    '" /Out "' + $loadLog + '" /DisableStartupDialogs /DisableStartupMessages'
Invoke-Designer -Executable $executable -Arguments $loadArguments -LogPath $loadLog

if (-not (Test-Path -LiteralPath $epfPath)) {
    throw "Designer did not produce $epfPath"
}

Write-Host "[2/2] Designer dump: $epfPath -> $dumpDir"
$dumpArguments = 'DESIGNER /DumpExternalDataProcessorOrReportToFiles "' + $dumpDir + '" "' + $epfPath +
    '" /Out "' + $dumpLog + '" /DisableStartupDialogs /DisableStartupMessages'
Invoke-Designer -Executable $executable -Arguments $dumpArguments -LogPath $dumpLog

$expectedDump = Join-Path $dumpDir (Join-Path $EpfName (Join-Path 'Forms' (Join-Path $FormName (Join-Path 'Ext' 'Form.bin'))))
if (-not (Test-Path -LiteralPath $expectedDump)) {
    throw "Designer dump does not contain the ordinary form payload: $expectedDump"
}

Write-Host 'Ordinary form accepted by 1C Designer.'
Write-Host ("  rebuilt: {0} bytes" -f (Get-Item -LiteralPath $formBinFull).Length)
Write-Host ("  dump:    {0} bytes" -f (Get-Item -LiteralPath $expectedDump).Length)

if ($Keep) {
    Write-Host "Scratch directory kept: $workRoot"
} else {
    Remove-Item -LiteralPath $workRoot -Recurse -Force -ErrorAction SilentlyContinue
}
