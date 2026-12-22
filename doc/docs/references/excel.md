# Excel

## Formatting

- Font: one family per workbook, 微软雅黑 by default. Title 14 pt bold, header row 11 pt bold, body 10 pt.
- Numbering: the first column is `序号`, centred, and a live formula, never typed values. Pick the formula by the table's shape:
  - Plain table: `=ROW()-x`, where x is the number of rows above the first data row (data on row 3 uses `=ROW()-2`). Re-check x after inserting rows above the table, and never copy a block of these rows to another position, because the offset then no longer matches.
  - Items that span merged rows, or numbering that runs on through `一、` `二、` section rows: `=MAX($A$h:A{r-1})+1`, where h is the header row. MAX skips text and the empty lower cells of a merge.
  - Numbering that restarts in each section: `=N(A{r-1})+1`, with the section numeral (`一`) typed in the 序号 cell of the section row, since text counts as 0. Don't merge 序号 cells in a table numbered this way.
  - Keep subtotal and total rows out of the numbered block. None of these renumbers a filtered view, so point this out when a table will be printed filtered.
  - Business codes share one prefix and digit width (`HT-2026-001`) and are stored as text so leading zeros survive.
- Spacing: in text cells, put one half-width space between Chinese and Latin letters or digits (`采购 AI 服务 3 项`). Add none next to full-width punctuation, before `%`, or inside codes, IDs, URLs, numeric cells and formulas.
- Values: store numbers and dates as real values, not text. Dates use `yyyy-mm-dd`. Amounts use `#,##0.00` with the same decimals throughout a column, and units go in the header (`金额（元）`). Store ID, bank account and other digit strings as text, because Excel silently corrupts digits beyond the 15th.
- Alignment: headers centred; numbers right; long text left; short categories, dates and codes centred. Vertically centre all cells.
- Structure: one title row merged across the table, then a single header row. Don't merge cells in the data area. Use thin borders, a light grey header fill, a frozen header and an autofilter; avoid decorative colour.
- Fit: size columns so nothing shows `###` or is cut off, and wrap long text with adequate row height.
- Totals: the total row is bold with a heavier top border. Add a reconciliation check when a table can be totalled two ways, such as rows against columns or detail against summary.
- Inputs: rates and other parameters live in labelled cells, not inside formulas. Use dropdown validation for fields with a fixed set of values.
- Print: A4, landscape for wide tables, fit to one page wide, repeat the header row, page numbers in the footer.

## Quotations and bills of quantities

报价单, 底价清单, 工程量清单, 增项清单, 费用清单 and 采购清单 follow the formatting rules above, plus these:

- Layout from top to bottom: title; a block for project, customer, quotation date and validity; the header row; `一、` `二、` section rows, each followed by its items and a 小计 row; then 价税合计 (sum the tax-inclusive amounts directly); then terms and notes. Each sheet holds one table. Put a second table on its own sheet, not under the first.
- Header units state the basis: `单价（元，含税）` or `单价（元，不含税）`, never a bare `单价`.
- Line amounts: `合价 = 数量 × 单价` is one formula filled down the whole column, `=ROUND(E5*F5,2)`. Rows with quantity 0 keep the formula. Never type an amount, and never type a lump sum on a section row.
- Subtotals: each 小计 is `=SUBTOTAL(9,G5:G12)`, and the grand total is `=SUBTOTAL(9,G5:G40)` over the whole block, which skips the subtotals inside it. Alternatively, total by category with `SUMIFS`. A typed figure on a section row is counted twice by the grand total.
- Omit tax rates and tax amounts on standard tax-inclusive quotes. For explicit tax breakdowns:
  - Every rate sits in its own labelled cell (`税率` `13%`) and formulas refer to it absolutely (`=G41*$C$3`).
  - Goods, installation and services often carry different rates (13%, 9%, 6%). Give each rate its own labelled cell and its own tax row, and say which items each covers.
  - Round the tax with `ROUND` at two decimals.
- Amount in words: put `人民币大写` beside 价税合计, as a formula, so it never disagrees with the figure:
  `=IF(ROUND(ABS(X)*100,0)=0,"零元整",IF(X<0,"负","")&IF(INT(ROUND(ABS(X)*100,0)/100)=0,"",TEXT(INT(ROUND(ABS(X)*100,0)/100),"[DBNum2]")&"元")&IF(MOD(INT(ROUND(ABS(X)*100,0)/10),10)=0,IF(AND(INT(ROUND(ABS(X)*100,0)/100)>0,MOD(ROUND(ABS(X)*100,0),10)>0),"零",""),TEXT(MOD(INT(ROUND(ABS(X)*100,0)/10),10),"[DBNum2]")&"角")&IF(MOD(ROUND(ABS(X)*100,0),10)=0,"整",TEXT(MOD(ROUND(ABS(X)*100,0),10),"[DBNum2]")&"分"))`
  Replace every `X` with the total cell, as a whole word, not the X inside `TEXT`. Tested in Excel, from 0.05 to 100000003. It hasn't been tested in WPS, so render it there before relying on it.
- 底价 and 报价:
  - Derive the quotation from one source: the 底价 sheet holds cost prices, and the quoted price is `=ROUND(底价×系数,0)` with the markup factor in a labelled cell. Never keep two files that are edited separately.
  - Before a quotation goes to a customer, deliver a copy that has the 底价, 成本, 进价 and 利润 sheets and columns deleted, not hidden, with values pasted over any formula that referred to them. Hidden sheets and columns are still in the file.
- Tiered versions (标准版, 增强版, 旗舰版) share one column layout, formulas and terms. Shared items take their price and parameters from one source sheet, so a price change reaches every version. After editing one version, compare the others row by row.

## Printed forms

验收单, 申请表, 审批表, 报销单, 巡检表 and similar sheets are printed and signed, not sorted or filtered. The checker treats a sheet as a form when its title names one or when a signature block follows the table, and then doesn't report merges, filters, frozen panes or repeated headers.

- Merges are fine in the header and for an item that spans rows, such as a 产品系列 cell over several products. Grouped headers use two rows: `施工单位调试记录` merged over `符合` `不符合` `说明`.
- Check boxes: use `☐` and `☑` (U+2610, U+2611) in the body font, not Wingdings letters, so they survive WPS and font changes. Render to confirm the glyph.
- Signature block, below the table in rows of its own:
  - One block per party (建设单位, 施工单位, 监理单位, 验收单位), side by side.
  - Each block holds `签字：`, `盖章：` and `日期：　　年　　月　　日`.
  - Draw lines for handwriting as bottom borders on cells, not as runs of spaces or underscores.
  - Make the rows at least 40 pt high so a seal fits.
- Print: A4, fit to one page wide and, for a one-page form, one page tall. Centre it horizontally, set the print area to the form, and keep the signature block on the same page as the table.

## Formulas

Whenever you edit a workbook, audit the formulas on every sheet, including hidden ones, and report what you found. Totals and derived values stay live formulas. Keep named ranges, validation and conditional formatting.

- Visible errors: find `#REF!`, `#N/A`, `#VALUE!`, `#DIV/0!`, `#NAME?`, `#NUM!`, `#NULL!`, `#SPILL!` and `#CALC!`, then fix the root cause. Never wrap a formula in `IFERROR` to hide a fault. Use `IFNA` or `IFERROR` only for an expected condition, with a meaningful fallback.
- Silent errors, which matter more because nothing looks wrong:
  - numbers stored as text, and stray or non-breaking spaces that break matches
  - `SUM` ranges that miss rows
  - constants hard-coded into formulas, or typed over a formula
  - one cell whose formula differs from the rest of its column
  - wrong `$` anchoring
  - `VLOOKUP` left on approximate match
  - circular references and broken external links
  - rounded display that doesn't add up, so round money explicitly with `ROUND` at the agreed step
- Judging a finding: a total, net or summary line is meant to differ from the rows it adds up. Compare a total against the other totals on its row or column, and only suggest "match the neighbours" when the cell belongs to that series.
- Newer formulas, only for a file that stays inside and opens in Excel 2021/365. A file sent to a customer keeps `INDEX`/`MATCH`, `SUMIFS` and `IFERROR`, because older Excel and some WPS versions show `#NAME?` for the others:
  - `VLOOKUP`, `HLOOKUP`, `INDEX`/`MATCH` → `XLOOKUP`
  - nested `IF` → `IFS`, `SWITCH`
  - conditional `SUMPRODUCT` → `SUMIFS`, `COUNTIFS`
  - `CONCATENATE` and long `&` chains → `TEXTJOIN`, `CONCAT`
  - legacy array formulas → `FILTER`, `UNIQUE`, `SORT`
  - repeated sub-expressions → `LET`
  - volatile `OFFSET`, `INDIRECT` → `INDEX` or table references
  - whole-column references → table references or bounded ranges
- Safe replacement: compare old and new results on every row before keeping a change. If they differ, the old formula may be wrong, so show the affected cells and values instead of deciding silently.
- Compatibility: these functions need Excel 2021/365 or a recent WPS, so state that requirement when you use one.
- Tooling: openpyxl and similar libraries write newer functions only with their prefix (`_xlfn.XLOOKUP`), and save no cached results. Recalculate with `office_convert.sh IN.xlsx OUT.xlsx`, which saves through Excel with cached values, then re-run the checker on that copy. Without Excel, set the delivered file to recalculate on open, and don't deliver a LibreOffice-resaved copy, because it can change formatting.
