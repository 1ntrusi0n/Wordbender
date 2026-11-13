[CmdletBinding()]
param(
    [string]$PythonPath = "",
    [switch]$SkipInstall,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$projectRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$buildDirectory = Join-Path $projectRoot "build"
$distDirectory = Join-Path $projectRoot "dist"

# PyInstaller may replace its own output; keep both targets inside this checkout.
foreach ($target in @($buildDirectory, $distDirectory)) {
    $resolvedTarget = [IO.Path]::GetFullPath($target)
    if (-not $resolvedTarget.StartsWith($projectRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Build output escapes the project directory: $resolvedTarget"
    }
}

if (-not $PythonPath) {
    $PythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $PythonPath)) {
        if ($SkipInstall) { throw "The build environment does not exist: $PythonPath" }
        & py -3.15 -c "import struct,sys; assert sys.version_info[:3] == (3,15,1) and struct.calcsize('P') == 8, 'Python 3.15.1 x64 is required'"
        if ($LASTEXITCODE -ne 0) { throw "Python 3.15.1 x64 is required to create the build environment." }
        & py -3.15 -m venv (Join-Path $projectRoot ".venv")
        if ($LASTEXITCODE -ne 0) { throw "Could not create the build environment." }
    }
}
$PythonPath = (Resolve-Path -LiteralPath $PythonPath).Path

Push-Location -LiteralPath $projectRoot
try {
    & $PythonPath -B -c "import struct,sys; assert sys.platform == 'win32' and sys.version_info[:3] == (3,15,1) and struct.calcsize('P') == 8, 'Windows with Python 3.15.1 x64 is required'"
    if ($LASTEXITCODE -ne 0) { throw "Use Windows and Python 3.15.1 x64 for this release." }
    if (-not $SkipInstall) {
        & $PythonPath -m pip install --disable-pip-version-check -r (Join-Path $projectRoot "requirements-build.txt")
        if ($LASTEXITCODE -ne 0) { throw "Installing the pinned build requirements failed." }
    }
    & $PythonPath -B (Join-Path $projectRoot "packaging\prepare_build.py") prepare
    if ($LASTEXITCODE -ne 0) { throw "Build environment or metadata validation failed." }
    if (-not $SkipTests) {
        $previousQtPlatform = [Environment]::GetEnvironmentVariable("QT_QPA_PLATFORM", "Process")
        try {
            $env:QT_QPA_PLATFORM = "offscreen"
            & $PythonPath -B -m unittest discover -s tests -v
            if ($LASTEXITCODE -ne 0) { throw "Tests failed; no release was built." }
        }
        finally {
            [Environment]::SetEnvironmentVariable("QT_QPA_PLATFORM", $previousQtPlatform, "Process")
        }
    }
    & $PythonPath -m PyInstaller --noconfirm --clean --distpath $distDirectory --workpath $buildDirectory (Join-Path $projectRoot "Wordbender.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
    & $PythonPath -B (Join-Path $projectRoot "packaging\prepare_build.py") archive
    if ($LASTEXITCODE -ne 0) { throw "Release archive creation failed." }
}
finally {
    Pop-Location
}
