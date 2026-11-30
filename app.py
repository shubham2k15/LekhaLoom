from __future__ import annotations

import csv
import hashlib
import difflib
import io
import json
import asyncio
import os
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
DB = Path(os.getenv("LEKHALOOM_DB", str(DATA / "lekhaloom.db"))).expanduser()
DB.parent.mkdir(parents=True, exist_ok=True)
STATIC = ROOT / "static"

# Load local key/value settings without adding a dotenv dependency.
env_file = ROOT / ".env"
if env_file.exists():
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip().lstrip("\ufeff")
        if line and not line.startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))

app = FastAPI(title="LekhaLoom", description="Voice-first bookkeeping and GST reconciliation demo")


@contextmanager
def db():
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def seed_demo_data(c: sqlite3.Connection) -> None:
    """Populate synthetic sample bookkeeping and GST records for a fresh demo database."""
    count = c.execute("SELECT COUNT(*) FROM purchases").fetchone()[0]
    if not count:
        sample = [
            ("books", "Gupta Electricals", "27AABCU9603R1ZM", "GE-2401", "2026-11-02", 20000, 3600, 23600, "2026-11-20"),
            ("books", "Om Components", "27AAACO1234F1Z2", "OC-117", "2026-11-04", 12000, 2160, 14160, "2026-12-04"),
            ("books", "Sharma Traders", "07AAECS4455G1Z9", "ST-88", "2026-11-07", 8000, 1440, 9440, "2026-11-21"),
            ("books", "National Cables", "27AAACN7788J1Z4", "NC-509", "2026-11-08", 5000, 900, 5900, "2026-11-22"),
            ("books", "Gupta Electricals", "27AABCU9603R1ZM", "GE-2402", "2026-11-12", 10000, 1800, 11800, "2026-12-12"),
            ("gstr2b", "Gupta Electricals", "27AABCU9603R1ZM", "GE-2401", "2026-11-02", 19491.53, 3508.47, 23000, ""),
            ("gstr2b", "Om Components", "27AAACO1234F1Z2", "OC-117", "2026-11-04", 12000, 2160, 14160, ""),
            ("gstr2b", "Sharma Traders", "07AAECS4455G1Z9", "ST-88", "2026-11-07", 8000, 1440, 9440, ""),
            ("gstr2b", "Bright Lamps", "27AAACB1234C1Z6", "BL-401", "2026-11-09", 7000, 1260, 8260, ""),
            ("gstr2b", "Gupta Electricals", "27AABCU9603R1ZM", "GE-2402", "2026-11-12", 10000, 1800, 11800, ""),
        ]
        c.executemany("INSERT INTO purchases(source,supplier,gstin,invoice_no,invoice_date,taxable,tax,total,due_date) VALUES(?,?,?,?,?,?,?,?,?)", sample)
    # Seed extra realistic open balances into existing demo databases once.
    c.execute("INSERT OR IGNORE INTO vouchers(id,date,party,kind,amount,description,status,due_date) VALUES(?,?,?,?,?,?,?,?)", ("seed-credit-sale", "2026-11-05", "Ravi Electrical Store", "credit_sale", 32000, "Credit sale · INV-S-104", "posted", "2026-11-20"))
    c.execute("INSERT OR IGNORE INTO vouchers(id,date,party,kind,amount,description,status) VALUES(?,?,?,?,?,?,?)", ("seed-credit-sale-2", "2026-11-10", "City Lights Shop", "credit_sale", 7500, "Credit sale · INV-S-111", "posted"))
    c.execute("INSERT OR IGNORE INTO vouchers(id,date,party,kind,amount,description,status) VALUES(?,?,?,?,?,?,?)", ("seed-customer-receipt", "2026-11-15", "Ravi Electrical Store", "receipt", 10000, "Part payment received · UPI", "posted"))
    # Explicit due dates belong only to known synthetic sample invoices.
    c.execute("UPDATE purchases SET due_date=CASE invoice_no WHEN 'GE-2401' THEN '2026-11-20' WHEN 'OC-117' THEN '2026-12-04' WHEN 'ST-88' THEN '2026-11-21' WHEN 'NC-509' THEN '2026-11-22' WHEN 'GE-2402' THEN '2026-12-12' ELSE due_date END WHERE source='books' AND invoice_no IN ('GE-2401','OC-117','ST-88','NC-509','GE-2402') AND (due_date IS NULL OR due_date='') AND (raw IS NULL OR raw='')")
    if not c.execute("SELECT 1 FROM vouchers WHERE id='seed-sale'").fetchone():
        c.executemany("INSERT INTO vouchers(id,date,party,kind,amount,description,status) VALUES(?,?,?,?,?,?,?)", [
            ("seed-sale", date.today().isoformat(), "Walk-in customers", "sale", 18500, "Cash sales", "posted"),
            ("seed-expense", date.today().isoformat(), "Office supplies", "expense", 1200, "Stationery", "posted"),
            ("seed-payment", date.today().isoformat(), "Sharma Traders", "payment", 5000, "Supplier payment", "posted"),
        ])


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS vouchers(
          id TEXT PRIMARY KEY, date TEXT NOT NULL, party TEXT NOT NULL, kind TEXT NOT NULL,
          amount REAL NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          due_date TEXT, invoice_no TEXT, gstin TEXT, taxable REAL, tax REAL
        );
        CREATE TABLE IF NOT EXISTS purchases(
          id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, supplier TEXT, gstin TEXT,
          invoice_no TEXT, invoice_date TEXT, taxable REAL DEFAULT 0, tax REAL DEFAULT 0, total REAL DEFAULT 0, raw TEXT, due_date TEXT
        );
        CREATE TABLE IF NOT EXISTS actions(
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', created_at TEXT DEFAULT CURRENT_TIMESTAMP, details TEXT
        );
        CREATE TABLE IF NOT EXISTS voucher_lines(
          id INTEGER PRIMARY KEY AUTOINCREMENT, voucher_id TEXT NOT NULL REFERENCES vouchers(id),
          account TEXT NOT NULL, debit REAL NOT NULL DEFAULT 0, credit REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS audit_events(
          id TEXT PRIMARY KEY, event TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS csv_imports(
          id TEXT PRIMARY KEY, source TEXT NOT NULL, previous_rows TEXT NOT NULL, imported_rows INTEGER NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, restored_at TEXT, filename TEXT, content_sha256 TEXT
        );
        CREATE TABLE IF NOT EXISTS chat_sessions(
          id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)
        # Migrate existing demo databases without replacing user-uploaded data.
        for table, column, declaration in (
            ("purchases", "due_date", "TEXT"), ("vouchers", "due_date", "TEXT"),
            ("vouchers", "invoice_no", "TEXT"), ("vouchers", "gstin", "TEXT"),
            ("vouchers", "taxable", "REAL"), ("vouchers", "tax", "REAL"),
            ("actions", "details", "TEXT"),
        ):
            columns = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
        import_columns = {r[1] for r in c.execute("PRAGMA table_info(csv_imports)")}
        if "filename" not in import_columns:
            c.execute("ALTER TABLE csv_imports ADD COLUMN filename TEXT")
        if "content_sha256" not in import_columns:
            c.execute("ALTER TABLE csv_imports ADD COLUMN content_sha256 TEXT")
        seed_demo_data(c)


init_db()


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=80)


class ApproveIn(BaseModel):
    approved: bool


class DraftUpdateIn(BaseModel):
    party: str = Field(min_length=2, max_length=120)
    amount: float = Field(gt=0, le=1000000000, allow_inf_nan=False)
    date: str
    description: str = Field(min_length=1, max_length=500)
    taxable: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tax: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class InvoiceDraftIn(BaseModel):
    supplier: str = Field(min_length=2, max_length=120)
    invoice_no: str = Field(min_length=1, max_length=80)
    gstin: str | None = Field(default=None, max_length=20)
    invoice_date: str | None = None
    due_date: str | None = None
    taxable: float = Field(ge=0,allow_inf_nan=False)
    tax: float = Field(ge=0,allow_inf_nan=False)
    total: float = Field(gt=0,allow_inf_nan=False)


class ActionStatusIn(BaseModel):
    status: str = Field(pattern="^(reviewed|dismissed)$")


class SupplierMessageIn(BaseModel):
    invoice_no: str = Field(min_length=1,max_length=100)


def money(n: float) -> str:
    return f"₹{n:,.2f}"


def summary() -> dict[str, Any]:
    today = date.today()
    month_start = today.replace(day=1).isoformat()
    month_end = today.isoformat()
    with db() as c:
        rows = c.execute("SELECT kind, SUM(amount) amount FROM vouchers WHERE status='posted' AND date>=? AND date<=? GROUP BY kind", (month_start, month_end)).fetchall()
        balances = {r["kind"]: r["amount"] or 0 for r in rows}
        pending = c.execute("SELECT COUNT(*) FROM vouchers WHERE status='draft'").fetchone()[0]
        inv = c.execute("SELECT COUNT(*) FROM purchases WHERE source IN ('books','manual')").fetchone()[0]
    ar, ap = balances_report()
    sales = balances.get("sale", 0) + balances.get("credit_sale", 0)
    return {"period_start": month_start, "period_end": month_end, "sales": sales, "expenses": balances.get("expense", 0), "purchases": balances.get("purchase", 0), "payments": balances.get("payment", 0), "receipts": balances.get("receipt", 0), "drafts": pending, "book_invoices": inv, "profit": sales-balances.get("expense", 0), "receivables": ar["total"], "payables": ap["total"], "overdue_receivables": ar["overdue"], "overdue_payables": ap["overdue"]}


def key_text(value: str | None) -> str:
    value = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]", "", value)


def balances_report() -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply posted customer receipts/supplier payments FIFO to open invoices."""
    with db() as c:
        books = [dict(r) for r in c.execute("SELECT * FROM purchases WHERE source IN ('books','manual') ORDER BY COALESCE(invoice_date,''), id")]
        vouchers = [dict(r) for r in c.execute("SELECT * FROM vouchers WHERE status='posted' ORDER BY date, created_at")]
    today = date.today()
    def allocate(invoices, payments, name_key):
        left = {}
        for payment in payments:
            party_key = key_text(payment["party"])
            left[party_key] = round(left.get(party_key, 0) + payment["amount"], 2)
        output = []
        for invoice in invoices:
            party = invoice["supplier"] if name_key == "supplier" else invoice["party"]
            total = round(float(invoice["total"] if name_key == "supplier" else invoice["amount"] or 0), 2)
            party_key = key_text(party)
            payment_left = left.get(party_key, 0)
            paid = min(total, payment_left)
            left[party_key] = round(payment_left-paid, 2)
            outstanding = round(total-paid, 2)
            due = invoice.get("due_date")
            try: overdue_days = max(0, (today-date.fromisoformat(due)).days) if due and outstanding > .009 else 0
            except ValueError: overdue_days = 0
            output.append({"party": party, "invoice_no": invoice.get("invoice_no") or "—", "invoice_date": invoice.get("invoice_date") or invoice.get("date"), "due_date": due, "total": total, "paid": round(paid,2), "outstanding": outstanding, "overdue_days": overdue_days, "status": "Paid" if outstanding < .01 else ("Overdue" if overdue_days else ("Due date missing" if not due else "Open"))})
        return output
    bills = [x for x in books if x.get("total")]
    supplier_payments = [v for v in vouchers if v["kind"] == "payment"]
    customer_invoices = [v for v in vouchers if v["kind"] == "credit_sale"]
    receipts = [v for v in vouchers if v["kind"] == "receipt"]
    payables = allocate(bills, supplier_payments, "supplier")
    receivables = allocate(customer_invoices, receipts, "party")
    def rollup(rows):
        open_rows = [r for r in rows if r["outstanding"] > .009]
        return {"total": round(sum(r["outstanding"] for r in rows),2), "overdue": round(sum(r["outstanding"] for r in rows if r["overdue_days"]),2), "invoices": rows, "open": open_rows}
    return rollup(receivables), rollup(payables)


def reconcile() -> list[dict[str, Any]]:
    with db() as c:
        books = [dict(r) for r in c.execute("SELECT * FROM purchases WHERE source IN ('books','manual')")]
        gst = [dict(r) for r in c.execute("SELECT * FROM purchases WHERE source='gstr2b'")]
    result = []
    used: set[int] = set()
    book_counts: dict[str,int] = {}
    gst_counts: dict[str,int] = {}
    for row in books: book_counts[key_text(row.get("invoice_no"))] = book_counts.get(key_text(row.get("invoice_no")),0)+1
    for row in gst: gst_counts[key_text(row.get("invoice_no"))] = gst_counts.get(key_text(row.get("invoice_no")),0)+1
    for b in books:
        invoice_key = key_text(b.get("invoice_no"))
        candidates = [(i, g) for i, g in enumerate(gst) if i not in used and invoice_key and key_text(g.get("invoice_no")) == invoice_key]
        fuzzy = False
        if not candidates and invoice_key:
            near=[]
            for i,g in enumerate(gst):
                gst_key=key_text(g.get("invoice_no"))
                same_party=(key_text(b.get("gstin")) and key_text(b.get("gstin"))==key_text(g.get("gstin"))) or (key_text(b.get("supplier")) and key_text(b.get("supplier"))==key_text(g.get("supplier")))
                ratio=difflib.SequenceMatcher(None,invoice_key,gst_key).ratio() if gst_key else 0
                if i not in used and same_party and ratio>=.86: near.append((i,g,ratio))
            if near:
                near.sort(key=lambda x:x[2],reverse=True)
                candidates=[(near[0][0],near[0][1])]
                fuzzy=True
        if not candidates:
            duplicate = "Possible duplicate in books" if invoice_key and book_counts.get(invoice_key,0)>1 else "Books only"
            result.append({**b, "status": duplicate, "difference": None, "gst_total": None, "gst_tax": None})
            continue
        # Prefer a same-GSTIN/supplier record when invoice numbers repeat.
        candidates.sort(key=lambda pair: (key_text(pair[1].get("gstin")) != key_text(b.get("gstin")), key_text(pair[1].get("supplier")) != key_text(b.get("supplier"))))
        i, g = candidates[0]
        used.add(i)
        reasons = []
        if fuzzy: reasons.append("Invoice number differs")
        book_gstin=key_text(b.get("gstin")); gst_gstin=key_text(g.get("gstin"))
        if not book_gstin: reasons.append("GSTIN missing in books")
        elif not gst_gstin: reasons.append("GSTIN missing in GSTR-2B")
        elif book_gstin != gst_gstin: reasons.append("GSTIN differs")
        if key_text(b.get("supplier")) != key_text(g.get("supplier")): reasons.append("Supplier name differs")
        if abs((b["taxable"] or 0)-(g["taxable"] or 0)) > 1: reasons.append("Taxable value differs")
        if abs((b["total"] or 0)-(g["total"] or 0)) > 1: reasons.append("Invoice total differs")
        if abs((b["tax"] or 0)-(g["tax"] or 0)) > 1: reasons.append("Tax amount differs")
        duplicate = book_counts.get(invoice_key,0)>1 or gst_counts.get(invoice_key,0)>1
        if duplicate: reasons.insert(0,"Possible duplicate invoice number")
        result.append({**b, "gst_total": g["total"], "gst_tax": g["tax"], "gst_taxable":g["taxable"], "gst_invoice_no":g["invoice_no"], "gst_supplier": g.get("supplier"), "gst_gstin":g.get("gstin"), "difference": round((b["total"] or 0)-(g["total"] or 0), 2), "status": "; ".join(reasons) if reasons else "Matched"})
    for i, g in enumerate(gst):
        if i not in used:
            invoice_key=key_text(g.get("invoice_no"))
            status="Possible duplicate in GSTR-2B" if invoice_key and gst_counts.get(invoice_key,0)>1 else "GSTR-2B only"
            result.append({**g, "gst_total": g["total"], "difference": None, "status": status})
    return result


def load_session(session_id: str | None) -> dict[str, Any]:
    if not session_id:
        return {"history": [], "pending_draft": None, "last_invoice": None}
    with db() as c:
        row = c.execute("SELECT state FROM chat_sessions WHERE id=?", (session_id,)).fetchone()
    if not row:
        return {"history": [], "pending_draft": None, "last_invoice": None}
    try:
        data = json.loads(row["state"])
        return {
            "history": list(data.get("history") or [])[-12:],
            "pending_draft": data.get("pending_draft"),
            "last_invoice": data.get("last_invoice"),
        }
    except (json.JSONDecodeError, TypeError):
        return {"history": [], "pending_draft": None, "last_invoice": None}


def save_session(session_id: str | None, state: dict[str, Any]) -> None:
    if not session_id:
        return
    compact = {
        "history": list(state.get("history") or [])[-12:],
        "pending_draft": state.get("pending_draft"),
        "last_invoice": state.get("last_invoice"),
    }
    with db() as c:
        c.execute(
            "INSERT INTO chat_sessions(id, state, updated_at) VALUES(?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(id) DO UPDATE SET state=excluded.state, updated_at=CURRENT_TIMESTAMP",
            (session_id, json.dumps(compact, ensure_ascii=False)),
        )


def record_turn(session_id: str | None, user_text: str, assistant_text: str, **updates: Any) -> None:
    if not session_id:
        return
    state = load_session(session_id)
    state["history"].append({"role": "user", "text": user_text[:600]})
    state["history"].append({"role": "model", "text": assistant_text[:600]})
    for key, val in updates.items():
        state[key] = val
    save_session(session_id, state)


def detect_kind(message: str) -> str | None:
    low = message.lower()
    if any(w in low for w in ("credit sale", "on credit", "udhaar", "udhar", "उधार बिक्री")): return "credit_sale"
    if re.search(r"\b(?:sale|sales|sold|becha|bechi|bika|biki)\b", low) or "बिक्री" in low: return "sale"
    if re.search(r"\b(?:received|receive|mila|mile|mili|aaya|aaye)\b", low) or "प्राप्त हुए" in low: return "receipt"
    if re.search(r"\b(?:payment|paid|pay kiya|pay kiye|diye|diya|bhugtan)\b", low) or "भुगतान किया" in low: return "payment"
    if re.search(r"\b(?:expense|stationery|rent|kharch|kharcha|bill paid)\b", low) or any(w in low for w in ("electricity bill", "खर्च")): return "expense"
    if re.search(r"\b(?:purchase|purchased|bought|kharida|khareeda|kharidi)\b", low) or "खरीदा" in low: return "purchase"
    return None


def extract_amount(message: str) -> float | None:
    """Extract rupee amount while ignoring alphanumeric invoice numbers and GSTINs."""
    # Strip GSTINs and invoice/reference tokens (e.g. GE-2401, ST-88, INV-S-104) before scanning numbers.
    cleaned = re.sub(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]\dZ[A-Z\d]\b", " ", message, flags=re.I)
    cleaned = re.sub(r"\b[A-Za-z]{1,6}[-/]\d[\w/-]*\b", " ", cleaned)
    unit_map = {"k": 1000, "thousand": 1000, "hazaar": 1000, "hazar": 1000, "lakh": 100000, "lac": 100000, "crore": 10000000}
    patterns = (
        r"(?:₹|rs\.?|rupees?|rupaye?|inr)\s*([\d,]+(?:\.\d{1,2})?)\s*(k|thousand|hazaar|hazar|lakh|lac|crore)?\b",
        r"\b([\d,]+(?:\.\d{1,2})?)\s*(k|thousand|hazaar|hazar|lakh|lac|crore)\b",
        r"\b([\d,]+(?:\.\d{1,2})?)\s*(?:rupees?|rupaye?|rs\.?|inr)\b",
        r"(?<![A-Za-z0-9-])([\d,]+(?:\.\d{1,2})?)(?![A-Za-z0-9-])",
    )
    for pattern in patterns:
        match = re.search(pattern, cleaned, re.I)
        if not match:
            continue
        try:
            amount = float(Decimal(match.group(1).replace(",", "")))
        except InvalidOperation:
            continue
        unit = (match.group(2) if match.lastindex and match.lastindex >= 2 else "") or ""
        amount = round(amount * unit_map.get(unit.lower(), 1), 2)
        if amount > 0:
            return amount
    return None


def clean_party_reply(message: str) -> str | None:
    text = re.sub(r"^(?:to|from|for|with|ko|se|maine)\s+", "", message.strip(), flags=re.I)
    text = re.sub(r"\s+(?:ko|se)$", "", text, flags=re.I).strip(" .,:;-\t")
    if not text or re.fullmatch(r"[\d,.\s]+", text):
        return None
    if text.lower() in {"cancel", "stop", "nahi", "chhodo", "nevermind", "skip"}:
        return None
    return text[:80]


def extract_party(message: str, kind: str) -> str | None:
    patterns = (
        r"\bmaine\s+(.+?)\s+se\s+(?:₹?\s*)[\d,]+",
        r"\b(.+?)\s+se\s+[₹]?\s*[\d,]+",
        r"\b(.+?)\s+ko\s+[₹]?\s*[\d,]+",
        r"\b(?:paid|pay|received from|sold to|bought from)\s+([A-Za-z][A-Za-z &'.-]{1,60}?)(?=\s+(?:against|for|of|worth|amount|invoice|₹|rs\.?|[\d,]+)|[,.!?]|$)",
        r"\b(?:from|to)\s+([A-Za-z][A-Za-z &'.-]{1,60}?)(?=\s+(?:against|for|of|worth|amount|invoice|₹|rs\.?|[\d,]+)|[,.!?]|$)",
    )
    for pattern in patterns:
        match = re.search(pattern, message, re.I)
        if match:
            party = match.group(1).strip(" .,:;-\t")
            party = re.sub(r"^(?:maine|from|to|paid|pay)\s+", "", party, flags=re.I).strip()
            if party and not re.fullmatch(r"[\d,]+(?:\.\d+)?", party): return party[:80]
    if kind == "sale" and re.search(r"cash|nakad", message, re.I): return "Walk-in customers"
    if kind == "expense": return "Business expense"
    return None


def journal_lines(kind: str, amount: float) -> list[dict[str, Any]]:
    accounts = {
        "sale": ("Cash / Bank", "Sales"), "credit_sale": ("Accounts receivable", "Sales"),
        "purchase": ("Purchases / Inventory", "Accounts payable"), "expense": ("Expense", "Cash / Bank"),
        "payment": ("Accounts payable", "Cash / Bank"), "receipt": ("Cash / Bank", "Accounts receivable"),
    }
    debit, credit = accounts[kind]
    return [{"account": debit, "debit": round(amount, 2), "credit": 0.0}, {"account": credit, "debit": 0.0, "credit": round(amount, 2)}]


def voucher_journal(row: Any) -> list[dict[str, Any]]:
    amount=float(row["amount"])
    if row["kind"]=="purchase" and row["taxable"] is not None and row["tax"] is not None and float(row["tax"])>0:
        return [{"account":"Purchases / Inventory","debit":round(float(row["taxable"]),2),"credit":0.0},{"account":"GST on purchase · review","debit":round(float(row["tax"]),2),"credit":0.0},{"account":"Accounts payable","debit":0.0,"credit":round(amount,2)}]
    return journal_lines(row["kind"],amount)


def backfill_posted_journals() -> None:
    with db() as c:
        rows=[dict(r) for r in c.execute("SELECT * FROM vouchers WHERE status='posted'")]
        for row in rows:
            if c.execute("SELECT 1 FROM voucher_lines WHERE voucher_id=? LIMIT 1",(row["id"],)).fetchone(): continue
            try: lines=voucher_journal(row)
            except KeyError: continue
            c.executemany("INSERT INTO voucher_lines(voucher_id,account,debit,credit) VALUES(?,?,?,?)",[(row["id"],x["account"],x["debit"],x["credit"]) for x in lines])


backfill_posted_journals()


def create_draft_record(kind: str, amount: float, party: str, description: str = "", entry_date: str | None = None) -> dict[str, Any]:
    """Validate and persist a balanced voucher draft without posting it."""
    if kind not in ("sale", "credit_sale", "purchase", "expense", "payment", "receipt"):
        raise ValueError("Unsupported transaction type")
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("Amount must be greater than zero")
    clean_party = party.strip()[:120]
    if len(clean_party) < 2:
        raise ValueError("Customer or supplier name is required")
    iso_date = normalize_date(entry_date or "") or date.today().isoformat()
    desc = (description or f"{kind.replace('_', ' ').title()} · {clean_party}").strip()[:500]
    uid = str(uuid.uuid4())[:8]
    with db() as c:
        c.execute(
            "INSERT INTO vouchers(id,date,party,kind,amount,description,status) VALUES(?,?,?,?,?,?,?)",
            (uid, iso_date, clean_party, kind, amount, desc, "draft"),
        )
        c.execute(
            "INSERT INTO audit_events(id,event,details) VALUES(?,?,?)",
            (str(uuid.uuid4()), "draft_created", json.dumps({"voucher_id": uid, "kind": kind, "party": clean_party, "amount": amount})),
        )
    return {
        "id": uid, "date": iso_date, "party": clean_party, "kind": kind,
        "amount": amount, "description": desc, "status": "draft", "journal": journal_lines(kind, amount),
    }


def create_draft(message: str) -> dict[str, Any] | None:
    kind = detect_kind(message)
    if not kind:
        return None
    amount = extract_amount(message)
    party = extract_party(message, kind)
    if not amount:
        return {"needs_amount": True, "kind": kind, "party": party}
    if not party:
        return {"needs_party": True, "kind": kind, "amount": amount}
    return create_draft_record(kind, amount, party, message.strip())


def supplier_message(record: dict[str, Any]) -> dict[str, Any]:
    status = record["status"]
    supplier = record.get("supplier") or "Supplier"
    invoice = record.get("invoice_no") or "the invoice"
    if status.startswith("Possible duplicate"):
        body = f"Hello {supplier}, invoice number {invoice} appears more than once in the files we reviewed. Could you confirm whether these are separate invoices or duplicates, and share the correct document details? We are holding this for review and have not made an accounting adjustment. Thank you."
    elif status == "Books only":
        body = f"Hello {supplier}, our purchase records show invoice {invoice} dated {record.get('invoice_date') or '—'} for ₹{float(record.get('total') or 0):,.2f}, but it is not visible in the GSTR-2B file we reviewed. Could you please confirm the filing/reporting status and let us know if a correction is needed? This is a request for clarification only. Thank you."
    elif status == "GSTR-2B only":
        body = f"Hello {supplier}, invoice {invoice} appears in the GSTR-2B file we reviewed for ₹{float(record.get('gst_total') or record.get('total') or 0):,.2f}, but we cannot find it in our purchase records. Could you please confirm the invoice details and share a copy if appropriate? Thank you."
    else:
        body = f"Hello {supplier}, we are reviewing invoice {invoice}. Our books show ₹{float(record.get('total') or 0):,.2f} while the GSTR-2B file we reviewed shows ₹{float(record.get('gst_total') or 0):,.2f} (difference ₹{abs(float(record.get('difference') or 0)):,.2f}). Could you please confirm the correct invoice value and tax details? Thank you."
    item = {"id": str(uuid.uuid4())[:8], "kind": "supplier_clarification", "supplier": supplier, "invoice_no": invoice, "body": body, "status": "draft"}
    with db() as c:
        c.execute("INSERT INTO actions(id,kind,body,status,details) VALUES(?,?,?,?,?)", (item["id"],item["kind"],body,"draft",json.dumps({"supplier":supplier,"invoice_no":invoice})))
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)", (str(uuid.uuid4()),"supplier_message_drafted",json.dumps({"action_id":item["id"],"invoice_no":invoice})))
    return item


def investigate_discrepancy(record: dict[str, Any]) -> dict[str, Any]:
    """Compare books and GSTR-2B fields deterministically and explain the likely issue."""
    supplier = record.get("supplier") or "Supplier"
    invoice_no = record.get("invoice_no") or "—"
    status = record.get("status") or "Needs review"
    if status == "Books only":
        explanation = (
            f"{supplier} invoice {invoice_no} ({money(float(record.get('total') or 0))}, "
            f"taxable {money(float(record.get('taxable') or 0))}, GST {money(float(record.get('tax') or 0))}) "
            f"is in your purchase books but missing from GSTR-2B. Likely issue: supplier has not reported it in GSTR-1/IFF yet, "
            f"reported under a different GSTIN/invoice number, or it falls in another return period."
        )
        return {"invoice_no": invoice_no, "supplier": supplier, "status": status, "explanation": explanation}
    if status == "GSTR-2B only":
        total = float(record.get("gst_total") or record.get("total") or 0)
        explanation = (
            f"{supplier} invoice {invoice_no} appears in GSTR-2B for {money(total)} "
            f"(taxable {money(float(record.get('taxable') or 0))}, GST {money(float(record.get('tax') or 0))}), "
            f"but is absent from your purchase books. Likely issue: unrecorded purchase bill, typo in your invoice number, or a supplier billing error."
        )
        return {"invoice_no": invoice_no, "supplier": supplier, "status": status, "explanation": explanation}
    books_taxable = round(float(record.get("taxable") or 0), 2)
    books_tax = round(float(record.get("tax") or 0), 2)
    books_total = round(float(record.get("total") or 0), 2)
    gst_taxable = round(float(record.get("gst_taxable") or 0), 2)
    gst_tax = round(float(record.get("gst_tax") or 0), 2)
    gst_total = round(float(record.get("gst_total") or 0), 2)
    taxable_diff = round(books_taxable - gst_taxable, 2)
    tax_diff = round(books_tax - gst_tax, 2)
    total_diff = round(books_total - gst_total, 2)
    reasons = []
    if abs(taxable_diff) > 1 or abs(tax_diff) > 1 or abs(total_diff) > 1:
        reasons.append(
            f"Books record taxable {money(books_taxable)} + GST {money(books_tax)} = {money(books_total)}, "
            f"whereas GSTR-2B shows taxable {money(gst_taxable)} + GST {money(gst_tax)} = {money(gst_total)} "
            f"(total difference {money(total_diff)}: taxable {money(taxable_diff)}, GST {money(tax_diff)})."
        )
        reasons.append("Likely issue: supplier reported a discounted/revised taxable value, issued a credit note, or entered a different invoice amount.")
    if record.get("gst_gstin") and key_text(record.get("gstin")) != key_text(record.get("gst_gstin")):
        reasons.append(f"GSTIN differs (books {record.get('gstin') or 'missing'} vs GSTR-2B {record.get('gst_gstin')}).")
    if record.get("gst_invoice_no") and key_text(invoice_no) != key_text(record.get("gst_invoice_no")):
        reasons.append(f"Invoice number formatting differs (books {invoice_no} vs GSTR-2B {record.get('gst_invoice_no')}).")
    explanation = f"{supplier} invoice {invoice_no}: " + (" ".join(reasons) if reasons else status)
    return {
        "invoice_no": invoice_no, "supplier": supplier, "status": status,
        "books_taxable": books_taxable, "books_tax": books_tax, "books_total": books_total,
        "gst_taxable": gst_taxable, "gst_tax": gst_tax, "gst_total": gst_total,
        "taxable_diff": taxable_diff, "tax_diff": tax_diff, "difference": total_diff,
        "explanation": explanation,
    }


def list_pending_drafts() -> list[dict[str, Any]]:
    with db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM vouchers WHERE status='draft' ORDER BY date DESC, created_at DESC")]
    for row in rows:
        try:
            row["journal"] = voucher_journal(row)
        except KeyError:
            row["journal"] = []
    return rows


def find_reconciliation_targets(query: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records = reconcile()
    issues = [x for x in records if x["status"] != "Matched"]
    qkey = key_text(query)
    matched_issues = []
    if qkey:
        for row in issues:
            inv_key = key_text(row.get("invoice_no"))
            sup_key = key_text(row.get("supplier"))
            if (inv_key and inv_key in qkey) or (sup_key and (sup_key in qkey or qkey in sup_key)):
                matched_issues.append(row)
        if not matched_issues:
            tokens = [
                token for token in re.findall(r"[A-Za-z0-9]{3,}", query.lower())
                if token not in {"check", "which", "invoice", "invoices", "mismatch", "mismatches", "reconcile", "reconciliation", "detail", "details", "about", "show", "tell", "what", "gstin", "karo", "explain", "diff", "difference", "status", "message", "draft", "supplier", "gstr", "gstr2b"}
            ]
            for row in issues:
                hay = f"{row.get('supplier') or ''} {row.get('invoice_no') or ''}".lower()
                if any(tok in hay for tok in tokens):
                    matched_issues.append(row)
    selected = matched_issues if matched_issues else issues
    selected.sort(key=lambda r: (
        0 if (qkey and key_text(r.get("invoice_no")) in qkey) else 1,
        0 if r.get("difference") is not None else 1,
    ))
    return records, selected


def local_answer(message: str, session_id: str | None = None) -> dict[str, Any]:
    low = message.lower()
    state = load_session(session_id)
    pending = state.get("pending_draft")

    # Handle multi-turn slot-filling replies when the previous turn asked for missing details.
    if pending:
        if low.strip() in {"cancel", "stop", "nahi", "chhodo", "nevermind", "forget it"}:
            record_turn(session_id, message, "Cancelled that pending draft.", pending_draft=None)
            return {"answer": "Okay, I cancelled that incomplete transaction draft.", "type": "clarification"}
        if pending.get("needs") == "party" and not detect_kind(message) and not extract_amount(message):
            party = clean_party_reply(message)
            if party:
                draft = create_draft_record(pending["kind"], pending["amount"], party, f"{pending.get('description', '')} · {party}".strip(" ·"))
                ans = f"I prepared a {draft['kind'].replace('_', ' ')} draft for {money(draft['amount'])} with {draft['party']}. The debit and credit entries balance. Review it in Draft approvals before posting."
                record_turn(session_id, message, ans, pending_draft=None)
                return {"answer": ans, "type": "draft", "draft": draft}
        if pending.get("needs") == "amount" and not detect_kind(message):
            amount = extract_amount(message)
            if amount:
                party = pending.get("party") or extract_party(message, pending["kind"])
                if party:
                    draft = create_draft_record(pending["kind"], amount, party, pending.get("description") or message.strip())
                    ans = f"I prepared a {draft['kind'].replace('_', ' ')} draft for {money(draft['amount'])} with {draft['party']}. The debit and credit entries balance. Review it in Draft approvals before posting."
                    record_turn(session_id, message, ans, pending_draft=None)
                    return {"answer": ans, "type": "draft", "draft": draft}
                ans = f"Got {money(amount)} for the {pending['kind'].replace('_', ' ')}. Which customer or supplier should I attach it to?"
                record_turn(session_id, message, ans, pending_draft={"kind": pending["kind"], "amount": amount, "needs": "party", "description": pending.get("description") or message.strip()})
                return {"answer": ans, "type": "clarification"}

    data = summary()
    if any(x in low for x in ("pending draft", "pending drafts", "drafts waiting", "show my drafts", "unapproved")):
        drafts = list_pending_drafts()
        if not drafts:
            ans = "There are no pending drafts waiting for review."
        else:
            items = ", ".join(f"{d['kind'].replace('_', ' ')} {money(d['amount'])} ({d['party']})" for d in drafts[:4])
            ans = f"You have {len(drafts)} draft(s) waiting for review: {items}. Approve or edit them in Draft approvals."
        record_turn(session_id, message, ans)
        return {"answer": ans, "type": "drafts_list", "drafts": drafts}

    is_question = bool(re.search(r"\b(?:how|what|which|who|why|show|list|total|summary|report|check|explain|investigate|compare|tell|kitna|kitne|kitni|kaun|kaunse|kis|kya|kyu|overdue|baki|baaki)\b", low)) or low.strip().endswith("?")
    explicit_command = bool(re.search(r"\b(?:record|log|add|enter|create|book)\b", low))
    draft = create_draft(message) if (not is_question or explicit_command) else None
    if draft and draft.get("needs_amount"):
        party_note = f" with {draft['party']}" if draft.get("party") else ""
        ans = f"I understood this as a {draft['kind'].replace('_', ' ')}{party_note}. What amount should I record?"
        record_turn(session_id, message, ans, pending_draft={"kind": draft["kind"], "party": draft.get("party"), "needs": "amount", "description": message.strip()})
        return {"answer": ans, "type": "clarification"}
    if draft and draft.get("needs_party"):
        ans = f"I heard a {draft['kind'].replace('_', ' ')} for {money(draft['amount'])}. Which customer or supplier should I attach it to?"
        record_turn(session_id, message, ans, pending_draft={"kind": draft["kind"], "amount": draft["amount"], "needs": "party", "description": message.strip()})
        return {"answer": ans, "type": "clarification"}
    if draft:
        ans = f"I prepared a {draft['kind'].replace('_', ' ')} draft for {money(draft['amount'])} with {draft['party']}. The debit and credit entries balance. Review it in Draft approvals before posting."
        record_turn(session_id, message, ans, pending_draft=None)
        return {"answer": ans, "type": "draft", "draft": draft}

    wants_followup = any(x in low for x in ("message", "follow up", "follow-up", "clarification", "email", "contact", "likho", "bhejo"))
    if wants_followup and any(x in low for x in ("supplier", "mismatch", "difference", "invoice", "gupta", "them", "him", "her", "draft")) or (wants_followup and state.get("last_invoice")):
        records, matched = find_reconciliation_targets(message)
        target = matched[0] if len(matched) == 1 or any(key_text(r.get("supplier")) in key_text(message) or key_text(r.get("invoice_no")) in key_text(message) for r in matched) else None
        if not target and state.get("last_invoice"):
            target = next((r for r in records if r["status"] != "Matched" and key_text(r.get("invoice_no")) == key_text(state["last_invoice"])), None)
        if target:
            action = supplier_message(target)
            ans = f"I drafted a supplier clarification for {action['supplier']} (invoice {action['invoice_no']}) in Supplier follow-ups. Nothing has been sent."
            record_turn(session_id, message, ans, last_invoice=target.get("invoice_no"))
            return {"answer": ans, "type": "action", "action": action}

    balance_words = ("outstanding", "payable", "payables", "receivable", "receivables", "pending payment", "overdue", "need to pay", "do i owe", "owe", "owed", "kitna dena", "kitna lena", "paisa baki", "paisa baaki", "udhaar", "udhar")
    reconciliation_words = ("mismatch", "reconcil", "2b", "match nahi", "gadbad", "farak", "antar", "difference", "explain")
    if any(x in low for x in reconciliation_words) or ("invoice" in low and not any(x in low for x in balance_words)):
        records, issues = find_reconciliation_targets(message)
        if not records:
            answer = "No purchase or GSTR-2B rows are loaded yet. Upload both CSV files to compare them."
        elif not issues:
            answer = "All uploaded invoice records are matched."
        elif len(issues) == 1 or any(key_text(r.get("invoice_no")) in key_text(message) or key_text(r.get("supplier")) in key_text(message) for r in issues):
            investigations = [investigate_discrepancy(r) for r in issues[:3]]
            first = issues[0]
            detail = investigations[0]
            extra = " " + " ".join(x["explanation"] for x in investigations[1:]) if len(investigations) > 1 else ""
            more = f" ({len(issues) - len(investigations)} more issue(s) also need review.)" if len(issues) > len(investigations) else ""
            answer = f"{detail['explanation']}{extra}{more} Would you like me to draft a supplier clarification message for {detail['supplier']}?"
            record_turn(session_id, message, answer, last_invoice=first.get("invoice_no"))
            return {"answer": answer, "type": "reconciliation", "records": issues[:8], "investigation": detail, "investigations": investigations}
        else:
            parts = [f"I found {len(issues)} invoice issue(s). "]
            for x in issues[:3]:
                if x["status"] == "Books only": parts.append(f"{x['supplier']} invoice {x['invoice_no']} is in books ({money(float(x.get('total') or 0))}) but missing from GSTR-2B. ")
                elif x["status"] == "GSTR-2B only": parts.append(f"{x['supplier']} invoice {x['invoice_no']} is in GSTR-2B ({money(float(x.get('gst_total') or x.get('total') or 0))}) but not in books. ")
                elif x.get("difference") is not None and abs(x["difference"]) > 1: parts.append(f"{x['supplier']} invoice {x['invoice_no']} differs by {money(x['difference'])} (books {money(x['total'])}, GSTR-2B {money(x['gst_total'])}). ")
                else: parts.append(f"{x['supplier']} invoice {x['invoice_no']} needs review: {x['status']}. ")
            answer = "".join(parts).strip()
        record_turn(session_id, message, answer, last_invoice=issues[0].get("invoice_no") if issues else None)
        return {"answer": answer, "type": "reconciliation", "records": issues[:8]}

    if any(x in low for x in balance_words):
        ar, ap = balances_report()
        customer_query = any(x in low for x in ("customer", "customers", "receivable", "receivables", "lena", "receive", "owe me", "owes me", "ravi", "city lights"))
        supplier_query = any(x in low for x in ("supplier", "suppliers", "payable", "payables", "dena", "payment", "owe to", "do i owe", "need to pay"))
        if customer_query and not supplier_query:
            top = ", ".join(r["party"] + " " + money(r["outstanding"]) + (f" ({r['overdue_days']}d overdue)" if r["overdue_days"] else "") for r in ar["open"][:4]) or "none"
            ans = f"Open customer receivables total {money(ar['total'])}; overdue is {money(ar['overdue'])}. Customers: {top}."
            record_turn(session_id, message, ans)
            return {"answer": ans, "type": "balances", "balances": ar}
        if supplier_query and not customer_query:
            top = ", ".join(r["party"] + " " + money(r["outstanding"]) + (f" ({r['overdue_days']}d overdue)" if r["overdue_days"] else "") for r in ap["open"][:4]) or "none"
            ans = f"Open supplier payables total {money(ap['total'])}; overdue is {money(ap['overdue'])}. Suppliers: {top}."
            record_turn(session_id, message, ans)
            return {"answer": ans, "type": "balances", "balances": ap}
        ans = f"Open customer receivables are {money(ar['total'])} ({money(ar['overdue'])} overdue). Supplier payables are {money(ap['total'])} ({money(ap['overdue'])} overdue)."
        record_turn(session_id, message, ans)
        return {"answer": ans, "type": "balances", "receivables": ar, "payables": ap}

    if any(x in low for x in ("profit", "expense", "sales", "sale", "summary", "financial", "position", "hisaab", "hisab")):
        ans = f"For {data['period_start']} through {data['period_end']}, posted sales are {money(data['sales'])}, recorded operating expenses are {money(data['expenses'])}, and their simple difference is {money(data['profit'])}. This is not net profit: inventory costs, taxes, drawings and other adjustments are not fully modeled."
        record_turn(session_id, message, ans)
        return {"answer": ans, "type": "finance"}
    if ("paid" in low or "payments" in low or "diya" in low or "diye" in low) and ("how much" in low or "total" in low or "supplier" in low or "kitna" in low):
        ans = f"Posted supplier payments this month total {money(data['payments'])}. This is the payment ledger total; review individual entries for exact allocation."
        record_turn(session_id, message, ans)
        return {"answer": ans, "type": "finance"}
    if ("received" in low or "receipts" in low or "mila" in low) and ("how much" in low or "total" in low or "customer" in low or "kitna" in low):
        ans = f"Posted customer receipts this month total {money(data['receipts'])}. This is the receipt ledger total; check each invoice allocation separately."
        record_turn(session_id, message, ans)
        return {"answer": ans, "type": "finance"}
    if any(x in low for x in ("hello", "hi", "namaste", "help")):
        return {"answer": "Namaste! I can record a sale, purchase, expense or payment; reconcile purchase invoices with GSTR-2B; or summarize the sample ledger. Try: ‘I bought 25,000 rupees from Gupta Electricals’ or ‘Check my GSTR-2B mismatches.’", "type": "help"}
    return {"answer": "I can help record a transaction, check GST reconciliation, or summarize the demo ledger. For a draft, include a transaction type and amount, for example: ‘Aaj 5,000 rupees ki cash sale hui.’", "type": "help"}


def execute_business_tool(name: str, args: dict[str, Any], session_id: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run a deterministic business tool for Gemini function calling and capture UI metadata."""
    args = args or {}
    if name == "get_ledger_summary":
        return summary(), {"type": "finance"}
    if name == "get_open_balances":
        ar, ap = balances_report()
        focus = str(args.get("focus") or "all").lower()
        if focus == "receivables":
            return {"receivables": ar}, {"type": "balances", "balances": ar}
        if focus == "payables":
            return {"payables": ap}, {"type": "balances", "balances": ap}
        return {"receivables": ar, "payables": ap}, {"type": "balances", "receivables": ar, "payables": ap}
    if name == "investigate_gst_reconciliation":
        query = str(args.get("query") or "")
        records, issues = find_reconciliation_targets(query)
        investigations = [investigate_discrepancy(row) for row in issues[:5]]
        state_update = {"last_invoice": issues[0].get("invoice_no")} if issues else {}
        if state_update and session_id:
            st = load_session(session_id)
            st.update(state_update)
            save_session(session_id, st)
        return {"total_records": len(records), "issue_count": len(issues), "issues": investigations}, {"type": "reconciliation", "records": issues[:8]}
    if name == "create_transaction_draft":
        kind = str(args.get("kind") or "").lower().strip()
        amount = args.get("amount")
        party = str(args.get("party") or "").strip()
        desc = str(args.get("description") or "").strip()
        entry_date = str(args.get("entry_date") or "").strip() or None
        if kind not in ("sale", "credit_sale", "purchase", "expense", "payment", "receipt"):
            return {"error": "Ask the user whether this is a sale, credit sale, purchase, expense, payment, or receipt."}, {"type": "clarification"}
        if not amount or float(amount) <= 0:
            if session_id:
                st = load_session(session_id)
                st["pending_draft"] = {"kind": kind, "party": party or None, "needs": "amount", "description": desc}
                save_session(session_id, st)
            return {"needs_amount": True, "kind": kind, "party": party}, {"type": "clarification"}
        if not party:
            if session_id:
                st = load_session(session_id)
                st["pending_draft"] = {"kind": kind, "amount": float(amount), "needs": "party", "description": desc}
                save_session(session_id, st)
            return {"needs_party": True, "kind": kind, "amount": float(amount)}, {"type": "clarification"}
        draft = create_draft_record(kind, float(amount), party, desc or f"{kind.replace('_', ' ').title()} · {party}", entry_date)
        return {"draft": draft, "note": "Created as draft only. User must review and approve before posting."}, {"type": "draft", "draft": draft}
    if name == "draft_supplier_message":
        target_q = str(args.get("target") or "")
        records, matched = find_reconciliation_targets(target_q)
        target = matched[0] if matched else None
        if not target:
            st = load_session(session_id)
            if st.get("last_invoice"):
                target = next((r for r in records if r["status"] != "Matched" and key_text(r.get("invoice_no")) == key_text(st["last_invoice"])), None)
        if not target:
            return {"error": "No unresolved invoice discrepancy matched that supplier or invoice number."}, {"type": "reconciliation"}
        action = supplier_message(target)
        return {"action": action, "note": "Draft saved in Supplier follow-ups. Nothing has been sent."}, {"type": "action", "action": action}
    if name == "list_pending_drafts":
        drafts = list_pending_drafts()
        return {"count": len(drafts), "drafts": drafts}, {"type": "drafts_list", "drafts": drafts}
    return {"error": f"Unknown tool: {name}"}, {"type": "assistant"}


async def google_answer(message: str, session_id: str | None = None) -> dict[str, Any] | None:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        return None

    async def _run_with_tools() -> dict[str, Any] | None:
        client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
        model_name = os.getenv("GEMINI_TEXT_MODEL", os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
        declarations = [
            types.FunctionDeclaration(name="get_ledger_summary", description="Get posted sales, expenses, surplus, payments, receipts, receivables, and payables totals for this month.", parameters_json_schema={"type": "object", "properties": {}}),
            types.FunctionDeclaration(name="get_open_balances", description="Get open and overdue customer receivables and supplier payables with invoice details.", parameters_json_schema={"type": "object", "properties": {"focus": {"type": "string", "enum": ["all", "receivables", "payables"]}}}),
            types.FunctionDeclaration(name="investigate_gst_reconciliation", description="Compare purchase books and GSTR-2B records, calculate differences, and explain discrepancies.", parameters_json_schema={"type": "object", "properties": {"query": {"type": "string", "description": "Optional supplier name or invoice number to focus on"}}}),
            types.FunctionDeclaration(name="create_transaction_draft", description="Prepare a balanced voucher draft (never posts automatically). Call when the user wants to record a sale, credit_sale, purchase, expense, payment, or receipt.", parameters_json_schema={"type": "object", "properties": {"kind": {"type": "string", "enum": ["sale", "credit_sale", "purchase", "expense", "payment", "receipt"]}, "amount": {"type": "number"}, "party": {"type": "string"}, "description": {"type": "string"}, "entry_date": {"type": "string"}}, "required": ["kind"]}),
            types.FunctionDeclaration(name="draft_supplier_message", description="Create a copy-ready supplier clarification draft for an unresolved GST discrepancy (never sends automatically).", parameters_json_schema={"type": "object", "properties": {"target": {"type": "string", "description": "Supplier name or invoice number"}}, "required": ["target"]}),
            types.FunctionDeclaration(name="list_pending_drafts", description="List unapproved transaction drafts currently awaiting human review.", parameters_json_schema={"type": "object", "properties": {}}),
        ]
        state = load_session(session_id)
        contents: list[Any] = []
        for turn in state.get("history", [])[-8:]:
            contents.append(types.Content(role=turn["role"], parts=[types.Part.from_text(text=turn["text"])]))
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=message)]))
        config = types.GenerateContentConfig(
            system_instruction=(
                "You are LekhaLoom, a careful Indian small-business bookkeeping and GST review assistant. "
                "Reply naturally and concisely in the user's language (English, Hindi, or Hinglish). "
                "Always call the deterministic Python tools for any numbers, balances, GST reconciliation, transaction drafts, or supplier messages. "
                "Never invent amounts, never claim a draft was posted, never claim a supplier message was sent, and never determine ITC eligibility."
            ),
            tools=[types.Tool(function_declarations=declarations)],
            temperature=0.2,
        )
        ui_meta: dict[str, Any] = {"type": "assistant"}
        for _ in range(4):
            resp = await asyncio.to_thread(client.models.generate_content, model=model_name, contents=contents, config=config)
            calls = getattr(resp, "function_calls", None) or []
            if not calls:
                text = (getattr(resp, "text", None) or "").strip()
                if not text:
                    return None
                record_turn(session_id, message, text)
                return {"answer": text, **ui_meta}
            if resp.candidates and resp.candidates[0].content:
                contents.append(resp.candidates[0].content)
            tool_parts = []
            for call in calls:
                tool_result, meta = await asyncio.to_thread(execute_business_tool, call.name, dict(call.args or {}), session_id)
                ui_meta.update(meta)
                tool_parts.append(types.Part.from_function_response(name=call.name, response=tool_result))
            contents.append(types.Content(role="user", parts=tool_parts))
        return None

    try:
        return await asyncio.wait_for(_run_with_tools(), timeout=15.0)
    except Exception:
        return None


def google_api_status() -> dict[str, Any]:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    return {
        "provider": "Google Gemini Developer API",
        "configured": bool(key),
        "text_model": os.getenv("GEMINI_TEXT_MODEL", os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")),
        "live_voice_model": os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live"),
        "invoice_model": os.getenv("GEMINI_VISION_MODEL", os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite")),
        "billing": "Google AI Studio / Gemini API account; not Google Cloud credits",
    }


async def gemini_extract_invoice(raw: bytes, mime_type: str) -> dict[str, Any]:
    """Extract candidate invoice fields; Python validates arithmetic and the user reviews them."""
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise HTTPException(503, "Gemini is not configured. Add GEMINI_API_KEY to .env and restart LekhaLoom.")
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        raise HTTPException(503, "Google Gemini SDK is not installed. Run .\\.venv\\Scripts\\python.exe -m pip install -r requirements-google.txt")

    prompt = """Read this Indian supplier tax invoice and extract only fields visibly present. Return JSON with keys supplier, invoice_no, gstin, invoice_date, due_date, taxable, cgst, sgst, igst, tax, total. Use empty strings for missing text fields and null for missing numbers. Dates must be YYYY-MM-DD when unambiguous, otherwise empty. Amounts are numbers in INR. Do not infer missing amounts, supplier details or tax treatment. This is extraction only, not an ITC eligibility decision."""
    schema = {
        "type": "OBJECT",
        "properties": {
            "supplier": {"type": "STRING"}, "invoice_no": {"type": "STRING"},
            "gstin": {"type": "STRING"}, "invoice_date": {"type": "STRING"},
            "due_date": {"type": "STRING"}, "taxable": {"type": "NUMBER", "nullable": True},
            "cgst": {"type": "NUMBER", "nullable": True}, "sgst": {"type": "NUMBER", "nullable": True},
            "igst": {"type": "NUMBER", "nullable": True}, "tax": {"type": "NUMBER", "nullable": True},
            "total": {"type": "NUMBER", "nullable": True},
        },
        "required": ["supplier", "invoice_no", "gstin", "invoice_date", "due_date", "taxable", "cgst", "sgst", "igst", "tax", "total"],
    }
    try:
        client = genai.Client(api_key=key)
        part = types.Part.from_bytes(data=raw, mime_type=mime_type)
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=os.getenv("GEMINI_VISION_MODEL", os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite")),
            contents=[prompt, part],
            config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema, temperature=0),
        )
        data = json.loads(response.text or "{}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Gemini invoice extraction failed: {str(exc)[:240]}")

    # Normalize only fields returned by the model; never accept model arithmetic as validated.
    extracted = {
        "supplier": str(data.get("supplier") or "").strip(),
        "invoice_no": str(data.get("invoice_no") or "").strip(),
        "gstin": str(data.get("gstin") or "").strip().upper(),
        "invoice_date": "",
        "due_date": "",
    }
    for field in ("invoice_date", "due_date"):
        if data.get(field):
            try: extracted[field] = normalize_date(str(data[field]))
            except ValueError: extracted[field] = ""
    for field in ("taxable", "cgst", "sgst", "igst", "tax", "total"):
        value = data.get(field)
        try:
            extracted[field] = round(float(value), 2) if value is not None and float(value) >= 0 else None
        except (ValueError, TypeError):
            extracted[field] = None
    component_tax = sum(extracted[x] or 0 for x in ("cgst", "sgst", "igst"))
    if extracted["tax"] is None and component_tax:
        extracted["tax"] = round(component_tax, 2)
    ready = bool(extracted["supplier"] and extracted["invoice_no"] and extracted["total"] is not None)
    diag = invoice_review_diagnostics(extracted)
    return {"extracted": extracted, "ready": ready, **diag, "source": "Gemini multimodal extraction", "note": "AI-extracted fields can be wrong. Review and correct every value before creating a draft; totals were checked locally. This does not determine ITC eligibility."}


def invoice_review_diagnostics(extracted: dict[str, Any]) -> dict[str, Any]:
    """Identify missing/uncertain extracted fields and check arithmetic deterministically."""
    missing = [f for f in ("supplier", "invoice_no", "invoice_date", "taxable", "tax", "total") if extracted.get(f) in (None, "")]
    uncertain: list[str] = []
    gstin = (extracted.get("gstin") or "").strip().upper()
    if not gstin:
        missing.append("gstin")
    elif not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z]\dZ[A-Z\d]", gstin):
        uncertain.append("gstin")
    taxable = extracted.get("taxable")
    tax = extracted.get("tax")
    total = extracted.get("total")
    arithmetic_diff = None
    arithmetic_ok = False
    if taxable is not None and tax is not None and total is not None:
        arithmetic_diff = round(round(float(taxable) + float(tax), 2) - float(total), 2)
        arithmetic_ok = abs(arithmetic_diff) <= 1
        if not arithmetic_ok:
            uncertain.extend(["taxable", "tax", "total"])
    return {
        "arithmetic_ok": arithmetic_ok,
        "arithmetic_diff": arithmetic_diff,
        "missing_fields": list(dict.fromkeys(missing)),
        "uncertain_fields": list(dict.fromkeys(uncertain)),
    }


@app.websocket("/ws/voice")
async def gemini_live_voice(websocket: WebSocket):
    """Server-side Gemini Live proxy. The browser never receives the API key."""
    await websocket.accept()
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        await websocket.send_json({"type": "error", "message": "Add GEMINI_API_KEY to .env to enable Gemini Live voice."})
        await websocket.close(code=1008)
        return
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        await websocket.send_json({"type": "error", "message": "Install the Google SDK with .\\.venv\\Scripts\\python.exe -m pip install -r requirements-google.txt"})
        await websocket.close(code=1011)
        return

    try:
        first = await websocket.receive_json()
        language = str(first.get("language") or "en-IN")[:12]
        session_id = str(first.get("session_id") or "")[:80] or None
        if first.get("type") != "start":
            await websocket.send_json({"type": "error", "message": "Start the voice session first."})
            await websocket.close(code=1003)
            return
        tool_declaration = {
            "name": "run_business_request",
            "description": "Use the local LekhaLoom Python tools to answer a bookkeeping, balance, or GSTR-2B question, investigate a mismatch, or create a reviewable transaction or supplier-message draft. Never post a voucher or send a message.",
            "parameters": {"type": "OBJECT", "properties": {"request": {"type": "STRING", "description": "A concise English or Hinglish description of the user's request, preserving parties, invoice numbers, and amounts exactly."}}, "required": ["request"]},
        }
        client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
        config = {
            "response_modalities": ["AUDIO"],
            "system_instruction": types.Content(parts=[types.Part(text=(
                "You are LekhaLoom, a voice-first assistant for Indian small businesses. Speak naturally in the user's language; Hindi, English, and Hinglish are supported. "
                "For any question about books, balances, invoices, GST reconciliation, or a requested transaction/message draft, call run_business_request. "
                "Never calculate or invent financial values yourself: say only what the local tool returns. "
                "Drafts are not posted and supplier messages are not sent. Ask the user to review a draft in the browser and approve it with the approval control. "
                "Never claim GST/ITC eligibility. Explain uncertain records simply. The browser's selected input language is " + language + "."
            ))]),
            "input_audio_transcription": {},
            "output_audio_transcription": {},
            "tools": [{"function_declarations": [tool_declaration]}],
        }
        await websocket.send_json({"type": "connecting", "model": os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live")})
        async with client.aio.live.connect(model=os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live"), config=config) as session:
            await websocket.send_json({"type": "ready", "model": os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live")})

            async def send_browser_input():
                while True:
                    event = await websocket.receive()
                    if event.get("type") == "websocket.disconnect":
                        return
                    chunk = event.get("bytes")
                    if chunk:
                        await session.send_realtime_input(audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000"))
                        continue
                    text = event.get("text")
                    if not text:
                        continue
                    payload = json.loads(text)
                    if payload.get("type") == "stop":
                        return
                    if payload.get("type") == "text" and payload.get("text"):
                        await session.send_realtime_input(text=str(payload["text"])[:2000])

            async def send_model_output():
                while True:
                    received_any = False
                    async for response in session.receive():
                        received_any = True
                        server_content = getattr(response, "server_content", None)
                        sent_audio = False
                        if server_content:
                            if getattr(server_content, "interrupted", False):
                                await websocket.send_json({"type": "interrupted"})
                            user_transcript = getattr(server_content, "input_transcription", None)
                            if user_transcript and getattr(user_transcript, "text", None):
                                await websocket.send_json({"type": "transcript", "role": "user", "text": user_transcript.text})
                            assistant_transcript = getattr(server_content, "output_transcription", None)
                            if assistant_transcript and getattr(assistant_transcript, "text", None):
                                await websocket.send_json({"type": "transcript", "role": "assistant", "text": assistant_transcript.text})
                            model_turn = getattr(server_content, "model_turn", None)
                            for part in getattr(model_turn, "parts", []) if model_turn else []:
                                inline = getattr(part, "inline_data", None)
                                if inline and getattr(inline, "data", None):
                                    audio_data = inline.data
                                    if isinstance(audio_data, str):
                                        import base64
                                        audio_data = base64.b64decode(audio_data)
                                    await websocket.send_bytes(audio_data)
                                    sent_audio = True
                            if getattr(server_content, "turn_complete", False):
                                await websocket.send_json({"type": "turn_complete"})
                        response_audio = getattr(response, "data", None)
                        if response_audio and not sent_audio:
                            await websocket.send_bytes(response_audio)
                        tool_call = getattr(response, "tool_call", None)
                        for call in getattr(tool_call, "function_calls", []) if tool_call else []:
                            if call.name != "run_business_request":
                                continue
                            query = str((call.args or {}).get("request") or "")[:2000]
                            result = await asyncio.to_thread(local_answer, query, session_id)
                            await websocket.send_json({"type": "business_result", "result": result})
                            payload_out: dict[str, Any] = {
                                "answer": result.get("answer", "I could not complete that request."),
                                "type": result.get("type", "help"),
                            }
                            for k in ("draft", "action", "investigation"):
                                if result.get(k):
                                    payload_out[k] = result[k]
                            tool_response = types.FunctionResponse(id=call.id, name=call.name, response=payload_out)
                            await session.send_tool_response(function_responses=[tool_response])
                    if not received_any:
                        return

            browser_task = asyncio.create_task(send_browser_input())
            model_task = asyncio.create_task(send_model_output())
            done, pending = await asyncio.wait((browser_task, model_task), return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                error = task.exception()
                if error:
                    raise error
    except WebSocketDisconnect:
        return
    except Exception as exc:
        try:
            await websocket.send_json({"type": "error", "message": f"Gemini Live session ended: {str(exc)[:240]}"})
            await websocket.close(code=1011)
        except Exception:
            pass


@app.get("/api/summary")
def api_summary(): return summary()


@app.get("/api/integrations")
def api_integrations():
    return {"google": google_api_status(), "voice_mode": "Gemini Live audio-to-audio streaming via a local FastAPI WebSocket proxy when configured; browser speech recognition/synthesis fallback when no key is set."}


@app.get("/api/balances")
def api_balances():
    ar, ap = balances_report()
    return {"receivables": ar, "payables": ap}


@app.get("/api/reconciliation")
def api_reconciliation(): return reconcile()


@app.get("/api/vouchers")
def api_vouchers():
    with db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM vouchers ORDER BY date DESC, created_at DESC")]
        for row in rows:
            row["journal"] = [dict(line) for line in c.execute("SELECT account,debit,credit FROM voucher_lines WHERE voucher_id=? ORDER BY id",(row["id"],))]
            if row["status"] == "draft" and not row["journal"]:
                try: row["journal"] = voucher_journal(row)
                except KeyError: row["journal"] = []
        return rows


@app.get("/api/actions")
def api_actions():
    with db() as c:
        rows=[dict(r) for r in c.execute("SELECT * FROM actions ORDER BY created_at DESC")]
        for row in rows:
            try: row.update(json.loads(row.get("details") or "{}"))
            except json.JSONDecodeError: pass
        return rows


@app.get("/api/audit")
def api_audit():
    with db() as c: return [dict(r) for r in c.execute("SELECT * FROM audit_events ORDER BY created_at DESC LIMIT 30")]


@app.post("/api/supplier-message")
def api_supplier_message(body: SupplierMessageIn):
    target=next((r for r in reconcile() if key_text(r.get("invoice_no"))==key_text(body.invoice_no) and r["status"]!="Matched"),None)
    if not target: raise HTTPException(404,"No unresolved discrepancy found for that invoice")
    return supplier_message(target)


@app.post("/api/chat")
async def chat(body: ChatIn):
    result = local_answer(body.message, body.session_id)
    # Financial/action intents are handled deterministically before any optional LLM phrasing.
    if result["type"] in ("reconciliation", "finance", "balances", "draft", "clarification", "action", "drafts_list"):
        return result
    richer = await google_answer(body.message, body.session_id)
    return richer or result


@app.post("/api/vouchers/{voucher_id}/approve")
def approve(voucher_id: str, body: ApproveIn):
    with db() as c:
        row = c.execute("SELECT * FROM vouchers WHERE id=?", (voucher_id,)).fetchone()
        if not row: raise HTTPException(404, "Draft not found")
        if row["status"] != "draft": raise HTTPException(409, "This voucher is no longer a draft")
        next_status = "posted" if body.approved else "rejected"
        if body.approved:
            if not row["party"] or row["party"].lower() in ("party to confirm","unknown party"):
                raise HTTPException(400,"Add a customer or supplier before approving this draft")
            try: lines = voucher_journal(row)
            except KeyError: raise HTTPException(400,"This transaction type cannot be posted")
            debit_total = round(sum(x["debit"] for x in lines),2)
            credit_total = round(sum(x["credit"] for x in lines),2)
            if abs(debit_total-credit_total) > .01:
                raise HTTPException(400,"Debit and credit totals do not balance. Review the invoice values before posting.")
            c.executemany("INSERT INTO voucher_lines(voucher_id,account,debit,credit) VALUES(?,?,?,?)", [(voucher_id,x["account"],x["debit"],x["credit"]) for x in lines])
            if row["kind"] == "purchase":
                duplicate = False
                if row["invoice_no"]:
                    known = c.execute("SELECT supplier,invoice_no FROM purchases WHERE source IN ('books','manual')").fetchall()
                    duplicate = any(key_text(x["supplier"])==key_text(row["party"]) and key_text(x["invoice_no"])==key_text(row["invoice_no"]) for x in known)
                if not duplicate:
                    taxable = float(row["taxable"]) if row["taxable"] is not None else float(row["amount"])
                    c.execute("INSERT INTO purchases(source,supplier,gstin,invoice_no,invoice_date,taxable,tax,total,raw,due_date) VALUES(?,?,?,?,?,?,?,?,?,?)",("manual",row["party"],row["gstin"],row["invoice_no"] or ("ENTRY-"+voucher_id),row["date"],taxable,row["tax"] or 0,row["amount"],json.dumps({"voucher_id":voucher_id}),row["due_date"]))
        c.execute("UPDATE vouchers SET status=? WHERE id=?", (next_status, voucher_id))
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)", (str(uuid.uuid4()),"voucher_"+next_status,json.dumps({"voucher_id":voucher_id,"party":row["party"],"amount":row["amount"]})))
    return {"ok": True, "status": next_status}


@app.put("/api/vouchers/{voucher_id}")
def update_draft(voucher_id: str, body: DraftUpdateIn):
    try: entry_date=normalize_date(body.date)
    except ValueError as e: raise HTTPException(400,str(e))
    if not entry_date: raise HTTPException(400,"Transaction date is required")
    if not body.party.strip(): raise HTTPException(400,"Party name is required")
    with db() as c:
        row=c.execute("SELECT * FROM vouchers WHERE id=?",(voucher_id,)).fetchone()
        if not row: raise HTTPException(404,"Draft not found")
        if row["status"]!="draft": raise HTTPException(409,"Only an unposted draft can be edited")
        next_taxable = round(body.taxable, 2) if body.taxable is not None else row["taxable"]
        next_tax = round(body.tax, 2) if body.tax is not None else row["tax"]
        if row["kind"]=="purchase" and next_tax is not None and next_taxable is not None and abs(round(body.amount,2)-round(float(next_taxable)+float(next_tax),2))>1:
            raise HTTPException(400,"For an invoice draft, total must equal taxable value plus GST.")
        c.execute("UPDATE vouchers SET party=?,amount=?,date=?,description=?,taxable=?,tax=? WHERE id=?",(body.party.strip(),round(body.amount,2),entry_date,body.description.strip(),next_taxable,next_tax,voucher_id))
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)",(str(uuid.uuid4()),"draft_edited",json.dumps({"voucher_id":voucher_id,"party":body.party.strip(),"amount":round(body.amount,2)})))
    return {"ok":True,"id":voucher_id,"party":body.party.strip(),"amount":round(body.amount,2),"date":entry_date,"taxable":next_taxable,"tax":next_tax}


def normalize_date(value: str) -> str | None:
    value = (value or "").strip()
    if not value: return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%d-%b-%y", "%d/%m/%y"):
        try: return datetime.strptime(value, fmt).date().isoformat()
        except ValueError: pass
    raise ValueError("Use dates like YYYY-MM-DD or DD/MM/YYYY")


def parse_csv(content: bytes, source: str, filename: str = "") -> tuple[int,str]:
    if len(content) > 10 * 1024 * 1024: raise ValueError("CSV must be 10 MB or smaller")
    try: text = content.decode("utf-8-sig")
    except UnicodeDecodeError: text = content.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames: raise ValueError("CSV has no header row")
    norm = {h.strip().lower().replace(" ", "_").replace("-", "_"): h for h in reader.fieldnames if h}
    def val(row, *keys, default=""):
        for k in keys:
            if k in norm and row.get(norm[k]) not in (None, ""): return str(row[norm[k]]).strip()
        return default
    rows = []
    for line_no, r in enumerate(reader, start=2):
        if not any(str(v or "").strip() for v in r.values()): continue
        supplier = val(r, "supplier", "supplier_name", "vendor", "trade_name", "trdnm", "party_name", "recipient_name")
        inv = val(r, "invoice_no", "invoice_number", "document_number", "bill_no", "inum", "ref_no")
        if not supplier or not inv: raise ValueError(f"Row {line_no}: supplier and invoice number are required")
        def num(field_label, *ks, optional=False):
            raw = val(r, *ks, default="")
            if not raw and optional: return None
            try: amount = Decimal(raw.replace(",", "").replace("₹", "").strip())
            except (InvalidOperation, AttributeError): raise ValueError(f"Row {line_no}: invalid {field_label}")
            if not amount.is_finite() or amount < 0: raise ValueError(f"Row {line_no}: {field_label} must be a non-negative amount")
            return round(float(amount), 2)
        taxable = num("taxable value", "taxable", "taxable_value", "assessable_value", "txval", optional=True) or 0.0
        tax_raw = num("tax amount", "tax", "tax_amount", "total_tax", optional=True)
        if tax_raw is None:
            tax = sum(num("tax component", key, optional=True) or 0 for key in ("igst", "iamt", "cgst", "camt", "sgst", "samt", "cess"))
        else: tax = tax_raw
        total = num("invoice total", "total", "invoice_total", "total_amount", "gross_total", "invoice_value", "val", optional=True)
        if total is None: total = round(taxable+tax,2)
        if total <= 0: raise ValueError(f"Row {line_no}: invoice total must be greater than zero")
        if tax > total+1 or taxable > total+1: raise ValueError(f"Row {line_no}: taxable value or tax exceeds invoice total")
        invoice_date = normalize_date(val(r,"invoice_date","date","document_date","idt"))
        due_date = normalize_date(val(r,"due_date","payment_due_date"))
        rows.append((source,supplier,val(r,"gstin","supplier_gstin","ctin"),inv,invoice_date,taxable,tax,total,json.dumps(r,ensure_ascii=False),due_date))
    if not rows: raise ValueError("No valid invoice rows found; existing records were left unchanged")
    # Replace only after every row has passed validation. A bad upload cannot wipe the previous import.
    import_id=str(uuid.uuid4())[:12]
    content_sha256=hashlib.sha256(content).hexdigest()
    with db() as c:
        previous=[dict(r) for r in c.execute("SELECT * FROM purchases WHERE source=?",(source,))]
        c.execute("INSERT INTO csv_imports(id,source,previous_rows,imported_rows,filename,content_sha256) VALUES(?,?,?,?,?,?)",(import_id,source,json.dumps(previous,ensure_ascii=False),len(rows),filename,content_sha256))
        c.execute("DELETE FROM purchases WHERE source=?",(source,))
        c.executemany("INSERT INTO purchases(source,supplier,gstin,invoice_no,invoice_date,taxable,tax,total,raw,due_date) VALUES(?,?,?,?,?,?,?,?,?,?)",rows)
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)",(str(uuid.uuid4()),"csv_import",json.dumps({"source":source,"rows":len(rows),"import_id":import_id})))
    return len(rows),import_id


@app.post("/api/upload/{source}")
async def upload_csv(source: str, file: UploadFile = File(...)):
    if source not in ("books", "gstr2b"): raise HTTPException(400, "source must be books or gstr2b")
    if not file.filename or not file.filename.lower().endswith(".csv"): raise HTTPException(400, "Upload a CSV file")
    content = await file.read(10*1024*1024+1)
    if len(content) > 10*1024*1024: raise HTTPException(413,"CSV must be 10 MB or smaller")
    fingerprint=hashlib.sha256(content).hexdigest()
    with db() as c:
        prior=c.execute("SELECT source,filename FROM csv_imports WHERE source!=? AND restored_at IS NULL AND content_sha256=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(source,fingerprint)).fetchone()
    if prior:
        other="Purchase register" if prior["source"]=="books" else "GSTR-2B"
        raise HTTPException(400,f"This file is already imported as {other} ({prior['filename'] or 'previous upload'}). Select the other CSV file.")
    try: count,import_id = parse_csv(content, source, file.filename)
    except (ValueError, csv.Error) as e: raise HTTPException(400, str(e))
    duplicates = [x for x in reconcile() if x["status"].startswith("Possible duplicate")]
    return {"ok": True, "source": source, "filename":file.filename, "count": count, "import_id":import_id, "duplicate_rows":len(duplicates), "message": f"Loaded {count} {source} invoice records from {file.filename}"}


@app.get("/api/imports")
def api_imports():
    with db() as c:
        return [dict(r) for r in c.execute("SELECT source,id,imported_rows,created_at,filename FROM csv_imports i WHERE restored_at IS NULL AND rowid=(SELECT rowid FROM csv_imports j WHERE j.source=i.source AND j.restored_at IS NULL ORDER BY j.created_at DESC,j.rowid DESC LIMIT 1) ORDER BY source")]


@app.post("/api/imports/{import_id}/restore")
def restore_import(import_id: str):
    with db() as c:
        snapshot=c.execute("SELECT * FROM csv_imports WHERE id=?",(import_id,)).fetchone()
        if not snapshot: raise HTTPException(404,"Import snapshot not found")
        if snapshot["restored_at"]: raise HTTPException(409,"This import was already undone")
        latest=c.execute("SELECT id FROM csv_imports WHERE source=? AND restored_at IS NULL ORDER BY created_at DESC,rowid DESC LIMIT 1",(snapshot["source"],)).fetchone()
        if not latest or latest["id"]!=import_id: raise HTTPException(409,"Undo the most recent import for this file type first")
        old_rows=json.loads(snapshot["previous_rows"])
        c.execute("DELETE FROM purchases WHERE source=?",(snapshot["source"],))
        c.executemany("INSERT INTO purchases(id,source,supplier,gstin,invoice_no,invoice_date,taxable,tax,total,raw,due_date) VALUES(?,?,?,?,?,?,?,?,?,?,?)",[(r["id"],r["source"],r["supplier"],r["gstin"],r["invoice_no"],r["invoice_date"],r["taxable"],r["tax"],r["total"],r["raw"],r.get("due_date")) for r in old_rows])
        c.execute("UPDATE csv_imports SET restored_at=CURRENT_TIMESTAMP WHERE id=?",(import_id,))
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)",(str(uuid.uuid4()),"csv_import_undone",json.dumps({"source":snapshot["source"],"import_id":import_id,"restored_rows":len(old_rows)})))
    return {"ok":True,"source":snapshot["source"],"restored_rows":len(old_rows)}


@app.post("/api/invoice")
async def invoice_upload(file: UploadFile = File(...)):
    if not file.filename: raise HTTPException(400, "Choose a file")
    suffix = Path(file.filename).suffix.lower()
    allowed_mime = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
    if suffix in allowed_mime:
        raw = await file.read(12*1024*1024+1)
        if len(raw) > 12 * 1024 * 1024: raise HTTPException(413, "File must be under 12 MB")
        mime_type = allowed_mime[suffix]
        allowed_content_types = {mime_type, "application/octet-stream"}
        if mime_type == "image/jpeg":
            allowed_content_types.update({"image/jpg", "image/pjpeg"})
        if file.content_type and file.content_type not in allowed_content_types:
            raise HTTPException(415, "File extension and content type do not match")
        result = await gemini_extract_invoice(raw, mime_type)
        return {"filename": file.filename, "size": len(raw), **result}
    if suffix != ".txt":
        raise HTTPException(415,"Upload a TXT invoice, or a PDF/JPG/PNG/WebP invoice when Gemini is configured.")
    raw = await file.read(12*1024*1024+1)
    if len(raw) > 12 * 1024 * 1024: raise HTTPException(413, "File must be under 12 MB")
    extract = raw.decode("utf-8-sig", "ignore")
    inv = re.search(r"\b(?:invoice\s*(?:no|number|#)|bill\s*no)\s*[:#-]?\s*([A-Za-z0-9][A-Za-z0-9/-]*)", extract, re.I)
    gstin = re.search(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z]\dZ[A-Z\d])\b", extract, re.I) or re.search(r"\bgstin\s*[:#-]?\s*([A-Za-z0-9-]{4,20})", extract, re.I)
    def find_amount(patterns):
        for pattern in patterns:
            found = re.search(pattern+r"\s*[:₹-]*\s*([\d,]+(?:\.\d{1,2})?)",extract,re.I)
            if found: return round(float(found.group(1).replace(",","")),2)
        return None
    taxable=find_amount(("taxable value","taxable amount","assessable value"))
    cgst=find_amount(("cgst",)) or 0
    sgst=find_amount(("sgst",)) or 0
    igst=find_amount(("igst",)) or 0
    tax=round(cgst+sgst+igst,2)
    total=find_amount(("grand total","invoice total","invoice value","total"))
    inv_date_match=re.search(r"invoice date\s*[:#-]?\s*([0-9A-Za-z/-]+)",extract,re.I)
    due_date_match=re.search(r"(?:payment )?due date\s*[:#-]?\s*([0-9A-Za-z/-]+)",extract,re.I)
    supplier=next((line.strip() for line in extract.splitlines() if line.strip() and not re.search(r"tax invoice|gstin|invoice (?:no|date)",line,re.I)),"")
    extracted={"supplier":supplier,"invoice_no":inv.group(1) if inv else "","gstin":gstin.group(1).upper() if gstin else "","invoice_date":normalize_date(inv_date_match.group(1)) if inv_date_match else "","due_date":normalize_date(due_date_match.group(1)) if due_date_match else "","taxable":taxable,"tax":tax if (cgst or sgst or igst) else None,"total":total}
    diag = invoice_review_diagnostics(extracted)
    return {"filename":file.filename,"size":len(raw),"extracted":extracted,"ready":bool(extracted["supplier"] and extracted["invoice_no"] and total is not None),**diag,"source":"Local TXT label extraction","note":"Text extraction is a convenience only. Review and correct every field before creating a draft. This does not establish GST/ITC eligibility."}


@app.post("/api/invoice/draft")
def invoice_to_draft(body: InvoiceDraftIn):
    if not body.supplier.strip() or not body.invoice_no.strip(): raise HTTPException(400,"Supplier and invoice number are required")
    if body.gstin and not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z]\dZ[A-Z\d]",body.gstin.strip().upper()): raise HTTPException(400,"GSTIN format appears invalid; check it before saving")
    if abs(round(body.taxable+body.tax,2)-round(body.total,2))>1:
        raise HTTPException(400,"Taxable value plus tax does not match invoice total. Correct the values before saving the draft.")
    try:
        invoice_date=normalize_date(body.invoice_date or "") or date.today().isoformat()
        due_date=normalize_date(body.due_date or "")
    except ValueError as e: raise HTTPException(400,str(e))
    uid=str(uuid.uuid4())[:8]
    description="Invoice review · "+body.invoice_no
    with db() as c:
        duplicates=c.execute("SELECT party,invoice_no FROM vouchers WHERE status IN ('draft','posted') AND invoice_no IS NOT NULL").fetchall()
        if any(key_text(r["party"])==key_text(body.supplier) and key_text(r["invoice_no"])==key_text(body.invoice_no) for r in duplicates): raise HTTPException(409,"This supplier invoice is already in a draft or posted transaction")
        known=c.execute("SELECT supplier,invoice_no FROM purchases WHERE source IN ('books','manual')").fetchall()
        if any(key_text(r["supplier"])==key_text(body.supplier) and key_text(r["invoice_no"])==key_text(body.invoice_no) for r in known): raise HTTPException(409,"This supplier invoice is already present in your purchase records")
        c.execute("INSERT INTO vouchers(id,date,party,kind,amount,description,status,due_date,invoice_no,gstin,taxable,tax) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(uid,invoice_date,body.supplier.strip(),"purchase",round(body.total,2),description,"draft",due_date,body.invoice_no.strip(),body.gstin,round(body.taxable,2),round(body.tax,2)))
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)",(str(uuid.uuid4()),"invoice_draft_created",json.dumps({"voucher_id":uid,"invoice_no":body.invoice_no,"supplier":body.supplier})))
    return {"id":uid,"date":invoice_date,"party":body.supplier,"kind":"purchase","amount":round(body.total,2),"description":description,"status":"draft","invoice_no":body.invoice_no,"gstin":body.gstin,"taxable":body.taxable,"tax":body.tax,"due_date":due_date,"journal":voucher_journal({"kind":"purchase","amount":body.total,"taxable":body.taxable,"tax":body.tax})}


@app.post("/api/actions/{action_id}")
def action_status(action_id: str, body: ActionStatusIn):
    with db() as c:
        row=c.execute("SELECT id FROM actions WHERE id=?",(action_id,)).fetchone()
        if not row: raise HTTPException(404,"Follow-up draft not found")
        c.execute("UPDATE actions SET status=? WHERE id=?",(body.status,action_id))
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)",(str(uuid.uuid4()),"supplier_message_"+body.status,json.dumps({"action_id":action_id})))
    return {"ok":True,"status":body.status}


@app.post("/api/demo/reset")
def reset_demo():
    with db() as c:
        for table in ("voucher_lines", "vouchers", "purchases", "actions", "csv_imports", "audit_events", "chat_sessions"):
            c.execute(f"DELETE FROM {table}")
        seed_demo_data(c)
        c.execute("INSERT INTO audit_events(id,event,details) VALUES(?,?,?)", (str(uuid.uuid4()), "demo_reset", json.dumps({"note": "Reset to synthetic sample data"})))
    backfill_posted_journals()
    return {"ok": True, "message": "Demo data reset to synthetic sample records"}


@app.get("/")
def home(): return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
