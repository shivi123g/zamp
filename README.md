# Invoice processing: PDF to decision (PS-1)
deloy : https://zamp-8fua.onrender.com/
Video Demo: https://www.loom.com/share/823cfa6d8eee4ab0966a644b52eb54d9
## Run
    pip install -r requirements.txt
    python gen_samples.py        # regenerates sample PDFs (already included)
    export ANTHROPIC_API_KEY=... # optional; without it a regex parser runs
    python app.py                # http://localhost:5000

Deploy: push to GitHub, create a Render/Railway web service, start command `python app.py`, add the API key env var.

## Pipeline
Ingest > Extract (Claude, vision for scans; regex fallback) > Completeness > Vendor check > PO match > Amount check > Duplicate check > Decision (APPROVE / REVIEW / REJECT + reasons).

## Edge cases (demo in file order, hit "Run all in order")
1. 02 Duplicate: same invoice number resubmitted -> REJECT
2. 03+04 Split PO: 20k then 30k on a 50k PO. Both approved, balance tracked across invoices
3. 05 vs 06 Tolerance: +0.8% approved with a note, +10% -> REVIEW
4. 07 Missing invoice number -> REVIEW, ask vendor to resend
5. 09 No PO on invoice: implied from vendor + open balance
6. 08 Unapproved vendor -> REJECT. 10 Scanned PDF -> Claude vision (or REVIEW if no key)

## Assumptions (mention in the pitch)
Currency INR, GST 18%, tolerance 2% (env TOLERANCE_PCT), only APPROVED invoices consume PO balance, REVIEW means a human decides.

## Added
Draft vendor email on REVIEW/REJECT (Claude, template fallback), Approve/Reject override buttons, fuzzy invoice-number duplicate check (INV-1001 = inv 1001), summary stats (auto-approved %, value, time saved at an assumed 6 min/invoice).

## Free AI option (Gemini)
Get a free key at aistudio.google.com/apikey (no card), then `export GEMINI_API_KEY=...` before `python app.py`. The app tries several Gemini models in order until one works (pin one with GEMINI_MODEL). If the API errors or hits the free rate limit, text PDFs fall back to the regex parser automatically.
