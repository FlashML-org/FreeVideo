# The launcher's window: found by its process, brought to the front, and its pages opened with the mouse, one after the other.
#
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File window.ps1 -Ids <process ids> -Has <names> [-Press <names>] -Picture <png> -Result <json>
#
# Windows PowerShell 5.1, in the manner of dialog.ps1. Names are those UI Automation gives, separated by commas. The window counts when it
# holds every name of -Has and is not one plain surface. A click counts when what is shown changed: other names in the window, or another
# picture of it. Exit 0 only when all of it was seen; the result says what was there otherwise. This file stays ASCII.
param(
  [Parameter(Mandatory = $true)][string]$Ids,
  [Parameter(Mandatory = $true)][string]$Has,
  [string]$Press = '',
  [Parameter(Mandatory = $true)][string]$Picture,
  [Parameter(Mandatory = $true)][string]$Result,
  [ValidateRange(1, 300)][int]$Seconds = 60
)
$ErrorActionPreference = 'Stop'
$answer = [ordered]@{ done = $false; why = ''; waited = 0; colours = 0; windows = @(); names = @(); steps = @(); trouble = '' }
$processes = @($Ids -split ',' | Where-Object { $_ } | ForEach-Object { [int]$_ })
$wanted = @($Has -split ',' | Where-Object { $_ })
$presses = @($Press -split ',' | Where-Object { $_ })

function Save-Answer {
  [System.IO.File]::WriteAllText($Result, (ConvertTo-Json $answer -Compress -Depth 5), (New-Object System.Text.UTF8Encoding $false))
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

# The colours of the window at 60 times 60 places.
function Get-Look($Window) {
  $place = $Window.Current.BoundingRectangle
  $area = [System.Windows.Forms.SystemInformation]::VirtualScreen
  $left, $top = [Math]::Max([int]$place.X, $area.Left), [Math]::Max([int]$place.Y, $area.Top)
  $width, $height = ([Math]::Min([int]$place.Right, $area.Right) - $left), ([Math]::Min([int]$place.Bottom, $area.Bottom) - $top)
  if ($width -lt 100 -or $height -lt 100) { throw "the window is not on the screen: $place" }
  $bitmap = New-Object System.Drawing.Bitmap $width, $height
  $drawing = [System.Drawing.Graphics]::FromImage($bitmap)
  try {
    $drawing.CopyFromScreen($left, $top, 0, 0, (New-Object System.Drawing.Size $width, $height))
    foreach ($row in 0..59) { foreach ($column in 0..59) {
      $bitmap.GetPixel([int](($column + 0.5) * $width / 60), [int](($row + 0.5) * $height / 60)).ToArgb()
    } }
  } finally { $drawing.Dispose(); $bitmap.Dispose() }
}

function Get-Names($Window) {
  @($Window.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition) |
    ForEach-Object { $_.Current.Name } | Where-Object { $_ })
}

function Get-Launcher {
  $all = [System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
  $seen = @()
  foreach ($window in $all) {
    try {
      if ($processes -notcontains $window.Current.ProcessId) { continue }
      $names = @(Get-Names $window)
      $seen += "$($window.Current.ProcessId): $($window.Current.Name) ($($names.Count) names)"
      $answer.names = @($names | Select-Object -Unique -First 60)
      if (@($wanted | Where-Object { $names -notcontains $_ }).Count -eq 0) { return $window }
    } catch {
      $answer.trouble = "$($_.Exception.Message)"    # a window that went away while it was read; the next round reads again
    }
  }
  $answer.windows = @($seen)
}

function Invoke-Click($Window, [string]$Name) {
  $called = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, $Name)
  $button = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
  $both = [System.Windows.Automation.AndCondition]::new([System.Windows.Automation.Condition[]]@($called, $button))
  $element = $Window.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $both)
  if (-not $element) { throw "no key is called $Name" }
  if (-not $element.Current.IsEnabled) { throw "$Name can not be pressed" }
  $place = $element.Current.BoundingRectangle
  if ($place.IsEmpty -or $place.Width -lt 4 -or $place.Height -lt 4) { throw "$Name has no place on the screen" }
  $x, $y = [int]($place.X + $place.Width / 2), [int]($place.Y + $place.Height / 2)
  $there = [System.Windows.Automation.AutomationElement]::FromPoint([System.Windows.Point]::new($x, $y))
  if ($processes -notcontains $there.Current.ProcessId) { throw "$Name is covered by a window of process $($there.Current.ProcessId) ($($there.Current.Name))" }
  if (-not [Clicks.Native]::SetCursorPos($x, $y)) { throw "the mouse did not move to $Name" }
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
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool ShowWindow(System.IntPtr window, int how);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool IsIconic(System.IntPtr window);
'@
  [void][Clicks.Native]::SetProcessDPIAware()          # places and pictures in the same pixels
  Add-Type -AssemblyName WindowsBase, UIAutomationTypes, UIAutomationClient, System.Drawing, System.Windows.Forms
  $clock = [System.Diagnostics.Stopwatch]::StartNew()
  $window = $null
  while (-not $window -and $clock.Elapsed.TotalSeconds -lt $Seconds) {
    $window = Get-Launcher
    if (-not $window) { Start-Sleep -Milliseconds 700 }
  }
  $answer.waited = [int]$clock.Elapsed.TotalSeconds
  if (-not $window) { Save-Picture $Picture; throw "no window of these processes holds $Has in $Seconds s" }
  $handle = [IntPtr]$window.Current.NativeWindowHandle
  if ([Clicks.Native]::IsIconic($handle)) { [void][Clicks.Native]::ShowWindow($handle, 9) }
  [void][Clicks.Native]::SetWindowPos($handle, [IntPtr](-1), 0, 0, 0, 0, 0x43)     # in front of the browser; not moved, not resized
  Start-Sleep -Milliseconds 1500
  $look = @(Get-Look $window)
  $answer.colours = @($look | Select-Object -Unique).Count
  Save-Picture $Picture
  if ($answer.colours -lt 6) { throw 'the window is one plain surface' }
  foreach ($name in $presses) {
    $names = @(Get-Names $window | Select-Object -Unique)
    [void][Clicks.Native]::SetCursorPos(2, 2)          # a key under the mouse is drawn in another colour
    Start-Sleep -Milliseconds 600
    $look = @(Get-Look $window)
    Invoke-Click $window $name
    Start-Sleep -Milliseconds 400
    [void][Clicks.Native]::SetCursorPos(2, 2)
    Start-Sleep -Milliseconds 2600
    $then = @(Get-Look $window)
    $changed = @(0..($look.Count - 1) | Where-Object { $look[$_] -ne $then[$_] }).Count
    $other = @(Compare-Object $names @(Get-Names $window | Select-Object -Unique)).Count
    $answer.steps += [ordered]@{ pressed = $name; places = $changed; names = $other }
    Save-Picture ([System.IO.Path]::ChangeExtension($Picture, $null).TrimEnd('.') + ' ' + $name + '.png')
    if ($changed -lt 36 -and $other -lt 3) { throw "$name was pressed and the window shows the same" }     # 36: one place in a hundred
  }
  if (-not (Get-Launcher)) { throw 'the window is gone after the last click' }
  $answer.done = $true
  Save-Answer
  exit 0
} catch {
  $answer.why = "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
  Save-Answer
  exit 1
}
