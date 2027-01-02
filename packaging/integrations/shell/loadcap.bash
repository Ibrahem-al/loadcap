# Source this file in Bash 3.2 or newer.
_loadcap() {
    local cur=${COMP_WORDS[COMP_CWORD]} cmd=${COMP_WORDS[1]} i name words
    COMPREPLY=()

    # After --, complete the wrapped command and let bash-completion handle its arguments.
    for ((i = 2; i < COMP_CWORD; i++)); do
        if [[ ${COMP_WORDS[i]} == -- ]]; then
            if (( COMP_CWORD == i + 1 )); then
                while IFS= read -r name; do
                    COMPREPLY+=("$name")
                done < <(compgen -c -- "$cur")
            elif declare -F _command_offset >/dev/null; then
                _command_offset "$((i + 1))"
            fi
            return 0
        fi
    done

    if [[ -z ${_loadcap_commands:-} ]]; then
        words=$(COLUMNS=200 loadcap --help 2>/dev/null |
            awk '/^  [a-z][a-z0-9-]*  / {printf "%s ", $1}')
        if [[ -n $words ]]; then
            _loadcap_commands=$words
        fi
    fi
    if (( COMP_CWORD == 1 )); then
        words=${_loadcap_commands:-}
    elif [[ $cur == -* || ( $cmd == run && -z $cur ) ]]; then
        # Only ask for help on a known command. Cache each result without associative arrays.
        [[ $cmd != *[!a-z0-9-]* && -n $cmd && " ${_loadcap_commands:-}" == *" $cmd "* ]] || return 0
        name=_loadcap_options_${cmd//-/_}
        if [[ -z ${!name:-} ]]; then
            words=$(COLUMNS=200 loadcap "$cmd" --help 2>/dev/null |
                awk '/^  -/ {
                    line = $0
                    sub(/^  /, "", line)
                    sub(/  .*/, "", line)
                    n = split(line, toks, " ")
                    for (i = 1; i <= n; i++) {
                        if (toks[i] ~ /^--?[a-zA-Z0-9-]+,?$/) {
                            sub(/,$/, "", toks[i])
                            print toks[i]
                        }
                    }
                }')
            if [[ -n $words ]]; then
                printf -v "$name" '%s' "$words"
            fi
        fi
        words=${!name:-}
    else
        case $cmd in
            cancel|pause|resume|stop|stop-after-save|priority)
                words=$(loadcap status 2>/dev/null | awk '/^  j_[0-9a-f]+  / {print $1}') ;;
            *) return 0 ;;
        esac
    fi
    for name in $words; do
        if [[ $name == "$cur"* ]]; then COMPREPLY+=("$name"); fi
    done
}

complete -o default -F _loadcap loadcap
