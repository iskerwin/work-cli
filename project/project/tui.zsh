#!/bin/zsh
# project 的 fzf 选择界面，由 tui.py 启动（不单独运行）。外观和按键提示来自 zsh-ui，没装时用自带的 ui-fallback.zsh
emulate -R zsh
setopt pipe_fail no_unset

here=${0:A:h}
[[ -n ${ZSH_UI_DIR-} && -r $ZSH_UI_DIR/ui.zsh ]] && source $ZSH_UI_DIR/ui.zsh
source $here/ui-fallback.zsh

export ZSH_UI_DIR=${ZSH_UI_DIR-} PROJECT_PYTHON PROJECT_TUI_STATE PROJECT_ROOT
self="zsh -f ${(q)${0:A}}"
helper() { "$PROJECT_PYTHON" -P -m project _tui "$@" }
state() { REPLY=$2; [[ -s $PROJECT_TUI_STATE/$1 ]] && REPLY=$(<$PROJECT_TUI_STATE/$1) }

# 输入框标题：视图标签、待处理数、当前筛选 → $REPLY
label() {
    local view pending k
    local -a on
    state view 全部; view=$REPLY
    state pending 0; pending=$REPLY
    for k in company city status category; do state $k ''; [[ -n $REPLY ]] && on+=( $REPLY ); done
    _ui_fzf_tabs grn " 项目 · 待处理 $pending${on:+ · ${(j: · :)on}} " $view 全部 最近使用 待处理 进行中 已归档
}

# fzf 的 transform 调用：换视图或筛选后重新载入列表和标题
case ${1-} in
    rows) helper rows; exit ;;
    preview) UI_COLOR=always helper preview "${2-}"; exit ;;
    label) label; print -r -- $REPLY; exit ;;
    now) state now ''; print -r -- $REPLY; exit ;;
    view) helper view $2; print -r -- "reload-sync($self rows)+first"; exit ;;
    filter)
        _ui_fzf_label grn ' 筛选 '
        local_pick=$(helper filter | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 --input-label="$REPLY") || exit 0
        helper filter "${local_pick%%$'\t'*}" "${local_pick##*$'\t'}"
        exit ;;
esac

if ! _ui_fzf_since 0.58; then _ui_err '需要 fzf 0.58 或更高'; exit 1; fi
TRAPINT() { return 0 }  # 在动作里按 ^C 只取消那个动作，回到列表
query=
typeset -a preview
while true; do
    rows=$(helper rows) || exit
    label
    title=$REPLY
    state now ''
    now=$REPLY
    _ui_fzf_keys blu ↵ 操作 ⇥ 视图 ^F 筛选 ^E 编辑 ^O 打开 ^N 新建 ^G 更多 ^Z 撤销
    keys=$REPLY
    _ui_fzf_keys cyn '^/' 预览
    out=$(print -r -- "$rows" | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 \
        --query="$query" --print-query --input-label="$title" --header="$now" --list-label="$keys" --preview-label="$REPLY" \
        --preview="$self preview {1}" --preview-window='right,50%,wrap,<100(down,50%,wrap)' \
        --bind="load:transform-input-label($self label)+transform-header($self now)" \
        --bind="tab:transform($self view 1)" --bind="btab:transform($self view -1)" \
        --bind="ctrl-f:execute($self filter)+reload-sync($self rows)" \
        --bind="ctrl-r:reload-sync($self rows)" \
        --bind='enter:transform:[ -n {1} ] && echo "print(menu)+accept"' \
        --bind='ctrl-e:transform:[ -n {1} ] && echo "print(edit)+accept"' \
        --bind='ctrl-o:transform:[ -n {1} ] && echo "print(open)+accept"' \
        --bind='ctrl-n:print(new)+accept-or-print-query' --bind='ctrl-g:print(more)+accept-or-print-query' --bind='ctrl-z:print(undo)+accept-or-print-query') || exit 0
    lines=( "${(@f)out}" )
    query=$lines[1]
    act=${lines[2]-}
    folder=${${lines[3]-}%%$'\t'*}
    [[ -n $act ]] || exit 0
    [[ $act == (new|more|undo) ]] && folder=
    if [[ $act == (menu|more) ]]; then
        _ui_fzf_label grn " ${${folder:t}:-更多} "
        title=$REPLY
        preview=( --preview="$self preview ${(q)folder}" --preview-window='right,50%,wrap,<100(down,50%,wrap)' )
        [[ -n $folder ]] || preview=( --no-preview )
        _ui_fzf_keys blu ↵ 执行 esc 返回
        act=$(helper actions "$folder" | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 \
            --input-label="$title" --list-label="$REPLY" "${(@)preview}") || continue
        act=${act%%$'\t'*}
    fi
    helper act "$act" "$folder"
    [[ $act == open ]] && continue
    read -k1 -s "?${(%):-%F{8\}按任意键返回%f}" || exit 0
    print
done
