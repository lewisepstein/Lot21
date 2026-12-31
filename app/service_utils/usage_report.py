"""Monthly usage summary as a PDF, downloaded from the Usage Review page."""
import io
from typing import Any, Dict, Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from service_utils.gemini_billing import monthly_summary

GREEN = colors.HexColor("#0f9d58")
GREY = colors.HexColor("#666666")


def _money(v: float, places: int = 3) -> str:
    v = round(v, places) + 0.0  # no "-$0.000" from rounding
    return f"-${-v:,.{places}f}" if v < 0 else f"${v:,.{places}f}"


def _pct(change: Optional[float]) -> str:
    return "—" if change is None else f"{change:+.0f}%"


def _table(rows, widths, numeric_from=1):
    t = Table(rows, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
        ("TEXTCOLOR", (0, 0), (-1, 0), GREY),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black),
        ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#dddddd")),
        ("ALIGN", (numeric_from, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def monthly_summary_pdf(month: str) -> bytes:
    """PDF of one month's Gemini usage (YYYY-MM), compared with the month before."""
    m: Dict[str, Any] = monthly_summary(month)
    styles = getSampleStyleSheet()
    h1, h2, body = styles["Title"], styles["Heading2"], styles["BodyText"]
    small = styles["BodyText"].clone("small", fontSize=8, textColor=GREY, leading=10)
    cell = styles["BodyText"].clone("cell", fontSize=8, leading=10)
    prev = m["prev"]

    story = [
        Paragraph(f"Lottie Gemini usage: {escape(m['month'])}", h1),
        Paragraph(
            (f"Month so far, up to {m['until'].strftime('%d %b %Y %H:%M')} UTC. " if m["partial"] else "")
            + f"Compared with {escape(m['prev_label'])}. Generated {m['generated'].strftime('%d %b %Y %H:%M')} UTC.",
            small,
        ),
        Spacer(1, 6 * mm),
        Paragraph("Key figures", h2),
        _table([
            ["", escape(m["month"]), escape(m["prev_label"]), "Change"],
            ["Spent", _money(m["total"], 2), _money(prev["total"], 2), _pct(m["change"]["total"])],
            ["AI requests", f"{m['calls']:,}", f"{prev['calls']:,}", _pct(m["change"]["calls"])],
            ["Images", f"{m['images']:,}", f"{prev['images']:,}", _pct(m["change"]["images"])],
            ["Average per request", _money(m["avg_cost"], 4), _money(prev["avg_cost"], 4), _pct(m["change"]["avg_cost"])],
            ["Saved by optimisation", _money(m["saved"]), _money(prev["saved"]), _pct(m["change"]["saved"])],
        ], [60 * mm, 38 * mm, 38 * mm, 30 * mm]),
    ]
    if not prev["total"]:
        story.append(Paragraph(f"Nothing to compare with: no usage in {escape(m['prev_label'])}.", small))
    story += [
        Spacer(1, 5 * mm),
        Paragraph("Cost with and without optimisation", h2),
        _table([
            ["Without optimisation", "Actual cost", "Saved"],
            [_money(m["baseline"]), f"{_money(m['total'])} (incl. {_money(m['cache_fees'])} cache fees)",
             f"{_money(m['saved'])} ({m['saved_pct']:.0f}%)"],
        ], [50 * mm, 70 * mm, 46 * mm], numeric_from=3),
        Paragraph(
            "\"Without optimisation\" is what the same requests would have cost with Lottie's previous setup "
            "(the last 10 chat messages, no cache, Google's full price). \"Actual\" includes the cache's own fees.",
            small,
        ),
    ]

    if m["insights"]:
        story += [Spacer(1, 4 * mm), Paragraph("What stands out", h2)]
        story += [Paragraph(f"• {escape(line)}", body) for line in m["insights"]]

    if m["features"]:
        story += [Spacer(1, 4 * mm), KeepTogether([Paragraph("Cost by feature", h2), _table(
            [["Feature", "Requests", "Cost", "Share", escape(m["prev_label"]), "Change", "Saved"]] + [
                [Paragraph(escape(f["feature"]), cell), f["calls"] or "—", _money(f["cost"], 4), f"{f['share']:.0f}%",
                 _money(f["prev_cost"], 4), _pct(f["change"]), _money(f["saved"], 4)]
                for f in m["features"]
            ],
            [44 * mm, 17 * mm, 21 * mm, 15 * mm, 29 * mm, 16 * mm, 22 * mm],
        )])]

    if m["daily"]:
        story += [Spacer(1, 4 * mm), KeepTogether([Paragraph("Cost by day (UTC)", h2), _table(
            [["Day", "Requests", "Images", "Without optimisation", "Actual cost", "Saved"]] + [
                [d["day"].strftime("%a %d %b"), d["calls"], d["images"], _money(d["baseline"], 4),
                 _money(d["cost"], 4), _money(d["saved"], 4)]
                for d in m["daily"]
            ],
            [30 * mm, 20 * mm, 18 * mm, 36 * mm, 30 * mm, 30 * mm],
        )])]

    if m["costliest"]:
        story += [Spacer(1, 4 * mm), KeepTogether([Paragraph("Most expensive requests", h2), _table(
            [["When (UTC)", "Feature", "Request", "Cost"]] + [
                [r["created_on"].strftime("%d %b %H:%M"), Paragraph(escape(r["feature"]), cell),
                 Paragraph(escape((r["prompt"] or "—")[:120]), cell), _money(float(r["cost_usd"]), 4)]
                for r in m["costliest"]
            ],
            [24 * mm, 40 * mm, 82 * mm, 20 * mm], numeric_from=3,
        )])]

    story += [Spacer(1, 6 * mm), Paragraph(
        "An estimate from the token counts Google returns with each reply and Google's published prices. "
        "Google's own figures in AI Studio are the final word. Google Search fees after the free 5,000 searches "
        "a month are not included.", small)]

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                      bottomMargin=16 * mm, title=f"Lottie Gemini usage {m['month']}").build(story)
    return buf.getvalue()
