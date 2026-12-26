# desktop_items.ps1 -Result <file>: the names of the icons the desktop shows, as a screen reader is told them. Windows PowerShell 5.1.
# Reads only. The list belongs to Explorer (class SysListView32, under Progman or a WorkerW); an icon that is in the folder and is not drawn is not in it.
param([Parameter(Mandatory = $true)][string]$Result)
$ErrorActionPreference = 'Stop'
$row = @{ done = $false; names = @(); why = '' }
try {
  Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
  $A = [System.Windows.Automation.AutomationElement]; $S = [System.Windows.Automation.TreeScope]
  $class = { param($name) New-Object System.Windows.Automation.PropertyCondition($A::ClassNameProperty, $name) }
  foreach ($top in 'Progman', 'WorkerW') {
    foreach ($window in $A::RootElement.FindAll($S::Children, (& $class $top))) {
      $list = $window.FindFirst($S::Descendants, (& $class 'SysListView32'))
      if ($list -and -not $row.done) {
        $kind = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::ListItem)
        $row.names = @($list.FindAll($S::Children, $kind) | ForEach-Object { $_.Current.Name })
        $row.done = $true
      }
    }
  }
  if (-not $row.done) { $row.why = 'no list of icons under Progman or WorkerW' }
} catch { $row.why = "$_" }
[System.IO.File]::WriteAllText($Result, (ConvertTo-Json $row -Compress), (New-Object System.Text.UTF8Encoding($false)))
