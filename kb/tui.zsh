#!/bin/zsh
# kb 的 fzf 选择界面，由 tui.py 启动（不单独运行）。外观和按键提示来自 zsh-ui，没装时用自带的 ui-fallback.zsh
emulate -R zsh
setopt pipe_fail no_unset

here=${0:A:h}
[[ -n ${ZSH_UI_DIR-} && -r $ZSH_UI_DIR/ui.zsh ]] && source $ZSH_UI_DIR/ui.zsh
source $here/ui-fallback.zsh

export ZSH_UI_DIR=${ZSH_UI_DIR-} KB_PYTHON KB_TUI_STATE KB_TUI_SCOPE KB_TUI_NAME
self="zsh -f ${(q)${0:A}}"
helper() { "$KB_PYTHON" -P -m kb _tui "$@" }

label() {
    local view=全部
    [[ -s $KB_TUI_STATE/view ]] && view=$(<$KB_TUI_STATE/view)
    _ui_fzf_tabs grn " 知识库 · $KB_TUI_NAME " $view 全部 待整理 产品 案例 停产
}

case ${1-} in
    rows) helper rows "${2-}"; exit ;;
    preview) helper preview "${2-}"; exit ;;
    label) label; print -r -- $REPLY; exit ;;
    view) helper view $2; print -r -- "reload-sync($self rows {q})+first"; exit ;;
esac

if ! _ui_fzf_since 0.58; then _ui_err '需要 fzf 0.58 或更高'; exit 1; fi
TRAPINT() { return 0 }  # 在动作里按 ^C 只取消那个动作，回到列表
query= home=
while true; do
    [[ -n $home ]] || home=$(helper home)  # 现状和下一步；做过动作后重新取
    label
    title=$REPLY
    _ui_fzf_keys blu ↵ 操作 ^O 打开 ⇥ 视图 ^A 速记 ^N 新建 ^G 更多
    keys=$REPLY
    _ui_fzf_keys cyn '^/' 预览
    # 搜索由 kb 做（--disabled）：能搜正文和问句，不只是标题
    out=$(helper rows "$query" | fzf "${_ui_fzf_opts[@]}" --header="$home" --disabled --height=100% --delimiter=$'\t' --with-nth=2 \
        --query="$query" --print-query --input-label="$title" --list-label="$keys" --preview-label="$REPLY" \
        --preview="$self preview {1}" --preview-window='right,55%,wrap,<100(down,55%,wrap)' \
        --bind="change:reload:sleep 0.15; $self rows {q}" \
        --bind="load:transform-input-label($self label)" \
        --bind="tab:transform($self view 1)" --bind="btab:transform($self view -1)" \
        --bind="ctrl-r:reload-sync($self rows {q})" \
        --expect=enter,ctrl-o,ctrl-a,ctrl-n,ctrl-g)
    (( $? <= 1 )) || exit 0  # 1 是没有匹配的行：速记、新建和更多照样能用
    lines=( "${(@f)out}" )
    query=$lines[1]
    item=${${lines[3]-}%%$'\t'*}
    view=全部
    [[ -s $KB_TUI_STATE/view ]] && view=$(<$KB_TUI_STATE/view)
    # 按得比搜索快：选中的还是上一次查询的行，不对它动手，回到新结果再选
    [[ ${lines[3]-} == *$'\t'"$view:${query//$'\t'/ }" ]] || item=
    case ${lines[2]-} in
        enter) act=menu ;;
        ctrl-o) act=open ;;
        ctrl-a) act=note item= ;;
        ctrl-n) act=new item= ;;
        ctrl-g) act=more item= ;;
        *) exit 0 ;;
    esac
    [[ $act == (menu|open) && -z $item ]] && continue
    if [[ $act == (menu|more) ]]; then
        _ui_fzf_label grn " ${${item:+操作}:-更多} "
        title=$REPLY
        preview=( --no-preview )
        [[ -n $item ]] && preview=( --preview="$self preview ${(q)item}" --preview-window='right,55%,wrap,<100(down,55%,wrap)' )
        _ui_fzf_keys blu ↵ 执行 esc 返回
        act=$(helper actions "$item" | fzf "${_ui_fzf_opts[@]}" --height=100% --delimiter=$'\t' --with-nth=2 \
            --input-label="$title" --list-label="$REPLY" "${(@)preview}") || continue
        act=${act%%$'\t'*}
    fi
    helper act "$act" "$item"
    [[ $act == (open|reveal) ]] && continue
    home=
    read -k1 -s "?${(%):-%F{8\}按任意键返回%f}" || exit 0
    print
done
