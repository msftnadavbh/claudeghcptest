<#
.SYNOPSIS
Switch Claude Desktop between GitHub Copilot and your previous configuration.

.EXAMPLE
.\ghcp.ps1 status
.\ghcp.ps1 on
.\ghcp.ps1 off
.\ghcp.ps1 on --dry-run
.\ghcp.ps1 uninstall
#>
$ErrorActionPreference = 'Stop'
$alias = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
$python = Get-Command python.exe, py.exe -CommandType Application -ErrorAction SilentlyContinue |
    Where-Object { -not $_.Source.StartsWith($alias, [StringComparison]::OrdinalIgnoreCase) } |
    Select-Object -First 1
if (-not $python) {
    Write-Error 'Python 3 was not found on PATH (the Microsoft Store alias is not supported). Install it from python.org.'
    exit 1
}
$arguments = @('-B', (Join-Path $PSScriptRoot 'scripts\ghcp_windows.py')) + $args
if ($python.Name -eq 'py.exe') { $arguments = @('-3') + $arguments }
& $python.Source @arguments
exit $LASTEXITCODE
