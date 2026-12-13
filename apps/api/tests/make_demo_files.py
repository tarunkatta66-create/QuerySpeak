"""Creates the demo/test files: students.csv, sales_q3.xlsx, invoice_report.pdf, notes.txt, paste_tsv.txt"""
import datetime as dt
import sys
from pathlib import Path


def make(folder: str) -> None:
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)

    # 1. CSV with messy Indian-style data
    rows = [
        "Roll No,Student Name,City,Marks,Fee Paid,Joined On,Phone,Active",
        "001,Aarav Sharma,Mumbai,88,\"₹12,500\",15/08/2024,9876543210,Yes",
        "002,Diya Patil,Pune,92,\"₹12,500\",16/08/2024,9123456780,Yes",
        "003,Kabir Singh,Delhi,N/A,\"₹9,000\",20/08/2024,,No",
        "004,Meera Iyer,Chennai,75,\"₹12,500\",25/08/2024,9988776655,Yes",
        "005,Rohan Das,Kolkata,64,\"₹1,05,000\",30/08/2024,9012345678,Yes",
        ",,,,,,,",
        "006,Sara Khan,Mumbai,81,\"₹12,500\",02/09/2024,9871234560,No",
    ]
    (out / "students.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    # 2. XLSX with two sheets
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Orders"
    ws.append(["Order ID", "Order Date", "Customer", "Amount", "Region"])
    base = dt.datetime(2026, 7, 1)
    for i in range(1, 41):
        ws.append([1000 + i, base + dt.timedelta(days=i * 2), f"Customer {i % 7 + 1}", round(250.5 + i * 13.25, 2), ["North", "South", "East", "West"][i % 4]])
    ws.append([None, None, None, None, None])
    ws2 = wb.create_sheet("Targets")
    ws2.append(["Region", "Target"])
    for r, t in [("North", 5000), ("South", 4200), ("East", 3900), ("West", 4800)]:
        ws2.append([r, t])
    wb.save(out / "sales_q3.xlsx")

    # 3. PDF with a table spanning two pages (header repeated)
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_font("Helvetica", size=10)
    data = [("Item", "Qty", "Unit Price", "Total")] + [(f"Widget {i}", str(i % 5 + 1), f"{10 + i}.50", f"{(i % 5 + 1) * (10 + i) + (i % 5 + 1) * 0.5:.2f}") for i in range(1, 61)]
    for page_rows in (data[:31], [data[0]] + data[31:]):
        pdf.add_page()
        pdf.cell(0, 8, "Invoice report", new_x="LMARGIN", new_y="NEXT")
        with pdf.table(first_row_as_headings=True) as table:
            for r in page_rows:
                row = table.row()
                for c in r:
                    row.cell(c)
    pdf.output(str(out / "invoice_report.pdf"))

    # 4. Prose for the AI path
    (out / "notes.txt").write_text(
        "Yesterday Ravi bought 3 shirts for 1500 rupees in Pune. Priya bought 2 jeans for 2400 in Mumbai on 5 Dec 2026. "
        "Amit took one jacket at 3200 from the Delhi store.\n", encoding="utf-8")

    # 5. Cells copied from Excel (tab separated)
    (out / "paste_tsv.txt").write_text("Name\tScore\tCity\nAsha\t91\tPune\nBhavik\t78\tSurat\nChitra\t85\tNagpur\n", encoding="utf-8")


if __name__ == "__main__":
    make(sys.argv[1])
