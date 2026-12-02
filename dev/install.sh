#!/bin/sh
# Release template rendered with dev/render-installers.py.
set -eu
install_couchmix() {
    tag='@COUCHMIX_TAG@'
    sha='@COUCHMIX_SHA256@'
    case "$tag" in @*) echo 'Download install.sh from a versioned Couchmix release.' >&2; exit 1;; esac
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo 'Couchmix needs Python 3.9 or newer.' >&2; exit 1; }
    bin="$HOME/.local/bin"
    mkdir -p "$bin"
    tmp=$(mktemp "$bin/.couchmix.XXXXXX")
    trap 'rm -f "$tmp"' EXIT
    if [ -n "${COUCHMIX_ARTIFACT_DIR:-}" ] && [ -f "$COUCHMIX_ARTIFACT_DIR/couchmix.pyz" ]; then
        cp "$COUCHMIX_ARTIFACT_DIR/couchmix.pyz" "$tmp"
    else
        curl -fsSL --proto '=https' "https://github.com/couchmix/couchmix-launcher/releases/download/$tag/couchmix.pyz" -o "$tmp"
    fi
    python3 -c 'import hashlib, pathlib, sys
if hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() != sys.argv[2]:
    sys.exit("Couchmix download failed SHA-256 verification.")' "$tmp" "$sha"
    chmod 755 "$tmp"
    mv -f "$tmp" "$bin/couchmix"
    case ":$PATH:" in *":$bin:"*) ;; *)
        shell=${SHELL:-sh}
        case "${shell##*/}" in
            zsh) profiles="${ZDOTDIR:-$HOME}/.zshrc";;
            bash) profiles="$HOME/.bashrc";;
            fish)
                dir="${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d"
                mkdir -p "$dir"
                echo 'contains -- "$HOME/.local/bin" $PATH; or set -gx PATH "$HOME/.local/bin" $PATH' > "$dir/couchmix-path.fish"
                profiles='';;
            *) profiles="$HOME/.profile";;
        esac
        line='case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH";; esac'
        if [ -n "$profiles" ]; then
            grep -Fqx "$line" "$profiles" 2>/dev/null || printf '\n%s\n' "$line" >> "$profiles"
        fi
        if [ "${shell##*/}" = bash ]; then
            login="$HOME/.profile"
            for candidate in "$HOME/.bash_profile" "$HOME/.bash_login"; do
                if [ -f "$candidate" ]; then login=$candidate; break; fi
            done
            grep -Fqx "$line" "$login" 2>/dev/null || printf '\n%s\n' "$line" >> "$login"
        fi
        echo "Open a new terminal to use couchmix. For this terminal, add $bin to PATH.";;
    esac
    echo "Installed Couchmix $tag at $bin/couchmix"
}
install_couchmix
