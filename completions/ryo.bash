# Bash completion for ryo
_ryo_completions() {
    local cur prev cmds presets
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"

    cmds="menu start stop model pull preset set comfy off status bench audit guard logs restart update doctor help"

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
            COMPREPLY=( $(compgen -W "1.5G 2G 3G 4G" -- "$cur") )
            ;;
        comfy|comfyui)
            COMPREPLY=( $(compgen -W "stop --no-open" -- "$cur") )
            ;;
        logs)
            COMPREPLY=( $(compgen -W "magnitude freehand comfy audit" -- "$cur") )
            ;;
        restart)
            COMPREPLY=( $(compgen -W "all magnitude freehand" -- "$cur") )
            ;;
        guard)
            COMPREPLY=( $(compgen -W "test edit" -- "$cur") )
            ;;
        status)
            COMPREPLY=( $(compgen -W "--json --waybar" -- "$cur") )
            ;;
        audit)
            COMPREPLY=( $(compgen -W "--blocked -n" -- "$cur") )
            ;;
        menu)
            COMPREPLY=( $(compgen -W "--dmenu" -- "$cur") )
            ;;
    esac
}
complete -F _ryo_completions ryo
