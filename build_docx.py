from pathlib import Path
import re

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(r"C:\Users\Данил\Desktop\lcaude\drom")
SOURCE = ROOT / "create_chapter.js"
OUTPUT = ROOT / "Глава_1_Проверка_рисков_перед_покупкой_авто.docx"

text = SOURCE.read_text(encoding="utf-8")
items = []
in_array = False
array_values = []
for raw_line in text.splitlines():
    line = raw_line.strip()
    if in_array:
        if line.startswith("].forEach"):
            numbered = "listItem(`${i + 1}.`, text)" in line
            for index, value in enumerate(array_values, 1):
                items.append(("list", f"{index}." if numbered else "—", value, None))
            in_array = False
            array_values = []
        else:
            match = re.search(r"T`(.*?)`", line)
            if match:
                array_values.append(match.group(1))
        continue
    if line == "[":
        in_array = True
        array_values = []
        continue
    match = re.match(r'children\.push\(heading\("(.*?)", (\d)\)\);', line)
    if match:
        items.append(("heading", match.group(1), int(match.group(2)), None))
        continue
    match = re.match(r"children\.push\(bodyWithNote\(T`(.*?)`, (\d+)\)\);", line)
    if match:
        items.append(("note", match.group(1), int(match.group(2)), "."))
        continue
    match = re.match(r"children\.push\(body\(T`(.*?)`\)\);", line)
    if match:
        items.append(("body", match.group(1), None, None))
        continue
    match = re.match(r"children\.push\(formula\(T`(.*?)`\)\);", line)
    if match:
        items.append(("formula", match.group(1), None, None))
        continue
    match = re.match(r'children\.push\(listItem\("(.*?)", T`(.*?)`\)\);', line)
    if match:
        items.append(("list", match.group(1), match.group(2), None))
        continue

footnotes = {
    int(match.group(1)): match.group(2)
    for match in re.finditer(r'(\d): \{ children: \[para\(run\(T`(.*?)`, \{ size: 20 \}\)', text)
}

if not items or len(footnotes) != 4:
    raise RuntimeError(f"Source parsing failed: {len(items)} items, {len(footnotes)} sources")


def set_run_font(run, size=14, bold=None, italic=None):
    run.font.name = "Times New Roman"
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Times New Roman")
    run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic


def set_paragraph_format(paragraph, first_line=True):
    fmt = paragraph.paragraph_format
    fmt.line_spacing = 1.5
    fmt.space_after = Pt(6)
    fmt.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    fmt.widow_control = True
    if first_line:
        fmt.first_line_indent = Cm(1.25)


def add_page_number(paragraph):
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = paragraph.add_run()
    set_run_font(run, 12)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    number = OxmlElement("w:t")
    number.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instr, separate, number, end])


doc = Document()
section = doc.sections[0]
section.page_width = Cm(21)
section.page_height = Cm(29.7)
section.left_margin = Cm(3)
section.right_margin = Cm(1.5)
section.top_margin = Cm(2)
section.bottom_margin = Cm(2)
section.header_distance = Cm(0.8)
section.footer_distance = Cm(0.8)

normal = doc.styles["Normal"]
normal.font.name = "Times New Roman"
normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
normal.font.size = Pt(14)
normal.paragraph_format.line_spacing = 1.5
normal.paragraph_format.space_after = Pt(6)
lang = OxmlElement("w:lang")
lang.set(qn("w:val"), "ru-RU")
normal._element.rPr.append(lang)

for style_name in ("Heading 1", "Heading 2", "Heading 3"):
    style = doc.styles[style_name]
    style.font.name = "Times New Roman"
    style._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    style.font.size = Pt(14)
    style.font.bold = True
    style.font.color.rgb = RGBColor(0, 0, 0)
    style.paragraph_format.line_spacing = 1.5
    style.paragraph_format.space_before = Pt(12)
    style.paragraph_format.space_after = Pt(8)
    style.paragraph_format.keep_with_next = True

header_p = section.header.paragraphs[0]
header_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
header_run = header_p.add_run("Проверка рисков перед покупкой авто")
set_run_font(header_run, 10, italic=True)
header_run.font.color.rgb = RGBColor(102, 102, 102)
add_page_number(section.footer.paragraphs[0])

for kind, value, extra, suffix in items:
    if kind == "heading":
        p = doc.add_paragraph(style=f"Heading {extra}")
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER if extra == 1 else WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = Pt(0 if extra == 1 else 12)
        p.paragraph_format.first_line_indent = Cm(0)
        set_run_font(p.add_run(value), 14, bold=True)
    elif kind == "body":
        p = doc.add_paragraph()
        set_paragraph_format(p)
        set_run_font(p.add_run(value))
    elif kind == "note":
        p = doc.add_paragraph()
        set_paragraph_format(p)
        set_run_font(p.add_run(value))
        note_run = p.add_run(str(extra))
        set_run_font(note_run, 10)
        note_run.font.superscript = True
        set_run_font(p.add_run(suffix or ""))
    elif kind == "formula":
        p = doc.add_paragraph()
        set_paragraph_format(p, first_line=False)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(6)
        set_run_font(p.add_run(value), italic=True)
    elif kind == "list":
        p = doc.add_paragraph()
        set_paragraph_format(p, first_line=False)
        p.paragraph_format.left_indent = Cm(1.25)
        p.paragraph_format.first_line_indent = Cm(-0.75)
        p.paragraph_format.space_after = Pt(4)
        set_run_font(p.add_run(f"{value} {extra}"))

p = doc.add_paragraph()
p.paragraph_format.space_before = Pt(16)
p.paragraph_format.space_after = Pt(8)
p.paragraph_format.keep_with_next = True
set_run_font(p.add_run("Источники"), 14, bold=True)
for number, source in sorted(footnotes.items()):
    p = doc.add_paragraph()
    set_paragraph_format(p, first_line=False)
    p.paragraph_format.left_indent = Cm(0.75)
    p.paragraph_format.first_line_indent = Cm(-0.75)
    p.paragraph_format.line_spacing = 1.0
    p.paragraph_format.space_after = Pt(6)
    set_run_font(p.add_run(f"{number}. {source}"), 10)

props = doc.core_properties
props.title = "Глава 1. Анализ предметной области — Проверка рисков перед покупкой авто"
props.subject = "Определение рейтинга продавца автомобиля по результатам проверки нескольких ресурсов"
props.language = "ru-RU"
doc.save(OUTPUT)
print(f"Created {OUTPUT}")
print(f"Content items: {len(items)}; sources: {len(footnotes)}")
