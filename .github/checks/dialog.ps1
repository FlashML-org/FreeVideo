# One question window of the launcher: find it by its keys (UI Automation), take a picture, tick, press, and see it close.
#
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File dialog.ps1 -Press picture -Picture <png> -Result <json>
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File dialog.ps1 -Press accept|reject|close [-Tick] -Exe <the file that asks>
#       -Words <json: title, text, check, accept, reject> -Picture <png> -Result <json> [-Seconds 180]
#
# Windows PowerShell 5.1. The words come from the launcher's own code (clicks.py), none are written here. Only a window of a process that
# runs exactly <the file that asks> counts, and only when both keys and the box are in it. Keys and the box are clicked with the mouse
# where UI Automation says they are, as a person does: UI Automation's own Toggle may set the box without the window hearing of it.
# Exit 0 only when everything asked for was seen to happen; the result says what was there otherwise. This file stays ASCII: 5.1 reads
# a file without a mark in the computer's own code page.
param(
  [Parameter(Mandatory = $true)][ValidateSet('accept', 'reject', 'close', 'picture')][string]$Press,
  [Parameter(Mandatory = $true)][string]$Picture,
  [Parameter(Mandatory = $true)][string]$Result,
  [string]$Exe = '',
  [string]$Words = '',
  [switch]$Tick,
  [ValidateRange(1, 600)][int]$Seconds = 180
)
$ErrorActionPreference = 'Stop'
$answer = [ordered]@{ done = $false; why = ''; waited = 0; title_seen = $false; text_seen = $false; ticked = $false; names = @(); trouble = '' }

function Save-Answer {
  [System.IO.File]::WriteAllText($Result, (ConvertTo-Json $answer -Compress -Depth 4), (New-Object System.Text.UTF8Encoding $false))
}

function Save-Picture([string]$Path) {
  $area = [System.Windows.Forms.SystemInformation]::VirtualScreen
  $bitmap = New-Object System.Drawing.Bitmap $area.Width, $area.Height
  $drawing = [System.Drawing.Graphics]::FromImage($bitmap)
  try {
    $drawing.CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
    $bitmap.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
  } finally { $drawing.Dispose(); $bitmap.Dispose() }
  if (-not (Test-Path -LiteralPath $Path)) { throw "no picture was written: $Path" }
}

function Get-Named($Window, $Type, [string]$Name) {
  $kind = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty, $Type)
  $called = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, $Name)
  $both = [System.Windows.Automation.AndCondition]::new([System.Windows.Automation.Condition[]]@($kind, $called))
  $Window.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $both)
}

function Get-Question {
  $any = [System.Windows.Automation.Condition]::TrueCondition
  $windows = [System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $any)
  foreach ($window in $windows) {
    try {
      $id = $window.Current.ProcessId
      $process = Get-Process -Id $id -ErrorAction SilentlyContinue
      if (-not $process -or -not $process.Path -or [System.IO.Path]::GetFullPath($process.Path) -ine $script:file) { continue }
      $names = @($window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $any) | ForEach-Object { $_.Current.Name } | Where-Object { $_ })
      $answer.names = @($names | Select-Object -Unique -First 40)
      $accept = Get-Named $window ([System.Windows.Automation.ControlType]::Button) $script:say.accept
      $reject = Get-Named $window ([System.Windows.Automation.ControlType]::Button) $script:say.reject
      $check = Get-Named $window ([System.Windows.Automation.ControlType]::CheckBox) $script:say.check
      if ($accept -and $reject -and $check) {
        return [pscustomobject]@{ Window = $window; Id = $id; Accept = $accept; Reject = $reject; Check = $check; Names = $names }
      }
    } catch {
      $answer.trouble = "$($_.Exception.Message)"    # a window that went away while it was read; the next round reads again
    }
  }
}

function Invoke-Click($Element, [int]$Id, [string]$What) {
  $place = $Element.Current.BoundingRectangle
  if ($place.IsEmpty -or $place.Width -lt 4 -or $place.Height -lt 4) { throw "$What has no place on the screen" }
  $x, $y = [int]($place.X + $place.Width / 2), [int]($place.Y + $place.Height / 2)
  $there = [System.Windows.Automation.AutomationElement]::FromPoint([System.Windows.Point]::new($x, $y))
  if ($there.Current.ProcessId -ne $Id) { throw "$What is covered by a window of process $($there.Current.ProcessId) ($($there.Current.Name))" }
  if (-not [Clicks.Native]::SetCursorPos($x, $y)) { throw "the mouse did not move to $What" }
  Start-Sleep -Milliseconds 250
  [Clicks.Native]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 80
  [Clicks.Native]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
}

try {
  if ($PSVersionTable.PSVersion.Major -ne 5) { throw 'this runs in Windows PowerShell 5.1' }
  Add-Type -Namespace Clicks -Name Native -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint x, uint y, uint data, System.UIntPtr extra);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetWindowPos(System.IntPtr window, System.IntPtr after, int x, int y, int width, int height, uint flags);
'@
  [void][Clicks.Native]::SetProcessDPIAware()          # places and pictures in the same pixels
  Add-Type -AssemblyName WindowsBase, UIAutomationTypes, UIAutomationClient, System.Drawing, System.Windows.Forms
  if ($Press -eq 'picture') {
    Save-Picture $Picture
    $answer.done = $true
    Save-Answer
    exit 0
  }
  $script:file = [System.IO.Path]::GetFullPath($Exe)
  $script:say = [System.IO.File]::ReadAllText($Words, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
  foreach ($name in 'title', 'text', 'check', 'accept', 'reject') {
    if (-not $script:say.$name) { throw "the words have no $name" }
  }
  $clock = [System.Diagnostics.Stopwatch]::StartNew()
  $question = $null
  while (-not $question -and $clock.Elapsed.TotalSeconds -lt $Seconds) {
    $question = Get-Question
    if (-not $question) { Start-Sleep -Milliseconds 500 }
  }
  $answer.waited = [int]$clock.Elapsed.TotalSeconds
  if (-not $question) {
    Save-Picture $Picture
    throw "no window of $($script:file) with both keys and the box in $Seconds s"
  }
  # In front of everything, so that the mouse reaches it; not moved, not resized.
  $handle = [IntPtr]$question.Window.Current.NativeWindowHandle
  [void][Clicks.Native]::SetWindowPos($handle, [IntPtr](-1), 0, 0, 0, 0, 0x43)
  Start-Sleep -Milliseconds 1500
  $question = Get-Question                              # its places once it stands still
  if (-not $question) { throw 'the window went away before anything was pressed' }
  $flat = { param($words) ($words -replace '\s+', ' ').Trim() }
  $all = @($question.Names | ForEach-Object { & $flat $_ })
  $answer.title_seen = $all -contains (& $flat $script:say.title)
  $answer.text_seen = $all -contains (& $flat $script:say.text)
  Save-Picture $Picture
  if ($Tick) {
    $state = $question.Check.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if ($state.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::Off) { throw 'the box is ticked before anybody ticked it' }
    Invoke-Click $question.Check $question.Id 'the box'
    $until = $clock.Elapsed.TotalSeconds + 5
    while ($state.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) {
      if ($clock.Elapsed.TotalSeconds -gt $until) { throw 'the box was clicked and is not ticked' }
      Start-Sleep -Milliseconds 200
    }
    $answer.ticked = $true
    Start-Sleep -Milliseconds 500                       # the tick is drawn
    Save-Picture ([System.IO.Path]::ChangeExtension($Picture, $null).TrimEnd('.') + ' ticked.png')
  }
  if ($Press -eq 'close') {
    $question.Window.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
  } elseif ($Press -eq 'accept') {
    Invoke-Click $question.Accept $question.Id 'the first key'
  } else {
    Invoke-Click $question.Reject $question.Id 'the second key'
  }
  $gone, $until = 0, ($clock.Elapsed.TotalSeconds + 30)
  while ($gone -lt 2) {                                 # twice: one read can fail while the window closes
    if ($clock.Elapsed.TotalSeconds -gt $until) { throw "$Press was pressed and the window is still there" }
    Start-Sleep -Milliseconds 700
    if (Get-Question) { $gone = 0 } else { $gone++ }
  }
  $answer.done = $true
  Save-Answer
  exit 0
} catch {
  $answer.why = "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
  Save-Answer
  exit 1
}
