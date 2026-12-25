# Shared by the launcher and CPU checks. Compatible with PowerShell 5.1 and 7.
function Clear-FreeVideoDebuggerState {
    # A breakpoint or step trace left in the session stops the setup at a
    # debugger prompt that nobody can answer. Setup never needs a debugger.
    try { Get-PSBreakpoint | Remove-PSBreakpoint } catch { }
    try { Set-PSDebug -Off } catch { }
}
Clear-FreeVideoDebuggerState

function Invoke-FreeVideoBootstrapCommand {
    param(
        [Parameter(Mandatory=$true)][string]$Executable,
        [Parameter(Mandatory=$true)][string[]]$Arguments,
        [Parameter(Mandatory=$true)][string]$LogPath,
        [Parameter(Mandatory=$true)][string]$Label,
        [switch]$Direct,
        [ref]$OutputTail
    )
    # Windows PowerShell 5.1 turns redirected native stderr into ErrorRecords.
    # uv writes normal progress there. Let the child finish and inspect its
    # exit code; keep these preferences local to this function.
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    Clear-FreeVideoDebuggerState
    $encoding = [Text.UTF8Encoding]::new($false)
    if (Test-Path -LiteralPath $LogPath) {
        # Preserve older PowerShell 5.1 UTF-16 logs when appending a retry.
        $reader = [IO.StreamReader]::new($LogPath, $encoding, $true)
        try {
            [void]$reader.Peek()
            $encoding = $reader.CurrentEncoding
        } finally { $reader.Dispose() }
    }
    $log = [IO.StreamWriter]::new($LogPath, $true, $encoding)
    $log.AutoFlush = $true
    $previousExitCode = $global:LASTEXITCODE
    $tail = [Collections.Generic.Queue[string]]::new()
    $savedProxy = @{}
    if ($Direct) {
        foreach ($name in @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')) {
            $savedProxy[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        }
        [Environment]::SetEnvironmentVariable('NO_PROXY', '*', 'Process')
    }
    try {
        # Native commands update the global automatic variable. A local
        # LASTEXITCODE would shadow their result and keep a stale/null value.
        $global:LASTEXITCODE = $null
        $log.WriteLine(('[{0}] {1}' -f [DateTime]::UtcNow.ToString('o'), $Label))
        & $Executable @Arguments 2>&1 | ForEach-Object {
            $line = $_.ToString()
            $log.WriteLine($line)
            if ($OutputTail) {
                $tail.Enqueue($line.Substring([Math]::Max(0, $line.Length - 4096)))
                if ($tail.Count -gt 12) { [void]$tail.Dequeue() }
            }
        }
        $nativeExit = $global:LASTEXITCODE
        if ($null -eq $nativeExit) { throw "Native command did not return an exit code: $Executable" }
        $log.WriteLine("Exit code: $nativeExit")
        return [int]$nativeExit
    } catch {
        $log.WriteLine('Invocation failed: ' + $_.Exception.Message)
        throw
    } finally {
        if ($OutputTail) { $OutputTail.Value = ($tail.ToArray() -join "`n") }
        foreach ($name in $savedProxy.Keys) {
            [Environment]::SetEnvironmentVariable($name, $savedProxy[$name], 'Process')
        }
        $global:LASTEXITCODE = $previousExitCode
        $log.Dispose()
    }
}

function Get-FreeVideoFailureReason {
    param([string]$Output)
    # The last two lines of a child's output on one short line, so the console and
    # the setup report carry what the tool said, not only its exit code.
    $lines = @($Output -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ } | Select-Object -Last 2)
    $reason = $lines -join ' | '
    if ($reason.Length -gt 400) { $reason = $reason.Substring(0, 400) }
    return $reason
}

function Test-FreeVideoAccessDenied {
    param([string]$Detail)
    # Keep aligned with network._access_denied: a mirror that refuses access (HTTP 401/403)
    # neither cancels the slow retry of a source that timed out nor is retried itself.
    $Detail = $Detail -replace 'https?://\S+', ''
    return ($Detail -match '\b(401|403)\b')
}

function Test-FreeVideoSlowDownloadFailure {
    param([string]$Detail)
    # Keep the patient-round gate aligned with network.slow_download_failure.
    # URL paths may contain validation words without a validation failure.
    $Detail = $Detail -replace 'https?://\S+', ''
    return ($Detail -match 'timed out|timeout|connection|could not resolve|failed to download|failed to fetch|network is unreachable|ssl|tls|http status|status code|requested url returned error|rpc failed|early eof|unable to access|remote end hung up|couldn''t connect|proxy' -and
        $Detail -notmatch '\b(401|403|404|410)\b' -and
        $Detail -notmatch 'no solution found|no matching distribution|could not find a version|\b(?:invalid|bad|wrong|incorrect|mismatched?)\s+checksums?\b|\bchecksums?\s+(?:mismatch|error|failed|failure)\b|\bchecksums?\s+(?:verification|validation)\s+(?:failed|failure|error)\b|\bchecksums?\s+(?:does\s+not|doesn''t|did\s+not|didn''t|do\s+not|don''t)\s+match\b|\b(?:does\s+not|doesn''t|did\s+not|didn''t|do\s+not|don''t)\s+match\s+(?:the\s+|its\s+|expected\s+)?(?:checksums?|hash(?:es)?)\b|\bhash\s+(?:mismatch|check\s+failed|does\s+not\s+match)\b|\bhashes\s+(?:do\s+not|didn''t)\s+match\b|\bsha-?256\s+mismatch\b|\bdigest\s+mismatch\b|\bintegrity\s+(?:check|verification)\s+failed\b|certificate verify failed|certificate_verify_failed|invalid peer certificate|unknown issuer|not found|resolutionimpossible|failed to build|invalid wheel|permission denied|no space left on device|disk full|not enough space on the disk|os error 112')
}

function Test-FreeVideoUvArchive {
    param([string]$Path, [string]$Hash, [long]$Bytes)
    return ((Test-Path -LiteralPath $Path -PathType Leaf) -and
        (Get-Item -LiteralPath $Path).Length -eq $Bytes -and
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $Hash)
}

function Expand-FreeVideoUv {
    param([string]$Archive, [string]$Member, [string]$Destination)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Directory]::CreateDirectory((Split-Path -Parent $Destination)) | Out-Null
    $zip = [IO.Compression.ZipFile]::OpenRead($Archive)
    try {
        $entry = $zip.GetEntry($Member)
        if (-not $entry) { throw 'The verified uv archive is missing its executable' }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, "$Destination.partial", $true)
    } finally { $zip.Dispose() }
    Move-Item -LiteralPath "$Destination.partial" -Destination $Destination -Force
    return $Destination
}

function Get-FreeVideoUv {
    param($Spec, $Catalog, [string]$BootstrapRoot, [string]$EngineRoot,
          [string]$LogPath, [string[]]$GithubSources, [string[]]$ProxyRoutes,
          [switch]$OfficialOnly)
    $wheel = $Catalog.windows
    if ($Catalog.version -ne $Spec.version -or $wheel.legacy_sha256 -ne $Spec.sha256) {
        throw "The uv download catalog does not match the pinned bootstrap version: this copy of FreeVideo is incomplete or mixes two versions. Download FreeVideo again from https://github.com/FlashML-org/FreeVideo/releases/latest. Log: $LogPath"
    }
    $destination = Join-Path $BootstrapRoot ('uv-' + $Spec.version + '\uv.exe')
    $artifacts = @(
        [pscustomobject]@{Name=$wheel.filename; Hash=$wheel.sha256; Bytes=$wheel.bytes; Member=$wheel.executable;
            Paths=@((Join-Path $BootstrapRoot $wheel.filename), (Join-Path $EngineRoot ('downloads\' + $wheel.filename)))},
        [pscustomobject]@{Name='uv.zip'; Hash=$Spec.sha256; Bytes=$wheel.legacy_bytes; Member=$Spec.executable;
            Paths=@((Join-Path $BootstrapRoot 'uv.zip'), (Join-Path $EngineRoot 'downloads\uv-windows.zip'))}
    )
    foreach ($artifact in $artifacts) {
        foreach ($path in $artifact.Paths) {
            foreach ($candidate in @($path, "$path.partial")) {
                if (Test-FreeVideoUvArchive $candidate $artifact.Hash $artifact.Bytes) {
                    Write-Host 'Using verified local download tools'
                    return Expand-FreeVideoUv $candidate $artifact.Member $destination
                }
            }
        }
    }
    $curlPath = $env:FREEVIDEO_CURL
    if (-not $curlPath -or -not (Test-Path -LiteralPath $curlPath -PathType Leaf)) {
        $curlCommand = Get-Command curl.exe -CommandType Application -ErrorAction SilentlyContinue
        $curlPath = if ($curlCommand) { $curlCommand.Source } else { $null }
    }
    if (-not $curlPath) {
        foreach ($directory in @('Sysnative', 'System32')) {
            $candidate = Join-Path $env:SystemRoot ($directory + '\curl.exe')
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { $curlPath = $candidate; break }
        }
    }
    if (-not $curlPath) { throw '[CURL_NOT_FOUND] No Windows curl.exe found in PATH or the system directory. Open FreeVideo.exe and retry installation to repair the tool automatically.' }
    $common = @('--disable', '--fail', '--location', '--silent', '--show-error',
                '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '5')
    $candidates = @()
    Write-Host 'Checking download tool sources'
    foreach ($source in $wheel.sources.PSObject.Properties) {
        if ($OfficialOnly -and $source.Name -ne 'official') { continue }
        foreach ($route in $ProxyRoutes) {
            # A small, bounded sample compares actual artifact delivery; no
            # region lookup or machine-wide proxy changes are involved.
            $sample = Join-Path $BootstrapRoot ('uv-probe-' + [Guid]::NewGuid().ToString('N'))
            $score = 0.0
            try {
                $watch = [Diagnostics.Stopwatch]::StartNew()
                $probeArgs = $common + @('--range', '0-262143', '--max-filesize', '1048576',
                                        '--max-time', '5', '--output', $sample, $source.Value)
                $code = Invoke-FreeVideoBootstrapCommand -Executable $curlPath -Arguments $probeArgs `
                    -LogPath $LogPath -Label ("Probe uv: {0}, {1}" -f $source.Name, $route) -Direct:($route -eq 'direct')
                $watch.Stop()
                if ($code -eq 0 -and (Test-Path -LiteralPath $sample)) {
                    $score = (Get-Item -LiteralPath $sample).Length / [Math]::Max(0.001, $watch.Elapsed.TotalSeconds)
                }
            } finally {
                if (Test-Path -LiteralPath $sample) { Remove-Item -LiteralPath $sample }
            }
            $candidates += [pscustomobject]@{Source=$source.Name; Route=$route; Url=$source.Value; Score=$score; Artifact=$artifacts[0]}
        }
    }
    $candidates = @($candidates | Sort-Object -Property @{Expression={$_.Score}; Descending=$true})
    # Release ZIPs remain a fallback and use a separate partial/cache file.
    foreach ($source in $GithubSources) {
        foreach ($route in $ProxyRoutes) {
            $candidates += [pscustomobject]@{Source='GitHub'; Route=$route;
                Url=$Spec.url.Replace('https://github.com', $source); Artifact=$artifacts[1]}
        }
    }
    foreach ($candidate in $candidates) {
        $artifact = $candidate.Artifact
        $archive = Join-Path $BootstrapRoot $artifact.Name
        $partial = "$archive.partial"
        if (Test-Path -LiteralPath $archive) {
            Move-Item -LiteralPath $archive -Destination "$archive.rejected-$([DateTime]::UtcNow.Ticks)"
        }
        for ($restart = 0; $restart -lt 2; $restart++) {
            $offset = if (Test-Path -LiteralPath $partial) { (Get-Item -LiteralPath $partial).Length } else { 0 }
            if ($offset -ge $artifact.Bytes) {
                if (Test-FreeVideoUvArchive $partial $artifact.Hash $artifact.Bytes) {
                    Move-Item -LiteralPath $partial -Destination $archive
                    return Expand-FreeVideoUv $archive $artifact.Member $destination
                }
                Move-Item -LiteralPath $partial -Destination "$partial.rejected-$([DateTime]::UtcNow.Ticks)"
                $offset = 0
            }
            Write-Host ('Downloading uv: {0:N1} / {1:N1} MiB; source {2}; {3} connection' -f
                ($offset / 1MB), ($artifact.Bytes / 1MB), $candidate.Source, $candidate.Route)
            $downloadArgs = $common + @('--max-time', '180', '--speed-limit', '32768', '--speed-time', '20',
                '--max-filesize', [string]($artifact.Bytes - $offset), '--output', $partial)
            if ($offset -gt 0) { $downloadArgs += @('--continue-at', [string]$offset) }
            $downloadArgs += $candidate.Url
            $code = Invoke-FreeVideoBootstrapCommand -Executable $curlPath -Arguments $downloadArgs `
                -LogPath $LogPath -Label ("Download uv: {0}, {1}" -f $candidate.Source, $candidate.Route) -Direct:($candidate.Route -eq 'direct')
            if (Test-FreeVideoUvArchive $partial $artifact.Hash $artifact.Bytes) {
                Move-Item -LiteralPath $partial -Destination $archive
                return Expand-FreeVideoUv $archive $artifact.Member $destination
            }
            if ($code -eq 0 -or ($offset -gt 0 -and $code -in @(22, 33))) {
                # Keep incompatible/unchecked bytes; do not append a different
                # artifact or treat a rejected Range response as completion.
                if (Test-Path -LiteralPath $partial) {
                    Move-Item -LiteralPath $partial -Destination "$partial.retained-$([DateTime]::UtcNow.Ticks)"
                }
                if ($restart -eq 0) { continue }
            }
            Write-Host ("Download source unavailable or too slow (curl {0}); trying another source" -f $code)
            break
        }
    }
    throw "uv download failed on all sources. Partial files retained. See $LogPath and retry."
}

function Test-FreeVideoCertificateFailure {
    param([string]$Detail)
    # Match network._certificate_failure and slow_download_failure certificate keywords.
    return ($Detail -match 'certificate verify failed|certificate_verify_failed|invalid peer certificate|unknown issuer')
}

function Get-FreeVideoManagedPythonProblem {
    param([string]$Uv, [string]$Version, [string]$LogPath)
    # Match managed_python.problem: @{Kind = $null; Path = <python.exe>} when uv finds the isolated Python and it answers
    # with its version; otherwise Kind is 'missing' (the file is gone), 'silent' (it ran and printed nothing) or 'failed'.
    $found = ''
    $findExit = Invoke-FreeVideoBootstrapCommand -Executable $Uv -Arguments @('python', 'find', '--managed-python', '--no-python-downloads', $Version) `
        -LogPath $LogPath -Label 'Find the isolated Python' -OutputTail ([ref]$found)
    $found = [string]$found
    if ($findExit -ne 0) {
        $named = [regex]::Match($found, 'at `([^`\r\n]+)`')
        $path = ''
        if ($named.Success) { $path = $named.Groups[1].Value }
        $kind = 'failed'
        if ($found -match 'interpreter not found at') { $kind = 'missing' }
        elseif ($found -match 'invalid response|EOF while parsing') { $kind = 'silent' }
        return @{Kind = $kind; Path = $path; Detail = (Get-FreeVideoFailureReason $found)}
    }
    $path = [string](@($found -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ }) | Select-Object -Last 1)
    if (-not $path -or -not (Test-Path -LiteralPath $path -PathType Leaf)) {
        return @{Kind = 'missing'; Path = $path; Detail = 'uv named a Python file that is not there'}
    }
    $answer = ''
    try {
        $checkExit = Invoke-FreeVideoBootstrapCommand -Executable $path -Arguments @('-I', '-B', '-c', 'import platform; print(platform.python_version())') `
            -LogPath $LogPath -Label 'Check the isolated Python' -OutputTail ([ref]$answer)
    } catch {
        # Windows refused to start it (security software, a policy): PowerShell throws instead of returning an exit code.
        return @{Kind = 'failed'; Path = $path; Detail = $_.Exception.Message}
    }
    $answer = ([string]$answer).Trim()
    if ($checkExit -eq 0 -and $answer -eq $Version) { return @{Kind = $null; Path = $path; Detail = ''} }
    $kind = 'failed'
    if (-not $answer) { $kind = 'silent' }
    if ($answer.Length -gt 80) { $answer = $answer.Substring(0, 80) }
    return @{Kind = $kind; Path = $path; Detail = "exit $checkExit, printed '$answer'"}
}

function Write-FreeVideoPythonReinstall {
    param([hashtable]$State, [string]$LogPath)
    # The console reaches the launcher's report; the log keeps uv's words.
    $what = 'does not answer'
    if ($State.Kind -eq 'missing') { $what = 'is missing' }
    $where = $State.Path
    if (-not $where) { $where = 'that setup uses' }
    $line = "The isolated Python $where $what ($($State.Detail)); installing it again."
    Write-Host $line
    [IO.File]::AppendAllText($LogPath, ('[' + [DateTime]::UtcNow.ToString('o') + '] ' + $line + [Environment]::NewLine), (New-Object System.Text.UTF8Encoding($false)))
}

function Get-FreeVideoManagedPythonMessage {
    param([hashtable]$State, [string]$LogPath)
    # Match managed_python.message: the first words are what failure_details reads for the card of a missing program
    # file (ENVIRONMENT_PYTHON_REMOVED) or of a Python file Windows refused to run (MANAGED_PYTHON_NO_ANSWER).
    if ($State.Kind -eq 'missing') {
        return "The Python file of the FreeVideo environment is missing: $($State.Path)`nThe isolated Python that setup uses was installed again and its file is still missing. See $LogPath."
    }
    return "The isolated Python that setup uses does not start or gives no answer: $($State.Path)`nIt was installed again and still does not answer ($($State.Detail)). See $LogPath."
}

function Get-FreeVideoBlockedTable {
    param([string]$Path)
    # windows_blocked.json: what Windows answers when security software, a policy or another program
    # stops a file. The launcher and setup in Python read the same table (windows_blocked.py).
    $table = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    $codes = @{}
    foreach ($row in $table.codes.PSObject.Properties) { $codes[[int]$row.Name] = [string]$row.Value }
    return @{Codes = $codes; Retry = @($table.retry | ForEach-Object { [int]$_ }); Waits = @($table.retry_waits | ForEach-Object { [int]$_ })}
}

function Get-FreeVideoUnpackBlocked {
    param([string]$Detail, [hashtable]$Table)
    # Match windows_blocked.unpack_blocked: uv could not unpack a Python file and Windows answered
    # with a code in the table (the words around it are in the system language). $null otherwise.
    $unpack = [regex]::Match([string]$Detail, 'failed to unpack `([^`\r\n]+)`', 'IgnoreCase')
    if (-not $unpack.Success) { return $null }
    # The line with "into" names the file as the archive has it; the line before it names the full path being written.
    $named = [regex]::Match([string]$Detail, 'failed to unpack `([^`\r\n]+)` into `', 'IgnoreCase')
    if ($named.Success) { $file = $named.Groups[1].Value } else { $file = $unpack.Groups[1].Value }
    foreach ($found in [regex]::Matches($Detail.Substring($unpack.Index + $unpack.Length), '\(os error (\d+)\)|\[WinError (\d+)\]')) {
        if ($found.Groups[1].Success) { $code = [int]$found.Groups[1].Value } else { $code = [int]$found.Groups[2].Value }
        if ($Table.Codes.ContainsKey($code)) {
            return @{Code = $code; Reason = $Table.Codes[$code]; File = $file}
        }
    }
    return $null
}

# Setup logs name this computer's folders and account. What a person is asked to attach to a public issue is a copy
# with placeholders; the log itself stays as it was written, for looking into the failure on this computer.

# A pattern for a name as it is, or with any of its characters percent-encoded as an address writes them.
function Get-FreeVideoNamePattern {
    param([Parameter(Mandatory=$true)][string]$Name)
    $pattern = ''
    for ($i = 0; $i -lt $Name.Length; $i++) {
        $character = [string]$Name[$i]
        if ([char]::IsHighSurrogate($Name[$i]) -and $i + 1 -lt $Name.Length) { $i++; $character += $Name[$i] }
        $plain = [regex]::Escape($character)
        if ($character -match '^[A-Za-z0-9_.~-]$') { $pattern += $plain; continue }
        $encoded = -join @([Text.Encoding]::UTF8.GetBytes($character) | ForEach-Object { '%' + $_.ToString('X2') })
        $pattern += "(?:$plain|$encoded)"
    }
    return $pattern
}

function Remove-FreeVideoPrivateText {
    param([AllowEmptyString()][string]$Text, [string[]]$Folders = @())
    # A password written into a proxy or index address, which may itself hold an @.
    $Text = [regex]::Replace($Text, '(?i)(://)[^/\\\s"''<>]+@', '${1}<CREDENTIAL>@')
    $known = @($Folders | Where-Object { $_ } | ForEach-Object { @{Path = $_; Label = '<FREEVIDEO>'} })
    if ($env:USERPROFILE) { $known += @{Path = $env:USERPROFILE; Label = '<HOME>'} }
    # The longest first, so a folder inside another one is not left half replaced.
    foreach ($entry in @($known | Sort-Object -Property { $_.Path.Length } -Descending)) {
        $parts = @($entry.Path -split '[\\/]+' | Where-Object { $_ })
        if ($parts.Count -lt 2) { continue }
        # Either kind of slash, also doubled as JSON writes it. It ends here unless the name goes on (FreeVideo2, FreeVideo.bak).
        $pattern = (@($parts | ForEach-Object { Get-FreeVideoNamePattern $_ }) -join '(?:[\\/]|%5C|%2F)+') + '(?![A-Za-z0-9_\-~]|\.[A-Za-z0-9_])'
        $Text = [regex]::Replace($Text, $pattern, $entry.Label, 'IgnoreCase')
    }
    # What this computer knows is taken out whole first, whatever it holds (a comma, brackets, ordinary words).
    $accounts = @()
    if ($env:USERPROFILE) { $accounts += @($env:USERPROFILE -split '[\\/]+' | Where-Object { $_ })[-1] }
    if ($env:USERNAME) { $accounts += $env:USERNAME }
    $organisations = @($env:OneDrive, $env:OneDriveCommercial, $env:OneDriveConsumer | Where-Object { $_ -match 'OneDrive - ([^\\/]+)[\\/]*$' } |
        ForEach-Object { $null = $_ -match 'OneDrive - ([^\\/]+)[\\/]*$'; $Matches[1] } | Select-Object -Unique)
    foreach ($organisation in $organisations) {
        $Text = [regex]::Replace($Text, '(OneDrive(?: |%20)-(?: |%20))' + (Get-FreeVideoNamePattern $organisation) + '(?![A-Za-z0-9_])', '${1}<ORG>', 'IgnoreCase')
    }
    # The whole folder level goes with it: "name.OLDPC", "name-LAPTOP.000", or a longer name a slash closes.
    $rest = '(?:(?=[ .\-_~(])[^\\/\r\n"''`<>|:*?]{0,255}(?<![ .])(?=[\\/])|(?:[.\-_~][^\\/\s"''`<>|:*?,;().\-_~]+){0,32})'
    foreach ($account in $accounts) {
        $Text = [regex]::Replace($Text, '([\\/]Users(?:[\\/]|%5C|%2F)+)' + (Get-FreeVideoNamePattern $account) + $rest + '(?![A-Za-z0-9_])', '${1}<USER>', 'IgnoreCase')
    }
    # Anything else is read from the text. An account or organisation folder name may hold spaces. Where a slash or a quote closes it, all of it is the name.
    # Otherwise it ends where a message goes on, so the reason of a failure is not thrown away with the name.
    $inside = '(?:[^\\/\r\n"''`<>|:*?\u2018\u2019\u201C\u201D]|[''\u2019](?=\w))'
    # Bounded by what a folder name can hold, so a long line cannot make this slow.
    $closed = $inside + '{1,255}(?<![ .])(?=[\\/"`\u201D]|[''\u2019](?!\w))'
    $goesOn = '\s{0,8}(?:[\r\n\\/"`<>|:*?,;()\u201C\u201D\u3001\u3002\uFF08\uFF09\uFF0C\uFF1A\uFF1B]|$)|[''\u2019](?!\w)|\s{1,8}-\s|\s{1,8}[\u4E00-\u9FFF]{3}|\.?\s{0,8}$|\s{1,8}(?-i:is|was|are|has|have|does|did|do|not|could|cannot|can|will|failed|denied|and|or|for|to|from|in|on|at|already|because|exists|with|by)(?!\w)'
    $segment = '(?:' + $closed + '|' + $inside + '{1,255}?(?=' + $goesOn + ')|' + $inside + '{1,255})'
    # A work account's OneDrive folder carries the organisation's name: "OneDrive - Name".
    $Text = [regex]::Replace($Text, '(?i)(OneDrive(?: |%20)-(?: |%20))(?!<)' + $segment, '${1}<ORG>')
    # Any other account folder, including the short form Windows gives it (NAME~1).
    $Text = [regex]::Replace($Text, '(?i)([\\/]Users[\\/]+)(?!Public[\\/]|<)' + $segment, '${1}<USER>')
    # The full domain name first: an account name may be its first part.
    $names = @(@{Name = $env:USERDNSDOMAIN; Label = '<DOMAIN>'}) + @($organisations | ForEach-Object { @{Name = $_; Label = '<ORG>'} }) + @($accounts | ForEach-Object { @{Name = $_; Label = '<USER>'} }) + @(
        @{Name = $env:COMPUTERNAME; Label = '<PC>'},
        @{Name = $env:USERDOMAIN; Label = '<DOMAIN>'}
    )
    foreach ($entry in $names) {
        if (-not $entry.Name -or $entry.Name -eq 'WORKGROUP') { continue }
        # Two Latin letters are ordinary text; two characters of another script are a whole name, and its text has no spaces.
        $latin = $entry.Name -notmatch '[^\x00-\x7F]'
        if ($entry.Name.Length -lt 2 -or ($latin -and $entry.Name.Length -lt 3)) { continue }
        $word = if ($latin) { '\w' } else { 'A-Za-z0-9_' }
        $pattern = "(?<![$word<])" + (Get-FreeVideoNamePattern $entry.Name) + "(?![$word>])"
        $Text = [regex]::Replace($Text, $pattern, $entry.Label, 'IgnoreCase')
    }
    return $Text
}

# Returns the copy's path, or $null when it could not be written (the person is then not asked to attach a log).
function Write-FreeVideoReportLog {
    param([Parameter(Mandatory=$true)][string]$LogPath, [AllowEmptyString()][string]$Message = '', [string[]]$Folders = @())
    try {
        $copy = Join-Path (Split-Path -Parent $LogPath) 'bootstrap-report.log'
        # ReadAllText reads both encodings these logs have had (UTF-8, and UTF-16 from older Windows PowerShell).
        $text = [IO.File]::ReadAllText($LogPath)
        # The end of a long log, where the failure is.
        if ($text.Length -gt 1000000) { $text = $text.Substring($text.IndexOf("`n", $text.Length - 1000000) + 1) }
        $text += [Environment]::NewLine + 'FreeVideo could not start: ' + $Message + [Environment]::NewLine
        [IO.File]::WriteAllText($copy, (Remove-FreeVideoPrivateText -Text $text -Folders $Folders), [Text.UTF8Encoding]::new($false))
        return $copy
    } catch { return $null }
}
