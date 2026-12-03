"""Generates the sample invoice PDFs in ./samples. Run: python gen_samples.py"""
import os
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "samples")
os.makedirs(OUT, exist_ok=True)

def lines_for(d, style):
    total = d["total"]; sub = round(total / 1.18, 2); tax = round(total - sub, 2)
    L = [d["vendor"], "TAX INVOICE" if style == "A" else "INVOICE", ""]
    if d.get("inv"): L.append(f"Invoice No: {d['inv']}" if style == "A" else f"Bill # {d['inv']}")
    L.append(f"Date: {d['date']}" if style == "A" else f"Dated {d['date']}")
    if d.get("po"): L.append(f"PO Reference: {d['po']}" if style == "A" else f"Your Order No: {d['po']}")
    L += ["", f"Description: {d['desc']}", ""]
    if style == "A":
        L += [f"Subtotal: INR {sub:,.2f}", f"GST (18%): INR {tax:,.2f}", f"Total: INR {total:,.2f}"]
    else:
        L += [f"Net INR {sub:,.2f}", f"VAT INR {tax:,.2f}", f"Amount Due INR {total:,.2f}"]
    return L

def make(name, d, style="A", scanned=False):
    path = os.path.join(OUT, name + ".pdf")
    c = canvas.Canvas(path, pagesize=A4); W, H = A4
    L = lines_for(d, style)
    if scanned:
        img = Image.new("L", (900, 700), 245); dr = ImageDraw.Draw(img)
        try: f = ImageFont.load_default(size=26)
        except TypeError: f = ImageFont.load_default()
        for i, t in enumerate(L): dr.text((40, 40 + i * 42), t, fill=40, font=f)
        img = img.rotate(0.8, fillcolor=245)
        c.drawImage(ImageReader(img), 40, H - 560, width=520, height=404)
    else:
        y = H - 80
        for i, t in enumerate(L):
            c.setFont("Helvetica-Bold" if i < 2 else "Helvetica", 16 if i == 0 else 11)
            c.drawString(60, y, t); y -= 20
    c.save()

A, B, N, Q = "Acme Supplies Pvt Ltd", "Bright Logistics", "Northwind Stationers", "Quickfix Traders"
make("01_happy_path", dict(vendor=A, inv="INV-1001", date="2026-11-03", po="PO-5001", desc="Office chairs x10", total=11800))
make("02_duplicate_resubmission", dict(vendor=A, inv="INV-1001", date="2026-11-03", po="PO-5001", desc="Office chairs x10", total=11800))
make("03_split_po_part1", dict(vendor=B, inv="BL/118", date="2026-11-05", po="PO-5002", desc="Freight Q4 - part 1 of 2", total=20000), "B")
make("04_split_po_part2", dict(vendor=B, inv="BL/131", date="2026-11-19", po="PO-5002", desc="Freight Q4 - part 2 of 2", total=30000), "B")
make("05_within_tolerance", dict(vendor=N, inv="NW-7781", date="2026-11-08", po="PO-5003", desc="Stationery bulk", total=25200), "B")
make("06_over_tolerance", dict(vendor=N, inv="NW-7790", date="2026-11-10", po="PO-5004", desc="Printer cartridges", total=44000), "B")
make("07_missing_invoice_number", dict(vendor=A, date="2026-11-12", po="PO-5005", desc="Server rack mounts", total=15000))
make("08_unapproved_vendor", dict(vendor=Q, inv="QF-22", date="2026-11-14", po="PO-5001", desc="Misc services", total=8000))
make("09_implied_po_no_reference", dict(vendor=B, inv="BL/140", date="2026-11-21", desc="Warehouse handling", total=9000), "B")
make("10_scanned_image", dict(vendor=N, inv="NW-7802", date="2026-11-22", po="PO-5007", desc="Folders and files", total=12000), "B", scanned=True)
print("samples written to", OUT)
