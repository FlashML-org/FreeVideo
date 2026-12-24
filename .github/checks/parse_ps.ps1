# Every *.ps1 of a source tree goes through the parsers of Windows PowerShell 5.1 and of PowerShell 7. Nothing in them is run.
#
#   pwsh -NoProfile -File parse_ps.ps1 <source tree>          (or powershell.exe -NoProfile -ExecutionPolicy Bypass -File ...)
#
# Red: an error in a file (said with file, line and column, and by which of the two), no *.ps1 at all, one of the two shells missing or of
# another version, or the two not having read the same number of files. 5.1 reads a file without a mark in the computer's own code page,
# as it does when a person starts it, so words that break there break here as well.
param(
  [Parameter(Mandatory = $true, Position = 0)][string]$Tree,
  [ValidateSet('', '5', '7')][string]$Worker = ''       # set by this script for the two it starts
)
$ErrorActionPreference = 'Stop'
$Tree = (Resolve-Path -LiteralPath $Tree).ProviderPath
if (-not (Test-Path -LiteralPath $Tree -PathType Container)) { Write-Output "$Tree is no folder"; Write-Output 'VERDICT: FAIL'; exit 1 }

if ($Worker) {
  $version = $PSVersionTable.PSVersion
  if (($Worker -eq '5' -and ($version.Major -ne 5 -or $version.Minor -ne 1)) -or ($Worker -eq '7' -and $version.Major -lt 7)) {
    Write-Output "this is PowerShell $version, not the one asked for ($Worker)"
    exit 2
  }
  $files = @(Get-ChildItem -LiteralPath $Tree -Recurse -File -Force | Where-Object { $_.Extension -ieq '.ps1' } | Sort-Object FullName)
  $bad = 0
  foreach ($file in $files) {
    $tokens, $errors = $null, $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($file.FullName, [ref]$tokens, [ref]$errors)
    foreach ($one in $errors) {
      $bad++
      Write-Output ('{0}:{1}:{2}: {3} [PowerShell {4}]' -f $file.FullName, $one.Extent.StartLineNumber, $one.Extent.StartColumnNumber, $one.Message, $version)
    }
  }
  Write-Output "PARSED $($files.Count) files, $bad errors, PowerShell $version"
  exit $(if ($bad) { 1 } else { 0 })
}

$seven = Get-Command pwsh.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$shells = [ordered]@{
  '5' = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
  '7' = $(if ($seven) { $seven.Source } else { '' })
}
$failed, $counts = $false, @()
$modules = $env:PSModulePath
try {
  # Each finds its own modules: one shell's list breaks the other. Removed, not emptied: from 7.5 on '' stays an empty list.
  Remove-Item Env:PSModulePath -ErrorAction SilentlyContinue
  foreach ($name in $shells.Keys) {
    $shell = $shells[$name]
    if (-not $shell -or -not (Test-Path -LiteralPath $shell)) {
      Write-Output "FAIL PowerShell $name is not on this computer"
      $failed = $true
      continue
    }
    $lines = @(& $shell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $PSCommandPath $Tree -Worker $name)
    $code = $LASTEXITCODE
    $lines | Write-Output
    $end = @($lines | Where-Object { $_ -match '^PARSED (\d+) files, (\d+) errors, ' })
    if ($end.Count -ne 1 -or $end[0] -notmatch '^PARSED (\d+) files, (\d+) errors, ') {
      Write-Output "FAIL PowerShell $name did not finish (exit code $code)"
      $failed = $true
      continue
    }
    $read, $wrong = [int]$Matches[1], [int]$Matches[2]
    $counts += $read
    if (-not $read) { Write-Output "FAIL PowerShell $name found no *.ps1 in $Tree"; $failed = $true }
    if ($wrong -or $code) { Write-Output "FAIL PowerShell ${name}: $wrong errors, exit code $code"; $failed = $true }
  }
} finally { $env:PSModulePath = $modules }
if ($counts.Count -ne 2 -or $counts[0] -ne $counts[1]) { Write-Output "FAIL the two did not read the same files: $($counts -join ' and ')"; $failed = $true }
Write-Output ('VERDICT: ' + $(if ($failed) { 'FAIL' } else { 'PASS' }))
exit $(if ($failed) { 1 } else { 0 })
