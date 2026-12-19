#!/bin/zsh
# doc 的 fzf 选择界面，由 tui.py 启动（不单独运行）。外观和按键提示来自 zsh-ui，没装时用自带的 ui-fallback.zsh
emulate -R zsh
setopt pipe_fail no_unset

here=${0:A:h}
[[ -n ${ZSH_UI_DIR-} && -r $ZSH_UI_DIR/ui.zsh ]] && source $ZSH_UI_DIR/ui.zsh
source $here/ui-fallback.zsh

export ZSH_UI_DIR=${ZSH_UI_DIR-} DOC_PYTHON DOC_TUI_STATE
self="zsh -f ${(q)${0:A}}"
helper() { "$DOC_PYTHON" -P -m doc _tui "$@" }
label() {
    local view=模板
    [[ -s $DOC_TUI_STATE/view ]] && view=$(<$DOC_TUI_STATE/view)
    _ui_fzf_tabs grn ' 文档 ' $view 档案 报价 合同 待处理 模板
}

# fzf 的 transform 调用：换视图后重新载入列表和标题
case ${1-} in
    rows) helper rows; exit ;;
    preview) helper preview "${2-}"; exit ;;
    label) label; print -r -- $REPLY; exit ;;
    view) helper view $2; print -r -- "reload-sync($self rows)+first"; exit ;;
esac

if ! _ui_fzf_since 0.58; then _ui_err '需要 fzf 0.58 或更高'; exit 1; fi
TRAPINT() { return 0 }  # 在动作里按 ^C 只取消那个动作，回到列表
query=
typeset -a preview
while true; do
    rows=$(helper rows) || exit
    label
    title=$REPLY
    _ui_fzf_keys blu ↵ 操作 ⇥ 视图 ^O 打开 ^N 新建报价 ^T 起草合同 ^G 更多 ^Z 撤销
    keys=$REPLY
    _ui_fzf_keys cyn '^/' 预览
    out=$(print -r -- "$rows" | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 \
        --header="$(<$DOC_TUI_STATE/head)" --query="$query" --print-query --input-label="$title" --list-label="$keys" --preview-label="$REPLY" \
        --preview="$self preview {1}" --preview-window='right,50%,wrap,<100(down,50%,wrap)' \
        --bind="load:transform-input-label($self label)" \
        --bind="tab:transform($self view 1)" --bind="btab:transform($self view -1)" \
        --bind="ctrl-r:reload-sync($self rows)" \
        --bind='enter:transform:[ -n {1} ] && echo "print(menu)+accept"' \
        --bind='ctrl-o:transform:case {1} in a:*) echo "print(open)+accept";; esac' \
        --bind='ctrl-n:print(quote)+accept-or-print-query' --bind='ctrl-t:print(contract)+accept-or-print-query' \
        --bind='ctrl-g:print(more)+accept-or-print-query' --bind='ctrl-z:print(undo)+accept-or-print-query') || exit 0
    lines=( "${(@f)out}" )
    query=$lines[1]
    act=${lines[2]-}
    key=${${lines[3]-}%%$'\t'*}
    [[ -n $act ]] || exit 0
    [[ $act == (quote|contract|more|undo) ]] && key=
    if [[ $act == (menu|more) ]]; then
        name=${${lines[3]-}#*$'\t'}
        [[ -n $key ]] && name=${name%%  *} || name=更多
        _ui_fzf_label grn " $name "
        title=$REPLY
        preview=( --preview="$self preview ${(q)key}" --preview-window='right,50%,wrap,<100(down,50%,wrap)' )
        [[ -n $key ]] || preview=( --no-preview )
        _ui_fzf_keys blu ↵ 执行 esc 返回
        act=$(helper actions "$key" | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 \
            --input-label="$title" --list-label="$REPLY" "${(@)preview}") || continue
        act=${act%%$'\t'*}
    fi
    helper act "$act" "$key"
    [[ $act == open ]] && continue
    read -k1 -s "?${(%):-%F{8\}按任意键返回%f}" || exit 0
    print
done
