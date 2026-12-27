#!/usr/bin/env bash
# Sourced by all Linux launchers. No system Python or shell activation required.
# Keep these pins in sync with bootstrap_versions.json (checked in CPU tests).
FV_UV_VERSION=0.9.0
FV_UV_URL=https://github.com/astral-sh/uv/releases/download/0.9.0/uv-x86_64-unknown-linux-gnu.tar.gz
FV_UV_SHA256=4dadaa5ff5009ccd6a0a43f6ccfa32bf36ed2eff18df7011275a9b1d81950e7b
FV_UV_URL_AARCH64=https://github.com/astral-sh/uv/releases/download/0.9.0/uv-aarch64-unknown-linux-gnu.tar.gz
FV_UV_SHA256_AARCH64=ca410766024d2d726c937bda2e9441823e2848894ac5a2f8b608902384fc391f
# The same uv as a PyPI wheel (uv_downloads.json), for networks that do not reach GitHub.
FV_UV_WHEEL=6f/92/7d491ede63c70e237168d7c6a53aa6353420414fa29e5ee06e0c130cfa35/uv-0.9.0-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl
FV_UV_WHEEL_SHA256=8fcd2f0d52ab16faa055ca2969d1d94ae1b1397ba5a0962332c500dd81b0f893
FV_UV_WHEEL_AARCH64=4a/52/25a5dcfccb7a905f9fde93acd0a6c6bb6d1a14333d2f696e64d33ec108df/uv-0.9.0-py3-none-manylinux_2_28_aarch64.whl
FV_UV_WHEEL_SHA256_AARCH64=5ff5954dc403b408d30470d499a40286bc549e2f9623dc05c93d5bb05af80340
FV_PYTHON_VERSION=3.12.3
# The processor names uv and the private Python use (x86_64 or aarch64); ARM64 takes its own uv build.
case "$(uname -m 2>/dev/null)" in
    aarch64|arm64) FV_ARCH=aarch64; FV_UV_URL=$FV_UV_URL_AARCH64; FV_UV_SHA256=$FV_UV_SHA256_AARCH64
                   FV_UV_WHEEL=$FV_UV_WHEEL_AARCH64; FV_UV_WHEEL_SHA256=$FV_UV_WHEEL_SHA256_AARCH64 ;;
    *) FV_ARCH=x86_64 ;;
esac

fv_note() { printf 'FreeVideo: %s\n' "$*" >&2; }
fv_fail() { fv_note "$*"; return 1; }

# Match network._certificate_failure and slow_download_failure certificate keywords.
fv_certificate_failure() {
    local detail="${1,,}"
    [[ "$detail" =~ certificate\ verify\ failed|certificate_verify_failed|invalid\ peer\ certificate|unknown\ issuer ]]
}

# Match network.slow_download_failure: unavailable artifacts and local errors
# may try another source, but must not earn a longer download round.
fv_slow_download_failure() {
    # Keep in sync with slow_download_failure in freevideo_engine/network.py.
    # Only a validation failure blocks the slow retry: a package or service
    # with "checksum" in its name is still a plain network failure.
    local detail="${1,,}" sp='[[:space:]]+' edge='(^|[^[:alnum:]_])' q="'"
    while [[ "$detail" =~ https?://[^[:space:]]+ ]]; do detail=${detail//"${BASH_REMATCH[0]}"/}; done
    local aux="(does${sp}not|doesn${q}t|did${sp}not|didn${q}t|do${sp}not|don${q}t)" end='($|[^[:alnum:]_])'
    local integrity="${edge}(invalid|bad|wrong|incorrect|mismatched?)${sp}checksums?${end}"
    integrity+="|${edge}checksums?${sp}(mismatch|error|failed|failure)${end}"
    integrity+="|${edge}checksums?${sp}(verification|validation)${sp}(failed|failure|error)${end}"
    integrity+="|${edge}checksums?${sp}${aux}${sp}match${end}"
    integrity+="|${edge}${aux}${sp}match${sp}(the${sp}|its${sp}|expected${sp})?(checksums?|hash(es)?)${end}"
    integrity+="|${edge}hash${sp}(mismatch|check${sp}failed|does${sp}not${sp}match)${end}"
    integrity+="|${edge}hashes${sp}(do${sp}not|didn${q}t)${sp}match${end}"
    integrity+="|${edge}(sha-?256|digest)${sp}mismatch${end}"
    integrity+="|${edge}integrity${sp}(check|verification)${sp}failed${end}"
    [[ "$detail" =~ timed\ out|timeout|connection|could\ not\ resolve|failed\ to\ download|failed\ to\ fetch|network\ is\ unreachable|ssl|tls|http\ status|status\ code|requested\ url\ returned\ error|rpc\ failed|early\ eof|unable\ to\ access|remote\ end\ hung\ up|couldn\'t\ connect|proxy ]] &&
    [[ ! "$detail" =~ (^|[^[:alnum:]_])(401|403|404|410)($|[^[:alnum:]_]) ]] &&
    [[ ! "$detail" =~ $integrity ]] &&
    [[ ! "$detail" =~ no\ solution\ found|no\ matching\ distribution|could\ not\ find\ a\ version|certificate\ verify\ failed|certificate_verify_failed|invalid\ peer\ certificate|unknown\ issuer|not\ found|resolutionimpossible|failed\ to\ build|invalid\ wheel|permission\ denied|no\ space\ left\ on\ device|disk\ full ]]
}

# freevideo-python-probe: begin
# fv_select_python PROBE NAMED CANDIDATE...: sets fv_selected_python to the first candidate that is a 64-bit Python 3.9 or later
# loading every module the setup program imports at start (PROBE is python_probe.py, which names the one that fails).
# NAMED is a Python the user chose, or empty: it is the only candidate then, and is never passed over. Returns 0 when one
# was chosen, 1 when none was, 2 when the named one cannot be used; fv_python_problem then holds the reason. Needs nothing else.
fv_python_problem=''
fv_selected_python=''
fv_select_python() {
    local probe="$1" named="$2" candidate output status
    shift 2
    fv_python_problem=''
    fv_selected_python=''
    [[ -z "$named" ]] || set -- "$named"
    for candidate in "$@"; do
        if [[ -z "$candidate" ]] || ! command -v -- "$candidate" >/dev/null 2>&1; then
            [[ -z "$named" ]] || { fv_python_problem="$candidate: not found"; return 2; }
            continue
        fi
        status=0
        output="$("$candidate" -I -B "$probe" ssl hashlib ctypes zlib lzma bz2 socket select unicodedata binascii math array json csv struct datetime random heapq queue tarfile zipfile http.client urllib.request subprocess shutil pathlib 2>/dev/null)" || status=$?
        if (( status == 0 )); then
            fv_selected_python="$(command -v -- "$candidate")"
            return 0
        fi
        [[ -z "$named" ]] || { fv_python_problem="$candidate: ${output:-did not start}"; return 2; }
    done
    return 1
}
# freevideo-python-probe: end

# The Python that setup installed itself is checked the same way.
fv_python_ok() {
    fv_select_python "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)/freevideo_engine/python_probe.py" '' "$1"
}

fv_find_python() {
    local rc=0
    fv_select_python "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)/freevideo_engine/python_probe.py" "${FREEVIDEO_PYTHON:-}" \
        "$fv_root/envs/unified/bin/python" "$fv_root/envs/engine/bin/python" \
        "$FREEVIDEO_BOOTSTRAP_ROOT/python/cpython-$FV_PYTHON_VERSION-linux-$FV_ARCH-gnu/bin/python3.12" \
        python3 python3.12 python || rc=$?
    if (( rc == 2 )); then
        fv_fail "FREEVIDEO_PYTHON must point to a working 64-bit Python 3.9+ executable. $fv_python_problem"
        return 2
    fi
    (( rc == 0 )) || return 1
    # A named Python is kept as it was written; a candidate becomes its full path.
    FREEVIDEO_BOOTSTRAP_PYTHON="${FREEVIDEO_PYTHON:-$fv_selected_python}"
}

fv_help() {
    cat <<'EOF'
FreeVideo Linux launcher

  ./setup.sh              Install FreeVideo, then open FreeVideo in the browser
  ./freevideo             Open FreeVideo again (starts it in the background if needed)
  ./freevideo server      Keep FreeVideo running for other computers; see ./freevideo server --help
  ./freevideo stop        Stop FreeVideo; ./freevideo status shows whether it runs
  ./test.sh               Generate and retain videos, timings and memory reports
  ./freevideo diagnose    Export a small local diagnostic ZIP

Setup launcher options:
  --root PATH             Engine/model installation directory
  --plan                  Check only; may prepare private Python if none is available
  --verbose               Show full setup details and per-step logs
  --install-system-deps   Allow missing OS packages without the interactive prompt
  --bootstrap-only        Prepare basic tools/Python only; no CUDA, models or GPU needed
  --network official      Upstream sources only; compare proxy/direct connections
  --model-downloader xet   Require HF Xet for large weights; stop instead of falling back
  --reuse-models PATH      Verify and reuse compatible models in an existing folder
  --no-launch              Stop after the engine; do not open FreeVideo

No Python, pip, virtual environment or CUDA toolkit installation is needed beforehand.
Default installation: this checkout's directory (independent of the current directory).
Private Python bootstrap: <installation>/.freevideo/bootstrap.
Missing OS packages require root/sudo approval. Full setup reviews GPU/RAM/disk needs
and model licenses separately. A working NVIDIA driver 580+ is required for the engine.
Rerun --help after bootstrap for the full command's options.
EOF
}

fv_missing_tools() {
    fv_missing=()
    local name
    for name in "$@"; do
        command -v "$name" >/dev/null 2>&1 || fv_missing+=("$name")
    done
}

fv_system_deps() {
    ((${#fv_missing[@]})) || return 0
    local manager name package reply listed
    local -a packages=() privilege=() install=() refresh=()
    printf -v listed '%s, ' "${fv_missing[@]}"; listed="${listed%, }"
    # Without a terminal (a desktop launcher) the failure text below names the tools instead.
    if (( fv_allow_system )) || [[ -t 0 ]]; then fv_note "Missing basic tools: ${listed}"; fi
    if command -v apt-get >/dev/null 2>&1; then manager=apt-get
    elif command -v dnf >/dev/null 2>&1; then manager=dnf
    elif command -v yum >/dev/null 2>&1; then manager=yum
    elif command -v zypper >/dev/null 2>&1; then manager=zypper
    elif command -v pacman >/dev/null 2>&1; then manager=pacman
    else
        fv_fail "缺少基础工具：${listed}。无法自动安装，请联系系统管理员安装以上工具，完成后重新开始安装。"
        fv_fail "Missing basic tools: ${listed}. They cannot be installed automatically. Ask your administrator to install them, then start the installation again."
        return 1
    fi
    for name in "${fv_missing[@]}"; do
        package="$name"
        case "$name" in
            g++|make) if [[ "$manager" == apt-get ]]; then package=build-essential; elif [[ "$manager" == pacman ]]; then package=gcc; else package=gcc-c++; fi ;;
            sha256sum) package=coreutils ;;
            flock) package=util-linux ;;
        esac
        [[ " ${packages[*]} " == *" $package "* ]] || packages+=("$package")
        if [[ "$name" == make && "$manager" != apt-get ]]; then packages+=(make); fi
    done
    # Minimal OS images may also lack the TLS trust store.
    packages+=(ca-certificates)
    case "$manager" in
        apt-get) refresh=(apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 update)
                 install=(apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 install -y --no-install-recommends "${packages[@]}") ;;
        dnf|yum) install=("$manager" --setopt=timeout=30 --setopt=retries=2 install -y "${packages[@]}") ;;
        zypper) install=(zypper --non-interactive install --no-recommends "${packages[@]}") ;;
        pacman) install=(pacman -S --needed --noconfirm "${packages[@]}") ;;
    esac
    if (( EUID != 0 )); then privilege=(sudo); fi
    if (( fv_readonly )); then
        fv_note 'System package step (existing Python and drivers are not replaced):'
        ((${#refresh[@]} == 0)) || { printf '  '; printf '%q ' "${privilege[@]}" "${refresh[@]}"; printf '\n'; } >&2
        { printf '  '; printf '%q ' "${privilege[@]}" "${install[@]}"; printf '\n'; } >&2
        fv_fail 'Check only: no system packages installed. Run ./setup.sh to install the missing tools.'
        return 1
    fi
    if (( ! fv_allow_system )) && [[ ! -t 0 ]]; then
        # What a person types by hand: no unattended-run options, and the package list refreshed first
        # because a minimal system often has an empty one.
        local manual
        manual="${privilege[*]:+sudo }$manager install ${packages[*]}"
        [[ "$manager" != pacman ]] || manual="${privilege[*]:+sudo }pacman -S --needed ${packages[*]}"
        [[ "$manager" != apt-get ]] || manual="${privilege[*]:+sudo }apt-get update && ${privilege[*]:+sudo }apt-get install ${packages[*]}"
        if (( EUID != 0 )) && ! command -v sudo >/dev/null 2>&1; then
            fv_fail "缺少基础工具：${listed}。此系统未安装 sudo，请联系系统管理员运行以下命令，完成后重新开始安装："
            printf '%s\n' "  ${manual//sudo /}" >&2
            fv_fail "Missing basic tools: ${listed}. sudo is not installed. Ask your administrator to run the following command, then start the installation again:"
            printf '%s\n' "  ${manual//sudo /}" >&2
            return 1
        fi
        fv_fail "缺少基础工具：${listed}。请在终端中运行以下命令，完成后重新开始安装："
        printf '%s\n' "  ${manual}" >&2
        fv_fail "Missing basic tools: ${listed}. Run the following command in a terminal, then start the installation again:"
        printf '%s\n' "  ${manual}" >&2
        return 1
    fi
    fv_note 'System package step (existing Python and drivers are not replaced):'
    ((${#refresh[@]} == 0)) || { printf '  '; printf '%q ' "${privilege[@]}" "${refresh[@]}"; printf '\n'; } >&2
    { printf '  '; printf '%q ' "${privilege[@]}" "${install[@]}"; printf '\n'; } >&2
    if (( ! fv_allow_system )); then
        printf 'Install these missing system packages? [Y/n] / 回车安装以上基础工具，n 取消： ' >&2
        read -r reply || reply=n
        case "$reply" in ''|y|Y|yes|YES) ;; *) fv_fail 'Cancelled. No system packages installed.'; return 1 ;; esac
    fi
    if (( EUID != 0 )) && ! command -v sudo >/dev/null 2>&1; then
        fv_fail 'sudo is unavailable. Ask your administrator to run the package commands above, then rerun setup as your normal user.'
        return 1
    fi
    mkdir -p -- "$FREEVIDEO_BOOTSTRAP_ROOT"
    fv_note "System package log: $FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"
    # Preserve proxy variables through sudo without passing proxy secrets as arguments.
    if ((${#privilege[@]})); then
        privilege+=("--preserve-env=http_proxy,https_proxy,all_proxy,no_proxy,HTTP_PROXY,HTTPS_PROXY,ALL_PROXY,NO_PROXY")
    fi
    if ((${#refresh[@]})); then
        fv_bootstrap_network "${privilege[@]}" "${refresh[@]}" 2>&1 | tee -a "$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log" >&2 || return 1
    fi
    fv_bootstrap_network "${privilege[@]}" "${install[@]}" 2>&1 | tee -a "$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log" >&2 || return 1
    fv_missing_tools "${fv_missing[@]}"
    ((${#fv_missing[@]} == 0)) || { fv_fail "Tools still missing after package installation: ${fv_missing[*]}"; return 1; }
}

fv_proxy_routes() {
    case "${FREEVIDEO_PROXY_MODE:-auto}" in
        proxy) fv_routes=(inherited); return ;;
        direct) fv_routes=(direct); return ;;
        auto) ;;
        *) fv_fail 'Invalid download connection mode.'; return 1 ;;
    esac
    fv_routes=(inherited)
    if [[ -n "${http_proxy:-}${https_proxy:-}${all_proxy:-}${HTTP_PROXY:-}${HTTPS_PROXY:-}${ALL_PROXY:-}" ]]; then
        fv_routes+=(direct)
    fi
}

fv_with_route() (
    local route="$1"
    shift
    if [[ "$route" == direct ]]; then
        unset http_proxy https_proxy all_proxy no_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
        export no_proxy='*' NO_PROXY='*'
    fi
    "$@"
)

fv_bootstrap_network() {
    local -a fv_routes=()
    fv_proxy_routes
    local route
    for route in "${fv_routes[@]}"; do
        if fv_with_route "$route" "$@"; then return 0; fi
    done
    return 1
}

# Match network._access_denied: a mirror that refuses access (HTTP 401/403) neither
# cancels the slow retry of a source that timed out nor is retried itself.
fv_access_denied() {
    local detail="${1,,}"
    while [[ "$detail" =~ https?://[^[:space:]]+ ]]; do detail=${detail//"${BASH_REMATCH[0]}"/}; done
    [[ "$detail" =~ (^|[^[:alnum:]_])(401|403)($|[^[:alnum:]_]) ]]
}

# fv_fetch_uv ARCHIVE SHA256 URL...: the first source whose file has that hash; attempt and fv_routes are the caller's.
fv_fetch_uv() {
    local url route archive="$1" sha256="$2" part
    shift 2
    if [[ -f "$archive" ]] && printf '%s  %s\n' "$sha256" "$archive" | sha256sum --check --status; then
        fv_note 'Reusing verified bootstrap archive.'
        return 0
    fi
    if [[ -e "$archive" ]]; then mv -- "$archive" "$archive.rejected.$(date +%s).$$"; fi
    for url in "$@"; do
      for route in "${fv_routes[@]}"; do
        ((attempt+=1))
        fv_note "Downloading bootstrap tool, attempt $attempt ($route connection)…"
        # Do not put credentials from a custom URL in argv or progress output.
        [[ "$url" != *$'\n'* && "$url" != *$'\r'* && "$url" != *'"'* && "$url" != *"\\"* ]] || { fv_fail 'Invalid mirror URL.'; return 1; }
        part="$archive.partial.$(date +%s).$$.$attempt"
        if printf 'url = "%s"\n' "$url" | fv_with_route "$route" curl --disable --config - --fail --location --silent --show-error \
            ${FREEVIDEO_CURL_PROXY_CA:+--proxy-cacert "$FREEVIDEO_CURL_PROXY_CA"} --connect-timeout 5 --max-time 120 --speed-limit 1024 --speed-time 20 --retry 1 \
            --retry-max-time 130 --output "$part" >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log" 2>&1; then
            if printf '%s  %s\n' "$sha256" "$part" | sha256sum --check --status; then
                mv -- "$part" "$archive"
                return 0
            fi
            fv_note 'SHA256 mismatch; rejected download retained. Trying the next source.'
            printf 'uv source %s: SHA256 mismatch\n' "$attempt" >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"
        else
            fv_note 'Transfer failed; partial download and log retained. Trying the next source.'
        fi
      done
    done
    return 1
}

# fv_unpack_uv_wheel: a wheel is a ZIP, which tar does not read. Without a file, only says whether something here can: a
# Python too old for setup is enough.
fv_unpack_uv_wheel() {
    local wheel="${1:-}" name python='' member="uv-$FV_UV_VERSION.data/scripts/uv" tools="$FREEVIDEO_BOOTSTRAP_ROOT/tools" folder
    for name in python3 /usr/libexec/platform-python; do
        if "$name" -I -c 'import zipfile, zlib' >/dev/null 2>&1; then python="$name"; break; fi
    done
    [[ -n "$python" ]] || command -v unzip >/dev/null 2>&1 || return 1
    [[ -n "$wheel" ]] || return 0
    folder="$tools/.uv-wheel.$$"
    mkdir -p -- "$folder" "$tools/uv-$FV_ARCH-unknown-linux-gnu" || return 1
    if [[ -n "$python" ]]; then "$python" -I -m zipfile -e "$wheel" "$folder"
    else unzip -q -o "$wheel" "$member" -d "$folder"; fi >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log" 2>&1 || return 1
    chmod 755 "$folder/$member" && mv -f -- "$folder/$member" "$tools/uv-$FV_ARCH-unknown-linux-gnu/uv" || return 1
    rm -rf -- "$folder"
}

fv_download_uv() {
    local attempt=0 archive="$FREEVIDEO_BOOTSTRAP_ROOT/uv-$FV_UV_VERSION.tar.gz" host
    local wheel="$FREEVIDEO_BOOTSTRAP_ROOT/uv-$FV_UV_VERSION.whl"
    local -a sources=("$FV_UV_URL") wheels=("https://files.pythonhosted.org/packages/$FV_UV_WHEEL")
    local -a fv_routes=()
    fv_proxy_routes
    if [[ "$fv_network" != official ]]; then
        if [[ -n "${FREEVIDEO_GITHUB_MIRROR:-}" ]]; then
            sources=("${FREEVIDEO_GITHUB_MIRROR%/}/${FV_UV_URL#https://github.com/}" "${sources[@]}")
        fi
        for host in https://pypi.tuna.tsinghua.edu.cn https://mirrors.aliyun.com/pypi https://repo.huaweicloud.com/repository/pypi; do
            wheels+=("$host/packages/$FV_UV_WHEEL")
        done
    fi
    if fv_fetch_uv "$archive" "$FV_UV_SHA256" "${sources[@]}"; then
        mkdir -p -- "$FREEVIDEO_BOOTSTRAP_ROOT/tools"
        tar -xzf "$archive" -C "$FREEVIDEO_BOOTSTRAP_ROOT/tools" --no-same-owner
        return
    fi
    if fv_unpack_uv_wheel && fv_fetch_uv "$wheel" "$FV_UV_WHEEL_SHA256" "${wheels[@]}" && fv_unpack_uv_wheel "$wheel"; then return 0; fi
    fv_fail "All bootstrap sources failed. Retry the same command; log: $FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"
}

fv_install_python() (
    # The subshell owns this lock: never pass it into setup/testing workers.
    mkdir -p -- "$FREEVIDEO_BOOTSTRAP_ROOT"
    exec 9>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.lock"
    flock -n 9 || { fv_fail 'Another command is preparing Python. Wait for it to finish and retry.'; exit 1; }
    if fv_python_ok "$FREEVIDEO_BOOTSTRAP_ROOT/python/cpython-$FV_PYTHON_VERSION-linux-$FV_ARCH-gnu/bin/python3.12"; then exit 0; fi
    fv_note "Preparing private Python $FV_PYTHON_VERSION (allow ~400 MiB including retained bootstrap downloads; no Torch or models yet)."
    fv_note "Files and log: $FREEVIDEO_BOOTSTRAP_ROOT"
    fv_download_uv || exit 1
    local uv="$FREEVIDEO_BOOTSTRAP_ROOT/tools/uv-$FV_ARCH-unknown-linux-gnu/uv" source route attempt=0
    local retry_sources retry_mode timeout retries attempt_log attempt_dir attempt_detail python_exit tee_exit other_failures=0 failed_source
    local -A fv_denied=() fv_slow=()
    local -a pipe_status
    # The capture only classifies failures: without a writable place for it the
    # install still runs, it just never starts the slow-network round.
    attempt_dir=$(mktemp -d 2>/dev/null) || attempt_dir=$(mktemp -d "$FREEVIDEO_BOOTSTRAP_ROOT/.attempt.XXXXXX" 2>/dev/null) || attempt_dir=''
    trap '[[ -z "$attempt_dir" ]] || rm -rf -- "$attempt_dir"' EXIT
    local -a fv_routes=()
    fv_proxy_routes
    local -a sources=(https://github.com/astral-sh/python-build-standalone/releases/download)
    if [[ "$fv_network" != official ]]; then
        if [[ -n "${UV_PYTHON_INSTALL_MIRROR:-}" ]]; then sources=("$UV_PYTHON_INSTALL_MIRROR" "${sources[@]}"); fi
        if [[ -n "${FREEVIDEO_GITHUB_MIRROR:-}" ]]; then sources+=("${FREEVIDEO_GITHUB_MIRROR%/}/astral-sh/python-build-standalone/releases/download"); fi
        # The public npmmirror copy of the release files (the same SHA-256 uv pins).
        sources+=(https://registry.npmmirror.com/-/binary/python-build-standalone)
    fi
    export UV_PYTHON_INSTALL_DIR="$FREEVIDEO_BOOTSTRAP_ROOT/python" UV_CACHE_DIR="$FREEVIDEO_BOOTSTRAP_ROOT/cache"
    # Keep these defaults and the notice in sync with network.py (CPU tests).
    for retry_mode in fast patient; do
      timeout=20 retries=1
      if [[ "$retry_mode" == patient ]]; then
        (( other_failures )) && break
        retry_sources=0
        for failed_source in "${!fv_slow[@]}"; do [[ -n "${fv_denied[$failed_source]:-}" ]] || retry_sources=1; done
        (( retry_sources )) || break
        timeout=120 retries=5
        fv_note 'The network is slow. Downloading again; this may take a while.'
      fi
      for source in "${sources[@]}"; do
        [[ "$retry_mode" != patient || -z "${fv_denied[$source]:-}" ]] || continue
        for route in "${fv_routes[@]}"; do
          ((attempt+=1))
          fv_note "Installing private Python, attempt $attempt ($route connection)…"
          if [[ "$retry_mode" == patient ]]; then
              printf 'Python source %s (%s)\n' "$attempt" "$retry_mode" >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"
          else
              printf 'Python source %s\n' "$attempt" >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"
          fi
          attempt_log=''
          [[ -z "$attempt_dir" ]] || attempt_log=$(mktemp "$attempt_dir/output.XXXXXX" 2>/dev/null) || attempt_log=''
          # Command-local defaults never turn our fast values into user settings.
          # Classify this attempt independently of main-log truncation/rotation.
          if UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT-$timeout}" UV_HTTP_RETRIES="${UV_HTTP_RETRIES-$retries}" \
              UV_PYTHON_INSTALL_MIRROR="$source" fv_with_route "$route" "$uv" --no-config python install --no-bin --no-registry \
              --no-progress --color never "$FV_PYTHON_VERSION" 2>&1 | \
              tee -a -- "${attempt_log:-/dev/null}" >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"; then
              pipe_status=("${PIPESTATUS[@]}")
          else
              pipe_status=("${PIPESTATUS[@]}")
          fi
          python_exit=${pipe_status[0]} tee_exit=${pipe_status[1]:-0}
          attempt_detail=''
          [[ -z "$attempt_log" ]] || attempt_detail=$(tail -n 12 -- "$attempt_log")
          [[ -z "$attempt_log" ]] || rm -f -- "$attempt_log"
          if (( tee_exit != 0 )); then
              # The main log could not take the output: keep what uv said on screen.
              [[ -z "$attempt_detail" ]] || printf '%s\n' "$attempt_detail" >&2
              fv_fail "Could not retain Python installation output. Check $FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log and retry the same command."
              exit 1
          fi
          if (( python_exit != 0 )) && fv_certificate_failure "$attempt_detail"; then
              local retry_log='' retry_detail='' retry_exit=0
              local orig_exit=$python_exit orig_detail="$attempt_detail"
              [[ -z "$attempt_dir" ]] || retry_log=$(mktemp "$attempt_dir/output.XXXXXX" 2>/dev/null) || retry_log=''
              printf 'Python source %s: retrying with the system certificate store\n' "$attempt" >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"
              if UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT-$timeout}" UV_HTTP_RETRIES="${UV_HTTP_RETRIES-$retries}" \
                  UV_PYTHON_INSTALL_MIRROR="$source" fv_with_route "$route" "$uv" --native-tls --no-config \
                  python install --no-bin --no-registry --no-progress --color never "$FV_PYTHON_VERSION" 2>&1 | \
                  tee -a -- "${retry_log:-/dev/null}" >>"$FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log"; then
                  pipe_status=("${PIPESTATUS[@]}")
              else
                  pipe_status=("${PIPESTATUS[@]}")
              fi
              retry_exit=${pipe_status[0]}
              [[ -z "$retry_log" ]] || retry_detail=$(tail -n 12 -- "$retry_log")
              [[ -z "$retry_log" ]] || rm -f -- "$retry_log"
              if (( retry_exit == 0 )); then
                  python_exit=0
                  attempt_detail="$retry_detail"
              else
                  python_exit=$orig_exit
                  attempt_detail="$orig_detail"
              fi
          fi
          if (( python_exit == 0 )); then
              fv_python_ok "$UV_PYTHON_INSTALL_DIR/cpython-$FV_PYTHON_VERSION-linux-$FV_ARCH-gnu/bin/python3.12" && exit 0
              other_failures=1
          elif fv_access_denied "$attempt_detail"; then
              fv_denied[$source]=1
          elif fv_slow_download_failure "$attempt_detail"; then
              fv_slow[$source]=1
          else
              other_failures=1
          fi
          fv_note 'Python preparation failed; retrying the next source. Existing files retained.'
        done
      done
    done
    fv_fail "Could not prepare Python. Check $FREEVIDEO_BOOTSTRAP_ROOT/bootstrap.log and retry the same command."
    exit 1
)

freevideo_bootstrap_linux() {
    local mode="$1" arg command_name='' help=0 bootstrap_only=0 found=1
    shift
    local fv_source="${FREEVIDEO_SOURCE_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)}"
    local fv_root="${FREEVIDEO_HOME:-$fv_source}"
    local fv_readonly=0 fv_allow_system=0 fv_network=auto
    local -a fv_missing=()
    FREEVIDEO_BOOTSTRAP_DONE=0
    FREEVIDEO_BOOTSTRAP_ARGS=()
    while (($#)); do
        arg="$1"; shift
        case "$arg" in
            --root|--config|--network|--model-downloader|--reuse-models|--reuse-models-manifest)
                (($#)) || { fv_fail "$arg requires a value."; return 1; }
                [[ "$arg" != --root ]] || fv_root="$1"
                [[ "$arg" != --network ]] || fv_network="$1"
                FREEVIDEO_BOOTSTRAP_ARGS+=("$arg" "$1"); shift ;;
            --root=*) fv_root="${arg#*=}"; FREEVIDEO_BOOTSTRAP_ARGS+=("$arg") ;;
            --network=*) fv_network="${arg#*=}"; FREEVIDEO_BOOTSTRAP_ARGS+=("$arg") ;;
            --install-system-deps) fv_allow_system=1 ;;
            --bootstrap-only) bootstrap_only=1 ;;
            --plan|--check) fv_readonly=1; FREEVIDEO_BOOTSTRAP_ARGS+=("$arg") ;;
            --help|-h) help=1; FREEVIDEO_BOOTSTRAP_ARGS+=("$arg") ;;
            *) FREEVIDEO_BOOTSTRAP_ARGS+=("$arg")
               if [[ "$mode" == cli && -z "$command_name" && "$arg" != -* ]]; then command_name="$arg"; fi ;;
        esac
    done
    # Resolve the selected installation before choosing Python or its download
    # directory. The same root reaches every Python launcher, even from another cwd.
    # shellcheck disable=SC2088 # Match literal user input, then expand it explicitly.
    case "$fv_root" in '~') fv_root="$HOME" ;; '~/'*) fv_root="$HOME/${fv_root:2}" ;; esac
    export FREEVIDEO_HOME="$fv_root"
    export FREEVIDEO_BOOTSTRAP_ROOT="${FREEVIDEO_BOOTSTRAP_ROOT:-$fv_root/.freevideo/bootstrap}"
    [[ "$mode" != cli || "$command_name" != setup ]] || mode=setup
    # ./freevideo alone opens an installed FreeVideo. Before ./setup.sh it only
    # shows how to install: nothing is downloaded without that explicit step.
    if [[ "$mode" == cli && -z "$command_name" ]] && (( ! help )); then
        if [[ -f "$fv_root/machine.json" ]]; then command_name=open; FREEVIDEO_BOOTSTRAP_ARGS+=(open); else help=1; fi
    fi
    if (( bootstrap_only || fv_allow_system )) && [[ "$mode" != setup ]]; then
        fv_fail '--bootstrap-only and --install-system-deps are setup options.'; return 1
    fi
    if (( bootstrap_only && fv_readonly )); then fv_fail '--bootstrap-only cannot be combined with --plan.'; return 1; fi
    [[ "$fv_network" == auto || "$fv_network" == official ]] || { fv_fail '--network must be auto or official.'; return 1; }
    fv_find_python && found=0 || found=$?
    (( found != 2 )) || return 1
    if (( help )); then
        if (( found )); then fv_help; FREEVIDEO_BOOTSTRAP_DONE=1
        elif [[ "$mode" == setup ]]; then fv_help; printf '\n'; fi
        return 0
    fi
    [[ "$(uname -s)" == Linux ]] && [[ "$(uname -m)" == x86_64 || "$(uname -m)" == aarch64 || "$(uname -m)" == arm64 ]] || { fv_fail 'Use native Windows launchers on Windows. Linux setup supports x86_64 and ARM64 (aarch64).'; return 1; }
    if command -v getconf >/dev/null 2>&1 && ! getconf GNU_LIBC_VERSION >/dev/null 2>&1; then
        fv_fail 'Linux setup needs glibc (for example Ubuntu/Debian); musl/Alpine CUDA wheels are unsupported.'; return 1
    fi
    # curl and system package managers differ in uppercase proxy handling.
    [[ -n "${http_proxy:-}" || -z "${HTTP_PROXY:-}" ]] || export http_proxy="$HTTP_PROXY"
    [[ -n "${https_proxy:-}" || -z "${HTTPS_PROXY:-}" ]] || export https_proxy="$HTTPS_PROXY"
    [[ -n "${all_proxy:-}" || -z "${ALL_PROXY:-}" ]] || export all_proxy="$ALL_PROXY"
    [[ -n "${no_proxy:-}" || -z "${NO_PROXY:-}" ]] || export no_proxy="$NO_PROXY"
    if [[ "$mode" == setup ]] && (( ! fv_readonly )); then
        # Git and a C++ compiler are downloaded privately by the installer when the machine has none.
        fv_missing_tools curl tar gzip sha256sum flock
        fv_system_deps || return 1
    fi
    if (( found )); then
        fv_missing_tools curl tar gzip sha256sum flock
        fv_system_deps || return 1
        (( ! fv_readonly )) || fv_note 'Check only: a private Python bootstrap is needed to display the plan. No engine, model or system package installation.'
        fv_install_python || return 1
        fv_find_python || { fv_fail 'Python installed but could not start. See bootstrap.log.'; return 1; }
    fi
    if (( bootstrap_only )); then
        fv_note "Basic tools ready. Python: $FREEVIDEO_BOOTSTRAP_PYTHON"
        fv_note 'Run ./setup.sh next to review GPU/RAM/disk requirements and install the engine.'
        # shellcheck disable=SC2034 # Output read by the sourcing launchers.
        FREEVIDEO_BOOTSTRAP_DONE=1
    fi
}
