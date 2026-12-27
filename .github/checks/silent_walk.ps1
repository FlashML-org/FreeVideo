# FreeVideo.exe /S /D=<folder> on a real Windows, with the package itself.   Windows PowerShell 5.1, run as administrator.
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File silent_walk.ps1 -Exe <FreeVideo.exe> -Work <new folder> [-Sha256 <hash>] [-Machine auto|none|card] [-Only abcdef]
#
# Six steps, each with a time limit and one line: "OK  <step>: ..." or "BAD <step>: ...".
#   a  wrong options, an empty /D= and a relative folder end with 2 within 60 s and leave nothing running
#   b  /S /D=<a folder with a space, no quotes> installs there and nowhere else, opens no browser, ends with the expected code
#   c  the same command again does not start over
#   d  with a launcher open it ends with 3, and the open one stays
#   e  the window closed midway gives 1, and a further run goes on
#   f  /D= alone opens the window with that folder filled in and installs nothing
# -Machine none (a computer without an NVIDIA card, as GitHub's): the engine's check of the card must stop the installation, so b, c
# and the second run of e must end with 1 AND name the missing driver. card: b and c must end with 0. auto looks as FreeVideo does.
# -Only: the letters of the steps to make, b and c together (c looks at what b installed). Without it all six.
# The last line is VERDICT: PASS, FAIL or CANNOT TELL (something of the walk itself did not work). Only PASS exits with 0.
# Ends only processes it recorded (id and start time) as started by it, and deletes nothing.
param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [Parameter(Mandatory = $true)][string]$Work,
    [string]$Sha256 = '',
    [ValidateSet('auto', 'none', 'card')][string]$Machine = 'auto',
    [ValidatePattern('^[a-f]{1,6}$')][string]$Only = 'abcdef'
)
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public class FvWindow { public IntPtr Handle; public int Owner; public string Title; }
public static class FvWindows {
    delegate bool Each(IntPtr window, IntPtr value);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll")] static extern bool EnumWindows(Each each, IntPtr value);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll", SetLastError = true)] static extern bool PostMessage(IntPtr window, uint message, IntPtr w, IntPtr l);
    public static FvWindow[] Visible() {
        List<FvWindow> found = new List<FvWindow>();
        EnumWindows(delegate(IntPtr window, IntPtr value) {
            if (IsWindowVisible(window)) {
                StringBuilder text = new StringBuilder(300);
                GetWindowText(window, text, 300);
                StringBuilder kind = new StringBuilder(300);
                GetClassName(window, kind, 300);
                // The launcher makes a console for its helpers and hides it at once; that one is not its window.
                if (text.Length > 0 && kind.ToString() != "ConsoleWindowClass" && kind.ToString() != "PseudoConsoleWindow") {
                    uint process; GetWindowThreadProcessId(window, out process);
                    FvWindow row = new FvWindow(); row.Handle = window; row.Owner = (int)process; row.Title = text.ToString();
                    found.Add(row);
                }
            }
            return true;
        }, IntPtr.Zero);
        return found.ToArray();
    }
    public static bool Close(IntPtr window) { return PostMessage(window, 0x0010, IntPtr.Zero, IntPtr.Zero); }   // WM_CLOSE, as the X of the window
}
'@

$DRIVER = 'nvidia-smi is missing'          # the engine's own words on a computer without a card (freevideo_engine/system.py)
$BROWSERS = @('msedge.exe', 'chrome.exe', 'firefox.exe', 'iexplore.exe', 'brave.exe', 'opera.exe', 'vivaldi.exe')
$STARTS = 'fv-silent-starts'
$BIG = 1MB
$STEPS = @('a', 'b', 'c', 'd', 'e', 'f' | Where-Object { $Only.Contains($_) })

$script:Family = New-Object System.Collections.ArrayList     # every process this walk started, directly or not
$script:Started = New-Object System.Collections.ArrayList    # every program start Windows told about
$script:Lines = @{}
$script:Reason = ''
$script:StepEnd = Get-Date
$script:Shown = @{}
$script:Traced = $false
$script:First = $null                                         # what step b leaves for step c

function Say([string]$text) { Write-Host $text }
function Note([string]$text) { Write-Host ('     note: ' + (($text -replace '\s+', ' ').Trim())) }
function Wrong([string]$text) { throw $text }
function Unknown([string]$text) { throw ('cannot tell: ' + $text) }
function Get-Field($row, [string]$name) {
    if ($null -eq $row) { return $null }
    $found = $row.PSObject.Properties[$name]
    if ($null -eq $found) { return $null }
    return $found.Value
}
function Read-Json([string]$path) {
    try { return (Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json) } catch { return $null }
}
function Read-Text([string]$path) {
    try { return [string](Get-Content -LiteralPath $path -Raw -Encoding UTF8) } catch { return '' }
}
function From-Codes([int[]]$codes) { return -join ($codes | ForEach-Object { [char]$_ }) }

# ---- processes: only what this walk started -------------------------------------------------------------------------------
function Test-Same([datetime]$one, [datetime]$other) { return [math]::Abs(($one - $other).TotalSeconds) -lt 0.1 }
function Add-ToFamily([int]$id, [datetime]$born, [string]$name, [string]$line) {
    [void]$script:Family.Add([pscustomobject]@{ Id = $id; Born = $born; Gone = $null; Name = $name; Line = $line })
}
function Update-Family {
    # A child belongs to it when its parent does and was there when the child was born; so does a program run from the walk's own folder.
    $rows = @(Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId, CreationDate, Name, ExecutablePath, CommandLine -OperationTimeoutSec 30 |
        Where-Object { $null -ne $_.CreationDate -and $_.ProcessId -ne $PID })
    $now = Get-Date
    $byId = @{}
    foreach ($row in $rows) { $byId[[int]$row.ProcessId] = $row }
    foreach ($member in $script:Family) {
        if ($null -ne $member.Gone) { continue }
        $row = $byId[[int]$member.Id]
        if ($null -eq $row -or -not (Test-Same $row.CreationDate $member.Born)) { $member.Gone = $now }
    }
    do {
        $added = $false
        foreach ($row in $rows) {
            $known = $false; $mine = $false
            foreach ($member in $script:Family) {
                if ($member.Id -eq [int]$row.ProcessId -and (Test-Same $row.CreationDate $member.Born)) { $known = $true; break }
                if ($member.Id -eq [int]$row.ParentProcessId -and $row.CreationDate -ge $member.Born.AddSeconds(-0.1) -and
                    ($null -eq $member.Gone -or $row.CreationDate -le $member.Gone)) { $mine = $true }
            }
            if ($known) { continue }
            if (-not $mine -and $row.ExecutablePath) {
                $mine = ([string]$row.ExecutablePath).StartsWith($script:Root + '\', [StringComparison]::OrdinalIgnoreCase)
            }
            if ($mine) { Add-ToFamily ([int]$row.ProcessId) $row.CreationDate ([string]$row.Name) ([string]$row.CommandLine); $added = $true }
        }
    } while ($added)
}
function Get-Alive { return @($script:Family | Where-Object { $null -eq $_.Gone }) }
function Get-Names($members) { return ((@($members) | ForEach-Object { '{0} ({1})' -f $_.Name, $_.Id }) -join ', ') }
function Stop-Family {
    for ($round = 0; $round -lt 4; $round++) {
        Update-Family
        $alive = @(Get-Alive)
        if ($alive.Count -eq 0) { return }
        foreach ($member in $alive) {
            try {
                $process = [System.Diagnostics.Process]::GetProcessById([int]$member.Id)
                $null = $process.Handle                       # held: the id can not go to another program from here on
                if (Test-Same $process.StartTime $member.Born) { $process.Kill(); [void]$process.WaitForExit(10000) }
            } catch { }                                       # it ended by itself, or Windows refuses: looked at again below
        }
    }
    Update-Family
    $alive = @(Get-Alive)
    if ($alive.Count) { Unknown ('processes of the walk could not be ended: ' + (Get-Names $alive)) }
}

# ---- browsers: Windows tells of every program that starts, also one that ends at once ----------------------------------------
function Read-Starts {
    if (-not $script:Traced) { return }
    foreach ($item in @(Get-Event -SourceIdentifier $STARTS -ErrorAction SilentlyContinue)) {
        $row = $item.SourceEventArgs.NewEvent
        [void]$script:Started.Add([pscustomobject]@{ Name = [string]$row.ProcessName; Id = [int]$row.ProcessID; Parent = [int]$row.ParentProcessID })
        Remove-Event -EventIdentifier $item.EventIdentifier -ErrorAction SilentlyContinue
    }
}
function Assert-NoBrowser([int]$from) {
    Start-Sleep -Seconds 4
    Read-Starts
    Update-Family
    if (-not $script:Traced) { Unknown 'Windows does not tell this walk which programs start (run it as administrator), so a browser could be missed' }
    $all = @($script:Started)
    $new = @(if ($all.Count -gt $from) { $all[$from..($all.Count - 1)] })
    if (@($new | Where-Object { $_.Name -like 'FreeVide*' }).Count -eq 0) { Unknown 'the start of FreeVideo itself was not told, so a browser could be missed' }
    $browserIds = @{}
    foreach ($row in $all) { if ($BROWSERS -contains $row.Name) { $browserIds[$row.Id] = $true } }
    foreach ($id in $script:BrowsersBefore) { $browserIds[$id] = $true }
    foreach ($row in $new) {
        if ($BROWSERS -notcontains $row.Name -or $browserIds.ContainsKey($row.Parent)) { continue }    # a browser's own helper
        if (@($script:Family | Where-Object { $_.Id -eq $row.Parent }).Count) { Wrong ('it opened a browser: ' + $row.Name) }
        Unknown ('{0} started meanwhile, by process {1}, which is not known to be FreeVideo' -f $row.Name, $row.Parent)
    }
}

# ---- the launcher as a person starts it ------------------------------------------------------------------------------------
function New-Place([string]$name) {
    $base = Join-Path $script:Root $name
    $place = [pscustomobject]@{ Name = $name; Base = $base; Home = (Join-Path $base 'launcher'); Local = (Join-Path $base 'Local AppData')
        Documents = (Join-Path $base 'Documents'); Temp = (Join-Path $base 'Temp'); Here = (Join-Path $base 'here'); Folder = (Join-Path $base 'my FreeVideo') }
    foreach ($folder in $place.Home, $place.Local, $place.Documents, $place.Temp, $place.Here) { [void](New-Item -ItemType Directory -Path $folder) }
    return $place                                             # Folder is not made: the installation makes it
}
function Start-Program([string]$file, [string]$arguments, $place) {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $file
    $info.Arguments = $arguments                              # passed on as it stands: no quotes are added
    $info.WorkingDirectory = $place.Here
    $info.UseShellExecute = $false
    # Nothing of the job reaches it: no engine folder, no switched off page environment, no Python, no hidden card.
    foreach ($key in @($info.EnvironmentVariables.Keys)) {
        if ($key -match '^(freevideo_|cuda_|python|uv_|pip_|qt_|virtual_env|conda)') { $info.EnvironmentVariables.Remove($key) }
    }
    $info.EnvironmentVariables['FREEVIDEO_LAUNCHER_HOME'] = $place.Home
    $info.EnvironmentVariables['FREEVIDEO_DOCUMENTS_HOME'] = $place.Documents
    $info.EnvironmentVariables['LOCALAPPDATA'] = $place.Local
    $info.EnvironmentVariables['TEMP'] = $place.Temp
    $info.EnvironmentVariables['TMP'] = $place.Temp
    $process = [System.Diagnostics.Process]::Start($info)
    $null = $process.Handle                                   # kept, so the exit code can be read afterwards
    Add-ToFamily $process.Id $process.StartTime (Split-Path $file -Leaf) $arguments
    $script:Shown = @{}
    return $process
}
function Start-Launcher([string]$arguments, $place) {
    Say ('     FreeVideo.exe ' + $arguments)
    return (Start-Program $script:Launcher $arguments $place)
}
function Get-OurWindows {
    $ids = @{}
    foreach ($member in @(Get-Alive)) { $ids[[int]$member.Id] = $true }
    return @([FvWindows]::Visible() | Where-Object { $ids.ContainsKey($_.Owner) })
}
function Get-End([double]$seconds) {
    $end = (Get-Date).AddSeconds($seconds)
    if ($end -gt $script:StepEnd) { return $script:StepEnd }
    return $end
}
function Look {
    Update-Family
    Read-Starts
    foreach ($window in @(Get-OurWindows)) { $script:Shown[$window.Title] = $true }
}
function Wait-Exit($process, [double]$seconds) {
    # The seconds it took, or -1 when it is still there at the end of the time.
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    $end = Get-End $seconds
    while (-not $process.HasExited) {
        if ((Get-Date) -ge $end) { return -1 }
        Look
        [void]$process.WaitForExit(400)
    }
    $process.WaitForExit()
    return [math]::Round($clock.Elapsed.TotalSeconds, 1)
}
function Wait-Window($process, [double]$seconds) {
    $end = Get-End $seconds
    while ((Get-Date) -lt $end) {
        if ($process.HasExited) { Wrong ('it ended with {0} before its window was there' -f $process.ExitCode) }
        Look
        $windows = @(Get-OurWindows)
        if ($windows.Count) { return $windows[0] }
        Start-Sleep -Milliseconds 300
    }
    Wrong ('no window in {0} s' -f $seconds)
}

# The keys of the two questions the window may ask before it closes, in English and Chinese (launcher/Main.qml).
$CLOSE_KEYS = @('Pause and close', 'Exit', (From-Codes 0x6682, 0x505C, 0x5E76, 0x9000, 0x51FA), (From-Codes 0x9000, 0x51FA))
function Find-Key($window) {
    $element = [System.Windows.Automation.AutomationElement]
    [System.Windows.Automation.Condition[]]$names = @($CLOSE_KEYS | ForEach-Object { New-Object System.Windows.Automation.PropertyCondition($element::NameProperty, [string]$_) })
    $any = New-Object System.Windows.Automation.OrCondition -ArgumentList (, $names)
    $button = New-Object System.Windows.Automation.PropertyCondition($element::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
    [System.Windows.Automation.Condition[]]$two = @($any, $button)
    $both = New-Object System.Windows.Automation.AndCondition -ArgumentList (, $two)
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($window.Handle)
    return $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $both)
}
function Close-Launcher($process, $window, [double]$seconds) {
    # The X of the window, then the answer a person gives. The keys pressed, or an exception.
    $pressed = @(); $end = Get-End $seconds; $asked = [datetime]::MinValue; $trouble = ''
    while (-not $process.HasExited) {
        if ((Get-Date) -ge $end) { Unknown ('the window did not close; keys pressed: [{0}] {1}' -f ($pressed -join ', '), $trouble) }
        if (((Get-Date) - $asked).TotalSeconds -gt 15) { [void][FvWindows]::Close($window.Handle); $asked = Get-Date }
        try {
            $key = Find-Key $window
            if ($null -ne $key) {
                $name = $key.Current.Name
                $key.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                $pressed += $name
            }
        } catch { $trouble = $_.Exception.Message }           # the window went away meanwhile, or is not ready
        [void]$process.WaitForExit(300)
    }
    $process.WaitForExit()
    Look
    return ($pressed -join ', ')
}
function Get-Fields($window) {
    $edit = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
    $values = @()
    try {
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($window.Handle)
        foreach ($field in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $edit)) {
            try { $values += [string]$field.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch { }
        }
    } catch { }
    return $values
}

# ---- what is on the disk ---------------------------------------------------------------------------------------------------
function Get-Engine($place) { return (Join-Path $place.Folder 'FreeVideo-engine') }
function Get-Receipt($place) { return (Join-Path (Get-Engine $place) 'envs\page\freevideo-page.json') }
function Get-EngineRecord($place) { return (Join-Path (Get-Engine $place) 'launcher\engine-install.json') }
function Get-Stamp([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return '' }
    $item = Get-Item -LiteralPath $path -Force
    return ('{0}|{1}' -f $item.Length, $item.LastWriteTimeUtc.Ticks)
}
function Get-BigFiles($place) {
    # What was downloaded and unpacked: Python, the packages, the cache and the models. Path -> size and time.
    $found = @{}
    foreach ($part in 'envs', 'python', 'downloads', 'models') {
        $folder = Join-Path (Get-Engine $place) $part
        if (-not (Test-Path -LiteralPath $folder)) { continue }
        foreach ($file in @(Get-ChildItem -LiteralPath $folder -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.Length -ge $BIG })) {
            $found[$file.FullName] = '{0}|{1}' -f $file.Length, $file.LastWriteTimeUtc.Ticks
        }
    }
    return $found
}
function Get-Uv($place) {
    # The first download of an installation: the tool that fetches the rest. Null until it is in place.
    return (Get-Item -LiteralPath (Join-Path (Get-Engine $place) 'tools\uv.exe') -Force -ErrorAction SilentlyContinue)
}
function Get-InstallStarts($place) {
    $text = Read-Text (Join-Path (Get-Engine $place) 'launcher\engine-install.log')
    return ([regex]::Matches($text, 'Engine install started')).Count
}
function Get-Logs($place) {
    $folder = Join-Path $place.Home 'errors'
    if (-not (Test-Path -LiteralPath $folder)) { return @() }
    return @(Get-ChildItem -LiteralPath $folder -Filter '*.log' -File | Sort-Object Name)
}
function Get-NewLogs($place, [int]$before) {
    $all = @(Get-Logs $place)
    if ($all.Count -le $before) { return '' }
    return ((@($all[$before..($all.Count - 1)]) | ForEach-Object { Read-Text $_.FullName }) -join "`n")
}
function Get-Around {
    # The places of this account where an installer could leave something.
    $found = @{}
    $places = @($env:USERPROFILE, $env:LOCALAPPDATA, $env:APPDATA, $env:ProgramData, ($env:SystemDrive + '\'),
        [Environment]::GetFolderPath('MyDocuments'), (Join-Path $env:LOCALAPPDATA 'Programs'))
    foreach ($place in $places) {
        if (-not $place -or -not (Test-Path -LiteralPath $place)) { continue }
        foreach ($item in @(Get-ChildItem -LiteralPath $place -Force -ErrorAction SilentlyContinue)) { $found[$item.FullName] = $true }
    }
    return $found
}
function Test-OnlyScreenCache([string]$folder) {
    # The window's own library (Qt) keeps what it worked out for drawing in the account's folder of local data, under the name of the
    # program. It asks Windows for that folder and not the environment, so it is the real one here. Nothing else may be in there.
    $all = @(Get-ChildItem -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName.Substring($folder.Length).TrimStart('\') })
    Note ('in ' + (Split-Path $folder -Leaf) + ' of the local data: ' + $all.Count + ' entries: ' + (($all | Select-Object -First 40) -join ', '))
    $other = @($all | Where-Object { $_ -notmatch '^(FreeVideo|(FreeVideo\\)?cache(\\(qmlcache(\\[^\\]+)?|q[\w.-]*(pipelinecache|shadercache)[^\\]*(\\[^\\]+)?))?)$' })
    if ($other.Count) { Note ('not of the drawing cache: ' + (($other | Select-Object -First 40) -join ', ')) }
    return ($all.Count -gt 1 -and $other.Count -eq 0)
}
function Assert-OnlyThere($place, $before) {
    $after = Get-Around
    $new = @($after.Keys | Where-Object { -not $before.ContainsKey($_) -and -not $_.StartsWith($script:Root, [StringComparison]::OrdinalIgnoreCase) })
    $ours = @($new | Where-Object { (Split-Path $_ -Leaf) -match 'freevideo|^\.?uv$|python|^\.cache$' })
    $cache = Join-Path $env:LOCALAPPDATA 'FreeVideo'
    if ($ours -contains $cache -and (Test-OnlyScreenCache $cache)) { $ours = @($ours | Where-Object { $_ -ne $cache }) }
    if ($ours.Count) { Wrong ('something was put outside the chosen folder: ' + ($ours -join ', ')) }
    if ($new.Count) { Note ('new in the account meanwhile, not of FreeVideo by its name: ' + ($new -join ', ')) }
    $python = @(foreach ($folder in $place.Home, $place.Local, $place.Documents, $place.Temp, $place.Here) {
        Get-ChildItem -LiteralPath $folder -Recurse -Filter 'python.exe' -File -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName } })
    if ($python.Count) { Wrong ('a Python was put outside the chosen folder: ' + ($python -join ', ')) }
    $engines = @(Get-ChildItem -LiteralPath $place.Base -Recurse -Directory -Filter 'FreeVideo-engine' -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    if ($engines.Count -ne 1 -or $engines[0] -ne (Get-Engine $place)) { Wrong ('engine folders: ' + ($engines -join ', ')) }
}
function Save-Evidence($place, [string]$name) {
    # Copies for reading afterwards; it never changes a result.
    try {
        $folder = Join-Path $script:Evidence $name
        [void](New-Item -ItemType Directory -Force -Path $folder)
        foreach ($file in @(Get-Logs $place)) { Copy-Item -LiteralPath $file.FullName -Destination $folder }
        foreach ($path in (Get-EngineRecord $place), (Join-Path (Get-Engine $place) 'launcher\engine-install.log'), (Join-Path $place.Home 'comfy-launcher.json')) {
            if (Test-Path -LiteralPath $path) { Copy-Item -LiteralPath $path -Destination $folder -Force }
        }
        $log = @(Get-Logs $place)
        if ($log.Count) {
            foreach ($line in @((Read-Text $log[-1].FullName) -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 12)) { Say ('     log: ' + $line) }
        }
    } catch { Note ('the evidence was not copied: ' + $_.Exception.Message) }
}
function Save-Screen([string]$name) {
    try {
        $area = [System.Windows.Forms.SystemInformation]::VirtualScreen
        $picture = New-Object System.Drawing.Bitmap($area.Width, $area.Height)
        $pen = [System.Drawing.Graphics]::FromImage($picture)
        $pen.CopyFromScreen($area.Left, $area.Top, 0, 0, $picture.Size)
        $picture.Save((Join-Path $script:Evidence ($name + '.png')), [System.Drawing.Imaging.ImageFormat]::Png)
        $pen.Dispose(); $picture.Dispose()
    } catch { Note ('no picture of the screen: ' + $_.Exception.Message) }
}

# ---- the expected end of an installation on this computer ---------------------------------------------------------------------
function Assert-End($process, $place, [int]$logsBefore) {
    $code = $process.ExitCode
    $said = Get-NewLogs $place $logsBefore
    if ($script:Card) {
        if ($code -ne 0) { Wrong ('it ended with {0}, not 0: {1}' -f $code, $said) }
        $record = Read-Json (Join-Path (Get-Engine $place) 'machine.json')
        if ((Get-Field $record 'ready') -ne $true -or (Get-Field $record 'video_model') -eq $false) { Wrong 'it ended with 0, but the engine or the video model is not recorded as installed' }
    } else {
        if ($code -ne 1) { Wrong ('it ended with {0}; without a card it must be 1' -f $code) }
        if ($said -notmatch [regex]::Escape($DRIVER)) { Wrong ('it ended with 1, but not because of the missing card: ' + $(if ($said) { $said } else { 'nothing in the log of the launcher' })) }
        $state = [string](Get-Field (Read-Json (Get-EngineRecord $place)) 'state')
        if ($state -ne 'failed') { Wrong ('the installation of the engine is recorded as "{0}", not failed' -f $state) }
    }
    if (-not (Test-Path -LiteralPath (Get-Receipt $place))) { Wrong 'the environment of the page is not finished in the chosen folder' }
    if (-not (Test-Path -LiteralPath (Join-Path (Get-Engine $place) 'envs\page\Scripts\python.exe'))) { Wrong 'the environment of the page has no Python' }
}
function Invoke-Step([string]$name, [double]$seconds, [scriptblock]$body) {
    if ($STEPS -notcontains $name) { return }
    Say ('---- {0} (at most {1:0} min)' -f $name, ($seconds / 60))
    $script:StepEnd = (Get-Date).AddSeconds($seconds)
    $script:Reason = ''
    $good = $false
    try {
        & $body | Out-Null
        $good = [bool]$script:Reason
        if (-not $good) { $script:Reason = 'cannot tell: the step ended without a result' }
    } catch {
        $script:Reason = $_.Exception.Message
        if ($_.FullyQualifiedErrorId -and $_.CategoryInfo.Category -ne 'OperationStopped') {      # not one of our own throws: the walk itself
            $script:Reason = 'cannot tell: ' + $script:Reason + ' (line ' + $_.InvocationInfo.ScriptLineNumber + ')'
        }
        Save-Screen ('bad ' + $name)
    }
    try { Stop-Family } catch { $good = $false; $script:Reason = $script:Reason + '; ' + $_.Exception.Message }
    $text = ($script:Reason -replace '\s+', ' ').Trim()
    if ($text.Length -gt 900) { $text = $text.Substring(0, 900) + ' ...' }
    $script:Lines[$name] = [pscustomobject]@{ Good = $good; Text = $text }
    Say ('{0} {1}: {2}' -f $(if ($good) { 'OK ' } else { 'BAD' }), $name, $text)
}

# ---- the steps -------------------------------------------------------------------------------------------------------------
$stepA = {
    $cases = @('/S /X', '/S /X /D={0}', '/X /S /D={0}', '/D=', '/S /D=', '/S /D=FreeVideo', 'cmd')
    $bad = @(); $times = @(); $number = 0
    foreach ($case in $cases) {
        $number++
        $place = New-Place ('a{0}' -f $number)
        $arguments = $case -f $place.Folder
        if ($case -eq 'cmd') {
            # As docs/WINDOWS.md writes it.
            $arguments = 'start /wait, then %ERRORLEVEL%'
            $file = Join-Path $place.Base 'as-in-the-guide.cmd'
            [IO.File]::WriteAllText($file, "@echo off`r`nstart /wait `"`" `"$($script:Launcher)`" /S /X`r`nexit /b %ERRORLEVEL%`r`n", [Text.Encoding]::ASCII)
            Say ('     ' + $file)
            $process = Start-Program (Join-Path $env:SystemRoot 'System32\cmd.exe') ('/d /c ""' + $file + '""') $place
        } else { $process = Start-Launcher $arguments $place }
        $took = Wait-Exit $process 60
        if ($took -lt 0) {
            $bad += ('[{0}] is still running after 60 s, windows: {1}' -f $arguments, (@($script:Shown.Keys) -join ', '))
        } else {
            $times += $took
            if ($process.ExitCode -ne 2) { $bad += ('[{0}] ended with {1}, not 2' -f $arguments, $process.ExitCode) }
            Start-Sleep -Seconds 2
            Update-Family
            $left = @(Get-Alive); $windows = @(Get-OurWindows)
            if ($left.Count -or $windows.Count) { $bad += ('[{0}] left behind: {1}; windows: {2}' -f $arguments, (Get-Names $left), (@($windows | ForEach-Object { $_.Title }) -join ', ')) }
            if ($script:Shown.Count) { Note ('[{0}] showed a window: {1}' -f $arguments, (@($script:Shown.Keys) -join ', ')) }
            if (@(Get-Logs $place).Count -eq 0) { Note ('[{0}] left no reason in the log of the launcher' -f $arguments) }
        }
        if ((Test-Path -LiteralPath $place.Folder) -or @(Get-ChildItem -LiteralPath $place.Here -Force).Count) { $bad += ('[{0}] began to install' -f $arguments) }
        Save-Evidence $place $place.Name
        Stop-Family
    }
    if ($bad.Count) { Wrong ($bad -join '; ') }
    $script:Reason = '{0} wrong calls ended with 2, the slowest after {1} s; nothing left running, nothing installed' -f $cases.Count, ($times | Measure-Object -Maximum).Maximum
}

$stepB = {
    $place = New-Place 'b'
    $around = Get-Around
    Read-Starts
    $from = $script:Started.Count
    $process = Start-Launcher ('/S /D=' + $place.Folder) $place
    [void](Wait-Window $process 180)
    Save-Screen 'b window'
    $took = Wait-Exit $process $script:Long
    Save-Evidence $place 'b'
    if ($took -lt 0) { Wrong ('it has not ended by itself in {0:0} min' -f ($script:Long / 60)) }
    Say ('     it ended with {0}' -f $process.ExitCode)
    $script:First = [pscustomobject]@{ Place = $place; Took = $took; Code = $process.ExitCode }
    Assert-End $process $place 0
    Assert-OnlyThere $place $around
    Assert-NoBrowser $from
    $left = @(Get-Alive)
    if ($left.Count) { Note ('still running after it ended: ' + (Get-Names $left)) }
    $script:Reason = 'window shown, no browser, everything in "{0}" and nowhere else, ended with {1} as expected {2}, {3} s' -f $place.Folder, $process.ExitCode, $script:Kind, $took
}

$stepC = {
    if ($null -eq $script:First) { Unknown 'step b left no installation to go on with' }
    $place = $script:First.Place
    $receipt = Get-Stamp (Get-Receipt $place)
    if (-not $receipt) { Unknown 'step b left no finished environment to compare with' }
    $before = Get-BigFiles $place
    if ($before.Count -eq 0) { Unknown 'no downloaded files were found to compare with' }
    $installs = Get-InstallStarts $place
    $logs = @(Get-Logs $place).Count
    Read-Starts
    $from = $script:Started.Count
    $process = Start-Launcher ('/S /D=' + $place.Folder) $place
    $took = Wait-Exit $process $script:Long
    Save-Evidence $place 'c'
    if ($took -lt 0) { Wrong 'it has not ended by itself' }
    Say ('     it ended with {0}' -f $process.ExitCode)
    Assert-End $process $place $logs
    if ((Get-Stamp (Get-Receipt $place)) -ne $receipt) { Wrong 'the environment of the page was made again' }
    $after = Get-BigFiles $place
    $fresh = @($after.Keys | Where-Object { $before[$_] -ne $after[$_] })
    if ($fresh.Count) { Wrong ('{0} large files are new or written again: {1}' -f $fresh.Count, (($fresh | Select-Object -First 5) -join ', ')) }
    $gone = @($before.Keys | Where-Object { -not $after.ContainsKey($_) })
    if ($gone.Count) { Note ('{0} large files are gone: {1}' -f $gone.Count, (($gone | Select-Object -First 5) -join ', ')) }
    $again = (Get-InstallStarts $place) - $installs
    if (-not $script:Card -and $again -ne 1) { Wrong ('it should go straight on to the engine once; it did so {0} times' -f $again) }
    Assert-NoBrowser $from
    $script:Reason = 'ended with {0}; {1} large files and the environment are untouched; {2} s, the first run took {3} s' -f $process.ExitCode, $before.Count, $took, $script:First.Took
}

$stepD = {
    $place = New-Place 'd'
    $open = Start-Launcher '' $place
    $window = Wait-Window $open 120
    Start-Sleep -Seconds 3
    $process = Start-Launcher ('/S /D=' + $place.Folder) $place
    $took = Wait-Exit $process 90
    if ($took -lt 0) { Wrong 'the second start is still running after 90 s' }
    if ($process.ExitCode -ne 3) { Wrong ('it ended with {0}, not 3' -f $process.ExitCode) }
    Start-Sleep -Seconds 5
    Look
    if ($open.HasExited) { Wrong ('the open launcher ended, with {0}' -f $open.ExitCode) }
    $windows = @(Get-OurWindows)
    if (@($windows | Where-Object { $_.Handle -eq $window.Handle }).Count -ne 1) { Wrong 'the window of the open launcher is gone' }
    if (@($windows | Where-Object { $_.Owner -ne $window.Owner }).Count) { Wrong 'a second window is there' }
    if (Test-Path -LiteralPath $place.Folder) { Wrong 'the second start began to install' }
    Save-Screen 'd'
    Save-Evidence $place 'd'
    try { [void](Close-Launcher $open $window 45) } catch { Note ('the open launcher was ended by the walk: ' + $_.Exception.Message) }
    $script:Reason = 'ended with 3 after {0} s; the open launcher and its window stayed, nothing was installed' -f $took
}

$stepE = {
    $closed = $false
    foreach ($try in 1, 2) {
        $place = New-Place ('e{0}' -f $try)
        $process = Start-Launcher ('/S /D=' + $place.Folder) $place
        $window = Wait-Window $process 180
        # Midway: the first download is in place (or, the second time, as soon as the folder is there), the environment not yet.
        $end = Get-End 300; $uv = $null
        while ($true) {
            if ($process.HasExited) { break }
            if (Test-Path -LiteralPath (Get-EngineRecord $place)) { break }
            if ($try -eq 2 -and (Test-Path -LiteralPath (Get-Engine $place))) { break }
            $uv = Get-Uv $place
            if ($null -ne $uv) { break }
            if ((Get-Date) -ge $end) { Wrong 'the installation did not begin in 5 min' }
            Start-Sleep -Milliseconds 200
        }
        $begun = Test-Path -LiteralPath (Get-EngineRecord $place)
        if ($process.HasExited -and -not $begun) { Wrong ('it ended by itself with {0} before the engine began: {1}' -f $process.ExitCode, (Get-NewLogs $place 0)) }
        if (-not $process.HasExited -and -not $begun) {
            $kept = $(if ($null -ne $uv) { Get-Stamp $uv.FullName } else { '' })
            $keys = Close-Launcher $process $window 90
            $said = Get-NewLogs $place 0
            Save-Evidence $place ('e closed {0}' -f $try)
            if ($said -notmatch [regex]::Escape($DRIVER) -and -not (Test-Path -LiteralPath (Get-Receipt $place))) { $closed = $true; break }
        }
        Note 'the installation was faster than the closing: once more'
        Stop-Family
    }
    if (-not $closed) { Unknown 'the window could not be closed before the environment was finished' }
    if ($process.ExitCode -ne 1) { Wrong ('closed midway it ended with {0}, not 1' -f $process.ExitCode) }
    $rest = (Get-Date).AddSeconds(20)
    do { Update-Family; $left = @(Get-Alive); if ($left.Count) { Start-Sleep -Seconds 1 } } while ($left.Count -and (Get-Date) -lt $rest)
    if ($left.Count) { Note ('still running 20 s after the window was closed: ' + (Get-Names $left)) }
    $said = Get-NewLogs $place 0
    if (-not $said) { Note 'the guide says that the reason is in the log of the launcher; after closing the window there is none' }

    $logs = @(Get-Logs $place).Count
    $again = Start-Launcher ('/S /D=' + $place.Folder) $place
    if ($script:Card) {
        # Not the whole models a second time: once the environment is finished and the engine has begun, it has gone on.
        $window = Wait-Window $again 180
        $end = Get-End 900
        while (-not ((Test-Path -LiteralPath (Get-Receipt $place)) -and (Test-Path -LiteralPath (Get-EngineRecord $place)))) {
            if ($again.HasExited) { Wrong ('the further run ended with {0}: {1}' -f $again.ExitCode, (Get-NewLogs $place $logs)) }
            if ((Get-Date) -ge $end) { Wrong 'the further run did not get to the engine in 15 min' }
            Look
            Start-Sleep -Milliseconds 500
        }
        $how = 'the further run finished the environment and began with the engine (then stopped by the walk)'
    } else {
        $took = Wait-Exit $again $script:Long
        if ($took -lt 0) { Wrong 'the further run has not ended by itself' }
        Assert-End $again $place $logs
        $how = 'the further run finished the environment and got to the engine, {0} s, ended with {1} {2}' -f $took, $again.ExitCode, $script:Kind
    }
    Save-Evidence $place 'e further'
    if ($kept) {
        if ((Get-Stamp $uv.FullName) -ne $kept) { Wrong 'the further run downloaded again what was there: uv.exe' }
        $how += '; uv.exe from before was kept'
    } else { Note 'it was closed before the first download was in place: that a download is kept is not shown' }
    $script:Reason = 'closed midway (keys: {0}) it ended with 1; {1}' -f $(if ($keys) { $keys } else { 'none asked' }), $how
}

$stepF = {
    $place = New-Place 'f'
    $process = Start-Launcher ('/D=' + $place.Folder) $place
    $window = Wait-Window $process 120
    $settings = Join-Path $place.Home 'comfy-launcher.json'
    $end = Get-End 60; $saved = ''; $fields = @()
    while ((Get-Date) -lt $end) {
        $saved = [string](Get-Field (Read-Json $settings) 'destination')
        $fields = @(Get-Fields $window)
        if ($saved -eq $place.Folder -and $fields -contains $place.Folder) { break }
        Start-Sleep -Seconds 1
    }
    Save-Screen 'f'
    if ($saved -ne $place.Folder) { Wrong ('the launcher keeps the folder "{0}"' -f $saved) }
    if ($fields.Count -eq 0) { Unknown 'the fields of the window could not be read (UI Automation)' }
    if ($fields -notcontains $place.Folder) { Wrong ('the window shows: ' + ($fields -join ' | ')) }
    $end = Get-End 40
    while ((Get-Date) -lt $end) {
        if ($process.HasExited) { Wrong ('it ended by itself, with {0}' -f $process.ExitCode) }
        Look
        if (Test-Path -LiteralPath $place.Folder) { Wrong 'an installation began: the folder was made' }
        $python = @($script:Family | Where-Object { $null -eq $_.Gone -and $_.Name -match '^(python|uv|curl)' })
        if ($python.Count) { Wrong ('an installation began: ' + (Get-Names $python)) }
        Start-Sleep -Seconds 1
    }
    Save-Evidence $place 'f'
    try { [void](Close-Launcher $process $window 45); Note ('closed, it ended with {0}' -f $process.ExitCode) } catch { Note ('ended by the walk: ' + $_.Exception.Message) }
    $script:Reason = 'the window shows "{0}" and its settings keep it; nothing was installed in 40 s' -f $place.Folder
}

# ---- the walk --------------------------------------------------------------------------------------------------------------
$verdict = 'CANNOT TELL'
try {
    $script:Root = [IO.Path]::GetFullPath($Work).TrimEnd('\')
    if ((Test-Path -LiteralPath $script:Root) -and @(Get-ChildItem -LiteralPath $script:Root -Force).Count) { throw 'the work folder must be new' }
    [void](New-Item -ItemType Directory -Force -Path $script:Root)
    $script:Evidence = Join-Path $script:Root 'evidence'
    [void](New-Item -ItemType Directory -Path $script:Evidence)
    $source = (Resolve-Path -LiteralPath $Exe).ProviderPath
    $hash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant()
    Say ('sha256 {0}  FreeVideo.exe' -f $hash)
    if ($Sha256 -and $hash -ne $Sha256.Trim().ToLowerInvariant()) { throw 'the package is not the one that was named' }
    [void](New-Item -ItemType Directory -Path (Join-Path $script:Root 'Downloads'))
    $script:Launcher = Join-Path $script:Root 'Downloads\FreeVideo.exe'
    Copy-Item -LiteralPath $source -Destination $script:Launcher
    if ((Get-FileHash -LiteralPath $script:Launcher -Algorithm SHA256).Hash.ToLowerInvariant() -ne $hash) { throw 'the copy of the package differs' }

    # As freevideo_engine/system.py looks for the driver.
    $smi = @((Join-Path $env:SystemRoot 'System32\nvidia-smi.exe'), (Join-Path $env:ProgramFiles 'NVIDIA Corporation\NVSMI\nvidia-smi.exe')) | Where-Object { Test-Path -LiteralPath $_ }
    $hasDriver = [bool]$smi -or [bool](Get-Command 'nvidia-smi.exe' -ErrorAction SilentlyContinue)
    if ($Machine -eq 'none' -and $hasDriver) { throw 'this computer has an NVIDIA driver: use -Machine card' }
    if ($Machine -eq 'card' -and -not $hasDriver) { throw 'this computer has no NVIDIA driver: use -Machine none' }
    $script:Card = $hasDriver
    $script:Kind = $(if ($script:Card) { 'with a card' } else { 'without a card (the engine''s check of the card stops it)' })
    $script:Long = $(if ($script:Card) { 4 * 3600 } else { 1200 })
    $drive = New-Object System.IO.DriveInfo([IO.Path]::GetPathRoot($script:Root))
    Say ('Windows {0}, {1}, {2:0.0} GB free on {3}' -f [Environment]::OSVersion.Version, $script:Kind, ($drive.AvailableFreeSpace / 1GB), $drive.Name)

    $script:BrowsersBefore = @(Get-CimInstance Win32_Process -Property ProcessId, Name | Where-Object { $BROWSERS -contains $_.Name } | ForEach-Object { [int]$_.ProcessId })
    try {
        Register-CimIndicationEvent -ClassName Win32_ProcessStartTrace -SourceIdentifier $STARTS -ErrorAction Stop | Out-Null
        $script:Traced = $true
    } catch { Note ('the starts of programs are not told: ' + $_.Exception.Message) }

    Invoke-Step 'a' 600 $stepA
    Invoke-Step 'b' ($script:Long + 300) $stepB
    Invoke-Step 'c' ($script:Long + 120) $stepC
    Invoke-Step 'd' 360 $stepD
    Invoke-Step 'e' $(if ($script:Card) { 2700 } else { 1800 }) $stepE
    Invoke-Step 'f' 360 $stepF
} catch {
    Say ('STOPPED ' + $_.Exception.Message + ' (line ' + $_.InvocationInfo.ScriptLineNumber + ')')
} finally {
    if ($script:Traced) { Unregister-Event -SourceIdentifier $STARTS -ErrorAction SilentlyContinue }
}
$missing = @($STEPS | Where-Object { -not $script:Lines.ContainsKey($_) })
foreach ($name in $missing) { Say ('BAD {0}: cannot tell: the step was not made' -f $name) }
$red = @($STEPS | Where-Object { $script:Lines.ContainsKey($_) -and -not $script:Lines[$_].Good })
$failed = @($red | Where-Object { $script:Lines[$_].Text -notlike 'cannot tell:*' })
if ($failed.Count) { $verdict = 'FAIL' } elseif ($red.Count -eq 0 -and $missing.Count -eq 0) { $verdict = 'PASS' }
Say ('VERDICT: ' + $verdict)
if ($verdict -eq 'PASS') { exit 0 }
exit 1
