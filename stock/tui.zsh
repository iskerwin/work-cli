#!/bin/zsh
# stock 的 fzf 选择界面，由 tui.py 启动（不单独运行）。外观和按键提示来自 zsh-ui，没装时用自带的 ui-fallback.zsh
emulate -R zsh
setopt pipe_fail no_unset

here=${0:A:h}
[[ -n ${ZSH_UI_DIR-} && -r $ZSH_UI_DIR/ui.zsh ]] && source $ZSH_UI_DIR/ui.zsh
source $here/ui-fallback.zsh

export ZSH_UI_DIR=${ZSH_UI_DIR-} STOCK_PYTHON STOCK_TUI_STATE
self="zsh -f ${(q)${0:A}}"
helper() { "$STOCK_PYTHON" -P -m stock _tui "$@" }

# 输入框标题：分组标签和待处理数 → $REPLY
label() {
    local view=常用 pending=0
    [[ -s $STOCK_TUI_STATE/view ]] && view=$(<$STOCK_TUI_STATE/view)
    [[ -s $STOCK_TUI_STATE/pending ]] && pending=$(<$STOCK_TUI_STATE/pending)
    _ui_fzf_tabs grn " 采购库存 · 待处理 $pending " $view 常用 采购 库存 结算 价格 查询 资料
}

case ${1-} in
    rows) helper rows; exit ;;
    preview) helper preview "${2-}"; exit ;;
    label) label; print -r -- $REPLY; exit ;;
    view) helper view $2; print -r -- "reload-sync($self rows)+first"; exit ;;
esac

if ! _ui_fzf_since 0.58; then _ui_err '需要 fzf 0.58 或更高'; exit 1; fi
TRAPINT() { return 0 }  # 在动作里按 ^C 只取消那个动作，回到列表
export STOCK_FZF=${(pj:\x1f:)_ui_fzf_opts}
while true; do
    helper pending > $STOCK_TUI_STATE/pending || exit
    rows=$(helper rows) || exit
    label
    title=$REPLY
    _ui_fzf_keys blu ↵ 执行 ⇥ 分组 ^N 采购 ^R 入库 ^L 领用 ^T 退库 ^Y 付款 ^F 查库存 ^Z 冲销
    keys=$REPLY
    _ui_fzf_keys cyn '^/' 预览
    picked=$(print -r -- "$rows" | fzf "${_ui_fzf_opts[@]}" --exact --height=100% --delimiter=$'\t' --with-nth=2 --header="$(<$STOCK_TUI_STATE/head)" \
        --input-label="$title" --list-label="$keys" --preview-label="$REPLY" \
        --preview="$self preview {1}" --preview-window='right,50%,wrap,<100(down,50%,wrap)' \
        --bind="load:transform-input-label($self label)" \
        --bind="tab:transform($self view 1)" --bind="btab:transform($self view -1)" \
        --bind='ctrl-n:become(echo buy)' --bind='ctrl-r:become(echo receive)' --bind='ctrl-l:become(echo issue)' --bind='ctrl-t:become(echo return)' \
        --bind='ctrl-y:become(echo pay)' --bind='ctrl-f:become(echo find)' --bind='ctrl-z:become(echo undo)') || exit 0
    [[ -n $picked ]] || continue
    helper act "${picked%%$'\t'*}"
    read -k1 -s "?${(%):-%F{8\}按任意键返回%f}" || exit 0
    print
done
