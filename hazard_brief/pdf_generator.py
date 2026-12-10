"""Maritime incident-log PDF for the civic hazard brief."""

from __future__ import annotations

from io import BytesIO
from typing import Any, Dict, List
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

PAPER = colors.HexColor("#F4F1EA")
INK = colors.HexColor("#101010")
ORANGE = colors.HexColor("#FF4500")
RULE = colors.HexColor("#B4AC9D")
MUTED = colors.HexColor("#5A554D")

PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN = 15 * mm
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN

LEVEL_COLOURS = {
    "severe": ORANGE,
    "high": ORANGE,
    "moderate": INK,
    "low": MUTED,
}


def _styles() -> Dict[str, ParagraphStyle]:
    return {
        "title": ParagraphStyle(
            "title", fontName="Helvetica-Bold", fontSize=15, leading=17, textColor=INK
        ),
        "kicker": ParagraphStyle(
            "kicker", fontName="Courier-Bold", fontSize=7.2, leading=9.4, textColor=MUTED
        ),
        "section": ParagraphStyle(
            "section",
            fontName="Courier-Bold",
            fontSize=7.6,
            leading=9.6,
            textColor=INK,
            spaceBefore=8,
            spaceAfter=3,
        ),
        "cell": ParagraphStyle("cell", fontName="Courier", fontSize=7.2, leading=9.2, textColor=INK),
        "cell_bold": ParagraphStyle(
            "cell_bold", fontName="Courier-Bold", fontSize=7.2, leading=9.2, textColor=INK
        ),
        "head_cell": ParagraphStyle(
            "head_cell", fontName="Courier-Bold", fontSize=6.6, leading=8.4, textColor=MUTED
        ),
        "note": ParagraphStyle("note", fontName="Helvetica", fontSize=7.4, leading=10, textColor=MUTED),
    }


def _p(text: Any, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape("" if text is None else str(text)), style)


def _table(rows: List[List[Paragraph]], widths: List[float], header: bool = True) -> Table:
    table = Table(rows, colWidths=widths, hAlign="LEFT")
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE),
        ("BOX", (0, 0), (-1, -1), 0.6, INK),
    ]
    if header:
        commands.append(("LINEBELOW", (0, 0), (-1, 0), 0.9, INK))
    table.setStyle(TableStyle(commands))
    return table


def _decorate(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFillColor(PAPER)
    canvas.rect(0, 0, PAGE_WIDTH, PAGE_HEIGHT, stroke=0, fill=1)
    canvas.setStrokeColor(INK)
    canvas.setLineWidth(0.8)
    canvas.rect(MARGIN - 4, MARGIN - 4, CONTENT_WIDTH + 8, PAGE_HEIGHT - 2 * MARGIN + 8, stroke=1, fill=0)
    canvas.setLineWidth(0.3)
    canvas.setStrokeColor(RULE)
    for offset in (6, 9):
        canvas.line(MARGIN - 4 + offset, MARGIN - 4, MARGIN - 4 + offset, PAGE_HEIGHT - MARGIN + 4)
    canvas.setFillColor(MUTED)
    canvas.setFont("Courier", 6.4)
    canvas.drawString(MARGIN, MARGIN - 14, "KOCHI PORT CONTROL / MARITIME INCIDENT LOG / FOR OFFICIAL CIVIC USE")
    canvas.drawRightString(PAGE_WIDTH - MARGIN, MARGIN - 14, "PAGE 1 OF 1")
    canvas.restoreState()


def build_pdf(context: Dict[str, Any]) -> bytes:
    """Render a single-page A4 incident log. Returns the PDF bytes."""
    styles = _styles()
    tide = context.get("tide", {})
    rainfall = context.get("rainfall", {})
    summary = context.get("summary", {})
    hazards = context.get("hazards", [])[:8]
    transit = context.get("transit", {})
    ksrtc = transit.get("ksrtc", {}).get("departures", [])[:2]
    metro = transit.get("watermetro", {}).get("departures", [])[:2]

    buffer = BytesIO()
    doc = BaseDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=MARGIN,
        bottomMargin=MARGIN + 8,
        title="Kochi Monsoon Hazard Brief",
        author="Kochi Port Control",
        subject="Monsoon surge commute advisory",
    )
    frame = Frame(MARGIN, MARGIN + 6, CONTENT_WIDTH, PAGE_HEIGHT - 2 * MARGIN - 6, id="log")
    doc.addPageTemplates([PageTemplate(id="log", frames=[frame], onPage=_decorate)])

    story: List[Any] = []

    story.append(_p("MARITIME INCIDENT LOG", styles["title"]))
    story.append(Spacer(1, 1))
    story.append(
        _p(
            f"BRIEF {context.get('brief_no', 'KCH-00000000-0000')}   ISSUED {context.get('issued_at', '')}"
            f"   STATION COCHIN PORT / ERNAKULAM",
            styles["kicker"],
        )
    )
    story.append(Spacer(1, 2))
    story.append(_p("MONSOON SURGE COMMUTE ADVISORY", styles["section"]))

    reading_rows = [
        [
            _p("TIDE LEVEL", styles["head_cell"]),
            _p("24H RAINFALL", styles["head_cell"]),
            _p("INTENSITY", styles["head_cell"]),
            _p("SURGE CLASS", styles["head_cell"]),
        ],
        [
            _p(f"{float(tide.get('water_level_m', 0.0)):+.2f} m", styles["cell_bold"]),
            _p(f"{float(rainfall.get('rainfall_24h_mm', 0.0)):.1f} mm", styles["cell"]),
            _p(f"{float(rainfall.get('intensity_mm_per_hr', 0.0)):.1f} mm/hr", styles["cell"]),
            _p(str(summary.get("level", "low")).upper(), styles["cell_bold"]),
        ],
    ]
    story.append(_table(reading_rows, [CONTENT_WIDTH * 0.22, CONTENT_WIDTH * 0.26, CONTENT_WIDTH * 0.26, CONTENT_WIDTH * 0.26]))

    story.append(_p("ROUTE DECISION", styles["section"]))
    route_rows = [
        [_p("FIELD", styles["head_cell"]), _p("VALUE", styles["head_cell"])],
        [_p("ORIGIN", styles["cell"]), _p(str(context.get("origin", "")).upper(), styles["cell_bold"])],
        [_p("DESTINATION", styles["cell"]), _p(str(context.get("destination", "")).upper(), styles["cell_bold"])],
        [_p("ADVISED CORRIDOR", styles["cell"]), _p(" > ".join(summary.get("path", [])).upper(), styles["cell"])],
        [_p("ADVISORY", styles["cell"]), _p(str(summary.get("advisory", "")), styles["cell_bold"])],
        [
            _p("JOURNEY TIME", styles["cell"]),
            _p(
                f"{summary.get('route_minutes', 0)} min advised / {summary.get('direct_minutes', 0)} min direct"
                f" ({summary.get('detour_minutes', 0)} min detour)",
                styles["cell"],
            ),
        ],
        [
            _p("FLOODED / AVOIDED", styles["cell"]),
            _p(", ".join(summary.get("avoided", [])) or "NONE REPORTED", styles["cell"]),
        ],
    ]
    story.append(_table(route_rows, [CONTENT_WIDTH * 0.26, CONTENT_WIDTH * 0.74]))
    story.append(_p(str(summary.get("advisory_note", "Citizens are advised to avoid low-lying corridors until the tide recedes.")), styles["note"]))

    story.append(_p("HAZARD REGISTER (ORANGE VECTORS ON CHART)", styles["section"]))
    hazard_rows = [[_p("NODE", styles["head_cell"]), _p("CORRIDOR", styles["head_cell"]), _p("INDEX", styles["head_cell"]), _p("LEVEL", styles["head_cell"]), _p("ACTION", styles["head_cell"])]]
    for hazard in hazards:
        hazard_rows.append(
            [
                _p(str(hazard.get("node", "")).upper(), styles["cell_bold"]),
                _p(str(hazard.get("corridor", "")), styles["cell"]),
                _p(f"{float(hazard.get('risk_index', 0.0)):.2f}", styles["cell"]),
                _p(str(hazard.get("risk_level", "")).upper(), styles["cell_bold"]),
                _p("AVOID" if hazard.get("risk_level") == "severe" else "CAUTION", styles["cell"]),
            ]
        )
    story.append(
        _table(
            hazard_rows,
            [CONTENT_WIDTH * 0.27, CONTENT_WIDTH * 0.33, CONTENT_WIDTH * 0.11, CONTENT_WIDTH * 0.14, CONTENT_WIDTH * 0.15],
        )
    )

    story.append(_p("FALLBACK TRANSIT (VERIFY BEFORE DEPARTURE)", styles["section"]))
    transit_rows = [[_p("SERVICE", styles["head_cell"]), _p("DEPART", styles["head_cell"]), _p("ARRIVE", styles["head_cell"]), _p("STATUS", styles["head_cell"])]]
    for row in ksrtc:
        transit_rows.append(
            [
                _p("KSRTC LOW FLOOR", styles["cell"]),
                _p(row.get("departure", ""), styles["cell_bold"]),
                _p(row.get("arrival", ""), styles["cell"]),
                _p("FALLBACK", styles["cell"]),
            ]
        )
    for row in metro:
        transit_rows.append(
            [
                _p("WATER METRO", styles["cell"]),
                _p(row.get("departure", ""), styles["cell_bold"]),
                _p(row.get("arrival", ""), styles["cell"]),
                _p("FALLBACK", styles["cell"]),
            ]
        )
    story.append(_table(transit_rows, [CONTENT_WIDTH * 0.34, CONTENT_WIDTH * 0.18, CONTENT_WIDTH * 0.18, CONTENT_WIDTH * 0.30]))
    story.append(Spacer(1, 6))
    story.append(
        _p(
            f"CONTROL HELPLINE {context.get('helpline', '0484 242 0000')}   |   "
            "REPORT WATERLOGGING VIA THE CIVIC CHART   |   DO NOT CROSS SUBMERGED ROADS",
            styles["kicker"],
        )
    )

    doc.build(story)
    return buffer.getvalue()
