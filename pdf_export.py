"""PDF export for the checklist app (reportlab, no external services)."""

import io
import re
from datetime import datetime
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

FONT_DIR = "/usr/share/fonts/truetype/dejavu"

INK = colors.HexColor("#12141a")
SOFT = colors.HexColor("#3d4351")
MUTED = colors.HexColor("#6b7280")
HAIR = colors.HexColor("#e5e7eb")
BAND = colors.HexColor("#f6f7f9")
OK = colors.HexColor("#15803d")
BAD = colors.HexColor("#b91c1c")
ACCENT = colors.HexColor("#2563eb")
OPEN = colors.HexColor("#9ca3af")

PAGE_W, PAGE_H = A4
MARGIN_X = 46
MARGIN_TOP = 44
MARGIN_BOTTOM = 52

_registered = False


def _fonts():
    global _registered
    if _registered:
        return
    pdfmetrics.registerFont(TTFont("DJ", f"{FONT_DIR}/DejaVuSans.ttf"))
    pdfmetrics.registerFont(TTFont("DJ-B", f"{FONT_DIR}/DejaVuSans-Bold.ttf"))
    pdfmetrics.registerFontFamily("DJ", normal="DJ", bold="DJ-B", italic="DJ", boldItalic="DJ-B")
    _registered = True


def _styles():
    _fonts()
    return {
        "kicker": ParagraphStyle("kicker", fontName="DJ-B", fontSize=8, leading=10, textColor=MUTED),
        "title": ParagraphStyle("title", fontName="DJ-B", fontSize=21, leading=25, textColor=INK),
        "meta": ParagraphStyle("meta", fontName="DJ", fontSize=9, leading=13, textColor=MUTED),
        "sec": ParagraphStyle("sec", fontName="DJ-B", fontSize=11.5, leading=15, textColor=INK),
        "sub": ParagraphStyle("sub", fontName="DJ-B", fontSize=9.6, leading=13, textColor=SOFT),
        "count": ParagraphStyle("count", fontName="DJ", fontSize=9, leading=13, textColor=MUTED, alignment=TA_RIGHT),
        "text": ParagraphStyle("text", fontName="DJ", fontSize=10, leading=14.5, textColor=INK),
        "textPass": ParagraphStyle("textPass", fontName="DJ", fontSize=10, leading=14.5, textColor=MUTED),
        "mark": ParagraphStyle("mark", fontName="DJ-B", fontSize=10, leading=14.5),
        "note": ParagraphStyle("note", fontName="DJ", fontSize=8.6, leading=12, textColor=MUTED),
        "side": ParagraphStyle("side", fontName="DJ", fontSize=8.4, leading=11.5, textColor=MUTED, alignment=TA_RIGHT),
        "empty": ParagraphStyle("empty", fontName="DJ", fontSize=9, leading=13, textColor=MUTED),
        "group": ParagraphStyle("group", fontName="DJ-B", fontSize=8.4, leading=11, textColor=MUTED),
    }


def _counts(items):
    passed = sum(1 for i in items if i["status"] == "pass")
    failed = sum(1 for i in items if i["status"] == "fail")
    return passed, failed, len(items)


def _mark(status, st):
    if status == "pass":
        return Paragraph('<font color="#15803d">\u2713</font>', st["mark"])
    if status == "fail":
        return Paragraph('<font color="#b91c1c">\u2717</font>', st["mark"])
    return Paragraph('<font color="#9ca3af">\u25cb</font>', st["mark"])


def _item_para(item, st):
    body = escape(item["text"] or "")
    if item["status"] == "pass":
        body = f"<strike>{body}</strike>"
        style = st["textPass"]
    else:
        style = st["text"]
    note = (item.get("note") or "").strip()
    if note:
        body += f'<br/><font size="8.6" color="#6b7280">{escape(note)}</font>'
    return Paragraph(body, style)


def _item_meta(item):
    bits = []
    n = len(item.get("attachments") or [])
    if n:
        bits.append(f"{n} file" + ("s" if n > 1 else ""))
    if item.get("kanban_task_id"):
        bits.append(item["kanban_task_id"])
    return Paragraph("<br/>".join(escape(b) for b in bits), _styles()["side"])


def _section_table(title, rows, st, width, level=0, tally=None, has_children=False, header=True):
    """Section header and its items in one table, so the header repeats on split."""
    margin = level * 18
    passed, failed, total = _counts(tally if tally is not None else rows)
    count = f"{passed}/{total}" if total else "empty"
    if failed:
        count += f' <font color="#b91c1c">· {failed} failed</font>'

    body = []
    if header:
        body.append(["", "", Paragraph(escape(title), st["sec"] if level == 0 else st["sub"]), Paragraph(count, st["count"])])
    for item in rows:
        body.append(["", _mark(item["status"], st), _item_para(item, st), _item_meta(item)])
    if header and not rows and not has_children:
        body.append(["", "", Paragraph("No items yet.", st["empty"]), ""])

    table = Table(
        body,
        colWidths=[margin, 18, width - margin - 18 - 96, 96],
        repeatRows=1 if header else 0,
        hAlign="LEFT",
    )
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 5.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5.5),
    ]
    if header:
        style += [
            ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
            ("BACKGROUND", (1, 0), (-1, 0), BAND if level == 0 else colors.HexColor("#fbfcfd")),
            ("LINEBEFORE", (1, 0), (1, 0), 2.6 if level == 0 else 1.4, ACCENT if level == 0 else colors.HexColor("#c7d2e8")),
            ("TOPPADDING", (1, 0), (-1, 0), 7),
            ("BOTTOMPADDING", (1, 0), (-1, 0), 7),
            ("LINEBELOW", (1, 0), (-1, 0), 0.5, HAIR),
        ]
    first = 1 if header else 0
    for r in range(first, len(body) - 1):
        style.append(("LINEBELOW", (1, r), (-1, r), 0.5, HAIR))
    table.setStyle(TableStyle(style))
    return table


def _group_heading(label, st, width):
    table = Table([[Paragraph(escape(label), st["group"])]], colWidths=[width], hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, HAIR),
            ]
        )
    )
    return table


def build_pdf(list_obj, generated_at=None):
    """Return PDF bytes for one list dict (shape: id, name, sections, items)."""
    st = _styles()
    tz = ZoneInfo("Asia/Jakarta")
    now = generated_at or datetime.now(tz)
    items = list_obj.get("items") or []
    sections = list_obj.get("sections") or []
    passed, failed, total_items = _counts(items)
    left = total_items - passed - failed

    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=MARGIN_X,
        rightMargin=MARGIN_X,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        title=f"Checklist — {list_obj['name']}",
        author="Checklist",
    )
    frame = Frame(MARGIN_X, MARGIN_BOTTOM, PAGE_W - 2 * MARGIN_X, PAGE_H - MARGIN_TOP - MARGIN_BOTTOM, id="body", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    def footer(canvas, _doc):
        canvas.saveState()
        y = MARGIN_BOTTOM - 22
        canvas.setStrokeColor(HAIR)
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN_X, y + 10, PAGE_W - MARGIN_X, y + 10)
        canvas.setFont("DJ", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(MARGIN_X, y, list_obj["name"][:70])
        canvas.drawRightString(PAGE_W - MARGIN_X, y, f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPage=footer)])

    avail = PAGE_W - 2 * MARGIN_X
    story = []
    story.append(Paragraph("CHECKLIST", st["kicker"]))
    story.append(Spacer(1, 4))
    story.append(Paragraph(escape(list_obj["name"]), st["title"]))
    story.append(Spacer(1, 6))
    story.append(
        Paragraph(
            f"{total_items} items · {passed} passed · {failed} failed · {left} left "
            f"· generated {now.strftime('%d %b %Y, %H:%M')} WIB",
            st["meta"],
        )
    )
    story.append(Spacer(1, 9))

    if items:
        total_n = len(items)
        seg_w = [avail * passed / total_n, avail * failed / total_n, avail * left / total_n]
        cells, widths, fills = [], [], []
        for w, col in zip(seg_w, (OK, BAD, HAIR)):
            if w <= 0:
                continue
            cells.append("")
            widths.append(w)
            fills.append(col)
        bar = Table([cells], colWidths=widths, rowHeights=[5], hAlign="LEFT")
        style = [
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]
        for idx, col in enumerate(fills):
            style.append(("BACKGROUND", (idx, 0), (idx, 0), col))
        bar.setStyle(TableStyle(style))
        story.append(bar)
        story.append(Spacer(1, 16))
    else:
        story.append(Spacer(1, 8))

    by_section = {}
    for item in items:
        by_section.setdefault(item.get("section_id"), []).append(item)

    tops = [s for s in sections if not s.get("parent_id")]
    kids = {}
    for s in sections:
        if s.get("parent_id"):
            kids.setdefault(s["parent_id"], []).append(s)

    for top in tops:
        rows = by_section.get(top["id"], [])
        child_list = kids.get(top["id"], [])
        sub_rows = [by_section.get(kid["id"], []) for kid in child_list]
        branch = rows + [r for group in sub_rows for r in group]

        parent = _section_table(top["name"], rows, st, avail, 0, tally=branch, has_children=bool(child_list))
        pairs = list(zip(child_list, sub_rows))

        if child_list and not rows:
            # Parent is only a label for its children: keep it glued to the first one.
            first = _section_table(child_list[0]["name"], sub_rows[0], st, avail, 1)
            story.append(KeepTogether([parent, Spacer(1, 8), first]))
            story.append(Spacer(1, 14))
            pairs = pairs[1:]
        else:
            story.append(KeepTogether(parent) if len(rows) <= 3 else parent)
            story.append(Spacer(1, 14))

        for kid, group in pairs:
            table = _section_table(kid["name"], group, st, avail, 1)
            story.append(KeepTogether(table) if len(group) <= 3 else table)
            story.append(Spacer(1, 10))

    loose = by_section.get(None, [])
    if loose:
        story.append(_group_heading("UNSECTIONED", st, avail))
        story.append(Spacer(1, 4))
        story.append(_section_table("", loose, st, avail, 0, header=False))
        story.append(Spacer(1, 10))

    if not tops and not loose:
        story.append(Paragraph("This list has no items yet.", st["empty"]))

    doc.build(story)
    return buf.getvalue()


def filename_for(list_obj, generated_at=None):
    tz = ZoneInfo("Asia/Jakarta")
    now = generated_at or datetime.now(tz)
    slug = re.sub(r"[^a-z0-9]+", "-", (list_obj.get("name") or "checklist").lower()).strip("-") or "checklist"
    return f"{slug}-{now.strftime('%Y-%m-%d')}.pdf"
