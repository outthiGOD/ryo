# Bash completion for ryo
_ryo_completions() {
    local cur prev cmds presets
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"

    cmds="web menu freehand fh models start stop model pull preset presets set comfy comfyui off game status st bench audit guard logs restart update doctor help"

    if [[ $COMP_CWORD -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$cmds" -- "$cur") )
        return 0
    fi

    case "$prev" in
        preset|presets)
            presets="list edit agent deep chat fast"
            COMPREPLY=( $(compgen -W "$presets" -- "$cur") )
            ;;
        set)
            COMPREPLY=( $(compgen -W "vram ctx temp effort idle" -- "$cur") )
            ;;
        effort)
            COMPREPLY=( $(compgen -W "off low high xhigh" -- "$cur") )
            ;;
        ctx|context)
            COMPREPLY=( $(compgen -W "64k 128k 256k auto" -- "$cur") )
            ;;
        vram)
            COMPREPLY=( $(compgen -W "1.5G 2G 3G 4G auto" -- "$cur") )
            ;;
        comfy|comfyui)
            COMPREPLY=( $(compgen -W "stop --no-open" -- "$cur") )
            ;;
        logs)
            COMPREPLY=( $(compgen -W "magnitude mag freehand fh comfy comfyui audit" -- "$cur") )
            ;;
        restart)
            COMPREPLY=( $(compgen -W "all magnitude mag freehand fh" -- "$cur") )
            ;;
        guard)
            COMPREPLY=( $(compgen -W "test edit" -- "$cur") )
            ;;
        status|st)
            COMPREPLY=( $(compgen -W "--json --waybar" -- "$cur") )
            ;;
        doctor)
            COMPREPLY=( $(compgen -W "--json" -- "$cur") )
            ;;
        audit)
            COMPREPLY=( $(compgen -W "--blocked -n --limit" -- "$cur") )
            ;;
        menu)
            COMPREPLY=( $(compgen -W "--dmenu" -- "$cur") )
            ;;
        security) COMPREPLY=( $(compgen -W "low medium high" -- "$cur") ) ;;
        freehand|fh)
            COMPREPLY=( $(compgen -W "open start stop restart use status security" -- "$cur") )
            ;;
        models)
            COMPREPLY=( $(compgen -W "list ls rm remove delete pull add info show load --yes --dmenu" -- "$cur") )
            ;;
        web)
            COMPREPLY=( $(compgen -W "--tab --no-open --no-model" -- "$cur") )
            ;;
    esac
}
complete -F _ryo_completions ryo
