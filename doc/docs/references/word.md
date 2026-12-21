# Word

- Structure: use real styles rather than direct formatting, and Word's multilevel lists bound to styles rather than typed numbers. Page numbers, tables of contents and cross-references are fields.
- Fonts: set East Asian and Latin fonts separately, with Times New Roman for Latin text and digits. Enable automatic CJK-Latin spacing (`autoSpaceDE`, `autoSpaceDN`) instead of typing spaces.
- Page: A4 unless the template says otherwise. Justify body text with a two-character first-line indent. Keep headings with the next paragraph, repeat table header rows across pages, and don't let rows split.
- Revisions: preserve existing tracked changes and comments. When editing the wording of a contract under review, use tracked changes.

## Contracts and agreements

Build every contract from a template in the library (`doc show 购销合同`, 项目合同, 服务合同), or the user's own, so all contracts share the same cover, header, footer and styles. To change the layout edit `scripts/build_contract_template.py`, the clauses `scripts/contract_clauses.py`, rebuild, and run `scripts/test_contract_fonts.py`.

- Cover: its own section with title in 黑体 二号, contract number, 甲方, 乙方, signing date and place. It has no header, footer or page number, and body page numbering restarts at 1.
- Header: from the first body page, contract name on the left, contract number on the right, thin rule beneath.
- Single entry: contract name, number, parties, address, contact, date and amount are content controls bound to one custom XML data store, so one entry updates the cover, header and signature block.
- Named styles: every paragraph uses a template style (封面标题, 条, 款, 项, 合同正文, 表格文字, 附件标题, 签署栏). No manual overrides.
- One-step font change: fonts are set only in the theme font scheme (headings 黑体, body 宋体, Latin Times New Roman), and styles reference theme fonts, with no font on any run. Changing the theme font under 设计 → 字体 → 自定义字体 then changes the whole document.
- Stable layout under font changes: use exact line spacing (正文 22 pt), no document-grid snapping, fixed table widths, and section breaks or pagination settings rather than blank lines. Use fixed values for list indents, because Word misreads character-unit hanging indents on list levels. Chinese fonts are full-width, so swapping them doesn't move text; a much wider Latin font can rewrap a line with long numbers. Give images their own single-spaced style so exact spacing doesn't clip them.
- Font-change test: on every template you build, swap the theme fonts, re-render, and confirm that numbering, styles, tables and the signature page hold. Report anything that shifts.
- Body: 宋体 小四, with parties block (甲方, 乙方, with 统一社会信用代码, address and contact) on the first body page; margins 2.54 cm top and bottom, 3.17 cm left and right.
- Numbering: one scheme throughout, `第一条` → `1.1` → `（1）`. After inserting or removing clauses, check that every `第X条` cross-reference and attachment number still points to the right place. References are `REF` fields: Word updates them on PDF export, and `Cmd+A` then `F9` updates them on screen.
- Consistency: use each defined term identically throughout. Give amounts in both forms (`人民币壹拾万元整（¥100,000.00）`) and dates as `YYYY年M月D日`.
- Blanks: a fill-in field is `【提示】` in the 填空 underline style, and a choice is `【选项一／选项二】`. Before delivery, every blank is filled and every choice is cut down to the one kept; flag any that remain.
- Signing: keep the signature block whole with enough room for seals (签字, 盖章, 日期), with each party's name on its own line so long names don't wrap. Never leave it alone on a page without a marker: end the body with `（以下无正文）` and head a separate page with `（本页无正文，为《合同名称》之签署页）`.
- Footer: `第 X 页 共 Y 页`, using `PAGE` and `SECTIONPAGES` fields, so the cover isn't counted.
- Attachments: number them `附件一`, `附件二` in the 附件标题 style, and check that every attachment mentioned in the body exists.
- Printing: when the contract will be bound or printed double-sided, use a gutter or mirrored margins, and leave room at the outer edge for 骑缝章.
- `doc check FILE --profile contract` checks part of this: 大写 amounts against the figure beside them, 第N条 numbers that skip or repeat, a party named two ways, and dates written in more than one style (the amount and date checks run on every profile). It reads typed text only, so numbering from styles and names inside bound fields are not compared.
- It also reviews the content, each finding with what it rests on (依据): wording for every term 民法典第四百七十条 lists (`MISSING_TERM`); for a supply, installation or works contract, acceptance, warranty period and payment schedule (`MISSING_WORKS_TERM`, 合同示范文本); a clause that excludes or limits liability, or bears heavily on the other side (giving up a right, a cap on damages, a contract that renews itself), without bold or underline, which 民法典第四百九十六条 requires be brought to the other side's attention (`FORMAT_CLAUSE_NOTICE`; force majeure clauses are left out, as the law excuses it, 第五百九十条); and a place to sign or seal (`NO_SIGNATURE_BLOCK`). These are review items found by wording, not legal advice. The layout rules (cover section, theme fonts, page fields, line spacing) are this skill's contract template, a company convention rather than a national standard; the output says so.
- Review checks, reported in your reply and not as legal advice: uppercase and numeric amounts agree; party names are identical throughout and match the full registered name; tax-inclusive or tax-exclusive and the rate are stated; dates and periods don't conflict; and the elements in 民法典第四百七十条 are present (当事人, 标的, 数量, 质量, 价款或报酬, 履行期限地点方式, 违约责任, 解决争议方法).
- External delivery: offer to clear author metadata, comments and revisions before a contract goes outside, and do so only once confirmed.

The clause wording in the template is a layout sample and has had no legal review.

## Proposals, plans and manuals

方案书, 实施方案, 施工计划, 操作手册 and 说明文档 follow these rules. Check them with `doc check FILE --profile report`.

- Tidy an existing one with `doc restyle IN.docx OUT.docx`, then render and compare pages.
  - It sorts paragraphs into heading, body, table, picture and caption roles, removes direct fonts, sizes and spacing, and applies one style set with theme fonts.
  - It keeps bold, italic and underline, and stops if any text would change.
  - It leaves typed numbers typed and lists them. Converting them to list numbering is a separate edit.
- Structure:
  - Cover, then a TOC field, then the body.
  - Headings use 标题 1-4 (`一、` → `（一）` → `1.` → `（1）` for Chinese documents, `1` → `1.1` → `1.1.1` for technical ones), never bold body text. Use one scheme throughout.
  - Update the TOC before delivery. Word does this when exporting a PDF.
- Body: 宋体 小四, 1.5 line spacing, first-line indent of two characters, justified. Headings 黑体, 三号 / 四号 / 小四.
- Pictures and screenshots:
  - Each picture sits in its own centred 图片 paragraph with single line spacing, so the line height can't clip it.
  - Keep every picture inside the text width. Size screenshots in a manual to one or two consistent widths, such as the full text width for a desktop screen and 6 cm for a phone screen.
  - Number captions `图 1`, `图 2` (or `图 3-1` by chapter) in the 题注 style, under the picture. Number table captions `表 1` above the table. Refer to them in the text by number.
- Tables: header row repeated and centred, fixed width within the text area, 表格文字 style at 五号 with single line spacing.
- Customer variants: a 方案书 reused for another customer is copied from the latest version. Replace every customer name, address, scale and date. Search the copy for the previous customer's name before delivery, and list in your reply any that remain.

## Forms and acceptance sheets

验收单, 委托书, 申请表 and 备案表 in Word are one table on a fixed page.

- Build the form as one table with fixed column widths (`w:tblLayout w:type="fixed"`), not tab stops or spaces. Label cells use the table text style. Fill-in cells stay empty, with a bottom border where a line is needed.
- Check boxes are `☐` and `☑` in the body font. Mark the chosen box with `☑` rather than drawing over it.
- Signature and seal cells are at least 2.5 cm high. `日期：　　年　　月　　日` uses full-width spaces (U+3000), because these are blanks for handwriting, not layout.
- Keep a one-page form on one page: allow no row to break across pages, and check the render.
- When filling in a government or customer form, keep its layout exactly and only add the content. Its formatting is the template.
- The generic forms in `doc/data/templates/` follow these rules: one fixed table on A4 with 2 cm margins, labels in the 表格标签 style, every row as wide as the text, a repeated header row on item lists, and signature cells 3 cm high with the date line. Build a new one as a spec in `scripts/build_forms.py`, not by hand.
- To turn an Excel 验收单 or 验收清单 into Word, run `doc form IN.xlsx [OUT.docx]`; without OUT it writes IN.docx, or IN_验收单.docx with `--acceptance`, next to the list. It keeps the text, merges and fonts, repeats the header, and gives each party in the signature block an equal cell, which Excel can't do because the block shares the table's columns. A sheet set to print on one page is fitted by narrowing the top and bottom margins and then shrinking table type, down to 7 pt. Render the result with `office_convert.sh` and check it fits; the fit is an estimate. `=ROW()-n` numbering becomes fixed numbers, so say so when the list may still change.
- A plain item list without check columns or a signature block becomes an acceptance form with `--acceptance equipment` (施工单位调试记录, 检测、验收结果, 文件资料; 建设, 施工, 检测验收单位 sign) or `--acceptance software` (乙方调试记录, 甲方验收结果, 交付资料, a 整体验收结论 row; 甲方 and 乙方 sign). Use `--columns` to keep only the columns wanted, as a range (`A:G`) or a list (`A,B,F,H,J,O`), e.g. to leave out prices and notes, `--parties` when other parties sign, and `--title` when the list's title plus 验收 reads badly. Rows of totals (总计, 小计, 其中：…, 税额) are left out. Quotation details above the header (报价单位, 报价日期) are kept verbatim, so point them out.
- `--columns` also takes header names: `序号,名称,规格,数量`. A name finds the column under that header or under another common name for the same field (名称 finds 产品名称 or 设备名称, 规格 finds 规格型号 or 技术参数); the script stops and lists the header when a name matches nothing or more than one column.
- A list with no title row is titled from its file name: `黄埔海关采购清单_20261116.xlsx` becomes 黄埔海关设备验收清单. Say so, and offer `--title`.
- When the user has a Word form to follow, such as an earlier acceptance form, fill it with `--template FORM.docx`. Its title, header, check columns and signature block stay; the list's items replace the template's, matched to its columns by header name, with 序号 renumbered, totals left out and a section row as one merged row. Template columns the list lacks stay empty and are reported. A title made from the file name says 软件 when the form is a software one (乙方调试记录, 甲方验收结果). Render the result, because a long list can run onto a second page.
- Without `--acceptance` or `--template`, a plain list is copied as it is, prices included, and the script prints a note; use one of them for an acceptance form.

## Announcements and official notices

Build from `doc/data/templates/行政/通知.dotx`. It follows GB/T 9704-2012 conventions, which bind Party and government bodies and which other organisations may adopt, so a house template wins for a company announcement. Don't add a red letterhead, 份号, 密级 or 版记 unless the user asks for formal issuance and supplies the content.

- Page: margins 37 mm top, 35 mm bottom, 28 mm left, 26 mm right, for a 156 mm × 225 mm text area, with about 22 lines of 28 characters per page.
- Fonts: title in 方正小标宋简体 二号, centred; body in 仿宋 三号 at a fixed line spacing of about 29 pt. If 方正小标宋 isn't installed on the recipient's machine, Word substitutes another font, so say so.
- Heading levels, all 三号 and auto-numbered: `一、` in 黑体, `（一）` in 楷体, `1.` and `（1）` in 仿宋.
- Font changes: 黑体 and 仿宋 come from the theme font scheme. 小标宋 and 楷体 have no theme slot, so change them once in the 公文标题 and 二级标题 styles.
- Sign-off: issuing organisation, then date in Arabic numerals without leading zeros (`2026年11月5日`), right-aligned with room for a seal.
- Page numbers: 四号 宋体 as `— 1 —`, odd pages right and even pages left, each indented one character. A plain notice printed single-sided can centre them if the user prefers.
