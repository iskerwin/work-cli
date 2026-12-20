#!/bin/zsh -f
# The zsh-ui look for desk' Python commands, which cannot call shell functions themselves.
# zsh-ui when the plugin exported ZSH_UI_DIR, else the plain fallback shipped next to this file.
#
#   ui.zsh render                    lines on stdin: fn<TAB>arg<TAB>arg…, fn one of head sect kv ok step hint warn err blank
emulate -L zsh
[[ -n ${ZSH_UI_DIR-} && -r $ZSH_UI_DIR/ui.zsh ]] && source $ZSH_UI_DIR/ui.zsh
source ${0:A:h}/ui-fallback.zsh

case $1 in
render)
    _ui_palette
    local line
    local -a f
    while IFS= read -r line; do
        f=( "${(@ps:\t:)line}" )
        case $f[1] in
            (head|sect|kv|ok|step|hint|warn|err) _ui_$f[1] "${(@)f[2,-1]}" ;;
            (blank) print ;;
            (*) print -r -- $line ;;
        esac
    done
    ;;

*)
    print -u2 "usage: ui.zsh render"
    return 2
    ;;
esac
