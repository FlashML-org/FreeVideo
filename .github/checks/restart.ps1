# The launcher offers a downloaded version: its words are read from the picture where Windows can, and its key is pressed with the mouse.
#
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File restart.ps1 -Exe <the launcher that runs> -Key <name> -Beside <name>
#       -Picture <png> -Result <json> [-Seconds 420] [-Look]
#
# Windows PowerShell 5.1, in the manner of card.ps1. The key may be on the page and in the panel over it: the one beside the key -Beside
# counts, as only the panel has both; without a panel the only one. -Look: read and take the picture, press nothing.
# Exit 0 when the key was found (and, without -Look, pressed). This file stays ASCII.
param(
  [Parameter(Mandatory = $true)][string]$Exe,
  [Parameter(Mandatory = $true)][string]$Key,
  [Parameter(Mandatory = $true)][string]$Beside,
  [Parameter(Mandatory = $true)][string]$Picture,
  [Parameter(Mandatory = $true)][string]$Result,
  [ValidateRange(1, 900)][int]$Seconds = 420,
  [switch]$Look
)
$ErrorActionPreference = 'Stop'
$answer = [ordered]@{ done = $false; why = ''; found = $false; panel = $false; waited = 0; reader = ''; text = ''; names = @(); trouble = '' }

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

# The words of a picture by the reader Windows brings; it is not on every Windows, and then that is said.
function Read-Picture([string]$Path) {
  $large = "$Path.large.png"
  $from = [System.Drawing.Image]::FromFile($Path)
  try {
    $times = [Math]::Min(2.5, 2400 / $from.Width)
    $bitmap = New-Object System.Drawing.Bitmap $from, ([int]($from.Width * $times)), ([int]($from.Height * $times))
    try { $bitmap.Save($large, [System.Drawing.Imaging.ImageFormat]::Png) } finally { $bitmap.Dispose() }
  } finally { $from.Dispose() }
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  [void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
  [void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
  [void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
  $wait = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
  function Wait-For($Operation, $Type) {
    $task = $wait.MakeGenericMethod($Type).Invoke($null, @($Operation))
    if (-not $task.Wait(30000)) { throw 'the reader did not answer' }
    $task.Result
  }
  $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
  if (-not $engine) { throw 'Windows has no reader for this language' }
  $file = Wait-For ([Windows.Storage.StorageFile]::GetFileFromPathAsync($large)) ([Windows.Storage.StorageFile])
  $stream = Wait-For ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder = Wait-For ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $soft = Wait-For ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  (Wait-For ($engine.RecognizeAsync($soft)) ([Windows.Media.Ocr.OcrResult])).Text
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

function Get-Places($Window, [string]$Name) {
  $called = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, $Name)
  foreach ($element in $Window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $called)) {
    try {
      $place = $element.Current.BoundingRectangle
      if ($element.Current.IsOffscreen -or $place.IsEmpty -or $place.Width -lt 4 -or $place.Height -lt 4) { continue }
      $point = [System.Windows.Point]::new([int]($place.X + $place.Width / 2), [int]($place.Y + $place.Height / 2))
      if (-not $Window.Current.BoundingRectangle.Contains($point)) { continue }
      [pscustomobject]@{ X = $point.X; Y = $point.Y }
    } catch {
      $answer.trouble = "$($_.Exception.Message)"
    }
  }
}

function Get-Key($Window) {
  $keys = @(Get-Places $Window $Key)
  foreach ($other in @(Get-Places $Window $Beside)) {
    foreach ($one in $keys) {
      if ([Math]::Abs($one.Y - $other.Y) -lt 12) { $answer.panel = $true; return $one }
    }
  }
  $answer.panel = $false
  if ($keys.Count -eq 1) { return $keys[0] }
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
  $clock = [System.Diagnostics.Stopwatch]::StartNew()
  $row, $window = $null, $null
  while (-not $row -and $clock.Elapsed.TotalSeconds -lt $Seconds) {
    $window = Get-Launcher
    if ($window) { $row = Get-Key $window }
    if (-not $row) { Start-Sleep -Milliseconds 700 }
  }
  $answer.waited = [int]$clock.Elapsed.TotalSeconds
  if ($window) {
    $any = [System.Windows.Automation.Condition]::TrueCondition
    $answer.names = @($window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $any) | ForEach-Object { try { $_.Current.Name } catch { '' } } |
        Where-Object { $_ } | Select-Object -Unique -First 60)
  }
  if (-not $row) { Save-Picture $Picture; throw "the key $Key is not in sight after $Seconds s" }
  $answer.found = $true
  [void][Card.Native]::SetWindowPos([IntPtr]$window.Current.NativeWindowHandle, [IntPtr](-1), 0, 0, 0, 0, 0x43)      # in front; not moved, not resized
  Start-Sleep -Milliseconds 1500                       # a panel that opens has opened
  Save-Picture $Picture
  try {
    $answer.text = "$(Read-Picture $Picture)"
    $answer.reader = 'read'
  } catch {
    $answer.reader = "not read: $($_.Exception.Message)"
  }
  if (-not $Look) {
    $window = Get-Launcher
    if ($window) { $row = Get-Key $window } else { $row = $null }
    if (-not $row) { throw "the key $Key went away before it was pressed" }
    if (-not [Card.Native]::SetCursorPos([int]$row.X, [int]$row.Y)) { throw 'the mouse did not move' }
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
