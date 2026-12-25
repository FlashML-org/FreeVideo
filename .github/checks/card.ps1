# The launcher's page: what of the asked words can be seen on it (UI Automation), a picture, and one key pressed with the mouse.
#
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File card.ps1 -Exe <the launcher that runs> -Words <json: until, names, press>
#       -Picture <png> -Result <json> [-Seconds 90]
#
# Windows PowerShell 5.1. until: words that must come into sight first; the page is scrolled until they do. names: words to look for once
# the page stands still. press: the key to click, or empty. A word counts as seen only when an element of that name is on the screen and
# the point in its middle belongs to the launcher: an element that is there but hidden does not count.
# Exit 0 when `until` was found and the key, if one was asked for, was clicked. This file stays ASCII: 5.1 reads a file without a mark
# in the computer's own code page.
param(
  [Parameter(Mandatory = $true)][string]$Exe,
  [Parameter(Mandatory = $true)][string]$Words,
  [Parameter(Mandatory = $true)][string]$Picture,
  [Parameter(Mandatory = $true)][string]$Result,
  [ValidateRange(1, 600)][int]$Seconds = 90
)
$ErrorActionPreference = 'Stop'
$answer = [ordered]@{ done = $false; why = ''; found = $false; seen = @(); hidden = @(); names = @(); scrolled = 0; trouble = '' }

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
}

function Get-Launcher {
  $any = [System.Windows.Automation.Condition]::TrueCondition
  foreach ($window in [System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $any)) {
    try {
      $process = Get-Process -Id $window.Current.ProcessId -ErrorAction SilentlyContinue
      if (-not $process -or -not $process.Path -or [System.IO.Path]::GetFullPath($process.Path) -ine $script:file) { continue }
      $place = $window.Current.BoundingRectangle
      if (-not $place.IsEmpty -and $place.Width -gt 300 -and $place.Height -gt 300) { return $window }
    } catch {
      $answer.trouble = "$($_.Exception.Message)"
    }
  }
}

function Get-Seen($Window, [string]$Name) {
  # The first element of this name that is in sight, and whether there is one at all.
  $called = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, $Name)
  $there = $false
  foreach ($element in $Window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $called)) {
    try {
      $there = $true
      $place = $element.Current.BoundingRectangle
      if ($element.Current.IsOffscreen -or $place.IsEmpty -or $place.Width -lt 4 -or $place.Height -lt 4) { continue }
      $point = [System.Windows.Point]::new([int]($place.X + $place.Width / 2), [int]($place.Y + $place.Height / 2))
      if (-not $Window.Current.BoundingRectangle.Contains($point)) { continue }
      if ([System.Windows.Automation.AutomationElement]::FromPoint($point).Current.ProcessId -ne $Window.Current.ProcessId) { continue }
      return [pscustomobject]@{ There = $true; Point = $point; Bottom = $place.Bottom }
    } catch {
      $answer.trouble = "$($_.Exception.Message)"    # it went away while it was read
    }
  }
  [pscustomobject]@{ There = $there; Point = $null; Bottom = 0 }
}

try {
  if ($PSVersionTable.PSVersion.Major -ne 5) { throw 'this runs in Windows PowerShell 5.1' }
  Add-Type -Namespace Card -Name Native -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint x, uint y, int data, System.UIntPtr extra);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetWindowPos(System.IntPtr window, System.IntPtr after, int x, int y, int width, int height, uint flags);
'@
  [void][Card.Native]::SetProcessDPIAware()            # places and pictures in the same pixels
  Add-Type -AssemblyName WindowsBase, UIAutomationTypes, UIAutomationClient, System.Drawing, System.Windows.Forms
  $script:file = [System.IO.Path]::GetFullPath($Exe)
  $say = [System.IO.File]::ReadAllText($Words, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
  $clock = [System.Diagnostics.Stopwatch]::StartNew()
  $window = $null
  while (-not $window -and $clock.Elapsed.TotalSeconds -lt $Seconds) {
    $window = Get-Launcher
    if (-not $window) { Start-Sleep -Milliseconds 500 }
  }
  if (-not $window) { Save-Picture $Picture; throw "no window of $($script:file) in $Seconds s" }
  # In front of everything and inside the screen, so that the mouse reaches it.
  $area = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
  $wide, $high = [Math]::Min(1280, $area.Width), [Math]::Min(860, $area.Height)
  [void][Card.Native]::SetWindowPos([IntPtr]$window.Current.NativeWindowHandle, [IntPtr](-1), $area.X, $area.Y, $wide, $high, 0x40)
  Start-Sleep -Milliseconds 1500
  $mark = $null
  while ($clock.Elapsed.TotalSeconds -lt $Seconds) {
    $window = Get-Launcher
    if (-not $window) { Start-Sleep -Milliseconds 500; continue }
    $frame = $window.Current.BoundingRectangle
    $mark = Get-Seen $window $say.until
    # With room below it for the line that belongs to it.
    if ($mark.Point -and $mark.Bottom -lt $frame.Bottom - $frame.Height / 3) { $answer.found = $true; break }
    if ($mark.Point -and $answer.scrolled -ge 40) { $answer.found = $true; break }          # the page ends there
    if ($answer.scrolled -ge 80) { break }
    [void][Card.Native]::SetCursorPos([int]($frame.X + $frame.Width / 2), [int]($frame.Y + $frame.Height / 2))
    [Card.Native]::mouse_event(0x0800, 0, 0, -120, [UIntPtr]::Zero)
    $answer.scrolled++
    Start-Sleep -Milliseconds 350
  }
  Start-Sleep -Milliseconds 1200                       # the page stands still, a line that comes or goes has done so
  $window = Get-Launcher
  if (-not $window) { throw 'the window went away' }
  $any = [System.Windows.Automation.Condition]::TrueCondition
  $answer.names = @($window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $any) | ForEach-Object { try { $_.Current.Name } catch { '' } } |
      Where-Object { $_ } | Select-Object -Unique -First 80)
  foreach ($name in $say.names) {
    $row = Get-Seen $window $name
    if ($row.Point) { $answer.seen += $name } elseif ($row.There) { $answer.hidden += $name }
  }
  Save-Picture $Picture
  if (-not $answer.found) { throw 'the words that show the place on the page were not found' }
  if ($say.press) {
    $row = Get-Seen $window $say.press
    if (-not $row.Point) { throw 'the key to press is not in sight' }
    if (-not [Card.Native]::SetCursorPos([int]$row.Point.X, [int]$row.Point.Y)) { throw 'the mouse did not move' }
    Start-Sleep -Milliseconds 250
    [Card.Native]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 80
    [Card.Native]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
  }
  $answer.done = $true
  Save-Answer
  exit 0
} catch {
  $answer.why = "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
  Save-Answer
  exit 1
}
