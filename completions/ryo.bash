# Bash completion for ryo
_ryo_completions() {
    local cur prev cmds presets
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"

    cmds="web menu engine apis dashboard settings mode backup freehand fh models start stop model pull preset presets set comfy comfyui off game status st bench audit guard logs restart update doctor help"

    if [[ $COMP_CWORD -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$cmds" -- "$cur") )
        return 0
    fi

    case "$prev" in
        engine) COMPREPLY=( $(compgen -W "list status recommend setup install configure pull use off benchmark" -- "$cur") ) ;;
        setup|install|configure|pull|use)
            if [[ ${COMP_WORDS[1]} == engine ]]; then
                local names=basalt
                [[ $prev == setup || $prev == install ]] && names="magnitude basalt"
                [[ $prev == use ]] && names="magnitude basalt off"
                COMPREPLY=( $(compgen -W "$names" -- "$cur") )
            elif [[ ${COMP_WORDS[2]} == addons && $prev == install ]]; then
                COMPREPLY=( $(compgen -W "ryo-debug ryo-tdd ryo-review ryo-feedback ryo-verify ryo-docs ryo-linux ryo-gpu ryo-comfy ryo-context unslop public-apis ryo-system ryo-git context-mode context7 ryo-table-check ryo-config-merge ryo-release-notes ryo-data ryo-time ryo-handoff" -- "$cur") )
            fi ;;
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
            COMPREPLY=( $(compgen -W "magnitude mag basalt freehand fh comfy comfyui audit" -- "$cur") )
            ;;
        restart)
            COMPREPLY=( $(compgen -W "all magnitude mag basalt freehand fh" -- "$cur") )
            ;;
        guard)
            COMPREPLY=( $(compgen -W "test edit" -- "$cur") )
            ;;
        status|st)
            COMPREPLY=( $(compgen -W "--json --waybar" -- "$cur") )
            ;;
        dashboard) COMPREPLY=( $(compgen -W "--once" -- "$cur") ) ;;
        mode) COMPREPLY=( $(compgen -W "eco balanced coding deep gaming image" -- "$cur") ) ;;
        backup) COMPREPLY=( $(compgen -W "create list restore" -- "$cur") ) ;;
        update) COMPREPLY=( $(compgen -W "self rollback" -- "$cur") ) ;;
        doctor)
            COMPREPLY=( $(compgen -W "--json --deep" -- "$cur") )
            ;;
        audit)
            COMPREPLY=( $(compgen -W "--blocked -n --limit" -- "$cur") )
            ;;
        menu)
            COMPREPLY=( $(compgen -W "--plain --dmenu --tab" -- "$cur") )
            ;;
        list|remove) [[ ${COMP_WORDS[2]} == addons ]] && COMPREPLY=( $(compgen -W "ryo-debug ryo-tdd ryo-review ryo-feedback ryo-verify ryo-docs ryo-linux ryo-gpu ryo-comfy ryo-context unslop public-apis ryo-system ryo-git context-mode context7 ryo-table-check ryo-config-merge ryo-release-notes ryo-data ryo-time ryo-handoff" -- "$cur") ) ;;
        addons) COMPREPLY=( $(compgen -W "list check install remove sync" -- "$cur") ) ;;
        check) [[ ${COMP_WORDS[2]} == addons ]] && COMPREPLY=( $(compgen -W "--online" -- "$cur") ) ;;
        security) COMPREPLY=( $(compgen -W "low medium high" -- "$cur") ) ;;
        freehand|fh)
            COMPREPLY=( $(compgen -W "open start stop restart use status security addons" -- "$cur") )
            ;;
        models)
            COMPREPLY=( $(compgen -W "list search verify ls rm remove delete pull add info show load --yes --dmenu" -- "$cur") )
            ;;
        web)
            COMPREPLY=( $(compgen -W "--tab --no-open --no-model" -- "$cur") )
            ;;
    esac
}
complete -F _ryo_completions ryo
