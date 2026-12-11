"""Generate and install shell tab completions from the Couchmix CLI parser."""
import argparse
from collections import Counter
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile

from cli_common import clean_text

SHELLS = ("bash", "zsh", "fish", "powershell")

BASH_COMPLETION_HOOK = (
    'case $- in *i*) if [ -n "${BASH_VERSION:-}" ] && '
    '[ -f "${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions/couchmix" ]; '
    'then . "${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions/couchmix"; fi ;; esac'
)
ZSH_COMPLETION_HOOK = (
    '[[ -o interactive ]] && [ -f "${XDG_DATA_HOME:-$HOME/.local/share}/couchmix/completions/_couchmix" ] '
    '&& { fpath=("${XDG_DATA_HOME:-$HOME/.local/share}/couchmix/completions" $fpath); '
    '(( $+functions[compdef] )) || { autoload -Uz compinit && compinit -i; }; '
    'source "${XDG_DATA_HOME:-$HOME/.local/share}/couchmix/completions/_couchmix"; }'
)
POWERSHELL_COMPLETION_HOOK = (
    'if (Test-Path -LiteralPath "$env:LOCALAPPDATA\\couchmix\\completions\\couchmix.ps1") '
    '{ . "$env:LOCALAPPDATA\\couchmix\\completions\\couchmix.ps1" }'
)


@dataclass
class OptionSpec:
    flags: tuple
    takes_value: bool
    kind: str  # none, choices, console, dir, file, value
    choices: tuple = ()
    help: str = ""
    repeatable: bool = False


@dataclass
class PositionalSpec:
    name: str
    kind: str  # none, choices, console, dir, file
    choices: tuple = ()
    nargs: object = None
    help: str = ""


@dataclass
class CommandSpec:
    name: str
    help: str = ""
    options: list = field(default_factory=list)
    positionals: list = field(default_factory=list)


@dataclass
class ParserSpec:
    prog: str
    global_options: list = field(default_factory=list)
    commands: list = field(default_factory=list)


def _option_spec(action):
    takes_value = action.nargs != 0
    flags = tuple(action.option_strings)
    choices = ()
    if not takes_value:
        kind = "none"
    elif action.choices is not None:
        kind = "choices"
        choices = tuple(str(c) for c in action.choices)
    elif "--console" in flags:
        kind = "console"
    elif action.metavar == "DIR" or "-C" in flags:
        kind = "dir"
    elif any(f in ("--key", "-o", "--output", "--image", "--device", "--bootstrap", "--repair-signers") for f in flags):
        kind = "file"
    else:
        kind = "value"
    repeatable = isinstance(action, (argparse._AppendAction, argparse._AppendConstAction))
    return OptionSpec(
        flags=flags,
        takes_value=takes_value,
        kind=kind,
        choices=choices,
        help=action.help or "",
        repeatable=repeatable,
    )


def _positional_spec(action, input_actions):
    choices = ()
    if action.choices is not None:
        kind = "choices"
        choices = tuple(str(c) for c in action.choices)
    elif action.dest == "which":
        kind = "console"
    elif action.dest == "actions":
        kind = "choices"
        choices = input_actions
    elif action.dest in ("src", "boot_dir", "directory"):
        kind = "dir"
    else:
        kind = "none"
    return PositionalSpec(
        name=action.dest,
        kind=kind,
        choices=choices,
        nargs=action.nargs,
        help=action.help or "",
    )


def introspect_parser(parser, commands, input_actions):
    """Use the same registered subcommands and arguments as the CLI's help."""
    def options(p):
        return [_option_spec(action) for action in p._actions
                if action.option_strings and action.help != argparse.SUPPRESS]

    spec = ParserSpec(parser.prog, options(parser))
    for name, subparser in commands.subparsers.choices.items():
        if name not in commands.descriptions:  # left out of the help, as github-action is
            continue
        positionals = [_positional_spec(action, input_actions) for action in subparser._actions
                       if not action.option_strings and action.help != argparse.SUPPRESS]
        spec.commands.append(CommandSpec(name, commands.descriptions.get(name, ""),
                                         options(subparser), positionals))
    return spec


def console_candidates(store):
    """Yield each usable local console ID or name and its display description."""
    consoles = store["consoles"]
    names = Counter(entry["name"].casefold() for entry in consoles.values()
                    if isinstance(entry.get("name"), str))
    for cid, entry in sorted(consoles.items()):
        name = entry.get("name")
        label = clean_text(name) if isinstance(name, str) else ""
        default = " (default)" if cid == store["default"] else ""
        yield cid, f"{label or cid}{default}"
        # IDs always work. Suggest a name only when it resolves to this console
        # and fits in one completion record.
        if (isinstance(name, str) and name.isprintable() and name.strip()
                and not name.startswith("-") and name not in consoles
                and names[name.casefold()] == 1):
            yield name, f"{cid}{default}"


def _fn_name(prog):
    safe = re.sub(r"[^A-Za-z0-9_]", "_", prog)
    return f"_{safe}"


def _bash_words(values):
    return " ".join(shlex.quote(value) for value in values)


def generate_bash(spec):
    """Generate Bash 3.2-compatible completion without requiring bash-completion."""
    fn = _fn_name(spec.prog)
    argument_cases = []
    option_cases = []

    def argument(pattern, arg):
        rhs = f"kind={arg.kind}"
        if arg.choices:
            rhs += f"; choices=({_bash_words(arg.choices)})"
        argument_cases.append(f"        {pattern}) {rhs} ;;")

    def options(command, opts):
        flags = [flag for opt in opts for flag in opt.flags]
        option_cases.append(f"            {shlex.quote(command)}) choices=({_bash_words(flags)}) ;;")
        for opt in opts:
            if opt.takes_value:
                argument("|".join(shlex.quote(f"{command}:{flag}") for flag in opt.flags), opt)

    options("", spec.global_options)
    for cmd in spec.commands:
        options(cmd.name, cmd.options)
        for idx, pos in enumerate(cmd.positionals):
            pattern = shlex.quote(f"{cmd.name}:{idx}")
            if pos.nargs in ("+", "*"):
                pattern = shlex.quote(f"{cmd.name}:") + "[0-9]*"
            argument(pattern, pos)

    # Insert exact words even when a filename or console name contains shell syntax.
    quote_candidate = r'''case "$quote" in
        "'") candidate="'${candidate//\'/\'\\\'\'}'" ;;
        '"')
            candidate=${candidate//\\/\\\\}
            candidate=${candidate//\"/\\\"}
            candidate=${candidate//\$/\\\$}
            candidate=${candidate//\`/\\\`}
            candidate=${candidate//\!/\"\'\!\'\"}
            candidate="\"$candidate\"" ;;
        *) printf -v candidate '%q' "$candidate" ;;
    esac'''

    return f"""# Bash completion for {spec.prog}
{fn}_argument() {{
    kind=""
    choices=()
    case "$1:$2" in
{chr(10).join(argument_cases)}
    esac
}}

{fn}_add() {{
    local candidate="$1"
    {quote_candidate}
    COMPREPLY+=("$prefix$candidate")
}}

{fn}_completions() {{
    local cur="${{COMP_WORDS[COMP_CWORD]}}" cmd="" pending="" kind="" prefix=""
    local i word candidate description pos=0 literal=0
    local -a choices
    COMPREPLY=()
    for ((i=1; i<COMP_CWORD; i++)); do
        word="${{COMP_WORDS[i]}}"
        if [[ -n "$pending" ]]; then
            # Readline normally puts the equals sign in a separate word.
            [[ "$word" == "=" ]] || pending=""
        elif [[ "$word" == -- ]] && (( !literal )); then
            literal=1
        elif [[ "$word" == -* ]] && (( !literal )); then
            {fn}_argument "$cmd" "$word"
            [[ -z "$kind" ]] || pending="$word"
        elif [[ -z "$cmd" ]]; then
            cmd="$word"
        else
            ((pos++))
        fi
    done

    if [[ -n "$pending" && "$cur" == "=" ]]; then
        cur=""
    elif [[ "$cur" == --*=* ]] && (( !literal )); then
        pending="${{cur%%=*}}"
        prefix="$pending="
        cur="${{cur#*=}}"
    fi
    if [[ -n "$pending" ]]; then
        {fn}_argument "$cmd" "$pending"
    elif [[ "$cur" == -* ]] && (( !literal )); then
        kind=choices
        case "$cmd" in
{chr(10).join(option_cases)}
        esac
    elif [[ -z "$cmd" ]]; then
        kind=choices
        choices=({_bash_words(cmd.name for cmd in spec.commands)})
    else
        {fn}_argument "$cmd" "$pos"
    fi

    local quote="" first="${{cur:0:1}}" directory=0
    if [[ "$first" == "'" || "$first" == '\"' ]]; then
        quote="$first"
        cur="${{cur:1}}"
    else
        local unescaped="" ch="" escaped=0 idx=0
        for ((idx=0; idx<${{#cur}}; idx++)); do
            ch="${{cur:idx:1}}"
            if (( escaped )); then
                unescaped+="$ch"
                escaped=0
            elif [[ "$ch" == "\\\\" ]]; then
                escaped=1
            else
                unescaped+="$ch"
            fi
        done
        cur="$unescaped"
    fi

    case "$kind" in
        choices)
            for candidate in "${{choices[@]}}"; do
                [[ "$candidate" == "$cur"* ]] && COMPREPLY+=("$prefix$candidate")
            done ;;
        console)
            while IFS=$'\\t' read -r candidate description; do
                [[ "$candidate" == "$cur"* ]] && {fn}_add "$candidate"
            done < <("${{COMP_WORDS[0]}}" completion --consoles 2>/dev/null) ;;
        dir|file)
            local mode=-f
            [[ "$kind" != dir ]] || mode=-d
            while IFS= read -r candidate; do
                if [[ -d "$candidate" ]]; then
                    candidate="${{candidate%/}}/"
                    directory=1
                fi
                {fn}_add "$candidate"
            done < <(compgen "$mode" -- "$cur") ;;
    esac
    if (( ${{#COMPREPLY[@]}} == 1 )); then
        if (( directory )); then
            compopt -o nospace 2>/dev/null || :
        elif (( BASH_VERSINFO[0] < 4 )); then
            COMPREPLY[0]+=" "
        fi
    fi
    return 0
}}
if (( BASH_VERSINFO[0] < 4 )); then
    complete -o nospace -F {fn}_completions {spec.prog}
else
    complete -F {fn}_completions {spec.prog}
fi
"""


def _zsh_escape_desc(text):
    return (
        text.replace("\\", "\\\\")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace(":", "\\:")
        .replace("'", "'\\''")
    )


def _zsh_option_specs(options, fn):
    specs = []
    for opt in options:
        desc = _zsh_escape_desc(opt.help)
        action = ""
        if opt.takes_value:
            if opt.kind == "choices":
                action = f":value:({' '.join(opt.choices)})"
            elif opt.kind == "console":
                action = f":console:{fn}_consoles"
            elif opt.kind == "dir":
                action = ":directory:_files -/"
            elif opt.kind == "file":
                action = ":file:_files"
            else:
                action = ":value: "
        prefix = "*" if opt.repeatable else ""
        short_flags = [f for f in opt.flags if not f.startswith("--")]
        long_flags = [f for f in opt.flags if f.startswith("--")]
        if len(short_flags) == 1 and len(long_flags) == 1 and not opt.repeatable:
            s_flag, l_flag = short_flags[0], long_flags[0]
            eq = "=" if opt.takes_value else ""
            specs.append(f"'({s_flag} {l_flag})'{{{s_flag},{l_flag}{eq}}}'[{desc}]{action}'")
        else:
            for flag in opt.flags:
                eq = "=" if (opt.takes_value and flag.startswith("--")) else ""
                specs.append(f"'{prefix}{flag}{eq}[{desc}]{action}'")
    return specs


def generate_zsh(spec):
    """Generate a zsh completion script usable in fpath or via eval/source."""
    fn = _fn_name(spec.prog)
    lines = [
        f"#compdef {spec.prog}",
        f"# Zsh completion for {spec.prog} (generated by `{spec.prog} completion zsh`)",
        "",
        f"{fn}_consoles() {{",
        "    local -a values labels",
        "    local id desc",
        "    while IFS=$'\\t' read -r id desc; do",
        '        [[ -n "$id" ]] || continue',
        '        values+=("$id")',
        '        labels+=("${desc:+$id -- $desc}${desc:-$id}")',
        '    done < <("${exe:-$words[1]}" completion --consoles 2>/dev/null)',
        '    (( ${#values} )) && compadd "$@" -d labels -a values',
        "}",
        "",
        f"{fn}() {{",
        '    local context state state_descr exe="$words[1]"',
        "    local -a line",
        "    typeset -A opt_args",
        "    _arguments -C \\",
    ]
    for opt_spec in _zsh_option_specs(spec.global_options, fn):
        lines.append(f"        {opt_spec} \\")
    lines.extend([
        "        '1: :->command' \\",
        "        '*::arg:->args'",
        "",
        "    case $state in",
        "        command)",
        "            local -a commands",
        "            commands=(",
    ])
    for cmd in spec.commands:
        desc = _zsh_escape_desc(cmd.help)
        lines.append(f"                '{cmd.name}:{desc}'")
    lines.extend([
        "            )",
        f"            _describe -t commands '{spec.prog} command' commands",
        "            ;;",
        "        args)",
        "            case $line[1] in",
    ])
    for cmd in spec.commands:
        lines.append(f"                {cmd.name})")
        arg_specs = _zsh_option_specs(cmd.options, fn)
        for idx, pos in enumerate(cmd.positionals, 1):
            desc = _zsh_escape_desc(pos.help or pos.name)
            multi = pos.nargs in ("+", "*")
            prefix = "*" if multi else str(idx)
            if pos.kind == "choices":
                arg_specs.append(f"'{prefix}:{desc}:({' '.join(pos.choices)})'")
            elif pos.kind == "console":
                arg_specs.append(f"'{prefix}:{desc}:{fn}_consoles'")
            elif pos.kind == "dir":
                arg_specs.append(f"'{prefix}:{desc}:_files -/'")
            elif pos.kind == "file":
                arg_specs.append(f"'{prefix}:{desc}:_files'")
            else:
                arg_specs.append(f"'{prefix}:{desc}: '")
        if arg_specs:
            lines.append("                    _arguments -s \\")
            for i, arg_spec in enumerate(arg_specs):
                suffix = " \\" if i < len(arg_specs) - 1 else ""
                lines.append(f"                        {arg_spec}{suffix}")
        lines.append("                    ;;")
    lines.extend([
        "            esac",
        "            ;;",
        "    esac",
        "}",
        "",
        f'if [ "$funcstack[1]" = "_{spec.prog}" ] || [ "$funcstack[1]" = "{fn}" ]; then',
        f'    {fn} "$@"',
        "else",
        f"    compdef {fn} {spec.prog}",
        "fi",
        "",
    ])
    return "\n".join(lines)


def _fish_quote(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _fish_option_lines(prog, condition, options, fn):
    lines = []
    for opt in options:
        desc = f" -d {_fish_quote(opt.help)}" if opt.help else ""
        if not opt.takes_value:
            val_part = ""
        elif opt.kind == "choices":
            val_part = f" -x -a {_fish_quote(' '.join(opt.choices))}"
        elif opt.kind == "console":
            val_part = f" -x -a '({fn}_consoles)'"
        elif opt.kind == "dir":
            val_part = " -x -a '(__fish_complete_directories)'"
        elif opt.kind == "file":
            val_part = " -r -F"
        else:
            val_part = " -x"

        short_flags = [f[1:] for f in opt.flags if len(f) == 2 and f.startswith("-")]
        long_flags = [f[2:] for f in opt.flags if f.startswith("--")]
        if len(short_flags) == 1 and len(long_flags) == 1:
            lines.append(
                f"complete -c {prog} -n {condition} -s {short_flags[0]} -l {long_flags[0]}{val_part}{desc}"
            )
        else:
            for s_flag in short_flags:
                lines.append(f"complete -c {prog} -n {condition} -s {s_flag}{val_part}{desc}")
            for l_flag in long_flags:
                lines.append(f"complete -c {prog} -n {condition} -l {l_flag}{val_part}{desc}")
    return lines


def generate_fish(spec):
    """Register native fish completions, scoped to the current subparser."""
    fn = "_" + _fn_name(spec.prog)
    lines = [
        f"# Fish completion for {spec.prog}",
        f"function {fn}_at",
        "    set -l cmd ''",
        "    set -l pos 0",
        "    set -l pending 0",
        "    set -l literal 0",
        "    set -l words (commandline -opc)",
        "    for word in $words[2..-1]",
        "        if test $pending = 1",
        "            set pending 0",
        "        else if test $literal = 0; and string match -qr '^-' -- \"$word\"",
        '            switch "$cmd:$word"',
    ]
    for name, options in [("", spec.global_options)] + [(c.name, c.options) for c in spec.commands]:
        patterns = [_fish_quote(f"{name}:{flag}") for opt in options if opt.takes_value for flag in opt.flags]
        if patterns:
            lines.extend([f"                case {' '.join(patterns)}", "                    set pending 1"])
    lines.extend([
        "                case '*:--'",
        "                    set literal 1",
        "            end",
        '        else if test -z "$cmd"',
        '            set cmd "$word"',
        "        else",
        "            set pos (math $pos + 1)",
        "        end",
        "    end",
        '    test "$cmd" = "$argv[1]"; or return 1',
        "    if test (count $argv) -gt 1",
        '        test "$pos" "$argv[2]" "$argv[3]"',
        "    end",
        "end",
        "",
        f"function {fn}_consoles",
        "    set -l words (commandline -opc)",
        "    test (count $words) -gt 0; or return 0",
        '    command "$words[1]" completion --consoles 2>/dev/null',
        "end",
        "",
        f"complete -c {spec.prog} -f",
    ])
    root = _fish_quote(f"{fn}_at ''")
    lines.extend(_fish_option_lines(spec.prog, root, spec.global_options, fn))
    for cmd in spec.commands:
        desc = f" -d {_fish_quote(cmd.help)}" if cmd.help else ""
        lines.append(f"complete -c {spec.prog} -n {root} -a {cmd.name}{desc}")
        cond = _fish_quote(f"{fn}_at {cmd.name}")
        lines.extend(_fish_option_lines(spec.prog, cond, cmd.options, fn))
        for idx, pos in enumerate(cmd.positionals):
            comparison = "-ge" if pos.nargs in ("+", "*") else "-eq"
            cond = _fish_quote(f"{fn}_at {cmd.name} {comparison} {idx}")
            if pos.kind == "choices":
                lines.append(
                    f"complete -c {spec.prog} -n {cond} -a {_fish_quote(' '.join(pos.choices))}"
                )
            elif pos.kind == "console":
                lines.append(f"complete -c {spec.prog} -n {cond} -a '({fn}_consoles)'")
            elif pos.kind == "dir":
                lines.append(f"complete -c {spec.prog} -n {cond} -a '(__fish_complete_directories)'")
            elif pos.kind == "file":
                lines.append(f"complete -c {spec.prog} -n {cond} -F")
    lines.append("")
    return "\n".join(lines)


def _ps_quote(text):
    # PowerShell recognizes curly single quotes as delimiters too.
    return "'" + re.sub(r"['\u2018-\u201b]", lambda m: m[0] * 2, text) + "'"


def _ps_spec(arg):
    choices = ", ".join(_ps_quote(c) for c in arg.choices)
    return f"@{{ Kind = {_ps_quote(arg.kind)}; Choices = @({choices}); Help = {_ps_quote(arg.help)} }}"


def _ps_options(options):
    entries = [f"{_ps_quote(flag)} = {_ps_spec(opt)}" for opt in options for flag in opt.flags]
    return "@{ " + "; ".join(entries) + " }"


def generate_powershell(spec):
    """Register a native argument completer in Windows PowerShell 5.1 or pwsh."""
    names = [_ps_quote(spec.prog)]
    if spec.prog == "couchmix":
        names.append("'couchmix.cmd'")

    lines = [
        f"# PowerShell completion for {spec.prog}",
        f"Register-ArgumentCompleter -Native -CommandName {', '.join(names)} -ScriptBlock {{",
        "    param($wordToComplete, $commandAst, $cursorPosition)",
        f"    $options = {_ps_options(spec.global_options)}",
        "    $commands = @{",
    ]
    for cmd in spec.commands:
        positions = ", ".join(_ps_spec(pos) for pos in cmd.positionals)
        repeat = bool(cmd.positionals and cmd.positionals[-1].nargs in ("+", "*"))
        lines.extend([
            f"        {_ps_quote(cmd.name)} = @{{",
            f"            Help = {_ps_quote(cmd.help)}",
            f"            Options = {_ps_options(cmd.options)}",
            f"            Positions = @({positions})",
            f"            RepeatLast = {'$true' if repeat else '$false'}",
            "        }",
        ])
    lines.append("    }")
    return "\n".join(lines) + r"""
    $command = $null
    $argument = $null
    $position = 0
    $positionalOnly = $false
    $prefix = ''
    $cur = [string]$wordToComplete
    $elements = $commandAst.CommandElements
    for ($i = 1; $i -lt $elements.Count; $i++) {
        $element = $elements[$i]
        if ($element.Extent.StartOffset -ge $cursorPosition) { break }
        $token = $element.Extent.Text
        if ($element -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
            $token = $element.Value
        }
        if ($element.Extent.EndOffset -ge $cursorPosition) {
            if ($element.Extent.EndOffset -eq $cursorPosition) { $cur = $token }
            break
        }
        if ($argument) {
            $argument = $null
        } elseif (!$positionalOnly -and $token -eq '--') {
            $positionalOnly = $true
        } elseif (!$positionalOnly -and $token.StartsWith('-')) {
            if ($options.ContainsKey($token) -and $options[$token].Kind -ne 'none') {
                $argument = $options[$token]
            }
        } elseif (!$command) {
            $command = $commands[$token]
            if (!$command) { return }
            $options = $command.Options
        } else {
            $position++
        }
    }

    function Suggest($value, $tip, $type) {
        if (!$value.StartsWith($cur, [StringComparison]::OrdinalIgnoreCase)) { return }
        $text = $prefix + $value
        if ($value -cnotmatch '^[a-zA-Z0-9._/-]+$') {
            $text = "'" + [System.Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($text) + "'"
        }
        if (!$tip) { $tip = $value }
        [System.Management.Automation.CompletionResult]::new($text, $value, $type, $tip)
    }

    if (!$argument -and !$positionalOnly -and $cur -match '^(--[^=]+)=(.*)$') {
        $argument = $options[$Matches[1]]
        if (!$argument) { return }
        $prefix = $Matches[1] + '='
        $cur = $Matches[2]
    }
    if (!$argument) {
        if (!$positionalOnly -and $cur.StartsWith('-')) {
            foreach ($flag in $options.Keys | Sort-Object) {
                Suggest $flag $options[$flag].Help 'ParameterName'
            }
            return
        }
        if (!$command) {
            foreach ($name in $commands.Keys | Sort-Object) {
                Suggest $name $commands[$name].Help 'ParameterValue'
            }
            return
        }
        $positions = $command.Positions
        if ($position -lt $positions.Count) { $argument = $positions[$position] }
        elseif ($command.RepeatLast) { $argument = $positions[-1] }
        else { return }
    }

    switch ($argument.Kind) {
        'choices' {
            foreach ($choice in $argument.Choices) { Suggest $choice $choice 'ParameterValue' }
        }
        'console' {
            $exe = $commandAst.GetCommandName()
            if ($exe) {
                # ASCII JSON also round-trips Unicode names through the Windows console code page.
                try {
                    $raw = & $exe completion --consoles-json 2>$null
                    if ($raw) {
                        $data = ConvertFrom-Json -InputObject (($raw -join "`n"))
                        foreach ($pair in $data.candidates) { Suggest $pair[0] $pair[1] 'ParameterValue' }
                    }
                } catch {}
            }
        }
        { $_ -in 'dir', 'file' } {
            foreach ($match in [System.Management.Automation.CompletionCompleters]::CompleteFilename($cur)) {
                if ($argument.Kind -eq 'dir' -and $match.ResultType -ne 'ProviderContainer') { continue }
                [System.Management.Automation.CompletionResult]::new(
                    $prefix + $match.CompletionText, $match.ListItemText, $match.ResultType, $match.ToolTip)
            }
        }
    }
}
"""


def generate(spec, shell):
    """Generate completion script text for the given shell."""
    generators = {
        "bash": generate_bash,
        "zsh": generate_zsh,
        "fish": generate_fish,
        "powershell": generate_powershell,
    }
    if shell not in generators:
        raise ValueError(f"unsupported shell {shell!r}; choose from {', '.join(SHELLS)}")
    return generators[shell](spec)


def _data_home():
    if sys.platform == "win32":
        localappdata = os.environ.get("LOCALAPPDATA")
        if not localappdata:
            raise ValueError("LOCALAPPDATA is not set")
        return Path(localappdata)
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def _config_home():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def bash_completion_path():
    return _data_home() / "bash-completion" / "completions" / "couchmix"


def zsh_completion_path():
    return _data_home() / "couchmix" / "completions" / "_couchmix"


def fish_completion_path():
    return _config_home() / "fish" / "completions" / "couchmix.fish"


def powershell_completion_path():
    return _data_home() / "couchmix" / "completions" / "couchmix.ps1"


def powershell_profile_paths():
    if sys.platform != "win32":
        return [_config_home() / "powershell/profile.ps1"]
    # Windows may redirect the user's Documents folder (for example to OneDrive).
    import ctypes
    documents = Path.home() / "Documents"
    if os.name == "nt":
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            documents = Path(buf.value)
    return [documents / shell / "profile.ps1" for shell in ("WindowsPowerShell", "PowerShell")]


def _profile_hooks(shell):
    home = Path.home()
    if shell == "bash":
        login = next((home / p for p in (".bash_profile", ".bash_login") if (home / p).is_file()),
                     home / ".profile")
        return [(p, BASH_COMPLETION_HOOK) for p in (home / ".bashrc", login)]
    if shell == "zsh":
        return [(Path(os.environ.get("ZDOTDIR") or home) / ".zshrc", ZSH_COMPLETION_HOOK)]
    if shell == "powershell":
        hook = POWERSHELL_COMPLETION_HOOK
        if sys.platform != "win32":
            hook = ('& { $data = if ($env:XDG_DATA_HOME) { $env:XDG_DATA_HOME } else { "$HOME/.local/share" }; '
                    '$script = Join-Path $data "couchmix/completions/couchmix.ps1"; '
                    'if (Test-Path -LiteralPath $script) { . $script } }')
        return [(p, hook) for p in powershell_profile_paths()]
    return []


_INSTALL_MARKER = b"# Installed by couchmix completion --install"
_EXTERNAL_SHELLS = ("bash", "fish")


def _completion_path(shell):
    paths = {"bash": bash_completion_path, "zsh": zsh_completion_path,
             "fish": fish_completion_path, "powershell": powershell_completion_path}
    return paths[shell]()


def is_installed_completion(path):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as source:
        return source.readline(len(_INSTALL_MARKER) + 2).rstrip(b"\r\n") == _INSTALL_MARKER


def _profile_contents(path):
    """Keep arbitrary POSIX and ANSI bytes, and preserve PowerShell's Unicode BOMs."""
    import codecs
    raw = path.read_bytes() if path.exists() else b""
    formats = [(codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
               (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"),
               (codecs.BOM_UTF8, "utf-8")]
    for bom, encoding in formats:
        if raw.startswith(bom):
            return bom, encoding, raw[len(bom):].decode(encoding, "surrogateescape")
    return b"", "latin1", raw.decode("latin1")


def _write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name + ".", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.chmod(tmp_path, mode)
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)


def edit_profile_hook(path, hook, *, remove=False):
    target = path.resolve() if path.is_symlink() else path
    bom, encoding, content = _profile_contents(target)
    lines = content.splitlines(keepends=True)
    kept = [line for line in lines if line.rstrip("\r\n") != hook]
    if remove:
        if len(kept) == len(lines):
            return
        updated = "".join(kept)
    else:
        if len(kept) != len(lines):
            return
        newline = "\r\n" if "\r\n" in content or (not content and os.name == "nt") else "\n"
        prefix = newline if content and not content.endswith(("\n", "\r")) else ""
        updated = content + prefix + hook + newline
    _write_bytes(target, bom + updated.encode(encoding, "surrogateescape"))


def discover_installed_completions(warnings):
    files = []
    hooks = []
    seen_hooks = set()
    shells = ("powershell",) if sys.platform == "win32" else SHELLS
    for shell in shells:
        if shell in _EXTERNAL_SHELLS:
            path = _completion_path(shell)
            try:
                if is_installed_completion(path):
                    files.append(path)
            except OSError as error:
                warnings.append(f"Could not inspect completion file {path}: {error}")
        candidates = _profile_hooks(shell)
        if shell == "bash":
            # The login profile selected during setup may since have changed.
            for name in (".bash_profile", ".bash_login", ".profile"):
                entry = (Path.home() / name, BASH_COMPLETION_HOOK)
                if entry not in candidates:
                    candidates.append(entry)
        for path, hook in candidates:
            if not path.is_file():
                continue
            key = (os.path.realpath(str(path)), hook)
            if key in seen_hooks:
                continue
            try:
                if hook in _profile_contents(path)[2].splitlines():
                    seen_hooks.add(key)
                    hooks.append((path, hook))
            except (ValueError, OSError) as error:
                warnings.append(f"Could not inspect shell profile {path}: {error}")
    return files, hooks


def detect_shells():
    if sys.platform == "win32":
        return ["powershell"]
    home = Path.home()
    active = os.path.basename(os.environ.get("SHELL", ""))
    if active == "pwsh":
        active = "powershell"
    configured = {
        "bash": (home / ".bashrc").is_file(),
        "zsh": (Path(os.environ.get("ZDOTDIR") or home) / ".zshrc").is_file(),
        "fish": (_config_home() / "fish").is_dir(),
        "powershell": (_config_home() / "powershell").is_dir(),
    }
    return [name for name in SHELLS if active == name or configured[name]]


def install_completions(spec, shells=None):
    if spec.prog != "couchmix":
        raise ValueError("run the installed couchmix for automatic setup, or source the output of "
                         f"{spec.prog} completion SHELL")
    installed = []
    errors = []
    for shell in detect_shells() if shells is None else shells:
        try:
            if sys.platform == "win32" and shell != "powershell":
                raise ValueError("automatic completion setup on Windows supports PowerShell")
            path = _completion_path(shell)
            # Windows PowerShell 5.1 reads a BOM-less script in the local code page.
            encoding = "utf-8-sig" if shell == "powershell" and sys.platform == "win32" else "utf-8"
            script = generate(spec, shell).encode(encoding)
            if shell in _EXTERNAL_SHELLS:
                if (path.exists() or path.is_symlink()) and not is_installed_completion(path):
                    raise ValueError(f"existing completion file at {path}; move it to enable automatic setup")
                script = _INSTALL_MARKER + b"\n" + script
            _write_bytes(path, script)
        except (OSError, ValueError) as error:
            errors.append(f"{shell}: {error}")
            continue
        for profile, hook in _profile_hooks(shell):
            try:
                edit_profile_hook(profile, hook)
            except (OSError, ValueError) as error:
                errors.append(f"{profile}: {error}")
        installed.append((shell, path))
    if errors:
        raise ValueError("\n".join(errors))
    return installed
