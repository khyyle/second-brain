spin() {
    local frames=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏) i=0
    while :; do
        printf '\r  \033[34m%s\033[0m %-34s \033[2m%5ds\033[0m' "${frames[i]}" "$1" "$((SECONDS - $2))"
        i=$(( (i + 1) % ${#frames[@]} ))
        sleep 0.1
    done
}

show_progress() {
    local steps=(
        'prerequisites:Checking prerequisites'
        'python:Preparing Python environment'
        'pi:Preparing Pi runtime'
        'gui:Building macOS interface'
        'package:Packaging application'
        'sign:Signing application'
        'verify:Verifying application'
        'install:Installing application'
    )
    local live=false item key label started elapsed spinner
    if [[ -t 1 && ${TERM:-dumb} != dumb && -z ${CI:-} && -z ${NO_COLOR+x} &&
          $(tput cols 2>/dev/null) -ge 50 && $(tput lines 2>/dev/null) -ge 12 ]]; then
        live=true
        # Draw the checklist, then move back to the first row to update each step in place.
        for item in "${steps[@]}"; do
            printf '  \033[2m○ %s\033[0m\n' "${item#*:}"
        done
        printf '\033[%dA' "${#steps[@]}"
    fi

    IFS= read -r key || key=prerequisites
    for item in "${steps[@]}"; do
        [[ $key == "${item%%:*}" ]] || continue
        label=${item#*:}
        started=$SECONDS
        if $live; then
            spin "$label" "$started" &
            spinner=$!
            trap 'kill "$spinner" 2>/dev/null || true; printf "\r\033[J\n"; exit 130' INT TERM HUP
        else
            printf '  %s...\n' "$label"
        fi
        # A closed pipe in place of the next step name or 'done' marks this step as failed.
        IFS= read -r key || key=
        if $live; then
            kill "$spinner" 2>/dev/null || true
            wait "$spinner" 2>/dev/null || true
            trap - INT TERM HUP
            printf '\r\033[2K'
        fi
        elapsed=$((SECONDS - started))
        if [[ -z $key ]]; then
            if $live; then printf '  \033[31m✗\033[0m %s\033[J\n' "$label"; fi
            printf '\n  Installation failed: %s\n\n' "$label" >&2
            tail -n 12 "$log" >&2 || true
            printf '\n  Full log: %s\n' "$log" >&2
            return 0  # Let pipefail report the installer's exit status.
        fi
        if $live; then
            if (( elapsed == 0 )); then elapsed='<1'; fi
            printf '  \033[32m✓\033[0m %-34s \033[2m%5ss\033[0m\n' "$label" "$elapsed"
        fi
    done
}
