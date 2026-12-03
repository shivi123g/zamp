"""Invoice -> decision. Run: python app.py  (then open http://localhost:5000)
Set GEMINI_API_KEY (free) or ANTHROPIC_API_KEY for AI extraction + scanned PDFs. Without a key, a regex fallback runs."""
import os, io, re, csv, json, time, base64, threading, uuid, difflib
from datetime import datetime
from flask import Flask, request, jsonify, render_template_string

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "runs.json")
TOL = float(os.getenv("TOLERANCE_PCT", "2"))  # % tolerance on amounts
MIN_PER_INVOICE = 6  # assumed manual handling minutes per invoice
MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5")
app = Flask(__name__)
LOCK = threading.Lock()

def load_csv(n): return list(csv.DictReader(open(os.path.join(BASE, "data", n))))
VENDORS = {r["vendor"]: r["approved"] == "yes" for r in load_csv("vendors.csv")}
POS = {r["po_number"]: {**r, "total": float(r["total"])} for r in load_csv("pos.csv")}
RUNS = json.load(open(STATE)) if os.path.exists(STATE) else []

def save():
    json.dump(RUNS, open(STATE, "w"), indent=1)

# ---------- extraction ----------
def pdf_text(data):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)

def pdf_image_b64(data):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        buf = io.BytesIO(); pdf.pages[0].to_image(resolution=130).original.save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()

PROMPT = ("Extract invoice fields. Reply with ONLY JSON: {vendor, invoice_number, invoice_date (YYYY-MM-DD), "
          "po_number, subtotal, tax, total, currency}. Use null for anything missing - never guess.")

GEMINI_MODELS = ["gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash-lite", "gemini-2.5-flash"]
GOOD_MODEL = None

def has_llm(): return bool(os.getenv("GEMINI_API_KEY") or os.getenv("ANTHROPIC_API_KEY"))
def llm_name(): return "Gemini" if os.getenv("GEMINI_API_KEY") else "Claude" if os.getenv("ANTHROPIC_API_KEY") else "none"

def llm(prompt, img_b64=None, max_tokens=500):
    """One entry point for the model. Gemini (free tier) if GEMINI_API_KEY is set, else Claude."""
    if os.getenv("GEMINI_API_KEY"):
        import requests
        global GOOD_MODEL
        parts = [{"text": prompt}] + ([{"inline_data": {"mime_type": "image/png", "data": img_b64}}] if img_b64 else [])
        cands = [os.getenv("GEMINI_MODEL")] if os.getenv("GEMINI_MODEL") else ([GOOD_MODEL] if GOOD_MODEL else GEMINI_MODELS)
        last = None
        for m in cands:  # model names/free-tier access change often, so try in order until one works
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                              headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, json={"contents": [{"parts": parts}]}, timeout=60)
            if r.status_code in (403, 404, 429, 503): last = f"{m}: HTTP {r.status_code}"; continue
            r.raise_for_status(); GOOD_MODEL = m
            return r.json()["candidates"][0]["content"]["parts"][0]["text"]
        raise Exception("no Gemini model worked: " + str(last))
    import anthropic
    content = ([{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img_b64}}] if img_b64 else []) + [{"type": "text", "text": prompt}]
    return anthropic.Anthropic().messages.create(model=MODEL, max_tokens=max_tokens, messages=[{"role": "user", "content": content}]).content[0].text

def extract_llm(text, data):
    out = llm(PROMPT + ("\n\n" + text if text else ""), None if text else pdf_image_b64(data))
    return clean_fields(json.loads(re.search(r"\{.*\}", out, re.S).group(0)))

def clean_fields(d):
    """LLMs return numbers as strings like '11,800.00' or 'INR 11800'. Coerce so downstream math never breaks."""
    for k in ("subtotal", "tax", "total"):
        v = d.get(k)
        if isinstance(v, str):
            m = re.search(r"-?\d[\d,]*\.?\d*", v)
            v = float(m.group(0).replace(",", "")) if m else None
        d[k] = float(v) if v not in (None, "") else None
    for k in ("vendor", "invoice_number", "invoice_date", "po_number", "currency"):
        v = d.get(k)
        d[k] = str(v).strip() if v not in (None, "", "null", "None") else None
    if d.get("po_number"): d["po_number"] = d["po_number"].upper().replace(" ", "")
    return d

def num(s): return float(s.replace(",", "")) if s else None
def grab(pat, t):
    m = re.search(pat, t, re.I | re.M); return m.group(1).strip() if m else None

def extract_regex(t):
    return {
        "vendor": t.strip().splitlines()[0].strip() if t.strip() else None,
        "invoice_number": grab(r"(?:Invoice\s*No\.?|Bill\s*#)\s*:?\s*(\S+)", t),
        "invoice_date": grab(r"(?:Date|Dated)\s*:?\s*(\d{4}-\d{2}-\d{2})", t),
        "po_number": grab(r"(?:PO Reference|Your Order No)\s*:?\s*(PO-\d+)", t),
        "subtotal": num(grab(r"(?:Subtotal|Net)\s*:?\s*INR\s*([\d,\.]+)", t)),
        "tax": num(grab(r"(?:GST[^:\n]*|VAT)\s*:?\s*INR\s*([\d,\.]+)", t)),
        "total": num(grab(r"^\s*(?:Total|Amount Due)\s*:?\s*INR\s*([\d,\.]+)", t)),
        "currency": "INR" if "INR" in t else None,
    }

# ---------- helpers ----------
def norm_inv(x): return re.sub(r"[^a-z0-9]", "", str(x or "").lower()).lstrip("0")

def match_vendor(name):
    if not name: return None
    best = max(VENDORS, key=lambda v: difflib.SequenceMatcher(None, v.lower(), name.lower()).ratio())
    return best if difflib.SequenceMatcher(None, best.lower(), name.lower()).ratio() >= 0.85 else None

def billed_on(po, exclude_id):
    return sum(r["fields"]["total"] for r in RUNS if r["id"] != exclude_id and r.get("decision") == "APPROVE"
               and r["fields"].get("matched_po") == po and r["fields"].get("total"))

def remaining(po, rid): return POS[po]["total"] - billed_on(po, rid)

def draft_email(run):
    F = run["fields"]; why = " ".join(run["reasons"]); kind = run["decision"]
    if has_llm():
        try:
            return llm(f"Write a short, polite, plain-English email from an Accounts Payable team to a vendor. Invoice {F.get('invoice_number') or '(no number)'} "
                       f"from {F.get('vendor') or 'the vendor'} was marked {kind}. Reason: {why}. "
                       + ("Say what we need from them to proceed." if kind == "REVIEW" else "Say we cannot process it and why.")
                       + " No jargon, under 100 words. Output the body only, sign off as 'AP Team'.", max_tokens=300).strip()
        except Exception: pass
    ask = "Could you please resend the corrected invoice or the missing details?" if kind == "REVIEW" else "Please contact us if you believe this is an error."
    return f"Hi {F.get('vendor') or 'there'},\n\nThanks for your invoice {F.get('invoice_number') or ''}. We could not process it yet: {why}\n\n{ask}\n\nRegards,\nAP Team"

# ---------- pipeline ----------
def process(run, data):
    F = run["fields"]; flags = []  # flags: (severity, message)
    def stage(name, status, detail):
        with LOCK: run["stages"].append({"name": name, "status": status, "detail": detail})
        time.sleep(0.5)

    stage("Ingest", "ok", f"Received {run['filename']} ({len(data)//1024 or 1} KB)")
    text = pdf_text(data).strip()
    scanned = len(text) < 30
    how = None
    try:
        if has_llm():
            F.update(extract_llm(None if scanned else text, data)); how = llm_name() + (" vision (scanned PDF)" if scanned else "")
    except Exception as e:
        stage("Extract", "warn", f"{llm_name()} call failed ({str(e)[:60]}), using fallback")
    if how is None and not scanned:
        F.update(extract_regex(text)); how = "rule-based parser" + (" (no API key)" if not has_llm() else " (fallback)")
    if how is None:
        reason = "Scanned image and no vision model available" if scanned else "Extraction failed"
        if not any(s["name"] == "Extract" for s in run["stages"]): stage("Extract", "fail", reason)
        run["decision"] = "REVIEW"; run["reasons"] = [reason + " - route to AP clerk for manual keying."]
        return
    clean_fields(F)
    stage("Extract", "ok", f"Pulled fields with {how}")

    # completeness
    hard = [k for k in ("invoice_number", "vendor", "total") if not F.get(k)]
    soft = [k for k in ("invoice_date", "po_number") if not F.get(k)]
    if hard:
        flags.append(("review", f"Missing required field(s): {', '.join(hard)}. Ask vendor to resend."))
        stage("Completeness", "fail", f"Missing required: {', '.join(hard)}")
    else:
        stage("Completeness", "warn" if soft else "ok", f"Missing optional: {', '.join(soft)}" if soft else "All key fields present")
    if F.get("subtotal") and F.get("tax") and F.get("total") and abs(F["subtotal"] + F["tax"] - F["total"]) > 1:
        flags.append(("review", "Subtotal + tax does not equal total."))

    # vendor
    vend = match_vendor(F.get("vendor"))
    if not vend:
        flags.append(("reject", f"Vendor '{F.get('vendor')}' is not in the approved vendor list."))
        stage("Vendor check", "fail", "Not an approved vendor")
    elif not VENDORS[vend]:
        flags.append(("reject", f"Vendor '{vend}' is blocked."))
        stage("Vendor check", "fail", "Vendor blocked")
    else:
        F["vendor_matched"] = vend; stage("Vendor check", "ok", f"Approved vendor: {vend}")

    # PO match
    po = F.get("po_number"); total = F.get("total")
    if po and po not in POS:
        flags.append(("review", f"PO {po} not found in procurement system.")); stage("PO match", "fail", f"{po} unknown"); po = None
    elif po:
        if vend and POS[po]["vendor"] != vend:
            flags.append(("review", f"PO {po} belongs to {POS[po]['vendor']}, not {vend}.")); stage("PO match", "fail", "Vendor/PO mismatch"); po = None
        else: stage("PO match", "ok", f"Explicit reference {po}")
    elif vend and total:
        cands = [p for p, v in POS.items() if v["vendor"] == vend and remaining(p, run["id"]) > 0
                 and abs(total - remaining(p, run["id"])) / remaining(p, run["id"]) * 100 <= TOL]
        if len(cands) == 1:
            po = cands[0]; F["po_implied"] = True
            stage("PO match", "warn", f"No PO on invoice. Implied {po}: vendor + open balance match amount")
            flags.append(("note", f"PO was not on the invoice; matched {po} by vendor and amount."))
        else:
            flags.append(("review", f"No PO reference and {len(cands)} candidate POs - cannot match safely."))
            stage("PO match", "fail", f"{len(cands)} candidates")
    F["matched_po"] = po

    # amount vs PO (split-PO aware)
    if po and total:
        rem = remaining(po, run["id"]); pct = (total - rem) / rem * 100 if rem > 0 else 100
        if rem <= 0: flags.append(("review", f"{po} is already fully billed.")); stage("Amount check", "fail", "PO fully billed")
        elif total > rem and pct > TOL:
            flags.append(("review", f"Invoice {total:,.2f} exceeds remaining PO balance {rem:,.2f} by {pct:.1f}% (tolerance {TOL}%)."))
            stage("Amount check", "fail", f"Over by {pct:.1f}% vs {TOL}% tolerance")
        elif abs(pct) <= TOL:
            if abs(pct) > 0: flags.append(("note", f"Amount differs from PO balance by {pct:+.2f}%, inside {TOL}% tolerance."))
            stage("Amount check", "ok", f"Within tolerance ({pct:+.2f}%) of balance {rem:,.2f}")
        else:
            flags.append(("note", f"Partial billing: {total:,.2f} of {rem:,.2f} remaining. Balance after: {rem-total:,.2f}."))
            stage("Amount check", "ok", f"Partial invoice, {rem-total:,.2f} still open on {po}")
    else:
        stage("Amount check", "skip", "No matched PO")

    # duplicates
    dup = None
    for r in RUNS:
        if r["id"] == run["id"] or r.get("decision") not in ("APPROVE", "REVIEW"): continue
        g = r["fields"]
        if g.get("vendor_matched") == vend and vend:
            if g.get("invoice_number") and norm_inv(g["invoice_number"]) == norm_inv(F.get("invoice_number")):
                dup = ("reject", f"Duplicate: invoice {F['invoice_number']} from {vend} was already processed ({r['filename']}).")
            elif not dup and g.get("total") == total and g.get("invoice_date") == F.get("invoice_date"):
                dup = ("review", f"Possible duplicate: same vendor, date and amount as {r['filename']} but different invoice number.")
    if dup: flags.append(dup); stage("Duplicate check", "fail", dup[1])
    else: stage("Duplicate check", "ok", "No prior invoice with the same number")

    # decision
    sev = [f[0] for f in flags]
    run["decision"] = "REJECT" if "reject" in sev else "REVIEW" if "review" in sev else "APPROVE"
    run["reasons"] = [f[1] for f in flags if f[0] == run["decision"].lower()] or [f[1] for f in flags if f[0] == "note"] or ["All checks passed."]
    if run["decision"] == "APPROVE": run["reasons"] = ["All checks passed."] + [f[1] for f in flags if f[0] == "note"]
    stage("Decision", "ok", run["decision"])

def worker(run, data):
    try: process(run, data)
    except Exception as e:
        run["decision"] = "REVIEW"; run["reasons"] = [f"Internal error, send to a human: {e}"]; run["internal_error"] = True
    if run.get("decision") in ("REVIEW", "REJECT") and not run.get("internal_error"):
        run["email"] = draft_email(run)
    with LOCK:
        run["status"] = "done"; save()

@app.post("/api/run")
def api_run():
    if "sample" in request.form:
        fn = os.path.basename(request.form["sample"]); data = open(os.path.join(BASE, "samples", fn), "rb").read()
    else:
        f = request.files["file"]; fn, data = f.filename, f.read()
    run = {"id": uuid.uuid4().hex[:8], "filename": fn, "started": datetime.now().strftime("%H:%M:%S"),
           "status": "running", "stages": [], "fields": {}, "decision": None, "reasons": []}
    with LOCK: RUNS.append(run)
    threading.Thread(target=worker, args=(run, data), daemon=True).start()
    return jsonify(id=run["id"])

@app.get("/api/runs")
def api_runs(): return jsonify(runs=RUNS[::-1], samples=sorted(os.listdir(os.path.join(BASE, "samples"))),
                               pos={p: {**v, "billed": billed_on(p, None)} for p, v in POS.items()}, tol=TOL, stats=stats(),
                               ai=llm_name())

@app.get("/api/runs/<rid>")
def api_one(rid): return jsonify(next(r for r in RUNS if r["id"] == rid))

@app.post("/api/runs/<rid>/override")
def api_override(rid):
    r = next(x for x in RUNS if x["id"] == rid); d = request.json["decision"]
    with LOCK:
        r["reasons"].insert(0, f"Manually {d.lower()}d by AP reviewer (was {r['decision']}).")
        r["decision"] = d; r["overridden"] = True; r.pop("email", None); save()
    return jsonify(ok=True)

def stats():
    done = [r for r in RUNS if r["status"] == "done"]; n = len(done)
    auto = [r for r in done if r["decision"] == "APPROVE" and not r.get("overridden")]
    appr = [r for r in done if r["decision"] == "APPROVE"]
    return dict(n=n, auto=len(auto), review=sum(r["decision"] == "REVIEW" for r in done),
                reject=sum(r["decision"] == "REJECT" for r in done),
                auto_pct=round(100 * len(auto) / n) if n else 0,
                value=sum(r["fields"].get("total") or 0 for r in appr), minutes=len(auto) * MIN_PER_INVOICE)

@app.post("/api/reset")
def api_reset():
    with LOCK: RUNS.clear(); save()
    return jsonify(ok=True)

PAGE = open(os.path.join(BASE, "page.html"), encoding="utf-8").read()

@app.get("/")
def index(): return PAGE

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=False)
