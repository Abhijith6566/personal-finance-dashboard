"""
Export credit card transactions for a date range (excluding internal transfers)
from finance.db into a Google Docs-ready .docx file with a formatted table
for trip expense splitting.

Usage:
    python export_trip_doc.py
    python export_trip_doc.py --start 2026-11-17 --end 2026-11-25 --title "Nov Trip Expenses"

To turn the output into a live Google Doc:
    Upload the generated .docx to https://drive.google.com -> Open with Google Docs -> Share.
"""

from __future__ import annotations

import argparse
import sqlite3
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import db

BASE_DIR = Path(__file__).resolve().parent
EXPORTS_DIR = BASE_DIR / "exports"


def format_category(raw: str | None) -> str:
    if not raw:
        return "Uncategorized"
    return raw.replace("_", " ").title().replace(" And ", " & ")


def fetch_credit_card_transactions(
    start_date: str, end_date: str, db_path: Path = db.DB_PATH
) -> list[dict]:
    placeholders = ",".join("?" for _ in db.TRANSFER_PRIMARY_CATEGORIES)
    params = [start_date, end_date, *db.TRANSFER_PRIMARY_CATEGORIES]

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT
                t.date,
                COALESCE(NULLIF(t.merchant_name, ''), t.name) AS transaction_name,
                COALESCE(t.custom_category, t.category_primary, 'UNCATEGORIZED') AS category,
                t.amount
            FROM transactions t
            JOIN accounts a ON a.account_id = t.account_id
            WHERE LOWER(a.type) = 'credit'
              AND COALESCE(a.is_excluded, 0) = 0
              AND t.date >= ?
              AND t.date <= ?
              AND t.amount > 0
              AND COALESCE(t.custom_category, t.category_primary, 'UNCATEGORIZED') NOT IN ({placeholders})
            ORDER BY t.date ASC, t.amount DESC
            """,
            params,
        ).fetchall()

    return [dict(r) for r in rows]


def _cell_xml(
    text: str,
    width_dxa: int,
    bold: bool = False,
    shade: str | None = None,
    align: str = "left",
) -> str:
    shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>' if shade else ""
    b_tag = "<w:b/>" if bold else ""
    return (
        "<w:tc>"
        f'<w:tcPr><w:tcW w:w="{width_dxa}" w:type="dxa"/>{shd}'
        '<w:tcMar><w:top w:w="80" w:type="dxa"/><w:bottom w:w="80" w:type="dxa"/>'
        '<w:left w:w="110" w:type="dxa"/><w:right w:w="110" w:type="dxa"/></w:tcMar>'
        "</w:tcPr>"
        f'<w:p><w:pPr><w:jc w:val="{align}"/><w:spacing w:before="0" w:after="0"/></w:pPr>'
        f'<w:r><w:rPr>{b_tag}<w:sz w:val="20"/></w:rPr>'
        f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'
        "</w:tc>"
    )


def write_docx(
    rows: list[dict],
    output_path: Path,
    title: str,
    start_date: str,
    end_date: str,
) -> None:
    """Create a valid, Google Docs-compatible .docx with a clean expense-splitting table."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    total_amount = sum(float(r["amount"]) for r in rows)

    # Column widths in twips (total ~9360 = 6.5 inches, fits standard US Letter margins)
    col_widths = [1300, 3100, 1900, 1260, 1800]
    headers = ["Date", "Transaction", "Category", "Amount", "Split / Notes"]

    header_cells = "".join(
        _cell_xml(
            h,
            w,
            bold=True,
            shade="1F2937",
            align="right" if h == "Amount" else "left",
        )
        for h, w in zip(headers, col_widths)
    )
    # Make header text white for readability on dark fill
    header_cells = header_cells.replace("<w:b/>", '<w:b/><w:color w:val="FFFFFF"/>')
    table_rows = [f"<w:tr><w:trPr><w:tblHeader/></w:trPr>{header_cells}</w:tr>"]

    for idx, r in enumerate(rows):
        shade = "F9FAFB" if idx % 2 == 1 else None
        cells = [
            _cell_xml(str(r["date"]), col_widths[0], shade=shade),
            _cell_xml(str(r["transaction_name"]), col_widths[1], shade=shade),
            _cell_xml(format_category(r["category"]), col_widths[2], shade=shade),
            _cell_xml(f"${float(r['amount']):,.2f}", col_widths[3], shade=shade, align="right"),
            _cell_xml("", col_widths[4], shade=shade),
        ]
        table_rows.append(f"<w:tr>{''.join(cells)}</w:tr>")

    total_cells = [
        _cell_xml("TOTAL", col_widths[0], bold=True, shade="E5E7EB"),
        _cell_xml(f"{len(rows)} credit card transactions", col_widths[1], bold=True, shade="E5E7EB"),
        _cell_xml("", col_widths[2], bold=True, shade="E5E7EB"),
        _cell_xml(f"${total_amount:,.2f}", col_widths[3], bold=True, shade="E5E7EB", align="right"),
        _cell_xml("", col_widths[4], bold=True, shade="E5E7EB"),
    ]
    table_rows.append(f"<w:tr>{''.join(total_cells)}</w:tr>")

    grid_cols = "".join(f'<w:gridCol w:w="{w}"/>' for w in col_widths)

    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p>
      <w:pPr><w:spacing w:after="100"/></w:pPr>
      <w:r><w:rPr><w:b/><w:sz w:val="32"/></w:rPr><w:t>{escape(title)}</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:spacing w:after="200"/></w:pPr>
      <w:r><w:rPr><w:sz w:val="20"/><w:color w:val="4B5563"/></w:rPr>
        <w:t>Credit card transactions from {escape(start_date)} to {escape(end_date)} (internal transfers excluded). Add names or split notes in the last column.</w:t>
      </w:r>
    </w:p>
    <w:tbl>
      <w:tblPr>
        <w:tblW w:w="{sum(col_widths)}" w:type="dxa"/>
        <w:tblBorders>
          <w:top w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>
          <w:left w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>
          <w:bottom w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>
          <w:right w:val="single" w:sz="4" w:space="0" w:color="D1D5DB"/>
          <w:insideH w:val="single" w:sz="4" w:space="0" w:color="E5E7EB"/>
          <w:insideV w:val="single" w:sz="4" w:space="0" w:color="E5E7EB"/>
        </w:tblBorders>
      </w:tblPr>
      <w:tblGrid>{grid_cols}</w:tblGrid>
      {''.join(table_rows)}
    </w:tbl>
    <w:sectPr>
      <w:pgSz w:w="12240" w:h="15840"/>
      <w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080"/>
    </w:sectPr>
  </w:body>
</w:document>
"""

    content_types_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>
"""

    rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/document.xml", document_xml)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export credit card trip transactions from finance.db to a Google Docs-ready .docx"
    )
    parser.add_argument("--start", default="2026-11-17", help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end", default="2026-11-25", help="End date (YYYY-MM-DD)")
    parser.add_argument("--title", default="Trip Expenses (Nov 17 - Nov 25, 2026)", help="Document title")
    parser.add_argument("--out", default="", help="Optional output .docx path")
    args = parser.parse_args()

    rows = fetch_credit_card_transactions(args.start, args.end)
    out_path = (
        Path(args.out)
        if args.out
        else EXPORTS_DIR / f"trip_expenses_{args.start}_to_{args.end}.docx"
    )
    write_docx(rows, out_path, args.title, args.start, args.end)

    total = sum(float(r["amount"]) for r in rows)
    print(f"Exported {len(rows)} credit card transactions (Total: ${total:,.2f})")
    print(f"Saved to: {out_path}")
    print("Upload to Google Drive -> Open with Google Docs to share and add splits.")


if __name__ == "__main__":
    main()
