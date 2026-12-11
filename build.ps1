param(
    [ValidateSet("patch", "minor", "major")]
    [string]$Bump = "patch",
    [switch]$NoBump
)

$ErrorActionPreference = "Stop"
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $python = "python"
}

$argsList = @("build.py", "--bump", $Bump)
if ($NoBump) {
    $argsList += "--no-bump"
}

& $python @argsList
exit $LASTEXITCODE
