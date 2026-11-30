"""Comprehensive unit and integration tests for LekhaLoom core workflows."""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException

ROOT = Path(__file__).parent


class _MemoryUpload:
    def __init__(self, filename: str, data: bytes, content_type: str) -> None:
        self.filename = filename
        self._data = data
        self.content_type = content_type

    async def read(self, size: int = -1) -> bytes:
        return self._data if size < 0 else self._data[:size]


class LekhaLoomTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._temp_dir = tempfile.TemporaryDirectory(prefix="lekhaloom-tests-")
        cls._prev_db = os.environ.get("LEKHALOOM_DB")
        cls._prev_key = os.environ.get("GEMINI_API_KEY")
        os.environ["LEKHALOOM_DB"] = str(Path(cls._temp_dir.name) / "test.db")
        os.environ["GEMINI_API_KEY"] = ""
        import app as app_mod

        cls.app = importlib.reload(app_mod)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._prev_db is None:
            os.environ.pop("LEKHALOOM_DB", None)
        else:
            os.environ["LEKHALOOM_DB"] = cls._prev_db
        if cls._prev_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = cls._prev_key
        cls._temp_dir.cleanup()

    def setUp(self) -> None:
        self.app.reset_demo()

    def _upload_file(self, filename: str, data: bytes, content_type: str = "text/csv") -> _MemoryUpload:
        return _MemoryUpload(filename, data, content_type)

    def test_initial_dashboard_and_balances(self) -> None:
        s = self.app.summary()
        self.assertGreater(s["sales"], 0)
        self.assertGreater(s["receivables"], 0)
        self.assertGreater(s["payables"], 0)
        ar, ap = self.app.balances_report()
        self.assertEqual(round(ar["total"]), 29500)
        self.assertEqual(round(ar["overdue"]), 22000)
        self.assertTrue(any(r["party"] == "Ravi Electrical Store" for r in ar["open"]))
        self.assertTrue(any(r["party"] == "Gupta Electricals" for r in ap["open"]))

    def test_books_questions_english_and_hinglish(self) -> None:
        r1 = self.app.local_answer("Which customers are overdue?", "q1")
        self.assertEqual(r1["type"], "balances")
        self.assertIn("22,000", r1["answer"])

        r2 = self.app.local_answer("Which suppliers do I need to pay?", "q2")
        self.assertEqual(r2["type"], "balances")
        self.assertIn("Gupta Electricals", r2["answer"])

        r3 = self.app.local_answer("What are my total sales this month?", "q3")
        self.assertEqual(r3["type"], "finance")
        self.assertIn("posted sales", r3["answer"])

        r4 = self.app.local_answer("Gupta Electricals ka mismatch check karo", "q4")
        self.assertEqual(r4["type"], "reconciliation")
        self.assertEqual(r4["investigation"]["difference"], 600.0)
        self.assertIn("23,600.00", r4["answer"])
        self.assertIn("23,000.00", r4["answer"])

    def test_transaction_draft_multi_turn_edit_approve_reject(self) -> None:
        before_recon = self.app.reconcile()
        before_payments = self.app.summary()["payments"]

        # Direct payment draft does not post or alter GST reconciliation
        d1 = self.app.local_answer("I paid 10,000 rupees to Sharma Traders", "s-pay")
        self.assertEqual(d1["type"], "draft")
        draft = d1["draft"]
        self.assertEqual(draft["kind"], "payment")
        self.assertEqual(draft["amount"], 10000.0)
        self.assertEqual(draft["party"], "Sharma Traders")
        self.assertEqual(sum(x["debit"] for x in draft["journal"]), 10000.0)
        self.assertEqual(sum(x["credit"] for x in draft["journal"]), 10000.0)
        self.assertEqual(self.app.summary()["payments"], before_payments)

        # Multi-turn missing party -> reply completes draft
        q_party = self.app.local_answer("I paid 10,000 rupees", "s-slot-party")
        self.assertEqual(q_party["type"], "clarification")
        d_party = self.app.local_answer("Sharma Traders", "s-slot-party")
        self.assertEqual(d_party["type"], "draft")
        self.assertEqual(d_party["draft"]["party"], "Sharma Traders")
        self.assertEqual(d_party["draft"]["amount"], 10000.0)

        # Multi-turn missing amount -> reply completes draft
        q_amt = self.app.local_answer("I paid Sharma Traders", "s-slot-amt")
        self.assertEqual(q_amt["type"], "clarification")
        d_amt = self.app.local_answer("12,500", "s-slot-amt")
        self.assertEqual(d_amt["type"], "draft")
        self.assertEqual(d_amt["draft"]["amount"], 12500.0)

        # Multi-turn cancel
        q_cancel = self.app.local_answer("I paid 5,000", "s-cancel")
        self.assertEqual(q_cancel["type"], "clarification")
        cancelled = self.app.local_answer("cancel", "s-cancel")
        self.assertEqual(cancelled["type"], "clarification")
        self.assertIn("cancelled", cancelled["answer"].lower())

        # Invoice ref inside message must not hijack amount
        inv_ref = self.app.local_answer("Paid Sharma Traders against ST-88 for 10,000 rupees", "s-ref")
        self.assertEqual(inv_ref["type"], "draft")
        self.assertEqual(inv_ref["draft"]["amount"], 10000.0)

        # Hinglish amounts & cash sale
        hi1 = self.app.local_answer("Sharma Traders ko 10 hazaar pay kiye", "s-hi1")
        self.assertEqual(hi1["type"], "draft")
        self.assertEqual(hi1["draft"]["amount"], 10000.0)
        hi2 = self.app.local_answer("Aaj 5,000 rupees ki cash sale hui", "s-hi2")
        self.assertEqual(hi2["type"], "draft")
        self.assertEqual(hi2["draft"]["kind"], "sale")
        self.assertEqual(hi2["draft"]["amount"], 5000.0)

        # Reject one draft and approve one draft
        rej = self.app.approve(d_party["draft"]["id"], self.app.ApproveIn(approved=False))
        self.assertEqual(rej["status"], "rejected")
        with self.assertRaises(HTTPException) as ctx:
            self.app.approve(d_party["draft"]["id"], self.app.ApproveIn(approved=True))
        self.assertEqual(ctx.exception.status_code, 409)

        app_res = self.app.approve(draft["id"], self.app.ApproveIn(approved=True))
        self.assertEqual(app_res["status"], "posted")
        self.assertEqual(self.app.summary()["payments"], before_payments + 10000.0)
        self.assertEqual(len(self.app.reconcile()), len(before_recon))

    def test_sample_csv_reconciliation_validation_and_undo(self) -> None:
        books_bytes = (ROOT / "sample_purchase_register.csv").read_bytes()
        gstr_bytes = (ROOT / "sample_gstr2b.csv").read_bytes()

        res_books = asyncio.run(self.app.upload_csv("books", self._upload_file("sample_purchase_register.csv", books_bytes)))
        self.assertEqual(res_books["count"], 3)

        # Uploading same file to the other slot warns cleanly
        with self.assertRaises(HTTPException) as same_ctx:
            asyncio.run(self.app.upload_csv("gstr2b", self._upload_file("sample_purchase_register.csv", books_bytes)))
        self.assertEqual(same_ctx.exception.status_code, 400)
        self.assertIn("already imported as Purchase register", same_ctx.exception.detail)

        # Malformed CSV fails without wiping existing books rows
        with self.assertRaises(HTTPException) as bad_ctx:
            asyncio.run(self.app.upload_csv("books", self._upload_file("bad.csv", b"supplier,invoice_no,total\n, ,1000\n")))
        self.assertEqual(bad_ctx.exception.status_code, 400)
        self.assertEqual(sum(r["source"] == "books" for r in self.app.reconcile()), 3)

        res_gst = asyncio.run(self.app.upload_csv("gstr2b", self._upload_file("sample_gstr2b.csv", gstr_bytes)))
        self.assertEqual(res_gst["count"], 3)

        records = self.app.reconcile()
        statuses = [r["status"] for r in records]
        self.assertEqual(sum(s == "Matched" for s in statuses), 1)
        self.assertEqual(sum(s == "Books only" for s in statuses), 1)
        self.assertEqual(sum(s == "GSTR-2B only" for s in statuses), 1)
        gupta = next(r for r in records if r.get("invoice_no") == "GE-2401")
        self.assertEqual(gupta["total"], 23600.0)
        self.assertEqual(gupta["gst_total"], 23000.0)
        self.assertEqual(gupta["difference"], 600.0)

        # Undo restores previous records and prevents duplicate undo
        undo_res = self.app.restore_import(res_books["import_id"])
        self.assertTrue(undo_res["ok"])
        with self.assertRaises(HTTPException) as dup_undo:
            self.app.restore_import(res_books["import_id"])
        self.assertEqual(dup_undo.exception.status_code, 409)

    def test_invoice_review_diagnostics_and_purchase_draft(self) -> None:
        txt_bytes = (ROOT / "sample_invoice.txt").read_bytes()
        parsed = asyncio.run(self.app.invoice_upload(self._upload_file("sample_invoice.txt", txt_bytes, "text/plain")))
        self.assertTrue(parsed["ready"])
        self.assertTrue(parsed["arithmetic_ok"])
        self.assertEqual(parsed["missing_fields"], [])
        self.assertEqual(parsed["uncertain_fields"], [])

        # Incomplete + mismatched invoice flags missing/uncertain fields
        bad_txt = b"Some Supplier\nInvoice No: X-1\nGSTIN: INVALID123\nTaxable Value: 1000\nCGST: 90\nSGST: 90\nGrand Total: 1500\n"
        bad_parsed = asyncio.run(self.app.invoice_upload(self._upload_file("bad.txt", bad_txt, "text/plain")))
        self.assertFalse(bad_parsed["arithmetic_ok"])
        self.assertEqual(bad_parsed["arithmetic_diff"], -320.0)
        self.assertIn("gstin", bad_parsed["uncertain_fields"])
        self.assertIn("total", bad_parsed["uncertain_fields"])
        self.assertIn("invoice_date", bad_parsed["missing_fields"])

        # Draft creation rejects arithmetic mismatch
        with self.assertRaises(HTTPException) as bad_draft:
            self.app.invoice_to_draft(
                self.app.InvoiceDraftIn(supplier="Gupta", invoice_no="X-9", taxable=1000, tax=180, total=1500)
            )
        self.assertEqual(bad_draft.exception.status_code, 400)

        x = parsed["extracted"]
        draft = self.app.invoice_to_draft(
            self.app.InvoiceDraftIn(
                supplier=x["supplier"], invoice_no=x["invoice_no"], gstin=x["gstin"],
                invoice_date=x["invoice_date"], due_date=x["due_date"],
                taxable=x["taxable"], tax=x["tax"], total=x["total"],
            )
        )
        self.assertEqual(draft["amount"], 17700.0)

        # Editing purchase draft taxable+tax+amount updates cleanly when balanced
        updated = self.app.update_draft(
            draft["id"],
            self.app.DraftUpdateIn(
                party=x["supplier"], amount=11800.0, taxable=10000.0, tax=1800.0,
                date="2026-11-24", description="Adjusted after review",
            ),
        )
        self.assertEqual(updated["amount"], 11800.0)
        self.assertEqual(updated["taxable"], 10000.0)

    def test_contextual_discrepancy_and_supplier_followup(self) -> None:
        inv = self.app.local_answer("Gupta Electricals ka mismatch check karo", "ctx-1")
        self.assertEqual(inv["type"], "reconciliation")
        self.assertEqual(inv["investigation"]["invoice_no"], "GE-2401")

        followup = self.app.local_answer("Supplier ko message draft karo", "ctx-1")
        self.assertEqual(followup["type"], "action")
        action = followup["action"]
        self.assertEqual(action["status"], "draft")
        self.assertIn("23,600.00", action["body"])
        self.assertIn("23,000.00", action["body"])

        reviewed = self.app.action_status(action["id"], self.app.ActionStatusIn(status="reviewed"))
        self.assertEqual(reviewed["status"], "reviewed")

    def test_business_tool_dispatcher(self) -> None:
        s_res, s_meta = self.app.execute_business_tool("get_ledger_summary", {}, "tool-1")
        self.assertEqual(s_meta["type"], "finance")
        self.assertIn("sales", s_res)

        b_res, b_meta = self.app.execute_business_tool("get_open_balances", {"focus": "receivables"}, "tool-1")
        self.assertEqual(b_meta["type"], "balances")
        self.assertIn("receivables", b_res)

        g_res, g_meta = self.app.execute_business_tool("investigate_gst_reconciliation", {"query": "GE-2401"}, "tool-1")
        self.assertEqual(g_meta["type"], "reconciliation")
        self.assertEqual(g_res["issues"][0]["difference"], 600.0)

        d_res, d_meta = self.app.execute_business_tool(
            "create_transaction_draft", {"kind": "expense", "amount": 750, "party": "Stationery Shop"}, "tool-1"
        )
        self.assertEqual(d_meta["type"], "draft")
        self.assertEqual(d_res["draft"]["status"], "draft")

        l_res, l_meta = self.app.execute_business_tool("list_pending_drafts", {}, "tool-1")
        self.assertEqual(l_meta["type"], "drafts_list")
        self.assertEqual(l_res["count"], 1)

        m_res, m_meta = self.app.execute_business_tool("draft_supplier_message", {"target": "GE-2401"}, "tool-1")
        self.assertEqual(m_meta["type"], "action")
        self.assertEqual(m_res["action"]["status"], "draft")


if __name__ == "__main__":
    unittest.main(verbosity=2)
