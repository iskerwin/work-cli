#!/bin/zsh
# device 的 fzf 选择界面，由 tui.py 启动（不单独运行）。外观和按键提示来自 zsh-ui，没装时用自带的 ui-fallback.zsh
emulate -R zsh
setopt pipe_fail no_unset

here=${0:A:h}
[[ -n ${ZSH_UI_DIR-} && -r $ZSH_UI_DIR/ui.zsh ]] && source $ZSH_UI_DIR/ui.zsh
source $here/ui-fallback.zsh

export ZSH_UI_DIR=${ZSH_UI_DIR-} DEVICE_PYTHON DEVICE_TUI_STATE DEVICE_ROOT
self="zsh -f ${(q)${0:A}}"
helper() { "$DEVICE_PYTHON" -P -m device _tui "$@" }

label() {
    local view=$(helper label)
    _ui_fzf_tabs grn ' 设备 ' $view 全部 待入库 待验收 维修中 待安装 已拆除
}

case ${1-} in
    rows) helper rows; exit ;;
    preview) helper preview "${2-}"; exit ;;
    label) label; print -r -- $REPLY; exit ;;
    now) helper now; exit ;;
    view) helper view $2; print -r -- "reload-sync($self rows)+first"; exit ;;
esac

if ! _ui_fzf_since 0.58; then _ui_err '需要 fzf 0.58 或更高'; exit 1; fi
TRAPINT() { return 0 }  # 在动作里按 ^C 只取消那个动作，回到列表
query=
while true; do
    rows=$(helper rows) || exit
    label
    title=$REPLY
    now=$(helper now)
    _ui_fzf_keys blu ↵ 操作 ⇥ 视图 ^G 更多 ^Z 撤销
    keys=$REPLY
    out=$(print -r -- "$rows" | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 --ansi \
        --query="$query" --print-query --input-label="$title" --header="$now" --list-label="$keys" \
        --preview="$self preview {1}" --preview-window='right,45%,wrap,<100(down,50%,wrap)' \
        --bind="load:transform-input-label($self label)+transform-header($self now)" \
        --bind="tab:transform($self view 1)" --bind="btab:transform($self view -1)" \
        --bind='enter:transform:[ -n {1} ] && echo "print(menu)+accept"' \
        --bind='ctrl-g:print(more)+accept-or-print-query' --bind='ctrl-z:print(undo)+accept-or-print-query') || exit 0
    lines=( "${(@f)out}" )
    query=$lines[1]
    act=${lines[2]-}
    item=${${lines[3]-}%%$'\t'*}
    [[ -n $act ]] || exit 0
    [[ $act == (more|undo) ]] && item=
    if [[ $act == (menu|more) ]]; then
        _ui_fzf_label grn " ${${item##*::}:-更多} "
        title=$REPLY
        _ui_fzf_keys blu ↵ 执行 esc 返回
        act=$(helper actions "$item" | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 \
            --input-label="$title" --list-label="$REPLY" --no-preview) || continue
        act=${act%%$'\t'*}
    fi
    helper act "$act" "$item"
    read -k1 -s "?${(%):-%F{8\}按任意键返回%f}" || exit 0
    print
done
