# Runs outside the installation so Windows can release the executable and DLLs.
# Windows PowerShell 5.1; never invoked through a generated command string.
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$RequestPath, [switch]$NoRestart)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$managed = [ordered]@{
    'Wordbender.exe' = 'file'; '_internal' = 'directory'; 'README.md' = 'file'
    'THIRD_PARTY_NOTICES.md' = 'file'; 'THIRD_PARTY_NOTICES' = 'directory'; 'VALIDATION.md' = 'file'
}

function Absolute([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value) -or
        $Value -notmatch '^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+\\[^\\/]+(?:\\|$))' -or
        $Value.StartsWith('\\?\') -or $Value.StartsWith('\\.\') -or $Value.Contains('"')) {
        throw 'An ordinary absolute Windows path is required.'
    }
    $result = [IO.Path]::GetFullPath($Value)
    $root = [IO.Path]::GetPathRoot($result)
    if ($result.Substring($root.Length).Contains(':')) { throw 'Alternate data streams are not allowed.' }
    if ($result.Length -gt $root.Length) { $result = $result.TrimEnd([char[]]'\/') }
    return $result
}

function Inside([string]$Path, [string]$Root) {
    return (Absolute $Path).StartsWith(((Absolute $Root).TrimEnd([char[]]'\/') + '\'), [StringComparison]::OrdinalIgnoreCase)
}
function Assert-Inside([string]$Path, [string]$Root) {
    if (-not (Inside $Path $Root)) { throw "Path is outside its permitted directory: $Path" }
}
function NoLinks([string]$Path) {
    $current = Absolute $Path
    while ($current) {
        if (Test-Path -LiteralPath $current) {
            $item = Get-Item -LiteralPath $current -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Reparse points are not permitted: $current"
            }
        }
        $parent = [IO.Path]::GetDirectoryName($current)
        if ([string]::IsNullOrEmpty($parent) -or $parent -eq $current) { break }
        $current = $parent
    }
}
function NoLinksTree([string]$Path) {
    NoLinks $Path
    $pending = New-Object 'Collections.Generic.Stack[string]'
    $pending.Push($Path)
    while ($pending.Count -gt 0) {
        $item = Get-Item -LiteralPath $pending.Pop() -Force
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Reparse points are not permitted: $($item.FullName)"
        }
        if ($item.PSIsContainer) {
            foreach ($child in @(Get-ChildItem -LiteralPath $item.FullName -Force)) {
                Assert-Inside $child.FullName $Path
                $pending.Push($child.FullName)
            }
        }
    }
}
function Retry([scriptblock]$Operation) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        try { & $Operation; return }
        catch {
            if ($timer.Elapsed.TotalSeconds -ge 10) { throw }
            Start-Sleep -Milliseconds 200
        }
    }
}
function MoveChecked([string]$Source, [string]$Destination, [string]$SourceRoot, [string]$DestinationRoot) {
    Retry {
        Assert-Inside $Source $SourceRoot
        Assert-Inside $Destination $DestinationRoot
        NoLinksTree $Source
        NoLinks $Destination
        if (Test-Path -LiteralPath $Destination) { throw "Move destination exists: $Destination" }
        Move-Item -LiteralPath $Source -Destination $Destination
    }
}
function RemoveChecked([string]$Path, [string]$Root) {
    Retry {
        Assert-Inside $Path $Root
        NoLinks $Path
        if (Test-Path -LiteralPath $Path) {
            NoLinksTree $Path
            Remove-Item -LiteralPath $Path -Recurse -Force
        }
    }
}
function CopyChecked([string]$Source, [string]$Destination, [string]$SourceRoot, [string]$DestinationRoot) {
    Assert-Inside $Source $SourceRoot
    Assert-Inside $Destination $DestinationRoot
    NoLinksTree $Source
    NoLinks $Destination
    if (Test-Path -LiteralPath $Destination) { throw "Copy destination exists: $Destination" }
    Copy-Item -LiteralPath $Source -Destination $Destination -Recurse
}
function CheckRoot([string]$Root) {
    NoLinks $Root
    if (-not (Test-Path -LiteralPath $Root -PathType Container)) { throw "Missing directory: $Root" }
    foreach ($name in $managed.Keys) {
        $path = Join-Path $Root $name
        Assert-Inside $path $Root
        NoLinks $path
        if (-not (Test-Path -LiteralPath $path)) {
            if ($name -in @('Wordbender.exe', '_internal')) { throw "Missing application file: $path" }
            continue
        }
        if (($managed[$name] -eq 'directory') -ne [bool](Get-Item -LiteralPath $path -Force).PSIsContainer) {
            throw "Unexpected application file type: $path"
        }
        NoLinksTree $path
    }
}
function CheckVersion([string]$Root, [string]$Expected) {
    $path = Join-Path $Root '_internal\build-manifest.json'
    Assert-Inside $path $Root
    NoLinks $path
    $manifest = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.application -cne 'Wordbender' -or $manifest.version -cne $Expected -or
        $manifest.architecture -cne 'x64' -or $manifest.distribution -notlike 'PyInstaller onedir*') {
        throw 'The build manifest does not match the expected release.'
    }
}

$requestDirectory = $null
$installDirectory = $null
$expectedVersion = $null
$backupDirectory = $null
$canWriteStatus = $false
$restartAllowed = $false
$committed = $false
$rollbackFailed = $false
$parentProcess = $null
$exitCode = 1
$finalError = $null
$backedUp = New-Object 'Collections.Generic.List[string]'
$attemptedCopies = New-Object 'Collections.Generic.List[string]'
function Status([string]$State, [AllowNull()][string]$Message) {
    if (-not $script:canWriteStatus) { return }
    $path = Join-Path $script:requestDirectory 'status.json'
    $temporary = Join-Path $script:requestDirectory ('status.' + [Guid]::NewGuid().ToString('N') + '.tmp')
    Assert-Inside $path $script:requestDirectory
    Assert-Inside $temporary $script:requestDirectory
    NoLinks $path
    NoLinks $temporary
    $json = [ordered]@{state=$State; error=$Message; version=$script:expectedVersion; backup_dir=$script:backupDirectory} | ConvertTo-Json -Compress
    [IO.File]::WriteAllText($temporary, $json, (New-Object Text.UTF8Encoding($false)))
    Retry {
        if ([IO.File]::Exists($path)) { [IO.File]::Replace($temporary, $path, [NullString]::Value) }
        else { [IO.File]::Move($temporary, $path) }
    }
}

try {
    $resolvedRequest = Absolute $RequestPath
    NoLinks $resolvedRequest
    $request = Get-Content -LiteralPath $resolvedRequest -Raw -Encoding UTF8 | ConvertFrom-Json
    $requestDirectory = Absolute ([string]$request.request_dir)
    if (-not $requestDirectory.Equals([IO.Path]::GetDirectoryName($resolvedRequest), [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The request must be directly inside request_dir.'
    }
    NoLinks $requestDirectory
    $canWriteStatus = $true
    $installDirectory = Absolute ([string]$request.install_dir)
    $stagedDirectory = Absolute ([string]$request.staged_dir)
    $expectedVersion = [string]$request.expected_version
    if ($expectedVersion -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid release version.' }
    if ($installDirectory -eq [IO.Path]::GetPathRoot($installDirectory) -or
        $installDirectory -eq $requestDirectory -or (Inside $requestDirectory $installDirectory) -or (Inside $installDirectory $requestDirectory)) {
        throw 'Installation and staging must be separate, non-root directories.'
    }
    Assert-Inside $stagedDirectory $requestDirectory
    $parentId = 0
    if (-not [int]::TryParse([string]$request.parent_pid, [ref]$parentId) -or $parentId -lt 0 -or $parentId -eq $PID) {
        throw 'Invalid parent process.'
    }
    CheckRoot $installDirectory
    CheckRoot $stagedDirectory
    CheckVersion $stagedDirectory $expectedVersion
    $probe = Join-Path $installDirectory ('.wordbender-update-probe-' + [Guid]::NewGuid().ToString('N'))
    Assert-Inside $probe $installDirectory
    NoLinks $probe
    try { [IO.File]::WriteAllText($probe, '') }
    finally { if (Test-Path -LiteralPath $probe) { [IO.File]::Delete($probe) } }
    if ($parentId -gt 0) {
        try {
            $parentProcess = [Diagnostics.Process]::GetProcessById($parentId)
            $null = $parentProcess.Handle
        } catch [ArgumentException] { $parentProcess = $null }
    }
    Status 'ready' $null
    if ($null -ne $parentProcess -and -not $parentProcess.WaitForExit(90000)) {
        throw 'Wordbender did not exit within 90 seconds. No files were changed.'
    }
    $applyPath = Join-Path $requestDirectory 'apply.flag'
    $consumedPath = Join-Path $requestDirectory 'apply.consumed'
    Assert-Inside $applyPath $requestDirectory
    Assert-Inside $consumedPath $requestDirectory
    NoLinks $applyPath
    NoLinks $consumedPath
    if (-not (Test-Path -LiteralPath $applyPath -PathType Leaf) -or
        [IO.File]::ReadAllText($applyPath) -cne 'apply') {
        throw 'Update canceled before installation. No files were changed.'
    }
    [IO.File]::Move($applyPath, $consumedPath)
    $restartAllowed = $true
    CheckRoot $installDirectory
    CheckRoot $stagedDirectory
    CheckVersion $stagedDirectory $expectedVersion
    Status 'applying' $null
    $backupDirectory = Join-Path $installDirectory ('.wordbender-update-backup-' + [Guid]::NewGuid().ToString('N'))
    Assert-Inside $backupDirectory $installDirectory
    NoLinks $backupDirectory
    [IO.Directory]::CreateDirectory($backupDirectory) | Out-Null
    foreach ($name in $managed.Keys) {
        $oldPath = Join-Path $installDirectory $name
        if (Test-Path -LiteralPath $oldPath) {
            MoveChecked $oldPath (Join-Path $backupDirectory $name) $installDirectory $backupDirectory
            $backedUp.Add($name)
        }
    }
    foreach ($name in $managed.Keys) {
        $newPath = Join-Path $stagedDirectory $name
        if (Test-Path -LiteralPath $newPath) {
            $attemptedCopies.Add($name)
            CopyChecked $newPath (Join-Path $installDirectory $name) $stagedDirectory $installDirectory
        }
    }
    CheckRoot $installDirectory
    CheckVersion $installDirectory $expectedVersion
    $committed = $true
    $exitCode = 0
    try { RemoveChecked $backupDirectory $installDirectory; $backupDirectory = $null }
    catch { $finalError = "Update installed; backup cleanup failed at $backupDirectory. $($_.Exception.Message)" }
    Status 'complete' $finalError
}
catch {
    $finalError = $_.Exception.Message
    if ($backupDirectory -and -not $committed) {
        $errors = New-Object 'Collections.Generic.List[string]'
        foreach ($name in $attemptedCopies) {
            try { RemoveChecked (Join-Path $installDirectory $name) $installDirectory }
            catch { $errors.Add($_.Exception.Message) }
        }
        foreach ($name in $backedUp) {
            try { MoveChecked (Join-Path $backupDirectory $name) (Join-Path $installDirectory $name) $backupDirectory $installDirectory }
            catch { $errors.Add($_.Exception.Message) }
        }
        if ($errors.Count -eq 0) {
            try { RemoveChecked $backupDirectory $installDirectory; $backupDirectory = $null }
            catch { $finalError += " Backup cleanup failed at $backupDirectory." }
        } else {
            $rollbackFailed = $true
            $finalError += " Restoration incomplete. Keep backup $backupDirectory. " + ($errors -join ' ')
        }
    }
    try {
        if ($committed) { $exitCode = 0; Status 'complete' $finalError }
        else { Status 'failed' $finalError }
    } catch { [Console]::Error.WriteLine($_.Exception.Message) }
    [Console]::Error.WriteLine($finalError)
}
finally {
    if ($null -ne $parentProcess) { $parentProcess.Dispose() }
}
if ($restartAllowed -and -not $NoRestart -and -not $rollbackFailed) {
    try {
        # The package is no longer needed after a completed install or restoration.
        try { RemoveChecked $stagedDirectory $requestDirectory } catch { }
        $executable = Join-Path $installDirectory 'Wordbender.exe'
        Assert-Inside $executable $installDirectory
        NoLinks $executable
        $arguments = '--update-result "' + $resolvedRequest + '"'
        Start-Process -FilePath $executable -WorkingDirectory $installDirectory -ArgumentList $arguments -WindowStyle Hidden | Out-Null
    } catch {
        $exitCode = 1
        $finalError = "Start Wordbender manually from $installDirectory. $($_.Exception.Message)"
        try {
            if ($committed) { Status 'complete' $finalError } else { Status 'failed' $finalError }
        } catch { [Console]::Error.WriteLine($_.Exception.Message) }
    }
}
exit $exitCode
