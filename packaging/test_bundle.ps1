[CmdletBinding()]
param(
    [string]$ArchivePath = "",
    [string]$OutputDirectory = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $ArchivePath) { $ArchivePath = Join-Path $projectRoot "dist\Wordbender-0.2.0-windows-x64.zip" }
$ArchivePath = (Resolve-Path -LiteralPath $ArchivePath).Path
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path ([IO.Path]::GetTempPath()) ("Wordbender-validation-" + [Guid]::NewGuid().ToString("N"))
}
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $OutputDirectory) { throw "Choose a new, nonexistent test directory: $OutputDirectory" }
New-Item -ItemType Directory -Path $OutputDirectory | Out-Null
$extractionDirectory = Join-Path $OutputDirectory ("extracted application " + [char]0x00E9 + " " + [char]::ConvertFromUtf32(0x1F4A1))
Expand-Archive -LiteralPath $ArchivePath -DestinationPath $extractionDirectory
$executable = Join-Path $extractionDirectory "Wordbender\Wordbender.exe"
$manifestPath = Join-Path $extractionDirectory "Wordbender\_internal\build-manifest.json"
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not ($manifest.PSObject.Properties.Name -contains "source_sha256")) { throw "The build has no runtime source hash inventory." }
foreach ($entry in $manifest.source_sha256.PSObject.Properties) {
    $sourcePath = Join-Path $projectRoot $entry.Name
    $sourceHash = (Get-FileHash -LiteralPath $sourcePath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($sourceHash -ne $entry.Value) { throw "Packaged manifest does not match current source: $($entry.Name)" }
}
$workingDirectory = Join-Path $OutputDirectory "external working directory"
New-Item -ItemType Directory -Path $workingDirectory | Out-Null
$reportPath = Join-Path $workingDirectory "smoke-report.json"

$start = New-Object System.Diagnostics.ProcessStartInfo
$start.FileName = $executable
$start.WorkingDirectory = $workingDirectory
$start.Arguments = '--smoke-test "' + $reportPath + '"'
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
$start.EnvironmentVariables["PATH"] = (Join-Path $env:SystemRoot "System32") + ";" + $env:SystemRoot
foreach ($key in @("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "VIRTUAL_ENV", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM", "QML2_IMPORT_PATH", "QML_IMPORT_PATH")) {
    $start.EnvironmentVariables.Remove($key)
}
$process = [Diagnostics.Process]::Start($start)
try {
    if (-not $process.WaitForExit(60000)) {
        $process.Kill()
        throw "The packaged smoke test exceeded 60 seconds. Artifacts: $OutputDirectory"
    }
    $exitCode = $process.ExitCode
}
finally {
    $process.Dispose()
}
if (-not (Test-Path -LiteralPath $reportPath)) { throw "The executable did not create a smoke report (exit $exitCode). Artifacts: $OutputDirectory" }
$report = Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($exitCode -ne 0 -or -not $report.success -or -not $report.frozen) {
    throw "Packaged smoke failed (exit $exitCode): $($report.error). Report: $reportPath"
}
if ($report.qt_platform -ne "windows") { throw "Expected the native Windows Qt platform; got $($report.qt_platform)." }
foreach ($artifact in $report.persistent_outputs) {
    if (-not (Test-Path -LiteralPath $artifact.path)) { throw "Output did not survive process exit: $($artifact.path)" }
    $file = Get-Item -LiteralPath $artifact.path
    $digest = (Get-FileHash -LiteralPath $artifact.path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($file.Length -ne $artifact.size -or $digest -ne $artifact.sha256) {
        throw "Persistent output size or SHA-256 mismatch: $($artifact.path)"
    }
}
$preferencesPath = Join-Path $report.fixture_directory "smoke preferences.ini"
if (-not (Test-Path -LiteralPath $preferencesPath)) { throw "Preferences did not survive process exit." }
$preferencesText = Get-Content -LiteralPath $preferencesPath -Raw -Encoding UTF8
if ($preferencesText -notmatch '(?m)^outputFolder=' -or $preferencesText -notmatch '(?m)^windowGeometry=') {
    throw "Output-folder or window-geometry preferences were not saved."
}
if ($report.PSObject.Properties.Name -contains "preferences") {
    $preferencesHash = (Get-FileHash -LiteralPath $report.preferences.path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($preferencesHash -ne $report.preferences.sha256) { throw "Preferences changed after process exit." }
}
$version = [Diagnostics.FileVersionInfo]::GetVersionInfo($executable)
if ($version.ProductName -ne "Wordbender" -or $version.CompanyName -ne "1ntrusi0n" -or $version.FileVersion -ne "0.2.0.0") {
    throw "Executable version metadata is incorrect."
}
Write-Output "Packaged native-Windows smoke passed with PATH limited to Windows directories."
Write-Output "Checks: $($report.checks.Count); persistent outputs verified after exit: $($report.persistent_outputs.Count)."
Write-Output "Bundled runtime source hashes match the current checkout."
Write-Output "Report: $reportPath"
Write-Output "Executable: $executable"
Write-Output "Version: $($version.FileVersion); company: $($version.CompanyName)"
