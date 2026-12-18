"""把 docs/最终实验报告.md 导出为符合课程模板格式的 Word 文档。

依赖：python-docx（pip install python-docx）。
用法：python scripts/export_report_docx.py
输出：docs/最终实验报告.docx
"""

import re
from pathlib import Path

try:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor
except ImportError as exc:  # pragma: no cover
    raise SystemExit("缺少 python-docx，请先执行：pip install python-docx") from exc

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SRC = DOCS / "最终实验报告.md"
OUT = DOCS / "最终实验报告.docx"


def set_run_font(run, name="宋体", size=12, bold=None, color=None):
    run.font.name = name
    run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if color:
        run.font.color.rgb = RGBColor(*color)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), name)


def add_inline(paragraph, text, base_size=12):
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    token_re = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`)")
    for token in token_re.split(text):
        if not token:
            continue
        if token.startswith("**") and token.endswith("**"):
            run = paragraph.add_run(token[2:-2])
            set_run_font(run, "宋体", base_size, bold=True)
        elif token.startswith("`") and token.endswith("`"):
            run = paragraph.add_run(token[1:-1])
            set_run_font(run, "Consolas", max(base_size - 1, 9))
        else:
            run = paragraph.add_run(token)
            set_run_font(run, "宋体", base_size)


def join_lines(lines):
    text = ""
    for line in lines:
        part = line.strip()
        if not part:
            continue
        if text and text[-1].isascii() and text[-1].isalnum() and part[0].isascii() and part[0].isalnum():
            text += " " + part
        else:
            text += part
    return text


def add_table(doc, rows):
    header = [c.strip() for c in rows[0].strip().strip("|").split("|")]
    body = []
    for line in rows[2:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        body.append(cells)
    table = doc.add_table(rows=1, cols=len(header))
    table.style = "Table Grid"
    for i, cell_text in enumerate(header):
        cell = table.rows[0].cells[i]
        cell.text = ""
        add_inline(cell.paragraphs[0], cell_text, base_size=10.5)
        for run in cell.paragraphs[0].runs:
            run.bold = True
    for cells in body:
        row = table.add_row().cells
        for i in range(len(header)):
            value = cells[i] if i < len(cells) else ""
            row[i].text = ""
            add_inline(row[i].paragraphs[0], value, base_size=10.5)
    doc.add_paragraph()


def build():
    text = SRC.read_text(encoding="utf-8")
    lines = text.splitlines()
    doc = Document()

    section = doc.sections[0]
    section.top_margin = Inches(1)
    section.bottom_margin = Inches(1)
    section.left_margin = Inches(1.1)
    section.right_margin = Inches(1.1)

    normal = doc.styles["Normal"]
    normal.font.name = "宋体"
    normal.font.size = Pt(12)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    normal.paragraph_format.line_spacing = 1.5
    normal.paragraph_format.space_after = Pt(6)

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            i += 1
            code_lines = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            for code in code_lines:
                p = doc.add_paragraph()
                p.paragraph_format.line_spacing = 1.0
                p.paragraph_format.space_after = Pt(0)
                run = p.add_run(code)
                set_run_font(run, "Consolas", 9)
            doc.add_paragraph()
            i += 1
            continue

        if stripped.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[i + 1]):
            table_rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table_rows.append(lines[i])
                i += 1
            add_table(doc, table_rows)
            continue

        image_match = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", stripped)
        if image_match:
            image_path = (DOCS / image_match.group(2)).resolve()
            if image_path.is_file():
                doc.add_picture(str(image_path), width=Inches(6.2))
                cap = doc.add_paragraph()
                cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                set_run_font(cap.add_run(image_match.group(1) or "图"), "宋体", 10.5)
            i += 1
            continue

        if stripped.startswith("# "):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            set_run_font(p.add_run(stripped[2:].strip()), "黑体", 20, bold=True)
            i += 1
            continue
        if stripped.startswith("## "):
            p = doc.add_paragraph()
            set_run_font(p.add_run(stripped[3:].strip()), "黑体", 16, bold=True)
            i += 1
            continue
        if stripped.startswith("### "):
            p = doc.add_paragraph()
            set_run_font(p.add_run(stripped[4:].strip()), "黑体", 14, bold=True)
            i += 1
            continue
        if stripped.startswith("#### "):
            p = doc.add_paragraph()
            set_run_font(p.add_run(stripped[5:].strip()), "黑体", 12, bold=True)
            i += 1
            continue

        if stripped.startswith(">"):
            quote_lines = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip()[1:].strip())
                i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.2)
            add_inline(p, join_lines(quote_lines), base_size=10.5)
            for run in p.runs:
                run.italic = True
                run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            continue

        if re.match(r"^[-*]\s+", stripped):
            while i < len(lines) and re.match(r"^\s*[-*]\s+", lines[i]):
                item = re.sub(r"^\s*[-*]\s+", "", lines[i])
                p = doc.add_paragraph(style="List Bullet")
                add_inline(p, item)
                i += 1
            continue

        if re.match(r"^\d+\.\s+", stripped):
            while i < len(lines) and re.match(r"^\s*\d+\.\s+", lines[i]):
                item = re.sub(r"^\s*\d+\.\s+", "", lines[i])
                p = doc.add_paragraph(style="List Number")
                add_inline(p, item)
                i += 1
            continue

        if not stripped:
            i += 1
            continue

        para_lines = []
        while (i < len(lines) and lines[i].strip()
               and not lines[i].strip().startswith(("#", "|", "```", ">", "- ", "* ", "!["))):
            para_lines.append(lines[i])
            i += 1
        p = doc.add_paragraph()
        add_inline(p, join_lines(para_lines))

    doc.save(OUT)
    print(f"已生成 {OUT}")


if __name__ == "__main__":
    build()
