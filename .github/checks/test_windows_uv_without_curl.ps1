# Get-FreeVideoUv on a Windows without a curl.exe that starts: the pinned download tool is fetched with what Windows brings,
# checked and unpacked. Uses the network (the published sources of the tool). Also what may never happen there: an address that
# is not HTTPS, more bytes than the file has, and bytes thrown away because the connection was gone.
# Windows PowerShell 5.1 and PowerShell 7; ASCII only, so 5.1 reads this file without a byte order mark.
$ErrorActionPreference = 'Stop'
$repository = Split-Path $PSScriptRoot -Parent
. (Join-Path $repository 'freevideo_engine/windows_bootstrap.ps1')
$catalog = [IO.File]::ReadAllText((Join-Path $repository 'freevideo_engine/uv_downloads.json')) | ConvertFrom-Json
$spec = ([IO.File]::ReadAllText((Join-Path $repository 'freevideo_engine/bootstrap_versions.json')) | ConvertFrom-Json).windows.uv
$folder = Join-Path ([IO.Path]::GetTempPath()) ('fv no curl ' + [guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($folder) | Out-Null
$log = Join-Path $folder 'bootstrap.log'
$address = $catalog.windows.sources.official
$bytes = [long]$catalog.windows.bytes
$common = @{Url = $address; LogPath = $log; Label = 'test'; Seconds = 180; Direct = $true}

function Assert { param([bool]$Holds, [string]$What) if (-not $Holds) { throw "Failed: $What`n$([IO.File]::ReadAllText($log))" }; Write-Host "ok $What" }
function Get-FreeVideoCurl { return $script:curlPath }

try {
    [IO.File]::WriteAllText($log, "begin`r`n")
    $fake = Join-Path $folder 'curl.exe'
    [IO.File]::WriteAllText($fake, 'not a program')
    foreach ($case in @('none', 'does not start')) {
        $script:curlPath = $null
        if ($case -ne 'none') { $script:curlPath = $fake }
        $root = Join-Path $folder $case
        [IO.Directory]::CreateDirectory($root) | Out-Null
        $uv = Get-FreeVideoUv -Spec $spec -Catalog $catalog -BootstrapRoot $root -EngineRoot $root -LogPath $log `
            -GithubSources @('https://github.com') -ProxyRoutes @('direct') -OfficialOnly
        Assert ((Test-Path -LiteralPath $uv -PathType Leaf) -and ((& $uv --version) -like "uv $($spec.version)*")) "the tool is here and runs: curl $case"
    }
    $part = Join-Path $folder 'part'
    Assert ((Invoke-FreeVideoWebDownload @common -Destination $part -FirstBytes 262144 -MaximumBytes 1048576) -eq 0) 'the first bytes'
    Assert ((Get-Item -LiteralPath $part).Length -eq 262144) 'as many as were asked for'
    Assert ((Invoke-FreeVideoWebDownload @common -Destination $part -Offset 262144 -MaximumBytes ($bytes - 262144)) -eq 0) 'the rest'
    Assert (Test-FreeVideoUvArchive $part $catalog.windows.sha256 $bytes) 'both together are the file'
    Assert ((Invoke-FreeVideoWebDownload @common -Destination (Join-Path $folder 'big') -MaximumBytes 1000) -eq 63) 'an answer larger than the file is not taken'
    $slow = Join-Path $folder 'slow'
    Assert ((Invoke-FreeVideoWebDownload @common -Destination $slow -MaximumBytes $bytes -SlowSeconds 0 -LeastPerSecond 1000000000000000) -eq 28) 'a source that is too slow is left'
    Assert ((Get-Item -LiteralPath $slow).Length -gt 0 -and (Get-Item -LiteralPath $slow).Length -lt $bytes) 'and what it sent stays'
    $plain = $common.Clone()
    $plain.Url = $address -replace '^https:', 'http:'
    Assert ((Invoke-FreeVideoWebDownload @plain -Destination (Join-Path $folder 'plain') -MaximumBytes $bytes) -eq 1) 'an address without HTTPS is not used'
    $away = $common.Clone()
    $away.Url = 'https://no-such-host.invalid/uv'
    Assert ((Invoke-FreeVideoWebDownload @away -Destination $part -Offset 262144 -MaximumBytes 1000) -eq 7) 'a connection that fails is told apart from a refusal'
    Assert ((Get-Item -LiteralPath $part).Length -eq $bytes) 'and what is here stays'
} finally {
    Remove-Item -LiteralPath $folder -Recurse -Force
}
