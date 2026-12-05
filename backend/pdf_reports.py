from datetime import datetime, timezone
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

INK = colors.HexColor("#18181b")
MUTED = colors.HexColor("#52525b")
BORDER = colors.HexColor("#e4e4e7")


def chart(points, limit=8):
    points = points[:limit]
    drawing = Drawing(470, 24 * len(points) + 6)
    maximum = max(point["count"] for point in points) or 1
    for index, point in enumerate(points):
        y = 24 * (len(points) - index - 1) + 7
        label = point["name"]
        if len(label) > 30:
            label = label[:27] + "..."
        drawing.add(String(0, y + 3, label, fontName="Helvetica", fontSize=9, fillColor=INK))
        drawing.add(Line(175, y, 175, y + 15, strokeColor=BORDER))
        bar_width = 250 * point["count"] / maximum
        drawing.add(Rect(176, y, bar_width, 13, fillColor=INK, strokeColor=None))
        drawing.add(String(181 + bar_width, y + 3, str(point["count"]), fontName="Helvetica", fontSize=9, fillColor=INK))
    return drawing


EXTRACT_LABELS = {
    "records": "Stable IDs", "complaints": "Complaint IDs", "unique_orders": "Unique order IDs",
    "late_rate": "Late rate (percentage points)", "known_outcomes": "Known outcomes", "average_rating": "Average rating",
}


def make_report(summary, urgent, evaluation, filters, urgency_evaluation=None):
    output = BytesIO()
    date = datetime.now(timezone.utc).strftime("%B %d, %Y")
    document = SimpleDocTemplate(output, pagesize=letter, rightMargin=55, leftMargin=55,
                                 topMargin=60, bottomMargin=55, title="NovaCart | CX Operations Report", author="NovaCart")
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="Cell", fontName="Helvetica", fontSize=9, leading=12, textColor=INK))
    styles["BodyText"].textColor = MUTED
    styles["Heading1"].textColor = INK
    flow = []

    def import_time(value):
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M") if value else "Unavailable"

    def para(content, style="BodyText"):
        flow.append(Paragraph(escape(str(content)), styles[style]))

    def table(headers, rows, widths):
        cells = [[Paragraph(escape(str(value)), styles["Cell"]) for value in row]
                 for row in [headers, *rows]]
        grid = Table(cells, colWidths=widths, repeatRows=1, hAlign="LEFT")
        grid.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f2")),
            ("LINEBELOW", (0, 0), (-1, -1), 0.35, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        flow.extend([grid, Spacer(1, 12)])

    def section(title, explanation, points):
        start = len(flow)
        para(title, "Heading2")
        para(explanation)
        if points and any(point["count"] for point in points):
            flow.append(chart(points))
        else:
            para("No matching records available.")
        flow[start:] = [KeepTogether(flow[start:])]

    para("Customer Experience Operations Report", "Heading1")
    para(f"Report date: {date} (UTC)")
    para("Executive summary", "Heading2")
    para(f"The selected scope contains {summary['feedback']} feedback records and {summary['complaints']} complaint tickets. "
         f"{summary['urgent_open']} high-priority complaints remain unresolved.")
    if filters:
        para("Applied filters: " + ", ".join(f"{key} = {value}" for key, value in filters.items()))
    para("Feedback and complaint KPIs", "Heading2")
    table(["Measure", "Value"], [
        ["Imported feedback in scope", summary["feedback"]], ["Complaint tickets in scope", summary["complaints"]],
        ["Unique orders across active sources", summary["orders"]], ["Rated feedback in scope", summary["rated"]],
        ["Complaints with repeat customer or order IDs", summary.get("repeat_complaints", 0)],
        ["Average of available ratings", summary["rating_average"] if summary["rating_average"] is not None else "Unavailable"],
        ["Latest successful import (UTC)", import_time(summary["latest_import"])],
    ], [295, 190])
    para("Dataset coverage", "Heading2")
    para("Counts below reflect accepted rows per source. Linked orders share one order ID in operational views.")
    datasets = summary["datasets"]
    if datasets:
        table(["Dataset", "Type", "Rows", "Imported (UTC)", "Status"],
              [[row["filename"], row["kind"].replace("_", " "), row["count"], import_time(row["created"]), row["status"]] for row in datasets],
              [164, 92, 44, 115, 70])
    else:
        para("No active datasets have been imported.")
    section("Customer ratings", "Counts of available feedback ratings on a 1 to 5 scale.", summary["ratings"])

    flow.append(PageBreak())
    para("Complaint patterns", "Heading1")
    section("Top complaint categories", "Up to eight categories ranked by count. Category sources can include imports, rules or a configured classifier.", summary["category"])
    dated = [item for item in summary["date"] if item["name"] != "Unknown"]
    undated = next((item["count"] for item in summary["date"] if item["name"] == "Unknown"), 0)
    section("Complaint trends by date", f"Counts for the eight most recent observed dates. Undated complaints in scope: {undated}.", dated[-8:])
    section("Urgency distribution", "Counts by current priority. Urgency rules and supplied priorities inform review.", summary["urgency"])

    flow.append(PageBreak())
    para("Regional and carrier comparisons", "Heading1")
    section("Complaints by region", "Up to eight regions ranked by volume. Counts reflect complaints, without normalizing by shipment volume.", summary["region"])
    section("Complaints by carrier", "Up to eight carriers ranked by volume. Unknown entries have no linked carrier value.", summary["carrier"])
    section("Ticket status breakdown", "Current ticket state from the workspace database.", summary["status"])

    flow.append(PageBreak())
    para("Operational follow-up", "Heading1")
    para("High-priority unresolved complaints", "Heading2")
    if urgent:
        para(f"Showing {len(urgent)} of {summary['urgent_open']} matching tickets, latest dated records first.")
        table(["Ticket", "Status", "Category", "Suggested action"],
              [[row["id"], row["status"], row["category"], row["suggestion"]] for row in urgent],
              [95, 60, 115, 215])
    else:
        para("No high-priority unresolved complaints in the selected scope.")
    para("Data quality findings", "Heading2")
    quality = []
    for row in datasets:
        issues = sum(sum(value.values()) if isinstance(value, dict) else value for value in row["warnings"].values())
        if issues:
            quality.append([row["filename"], issues, row["warnings"].get("duplicate_ids", 0),
                            sum(row["warnings"].get("invalid_dates", {}).values())])
    if quality:
        table(["Dataset", "Validation flags", "Duplicate IDs", "Invalid date cells"], quality, [210, 92, 86, 97])
        para("A row can contribute more than one flag. Overlapping IDs can be expected across linked sources. The Data Hub shows the full breakdown.")
    else:
        para("No recorded validation flags for active datasets.")
    para("AI model and evaluation", "Heading2")
    para(f"{evaluation['model']}. Human-verified labels: {evaluation['verified']}. Classifier-evaluated tickets: {evaluation['evaluated']}.")
    para("Rules provide urgency reasons and suggested actions. Accuracy cannot be inferred without appropriate human-verified evaluation data.")
    for result in (evaluation, urgency_evaluation):
        if result is None:
            continue
        para(f"{result['source']} scored on {result['evaluated']} human-verified {result['target']} labels.")
        if result["metrics"]:
            para(f"Mismatches in this sample: {len(result['errors'])}.")
            table(["Label", "Precision", "Recall", "F1", "Support"],
                  [[row["category"], f"{row['precision']:.2f}", f"{row['recall']:.2f}", f"{row['f1']:.2f}", row["support"]]
                   for row in result["metrics"]], [193, 73, 73, 73, 73])
        else:
            para("Precision, recall and F1 are unavailable for this evaluation.")
    para("Review samples are stratified. Scores describe the verified sample.")
    para("Operational recommendations", "Heading2")
    if urgent:
        para(f"Review the {summary['urgent_open']} unresolved high-priority tickets and verify the suggested actions against the order records.")
    if summary["category"]:
        top = summary["category"][0]
        para(f"Sample recent tickets in {top['name']} ({top['count']} complaint records) to check for recurring causes.")
    if quality:
        para("Review flagged source fields before interpreting changes in trends or distribution.")
    if not urgent and not summary["category"] and not quality:
        para("Import a verified dataset before drawing operational conclusions.")

    flow.append(PageBreak())
    para("Delivery service performance", "Heading1")
    delivery = summary["delivery"]
    section("Observed delivery outcomes", "Unique orders. Late rate divides late orders by late plus on-time orders. Unknown outcomes are excluded from that denominator.",
            [{"name": name, "count": delivery[key]} for key, name in
             (("late", "Late"), ("on_time", "On time"), ("unknown", "Unknown"))])
    if delivery["known"]:
        para(f"{delivery['late_rate']}% late across {delivery['known']} orders with known outcomes.")
    para("Ratings and tickets by observed outcome", "Heading2")
    para("Feedback and tickets are linked to in-scope orders by order ID. Mean ratings use available ratings. "
         "Open tickets exclude resolved tickets.")
    table(["Outcome", "Orders", "Feedback", "Rated", "Mean rating", "Tickets", "Open tickets"],
          [[row["name"], row["orders"], row["feedback"], row["rated"],
            row["average_rating"] if row["average_rating"] is not None else "Unavailable", row["tickets"], row["open_tickets"]]
           for row in summary["outcome_patterns"]], [82, 59, 73, 51, 80, 60, 80])
    for key in ("carrier", "region"):
        start = len(flow)
        para(f"Observed performance by {key}", "Heading2")
        if delivery[key]:
            ranked = sorted(delivery[key], key=lambda entry: (-entry["known"], entry["name"]))[:8]
            table([key.title(), "Late", "On time", "Unknown", "Late rate"],
                  [[row["name"], row["late"], row["on_time"], row["unknown"],
                    f"{row['late_rate']}%" if row["late_rate"] is not None else "Unavailable"] for row in ranked],
                  [170, 70, 75, 75, 95])
        else:
            para("No matching orders.")
        flow[start:] = [KeepTogether(flow[start:])]
    risk = summary.get("risk", {"status": "Not configured", "linked": 0})
    para("Dispatch-time risk predictions", "Heading2")
    para(f"{risk['status']}. Supplied predictions linked to {risk['linked']} active orders across the workspace. "
         "Predictions are kept separate from observed delivery outcomes and are not included in the late rate.")
    if risk.get("rows"):
        para("Up to five linked workspace orders ranked by supplied risk. Report filters apply to the observed analysis above.")
        table(["Order ID", "Model version", "Supplied late risk", "Observed outcome"],
              [[row["order_id"], row["model_version"], f"{row['probability']:.1%}", row["actual"]]
               for row in risk["rows"][:5]], [120, 125, 120, 120])
    if delivery["late"]:
        para(f"Review carrier and regional counts for the {delivery['late']} observed late orders. Check coverage and shipment mix before comparing rates.")

    if summary["extracts"]:
        flow.append(PageBreak())
        para("Extract comparisons", "Heading1")
        para("Latest active extract per type versus its recorded predecessor. Each extract counts each stable ID once. "
             "These are source comparisons across full extracts, independent of report filters. Late rates use known outcomes only.")
        for row in summary["extracts"]:
            start = len(flow)
            comparison = row["comparison"]
            para(row["filename"], "Heading2")
            para(f"Source date: {row.get('source_date') or 'not supplied'}. Previous: {comparison['previous_name'] or 'none'}. "
                 f"Added: {comparison['added']}. Changed: {comparison['changed']}. Identical: {comparison['duplicates']}. "
                 f"Absent in current extract: {comparison['absent']}.")
            table(["Metric", "Previous", "Current", "Change"],
                  [[EXTRACT_LABELS[item["key"]], *(item[key] if item[key] is not None else "Unavailable"
                    for key in ("previous", "current", "delta"))] for item in comparison["metrics"]
                   if item["current"] is not None or item["previous"] is not None], [215, 90, 90, 90])
            flow[start:] = [KeepTogether(flow[start:])]

    def decorate(canvas, doc):
        canvas.setStrokeColor(BORDER)
        canvas.line(55, 748, 557, 748)
        canvas.line(55, 44, 557, 44)
        canvas.setFillColor(INK)
        canvas.setFont("Helvetica-Bold", 12)
        canvas.drawString(55, 758, "N  |  NovaCart")
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 9)
        canvas.drawString(55, 30, "Customer Experience Command Center")
        canvas.drawRightString(557, 30, f"Page {doc.page}")

    document.build(flow, onFirstPage=decorate, onLaterPages=decorate)
    return output.getvalue()
