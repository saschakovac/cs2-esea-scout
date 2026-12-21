from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

NAVY = RGBColor(0x1E, 0x29, 0x3B)
ACCENT = RGBColor(0x0F, 0x4C, 0x81)
MUTED = RGBColor(0x47, 0x55, 0x69)
DARK_TEXT = RGBColor(0x11, 0x18, 0x27)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)

INLINE_TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`|\[[^\]]+\]\([^)]+\))")


def _set_cell_shading(cell, hex_color: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_table_borders(table) -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="94A3B8"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        '<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="none"/>'
        "</w:tblBorders>"
    )
    tblPr.append(borders)


def _add_inline_runs(para, text: str, *, base_size: int = 10, base_color: RGBColor = DARK_TEXT, force_bold: bool = False) -> None:
    pos = 0
    for m in INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            r = para.add_run(text[pos : m.start()])
            r.font.name = "Calibri"
            r.font.size = Pt(base_size)
            r.font.color.rgb = base_color
            if force_bold:
                r.bold = True

        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            r = para.add_run(tok[2:-2])
            r.font.name = "Calibri"
            r.font.size = Pt(base_size)
            r.font.color.rgb = base_color
            r.bold = True
        elif tok.startswith("*") and tok.endswith("*"):
            r = para.add_run(tok[1:-1])
            r.font.name = "Calibri"
            r.font.size = Pt(base_size)
            r.font.color.rgb = base_color
            r.italic = True
            if force_bold:
                r.bold = True
        elif tok.startswith("`") and tok.endswith("`"):
            r = para.add_run(tok[1:-1])
            r.font.name = "Consolas"
            r.font.size = Pt(max(base_size - 1, 8))
            r.font.color.rgb = ACCENT
            if force_bold:
                r.bold = True
        elif tok.startswith("["):
            label = tok[1 : tok.index("]")]
            r = para.add_run(label)
            r.font.name = "Calibri"
            r.font.size = Pt(base_size)
            r.font.color.rgb = ACCENT
            r.underline = True
        pos = m.end()

    if pos < len(text):
        r = para.add_run(text[pos:])
        r.font.name = "Calibri"
        r.font.size = Pt(base_size)
        r.font.color.rgb = base_color
        if force_bold:
            r.bold = True


def _add_hr(doc: Document) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(6)
    pPr = p._p.get_or_add_pPr()
    pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="1" w:color="CBD5E1"/></w:pBdr>')
    pPr.append(pBdr)


def _render_table(doc: Document, table_lines: list[str]) -> None:
    rows: list[list[str]] = []
    for idx, ln in enumerate(table_lines):
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if idx == 1 and all(re.fullmatch(r":?-+:?", c) for c in cells if c):
            continue
        rows.append(cells)
    if not rows:
        return

    ncols = max(len(r) for r in rows)
    tbl = doc.add_table(rows=len(rows), cols=ncols)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl)

    for r_idx, row_vals in enumerate(rows):
        is_hdr = r_idx == 0
        bg = "1E293B" if is_hdr else ("F8FAFC" if r_idx % 2 == 1 else "FFFFFF")
        for c_idx in range(ncols):
            cell = tbl.cell(r_idx, c_idx)
            _set_cell_shading(cell, bg)
            _set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            val = row_vals[c_idx] if c_idx < len(row_vals) else ""
            _add_inline_runs(
                p,
                val,
                base_size=9,
                base_color=WHITE if is_hdr else DARK_TEXT,
                force_bold=is_hdr,
            )

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(4)


def markdown_to_docx(
    md_path: Path,
    docx_path: Path | None = None,
    *,
    embed_radars: list[Path] | None = None,
) -> Path:
    md_path = Path(md_path)
    docx_path = Path(docx_path) if docx_path else md_path.with_suffix(".docx")
    text = md_path.read_text(encoding="utf-8")

    doc = Document()
    for sec in doc.sections:
        sec.top_margin = Inches(0.6)
        sec.bottom_margin = Inches(0.6)
        sec.left_margin = Inches(0.65)
        sec.right_margin = Inches(0.65)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10)
    normal.font.color.rgb = DARK_TEXT

    lines = text.splitlines()
    i = 0
    embedded_seen: set[Path] = set()

    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()

        if not stripped:
            i += 1
            continue

        # Markdown Table
        if stripped.startswith("|") and "|" in stripped[1:]:
            t_lines = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                t_lines.append(lines[i])
                i += 1
            _render_table(doc, t_lines)
            continue

        # Horizontal Rule
        if stripped in ("---", "***", "___"):
            _add_hr(doc)
            i += 1
            continue

        # Headings (#, ##, ###, ####)
        hm = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            htext = hm.group(2).strip()
            p = doc.add_paragraph()
            p.paragraph_format.keep_with_next = True
            sizes = {1: 18, 2: 14, 3: 11.5, 4: 10.5}
            p.paragraph_format.space_before = Pt(12 if lvl <= 2 else 8)
            p.paragraph_format.space_after = Pt(4)
            _add_inline_runs(
                p,
                htext,
                base_size=sizes[lvl],
                base_color=NAVY if lvl <= 2 else ACCENT,
                force_bold=True,
            )
            i += 1
            continue

        # Standalone italic section subheaders (Drive template style: *Overall*, *A site*, *Pistol Rounds (CT)*)
        if re.fullmatch(r"\*[^*]+\*", stripped):
            p = doc.add_paragraph()
            p.paragraph_format.keep_with_next = True
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.space_after = Pt(2)
            r = p.add_run(stripped[1:-1])
            r.font.name = "Calibri"
            r.font.size = Pt(11)
            r.font.color.rgb = ACCENT
            r.bold = True
            r.italic = True
            i += 1
            continue

        # Bullet items (* or - with optional indentation)
        bm = re.match(r"^(\s*)[*-]\s+(.*)$", raw)
        if bm:
            indent_spaces = len(bm.group(1))
            btext = bm.group(2).strip()
            style_name = "List Bullet 2" if indent_spaces >= 2 else "List Bullet"
            p = doc.add_paragraph(style=style_name)
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(2)
            _add_inline_runs(p, btext, base_size=10)

            # Check if this bullet links to a local radar PNG so we can embed it right below
            for link_m in re.finditer(r"\(([^)]+\.png)\)", btext, re.IGNORECASE):
                candidate = link_m.group(1).replace("file:///", "")
                cpath = Path(candidate) if Path(candidate).is_absolute() else (md_path.parent / candidate)
                if cpath.exists() and cpath not in embedded_seen:
                    embedded_seen.add(cpath)
                    ip = doc.add_paragraph()
                    ip.paragraph_format.space_before = Pt(4)
                    ip.paragraph_format.space_after = Pt(6)
                    ip.add_run().add_picture(str(cpath), width=Inches(7.1))
            i += 1
            continue

        # Regular paragraph (including template titles like **CT positions**, **Dude Picks - Cache**)
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(3)
        p.paragraph_format.space_after = Pt(3)
        is_section_title = stripped in ("**CT positions**", "**T positions**") or stripped.endswith("(AWPer)**")
        if is_section_title:
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.keep_with_next = True
        _add_inline_runs(
            p,
            stripped,
            base_size=13 if i == 0 else (11.5 if is_section_title else 10),
            base_color=NAVY if (i == 0 or is_section_title) else DARK_TEXT,
        )
        i += 1

    # Embed any explicitly requested radar images not already embedded inline
    if embed_radars:
        new_radars = [r for r in embed_radars if Path(r).exists() and Path(r) not in embedded_seen]
        if new_radars:
            _add_hr(doc)
            hp = doc.add_paragraph()
            hp.paragraph_format.keep_with_next = True
            _add_inline_runs(hp, "2D Tactical Radar Boards", base_size=13, base_color=NAVY, force_bold=True)
            for rpath in new_radars:
                cp = doc.add_paragraph()
                cp.paragraph_format.space_before = Pt(4)
                cp.paragraph_format.space_after = Pt(2)
                _add_inline_runs(cp, Path(rpath).stem.replace("_", " "), base_size=10, base_color=MUTED, force_bold=True)
                ip = doc.add_paragraph()
                ip.add_run().add_picture(str(rpath), width=Inches(7.1))

    docx_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(docx_path)
    return docx_path
