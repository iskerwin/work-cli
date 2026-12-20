#!/bin/zsh
# vault 的 fzf 选择框，由 tui.py 启动（不单独运行）：从标准输入读「键<TAB>文字」，输出选中的键。
# 外观来自 zsh-ui，没装时用自带的 ui-fallback.zsh。名单只经过管道，不写文件，也不记搜索历史
emulate -R zsh
setopt pipe_fail no_unset

here=${0:A:h}
[[ -n ${ZSH_UI_DIR-} && -r $ZSH_UI_DIR/ui.zsh ]] && source $ZSH_UI_DIR/ui.zsh
source $here/ui-fallback.zsh

_ui_fzf_label grn " $1 "
title=$REPLY
_ui_fzf_keys blu ↵ $2 esc $3
keys=$REPLY
note=()
[[ -n ${4-} ]] && note=( --header="$4" )
rows=$(<&0)
query=
while true; do
    out=$(print -r -- "$rows" | fzf "${_ui_fzf_opts[@]}" "${note[@]}" --no-history --height=100% --delimiter=$'\t' --with-nth=2.. \
        --query="$query" --print-query --input-label="$title" --list-label="$keys")
    (( $? <= 1 )) || exit 130
    query=${out%%$'\n'*}
    line=${${out#"$query"}#$'\n'}
    # 按得比搜索快：选中的可能还是搜索前的那一行，对不上就回去重选
    [[ -n $line ]] && print -r -- "$line" | fzf --no-history --delimiter=$'\t' --with-nth=2.. --filter="$query" >/dev/null && break
done
print -r -- "${line%%$'\t'*}"
