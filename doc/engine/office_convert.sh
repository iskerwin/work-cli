#!/bin/zsh
# Usage: office_convert.sh <in> [<out>]
# Opens <in> in Microsoft Word or Excel and saves a copy as <out>; the output extension picks the format:
#   .docx/.doc/.dotx -> .pdf or .docx   (Word)
#   .xlsx/.xlsm/.xls -> .pdf or .xlsx   (Excel; fully recalculates first, so formulas get cached values)
# Word and Excel are sandboxed and ask (授予文件访问权限) for each new folder, so the file is converted in the app's own
# container, where it needs no permission, under a name of its own; the document it opened is the only one it touches.
# Without <out> it renders a PDF next to <in>, replacing an earlier one.
set -eu
(( $# == 1 || $# == 2 )) || { print -u2 "usage: office_convert.sh <in> [<out>]"; exit 2; }
in=${1:A}; out=${2:-${1:r}.pdf}; out=${out:A}
[[ -f "$in" ]] || { print -u2 "no such file: $in"; exit 2; }
[[ "$in" != "$out" ]] || { print -u2 "output would overwrite the input"; exit 2; }
name=${in:t}
src=${(L)in:e}; dst=${(L)out:e}
case "$src:$dst" in
  (doc:pdf|docx:pdf|dotx:pdf) app=word; fmt="format PDF" ;;
  (doc:docx|dotx:docx) app=word; fmt="format document" ;;
  (xls:pdf|xlsx:pdf|xlsm:pdf) app=excel; fmt="PDF file format" ;;
  (xls:xlsx|xlsx:xlsx) app=excel; fmt="Excel XML file format" ;;
  (xlsm:xlsm) app=excel; fmt="macro enabled XML file format" ;;
  (*) print -u2 "can't convert .$src to .$dst"; exit 2 ;;
esac
proc=${${app:/word/Microsoft Word}:/excel/Microsoft Excel}
box=$HOME/Library/Containers/com.microsoft.${proc#Microsoft }/Data/tmp
final=$out stage=""
if [[ -d ${box:h} ]]; then
  mkdir -p "$box"
  stage=$(mktemp -d "$box/doc.XXXXXX")
  trap 'command rm -rf "$stage"' EXIT
  name="convert-${stage:e}.$src"
  command cp "$in" "$stage/$name"
  in=$stage/$name out=$stage/out-${stage:e}.$dst
else
  command rm -f "$out"
fi
# Paths go in as arguments, never into the script text, so quotes in a file name can't break it.
if [[ $app == word ]]; then
  script=$(cat <<EOF
on run {inPath, outPath, docName, outName}
  tell application "Microsoft Word"
    if (name of documents) contains docName then error docName & " is already open in Word; close it first"
    with timeout of 280 seconds
      open POSIX file inPath
      set opened to false
      repeat 40 times
        if (name of documents) contains docName then
          set opened to true
          exit repeat
        end if
        delay 0.5
      end repeat
      if not opened then error "Word did not open " & docName
      set d to document docName
      save as d file name outPath file format $fmt
      -- Saving as .docx renames the open document; exporting a PDF doesn't.
      if (name of documents) contains outName then
        close document outName saving no
      else
        close document docName saving no
      end if
    end timeout
  end tell
end run
EOF
)
else
  script=$(cat <<EOF
on run {inPath, outPath, docName, outName}
  tell application "Microsoft Excel"
    if (name of workbooks) contains docName then error docName & " is already open in Excel; close it first"
    with timeout of 280 seconds
      open POSIX file inPath
      set opened to false
      repeat 40 times
        if (name of workbooks) contains docName then
          set opened to true
          exit repeat
        end if
        delay 0.5
      end repeat
      if not opened then error "Excel did not open " & docName
      set wb to workbook docName
      calculate full
      save workbook as wb filename outPath file format $fmt with overwrite
      if (name of workbooks) contains outName then
        close workbook outName saving no
      else
        close workbook docName saving no
      end if
    end timeout
  end tell
end run
EOF
)
fi
if ! timeout ${OFFICE_CONVERT_TIMEOUT:-300} osascript -e "$script" "$in" "$out" "$name" "${out:t}" >/dev/null; then
  # The usual cause is a modal dialog, such as the sandbox's 授予文件访问权限, waiting for the user.
  windows=$(osascript -e "tell application \"System Events\" to get name of every window of process \"$proc\"" 2>/dev/null || true)
  print -u2 "$proc did not finish. Open windows: ${windows:-none}. If a dialog is waiting, answer it in $proc and run again."
  exit 1
fi
for i in 1 2 3 4 5; do [[ -s "$out" ]] && break; command sleep 1; done
[[ -s "$out" ]] || { print -u2 "no output written"; exit 1; }
[[ -z $stage ]] || command mv -f "$out" "$final"
print -r -- "OK $final"
