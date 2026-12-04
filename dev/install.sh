#!/bin/sh
# Release template rendered with dev/render-installers.py.
set -eu

couchmix_quote() {
    printf "'%s'" "$(printf '%s\n' "$1" | sed "s/'/'\\\\''/g")"
}

couchmix_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print tolower($1)}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print tolower($1)}'
    elif command -v openssl >/dev/null 2>&1; then
        openssl dgst -sha256 "$1" | awk '{print tolower($NF)}'
    else
        echo 'Couchmix needs sha256sum, shasum, or openssl to verify downloads.' >&2
        return 1
    fi
}

couchmix_download_checked() {
    url=$1
    dest=$2
    expected=$3
    name=$4
    if [ -n "${COUCHMIX_ARTIFACT_DIR:-}" ] && [ -f "$COUCHMIX_ARTIFACT_DIR/$name" ]; then
        cp "$COUCHMIX_ARTIFACT_DIR/$name" "$dest" || return 1
    else
        curl -fsSL --proto '=https' --proto-redir '=https' "$url" -o "$dest" || return 1
    fi
    actual=$(couchmix_sha256 "$dest") || return 1
    if [ "$actual" != "$expected" ]; then
        echo "Couchmix download failed SHA-256 verification for $name." >&2
        return 1
    fi
}

couchmix_find_python() (
    os_name=$1
    native_arch=$2
    clt_ready=1
    if [ "$os_name" = "Darwin" ]; then
        if ! xcode-select -p >/dev/null 2>&1; then
            clt_ready=0
        fi
    fi
    probe='import os, platform, ssl, sys, zipfile
assert sys.version_info >= (3, 9)
if sys.platform == "darwin" and sys.argv[1] == "arm64":
    assert platform.machine() == "arm64"
base = getattr(sys, "_base_executable", "") or sys.executable
# Python 3.9 can report the copied executable inside a temporary venv.
if sys.prefix != sys.base_prefix and os.path.commonpath([sys.prefix, base]) == sys.prefix:
    base = os.path.join(sys.base_prefix, "bin", "python%d.%d" % sys.version_info[:2])
assert base and os.path.isabs(base) and os.path.isfile(base) and os.access(base, os.X_OK)
print(base)'
    IFS=:
    set -f
    for dir in ${PATH:-}; do
        case "$dir" in
            /*) ;;
            *) continue;;
        esac
        cand="${dir%/}/python3"
        [ -x "$cand" ] && [ ! -d "$cand" ] || continue
        if [ "$os_name" = "Darwin" ] && [ "$clt_ready" = "0" ]; then
            real_dir=$(cd "$dir" 2>/dev/null && pwd -P || true)
            case "${real_dir%/}/python3" in
                /usr/bin/python3) continue;;
            esac
            if [ -L "$cand" ] && command -v readlink >/dev/null 2>&1; then
                case "$(readlink "$cand" 2>/dev/null || true)" in
                    /usr/bin/python3|/usr/bin/python3.*) continue;;
                esac
            fi
        fi
        base=$("$cand" -I -c "$probe" "$native_arch" 2>/dev/null || true)
        if [ -n "$base" ] && [ -x "$base" ] && [ ! -d "$base" ]; then
            if [ "$os_name" = "Darwin" ] && [ "$clt_ready" = "0" ]; then
                case "$base" in
                    /usr/bin/python3|/usr/bin/python3.*) continue;;
                esac
            fi
            printf '%s\n' "$base"
            return 0
        fi
    done
    return 1
)

couchmix_standalone_python() {
    os_name=$1
    native_arch=$2
    data=$3
    stage=$4
    py_ver='3.13.18'
    py_rel='20261201'
    case "$os_name:$native_arch" in
        Darwin:arm64|Darwin:aarch64)
            py_target='aarch64-apple-darwin'
            py_sha='268742d897c489ab565f7d6d00079ddf27cf5960abae4901dfb9abe51a774474';;
        Darwin:x86_64)
            py_target='x86_64-apple-darwin'
            py_sha='da5273ffab2c8ea9dcade58c3f9fbf9df8cc43c7838b7d1e65b0a00b8c2e4e06';;
        Linux:x86_64|Linux:amd64)
            py_target='x86_64-unknown-linux-gnu'
            py_sha='6b9a3ca15bd1a14613d89ad374d7bd2e020e7a5ac7df2ad0159fd10d8605a182';;
        Linux:aarch64|Linux:arm64)
            py_target='aarch64-unknown-linux-gnu'
            py_sha='13df21530cd9a7b6eb08dc9ee3d8a20ddfc68bf4ab8b06c209d026d59a893291';;
        *)
            echo "Couchmix needs Python 3.9 or newer (no standalone runtime for $os_name $native_arch)." >&2
            return 1;;
    esac
    runtime_dir="$data/python-${py_ver}-${py_target}"
    stamp="$runtime_dir/.couchmix-archive-sha256"
    if [ -x "$runtime_dir/bin/python3" ] && [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$py_sha" ]; then
        printf '%s\n' "$runtime_dir/bin/python3"
        return 0
    fi
    py_name="cpython-${py_ver}+${py_rel}-${py_target}-install_only_stripped.tar.gz"
    py_url="https://github.com/astral-sh/python-build-standalone/releases/download/${py_rel}/cpython-${py_ver}%2B${py_rel}-${py_target}-install_only_stripped.tar.gz"
    echo "Installing standalone Python ${py_ver} (${py_target})..." >&2
    couchmix_download_checked "$py_url" "$stage/$py_name" "$py_sha" "$py_name" || return 1
    mkdir -p "$stage/py-extract" || return 1
    tar -xzf "$stage/$py_name" -C "$stage/py-extract" || return 1
    if [ ! -x "$stage/py-extract/python/bin/python3" ]; then
        echo 'Standalone Python archive did not contain python/bin/python3.' >&2
        return 1
    fi
    if ! "$stage/py-extract/python/bin/python3" -I -c 'import ssl, zipfile' >/dev/null 2>&1; then
        echo 'Standalone Python could not run on this host (glibc is required on Linux). Install Python 3.9+ with your system package manager and re-run install.sh.' >&2
        return 1
    fi
    printf '%s' "$py_sha" > "$stage/py-extract/python/.couchmix-archive-sha256" || return 1
    if [ -e "$runtime_dir" ] || [ -L "$runtime_dir" ]; then
        mv "$runtime_dir" "$stage/old-runtime" || return 1
    fi
    mv "$stage/py-extract/python" "$runtime_dir" || return 1
    printf '%s\n' "$runtime_dir/bin/python3"
}

couchmix_add_profile_line() {
    profile=$1
    line=$2
    if [ -n "$profile" ]; then
        if ! (mkdir -p "$(dirname "$profile")" && (grep -Fqx "$line" "$profile" 2>/dev/null || printf '\n%s\n' "$line" >> "$profile")); then
            echo "Warning: could not update shell profile $profile. Add \$HOME/.local/bin to PATH manually." >&2
        fi
    fi
}

install_couchmix() {
    tag='@COUCHMIX_TAG@'
    sha='@COUCHMIX_SHA256@'
    case "$tag" in @*) echo 'Download install.sh from a versioned Couchmix release.' >&2; exit 1;; esac

    os_name=$(uname -s)
    native_arch=$(uname -m)
    if [ "$os_name" = "Darwin" ] && [ "$native_arch" = "x86_64" ]; then
        if [ "$(/usr/sbin/sysctl -in hw.optional.arm64 2>/dev/null || true)" = "1" ]; then
            native_arch='arm64'
        fi
    fi

    bin="$HOME/.local/bin"
    data="${XDG_DATA_HOME:-$HOME/.local/share}/couchmix"
    mkdir -p "$bin" "$data"
    data=$(cd "$data" && pwd)

    stage=''
    tmp_wrapper=''
    couchmix_cleanup() {
        if [ -n "$stage" ]; then rm -rf "$stage"; fi
        if [ -n "$tmp_wrapper" ]; then rm -f "$tmp_wrapper"; fi
    }
    trap couchmix_cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    stage=$(mktemp -d "$data/.stage.XXXXXX")
    app_url="https://github.com/@COUCHMIX_REPOSITORY@/releases/download/$tag/couchmix.pyz"
    couchmix_download_checked "$app_url" "$stage/couchmix.pyz" "$sha" 'couchmix.pyz'
    chmod 644 "$stage/couchmix.pyz"

    python_bin=$(couchmix_find_python "$os_name" "$native_arch" || true)
    if [ -z "$python_bin" ]; then
        python_bin=$(couchmix_standalone_python "$os_name" "$native_arch" "$data" "$stage")
    fi

    tmp_wrapper=$(mktemp "$bin/.couchmix.XXXXXX")
    quoted_app=$(couchmix_quote "$data/couchmix.pyz")
    quoted_py=$(couchmix_quote "$python_bin")
    printf '%s\n' \
        '#!/bin/sh' \
        "COUCHMIX_APP=$quoted_app" \
        "COUCHMIX_PY=$quoted_py" \
        'if [ -x "$COUCHMIX_PY" ]; then' \
        '    exec "$COUCHMIX_PY" -I "$COUCHMIX_APP" "$@"' \
        'fi' \
        'py=$(command -v python3 2>/dev/null || true)' \
        'if [ -n "$py" ] && [ -x "$py" ]; then' \
        '    if [ "$py" != "/usr/bin/python3" ] || [ "$(uname -s)" != "Darwin" ] || xcode-select -p >/dev/null 2>&1; then' \
        '        exec "$py" -I "$COUCHMIX_APP" "$@"' \
        '    fi' \
        'fi' \
        "echo 'Couchmix could not find its Python runtime. Re-run install.sh to repair it.' >&2" \
        'exit 1' > "$tmp_wrapper"
    chmod 755 "$tmp_wrapper"

    mv -f "$stage/couchmix.pyz" "$data/couchmix.pyz"
    mv -f "$tmp_wrapper" "$bin/couchmix"
    tmp_wrapper=''

    need_path=0
    shell=${SHELL:-sh}
    shell_name=${shell##*/}
    case ":$PATH:" in
        *":$bin:"*) ;;
        *)
            need_path=1
            line='case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH";; esac'
            case "$shell_name" in
                zsh)
                    couchmix_add_profile_line "${ZDOTDIR:-$HOME}/.zshrc" "$line"
                    ;;
                bash)
                    couchmix_add_profile_line "$HOME/.bashrc" "$line"
                    login="$HOME/.profile"
                    for candidate in "$HOME/.bash_profile" "$HOME/.bash_login"; do
                        if [ -f "$candidate" ]; then login=$candidate; break; fi
                    done
                    couchmix_add_profile_line "$login" "$line"
                    ;;
                fish)
                    dir="${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d"
                    mkdir -p "$dir"
                    echo 'contains -- "$HOME/.local/bin" $PATH; or set -gx PATH "$HOME/.local/bin" $PATH' > "$dir/couchmix-path.fish"
                    ;;
                *)
                    couchmix_add_profile_line "$HOME/.profile" "$line"
                    ;;
            esac
            if [ "$shell_name" != "zsh" ] && [ -f "${ZDOTDIR:-$HOME}/.zshrc" ]; then
                couchmix_add_profile_line "${ZDOTDIR:-$HOME}/.zshrc" "$line"
            fi
            if [ "$shell_name" != "bash" ] && [ -f "$HOME/.bashrc" ]; then
                couchmix_add_profile_line "$HOME/.bashrc" "$line"
            fi
            ;;
    esac

    comp_shells=''
    if comp_out=$("$bin/couchmix" completion --install 2>&1); then
        comp_shells=$(printf '%s\n' "$comp_out" | awk '/^Installed [^ ]+ completions in / { if (s != "") s = s ", "; s = s $2 } END { print s }')
    else
        echo 'Shell completion setup did not finish. Run couchmix completion --install to retry.' >&2
        if [ -n "$comp_out" ]; then
            printf '%s\n' "$comp_out" >&2
        fi
    fi

    c_reset=''
    c_bold=''
    c_dim=''
    c_green=''
    c_cyan=''
    mark=''
    if [ -t 1 ] && [ "${TERM:-}" != 'dumb' ] && [ -z "${NO_COLOR:-}" ]; then
        esc=$(printf '\033')
        c_reset="${esc}[0m"
        c_bold="${esc}[1m"
        c_dim="${esc}[2m"
        c_green="${esc}[1;32m"
        c_cyan="${esc}[36m"
        case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in
            *[Uu][Tt][Ff]-8*|*[Uu][Tt][Ff]8*) mark="${c_green}✓${c_reset} " ;;
        esac
    fi

    bin_display="$bin/couchmix"
    case "$bin_display" in
        "$HOME"/*) bin_display="~/${bin_display#"$HOME"/}" ;;
    esac

    printf '\n%s%sInstalled Couchmix %s%s\n' "$mark" "$c_bold" "$tag" "$c_reset"
    printf '  %sBinary%s       %s\n' "$c_dim" "$c_reset" "$bin_display"
    if [ -n "$comp_shells" ]; then
        printf '  %sCompletions%s  %s\n' "$c_dim" "$c_reset" "$comp_shells"
    fi
    if [ "$need_path" = "1" ]; then
        printf '\n%sAdd Couchmix to PATH for this session%s %s(new terminals pick it up automatically)%s\n' "$c_bold" "$c_reset" "$c_dim" "$c_reset"
        if [ "$shell_name" = "fish" ]; then
            printf '    %sset -gx PATH "$HOME/.local/bin" $PATH%s\n' "$c_cyan" "$c_reset"
        else
            printf '    %sexport PATH="$HOME/.local/bin:$PATH"%s\n' "$c_cyan" "$c_reset"
        fi
    fi
    printf '\n%sNext steps%s\n' "$c_bold" "$c_reset"
    printf '  %sStart a game from the starter project%s\n' "$c_dim" "$c_reset"
    printf '    %scouchmix new my-game%s\n' "$c_cyan" "$c_reset"
    printf '    %scd my-game%s\n\n' "$c_cyan" "$c_reset"
    printf '  %sRun it on your Couchmix TV%s\n' "$c_dim" "$c_reset"
    printf '    %scouchmix dev%s\n\n' "$c_cyan" "$c_reset"
    printf '  %sFirst time? Set up the TV: flash a card, then couchmix prepare-card%s\n' "$c_dim" "$c_reset"
    printf '    %shttps://github.com/couchmix/couchmix-launcher/blob/main/dev/README.md#first-run-on-a-tv%s\n\n' "$c_cyan" "$c_reset"
    printf '  %sSee project commands (new, init, dev, pack, publish)%s\n' "$c_dim" "$c_reset"
    printf '    %scouchmix --help%s\n\n' "$c_cyan" "$c_reset"
}
install_couchmix
