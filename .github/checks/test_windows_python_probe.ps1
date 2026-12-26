# Run freevideo.ps1's Select-FreeVideoPython (between "freevideo-python-probe: begin" and "end") on stand-in Pythons:
# one whose ssl cannot be loaded is passed over for the next candidate, none usable leaves the choice empty, and a Python
# the user named is never passed over and is reported with the reason. Windows PowerShell 5.1 and PowerShell 7 (also on
# Linux); ASCII only, so 5.1 reads this file without a byte order mark.
# The stand-ins answer as python_probe.py does (the reason on one line, exit 3 or 1), so no Python is needed. When one is
# on the computer, the real probe is also run on a Python whose ssl cannot be loaded, and with -Python32 on a real 32-bit
# one. Nothing is installed either way.
param([string]$Python, [switch]$NoPython, [string]$Python32)
$ErrorActionPreference = 'Stop'
$windows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
if ($NoPython) { $Python = '' }
elseif (-not $Python) {
    # The Microsoft Store stand-in for python.exe is not a Python and opens the Store, so it is not used.
    $found = @(Get-Command python.exe, python3 -ErrorAction SilentlyContinue | Where-Object { $_.Source -and $_.Source -notlike '*\Microsoft\WindowsApps\*' })
    if ($found) { $Python = $found[0].Source }
}
$repository = Split-Path $PSScriptRoot -Parent
$entry = [IO.File]::ReadAllText((Join-Path $repository 'freevideo.ps1'))
$begin = $entry.IndexOf('# freevideo-python-probe: begin')
$end = $entry.IndexOf('# freevideo-python-probe: end')
if ($begin -lt 0 -or $end -lt $begin) { throw 'freevideo.ps1 has no Python probe block' }
. ([scriptblock]::Create($entry.Substring($begin, $end - $begin)))
$probe = Join-Path $repository 'freevideo_engine/python_probe.py'
$folder = Join-Path ([IO.Path]::GetTempPath()) ('fv-probe-' + [guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($folder) | Out-Null

$wrapperText = @'
"""A Python whose ssl cannot be loaded: the real one, with ssl made unimportable for whatever it is asked to run."""
import runpy, sys
args = sys.argv[1:]
sys.modules['ssl'] = None
if '-c' in args:
    at = args.index('-c')
    sys.argv = ['-c'] + args[at + 2:]
    exec(compile(args[at + 1], '<string>', 'exec'), {'__name__': '__main__'})
else:
    at = 0
    while args[at].startswith('-'):
        at += 2 if args[at] == '-X' else 1
    sys.argv = args[at:]
    runpy.run_path(args[at], run_name='__main__')
'@

function New-Command {
    param([string]$Name, [string]$WindowsBody, [string]$UnixBody)
    $path = Join-Path $folder ($Name + $(if ($windows) { '.cmd' } else { '' }))
    if ($windows) { [IO.File]::WriteAllText($path, "@echo off`r`n$WindowsBody`r`n") }
    else { [IO.File]::WriteAllText($path, "#!/bin/sh`n$UnixBody`n"); & chmod +x $path }
    return $path
}
function New-AnsweringPython {
    param([string]$Name, [int]$Code, [string]$Reason)
    $body = "exit /b $Code"
    if ($Reason) { $body = "echo $Reason`r`n$body" }
    return New-Command $Name $body "echo '$Reason'; exit $Code"
}
function New-NoSslPython {
    param([string]$Name)
    $wrapper = Join-Path $folder ($Name + '.py')
    [IO.File]::WriteAllText($wrapper, $wrapperText.Replace("`r`n", "`n"))
    return New-Command $Name "`"$Python`" `"$wrapper`" %*" "exec '$Python' '$wrapper' `"`$@`""
}

$noSsl = New-AnsweringPython 'answer-no-ssl' 3 'cannot load ssl: DLL load failed while importing _ssl'
$noSslToo = New-AnsweringPython 'answer-no-ssl-too' 3 'cannot load ssl: DLL load failed while importing _ssl'
$old = New-AnsweringPython 'answer-old' 1 'Python 3.8 is older than 3.9'
$small = New-AnsweringPython 'answer-32' 1 'Python 3.12 is a 32-bit Python, and FreeVideo needs a 64-bit one'
$good = New-AnsweringPython 'answer-good' 0 ''
$missing = Join-Path $folder 'python-missing'
$failures = @()
function Check($condition, $text) { if (-not $condition) { $script:failures += $text } }
try {
    $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @(, @($good))
    Check ($result.Path -eq $good) "a working Python is chosen: '$($result.Path)'"

    $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @((, $missing), (, $noSsl), (, $old), (, $good))
    Check ($result.Path -eq $good) "a missing, an ssl-less and an old Python are passed over for the next candidate: '$($result.Path)'"

    $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @((, $noSsl), (, $noSslToo))
    Check (-not $result.Path) 'no candidate can load ssl: nothing is chosen (the isolated Python is installed then)'

    $result = Select-FreeVideoPython -Probe $probe -Named $noSsl -Candidates @((, $good))
    Check (-not $result.Path) 'a named Python that cannot load ssl is not replaced by the next candidate'
    Check ($result.Problem -like "*$noSsl*" -and $result.Problem -like '*cannot load ssl*') "the reason names the Python and the module: '$($result.Problem)'"

    $result = Select-FreeVideoPython -Probe $probe -Named $old -Candidates @((, $good))
    Check (-not $result.Path -and $result.Problem -like '*older than 3.9*') "a named old Python is reported: '$($result.Problem)'"

    # py.exe -3 may start a 32-bit Python: the next candidate is asked, and alone it leaves the choice empty.
    $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @(@($small, '-3'), (, $good))
    Check ($result.Path -eq $good) "a 32-bit Python is passed over: '$($result.Path)'"
    $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @(, @($small, '-3'))
    Check (-not $result.Path) 'only a 32-bit Python: nothing is chosen (the isolated Python is installed then)'
    $result = Select-FreeVideoPython -Probe $probe -Named $small -Candidates @((, $good))
    Check (-not $result.Path -and $result.Problem -like "*$small*32-bit Python*") "a named 32-bit Python is reported: '$($result.Problem)'"

    $result = Select-FreeVideoPython -Probe $probe -Named $missing -Candidates @((, $good))
    Check (-not $result.Path -and $result.Problem -like '*not found*') "a named Python that is missing is reported: '$($result.Problem)'"

    $result = Select-FreeVideoPython -Probe $probe -Named $good -Candidates @((, $noSsl))
    Check ($result.Path -eq $good) 'a named working Python is used'

    # A candidate that is a launcher with an argument (py.exe -3) keeps its argument.
    $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @(, @($good, '-3'))
    Check ($result.Path -eq $good -and @($result.Prefix).Count -eq 1 -and $result.Prefix[0] -eq '-3') 'the arguments of a launcher candidate are kept'

    if ($Python) {
        $real = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @(, @($Python))
        Check ($real.Path -eq $Python) "the real probe accepts a working Python: '$($real.Problem)'"
        $broken = New-NoSslPython 'real-no-ssl'
        $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @((, $broken), (, $Python))
        Check ($result.Path -eq $Python) "a real Python whose ssl cannot load is passed over: '$($result.Path)'"
        $result = Select-FreeVideoPython -Probe $probe -Named $broken -Candidates @((, $Python))
        Check (-not $result.Path -and $result.Problem -like '*cannot load ssl*') "the real probe names ssl for a named Python: '$($result.Problem)'"
        if ($Python32) {
            $result = Select-FreeVideoPython -Probe $probe -Named '' -Candidates @((, $Python32), (, $Python))
            Check ($result.Path -eq $Python) "a real 32-bit Python is passed over: '$($result.Path)'"
            $result = Select-FreeVideoPython -Probe $probe -Named $Python32 -Candidates @((, $Python))
            Check (-not $result.Path -and $result.Problem -like '*32-bit Python*') "a real 32-bit Python that is named is reported: '$($result.Problem)'"
        }
    } else { Write-Host 'No Python on this computer: the checks on the real probe were skipped.' }

    Check ($entry -match 'Select-FreeVideoPython -Probe' -and $entry -notmatch "version_info >= \(3, 9\) else 1\)' 2>") 'freevideo.ps1 chooses through the function and keeps no version-only check'
} finally {
    Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
}
if ($failures) { $failures | ForEach-Object { Write-Host "FAIL: $_" }; exit 1 }
Write-Host 'Python probe checks passed.'
# The last real probe run above exits non-zero on purpose (a Python whose ssl cannot load); the runner takes
# `$LASTEXITCODE` as this script's result, so a pass says so itself.
exit 0
