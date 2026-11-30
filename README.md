# LekhaLoom

**Your Business. One Conversation. Clear Books.**

LekhaLoom is a local, voice-first accounting and GST purchase reconciliation demo for Indian small businesses. It lets an owner ask questions about sample books, record transactions as reviewable drafts, upload purchase and GSTR-2B CSV files, inspect invoice extraction, and prepare supplier clarification messages.

This is a hackathon prototype, not production accounting or tax software. It does not file GST returns, decide input tax credit eligibility, sync with a bank or Tally, or send email/WhatsApp messages.

## What the application does

### Conversational business assistant

Use the conversation box to ask about the local ledger or describe a transaction. English, Hindi and Hinglish phrases are supported to varying degrees. Example questions:

- `Check my GSTR-2B mismatches`
- `Gupta Electricals ka mismatch check karo`
- `Which customers are overdue?`
- `Which suppliers do I need to pay?`
- `What are my total sales this month?`

The dashboard displays posted sales, expenses, approximate surplus, receivables, payables, recent entries, GST exceptions, pending drafts, supplier follow-ups and audit events.

### Voice conversation

With a Gemini API key and the optional Google GenAI SDK installed, choose **EN** or **HI** and use the microphone in Chrome or Edge. The browser streams microphone audio through a local FastAPI WebSocket to Gemini Live. Spoken replies stream back to the browser, and the conversation displays the transcript. Gemini Live can use a local Python tool for business questions and draft requests. Audio playback stops when Gemini signals that the user interrupted it.

Without Gemini configured, the browser can use its built-in Speech Recognition and speech synthesis support. That fallback is turn-based and depends on the browser; it is not the same as Gemini Live streaming voice. Typing always remains available.

### Transaction drafts and approvals

Try:

- `Aaj 5,000 rupees ki cash sale hui`
- `I bought 25,000 rupees from Gupta Electricals`
- `I paid 10k to Sharma Traders`
- `I received 500 from Ravi Electrical Store`

LekhaLoom extracts the transaction type, amount and party, asks for missing fields when needed, and creates a draft voucher. It shows debit and credit lines. A draft affects neither posted totals nor the ledger until the user approves it. Approved entries are stored in SQLite and added to the local audit trail; rejected drafts remain in transaction history. Approved in-app purchases are included in the books side of reconciliation.

The demo uses simple fixed journal mappings rather than a configurable chart of accounts. Payments and receipts use an oldest-invoice-first allocation by party name. The demo does not match bank references or let the user select a particular invoice allocation.

### GST purchase reconciliation

Upload a purchase register with **Purchase CSV** and a separate GSTR-2B file with **GSTR-2B CSV**. The importer accepts common field names such as `supplier`, `supplier_name`, `trade_name`, `trdnm`, `gstin`, `ctin`, `invoice_no`, `inum`, `invoice_date`, `idt`, `taxable_value`, `txval`, `tax_amount`, `iamt`, `camt`, `samt`, and `total`/`val`. Dates may be `YYYY-MM-DD` or `DD/MM/YYYY`. CSV files are limited to 10 MB.

The reconciliation logic normalizes invoice number punctuation and case, compares supplier and GSTIN, and checks taxable value, GST amount and total. It reports matched rows, books-only rows, GSTR-2B-only rows, mismatches, possible duplicates and likely invoice-number differences. It may suggest fuzzy matches only when supplier name or GSTIN also agrees; flagged pairs still need human review.

On a clean demo workspace, the included sample files should produce:

| Result | Sample |
| --- | --- |
| Matched | Om Components, OC-117 |
| Mismatch | Gupta Electricals, GE-2401: books ₹23,600; GSTR-2B ₹23,000; difference ₹600 |
| Books only | National Cables, NC-509 |
| GSTR-2B only | Bright Lamps, BL-401 |

The same exact CSV cannot be imported into both slots. Successful imports replace the rows for that source and can be undone from the reconciliation panel. Imported filenames are shown to help verify that the correct file was selected. GSTR-2B rows are comparison evidence; they do not add supplier payables.

### Invoice extraction and review

Use **Invoice PDF / photo / TXT** to upload a PDF, JPG, PNG, WebP or TXT invoice (maximum 12 MB). TXT files are parsed locally with labels. PDFs and images are sent to Gemini for multimodal extraction when Gemini is configured. The results are candidate fields, not verified facts.

LekhaLoom checks the extracted GSTIN format and arithmetic (taxable value plus tax against the total) in Python and highlights missing or uncertain fields. The user can correct the review form and create a purchase draft. The draft must still be approved before posting. This feature does not determine GST/ITC eligibility.

### Discrepancy investigation and supplier follow-up

Ask about a supplier or invoice to see the source records and a deterministic comparison. Use **Draft supplier message** to create copy-ready clarification text for an unresolved reconciliation item. The message appears under **Supplier follow-ups**; “reviewed” means only that you reviewed the text. It is not sent. Email, WhatsApp and other external messaging integrations are not implemented.

## Where the AI and agent logic run

LekhaLoom keeps financial work deterministic:

1. The browser sends text to `POST /api/chat`, or streams audio/text to `WS /ws/voice`.
2. Python handles known ledger and reconciliation intents, reads SQLite, extracts supported transaction fields, and runs the calculations.
3. When Gemini is configured, the text model can call typed Python business tools for ledger summaries, balances, GST investigation, transaction drafts, supplier-message drafts and pending drafts. Gemini explains tool results in the conversation; Python supplies the financial figures.
4. For Live voice, Gemini handles streaming audio and conversation context and may call the local Python business request tool.
5. Python validates voucher balance and invoice arithmetic. The browser asks the user to review and approve drafts before posting.

The LLM must not invent figures, approve a voucher, post records, determine ITC eligibility, or claim that a supplier message was sent.

## Technology and project structure

- **Backend:** Python 3.10+, FastAPI, Uvicorn
- **Database:** SQLite, stored locally in `data/lekhaloom.db`
- **Frontend:** Static HTML, CSS and JavaScript served by FastAPI
- **AI:** Optional Google Gemini Developer API from Google AI Studio; no Vertex AI or Google Cloud service is required
- **Tests:** Python `unittest` suite plus an HTTP smoke check using a temporary database

```text
LekhaLoom/
├── app.py                         # API, database, Python business rules and Gemini orchestration
├── static/
│   ├── index.html                 # Dashboard and upload/review interface
│   ├── app-practical.js           # Chat, voice, uploads and dashboard refresh logic
│   ├── styles.css                 # Main interface styles
│   └── practical.css              # Additional workflow styles
├── data/                          # Local database and server logs; ignored by Git
├── test_files/                    # Synthetic edge-case invoices and CSVs
├── sample_purchase_register.csv   # Reconciliation demo input
├── sample_gstr2b.csv              # Reconciliation demo input
├── sample_invoice.txt             # Local invoice extraction demo
├── sample_invoice.pdf             # Gemini invoice extraction demo
├── test_lekhaloom.py              # Unit/workflow tests
├── smoke_check.py                 # Local HTTP end-to-end smoke check
├── run.ps1                        # Windows setup and launch script
├── requirements.txt               # Core application dependencies
├── requirements-google.txt        # Optional Gemini SDK plus core dependencies
└── .env.example                   # Optional Gemini configuration template
```

## Run locally on Windows

1. Install Python 3.10 or later.
2. Open PowerShell in the project folder.
3. If script execution is blocked for this PowerShell window, run:

   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   ```

4. Start the app:

   ```powershell
   .\run.ps1
   ```

   On first run, the script creates `.venv`, installs the core dependencies and starts the local server.

5. Open `http://127.0.0.1:8000` if the browser does not open automatically. Keep the PowerShell window open; press Enter in it to stop LekhaLoom.

On first start, the app initializes `data/lekhaloom.db` with synthetic demo records. **Reset demo data** in the page footer restores the initial synthetic workspace and clears local imports, drafts and transactions. Back up the database first if you need to preserve any local work.

## Optional Gemini setup

Gemini is optional. The core ledger and reconciliation workflows run locally without an API key.

1. Create an API key in [Google AI Studio](https://aistudio.google.com/api-keys).
2. In PowerShell, create a local environment file and open it:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

3. Add your key to `GEMINI_API_KEY` in `.env`. Keep the file private; it is ignored by Git and the browser does not receive the key.
4. Install the optional Google SDK:

   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements-google.txt
   ```

5. Restart LekhaLoom.

The example configuration uses `gemini-3.5-flash-lite` for text and invoice extraction and `gemini-3.8-live` for Live voice. Model access and availability depend on your AI Studio account; change `GEMINI_TEXT_MODEL`, `GEMINI_VISION_MODEL` or `GEMINI_LIVE_MODEL` in `.env` as needed. Gemini API billing is separate from Google Cloud credits. Review [current Gemini API pricing and data terms](https://ai.google.dev/gemini-api/docs/pricing) before sending any document to the API; free-tier data handling may differ from paid-tier terms.

## Test scenarios

### Reconcile the bundled CSVs

1. Run LekhaLoom.
2. Upload `sample_purchase_register.csv` with **Purchase CSV**.
3. Upload `sample_gstr2b.csv` with **GSTR-2B CSV**.
4. Confirm the expected four categories in the table above.
5. Try uploading the same CSV to the other slot; the app should reject it and identify the earlier file.
6. Click **Undo this import** to restore the previous rows.

### Test bookkeeping approvals

1. Enter `I paid 10k to Sharma Traders` in the chat box.
2. Confirm that a draft appears under **Draft approvals** and is not posted yet.
3. Edit or reject it, or approve it and confirm it appears in recent activity and the ledger summary.
4. A payment does not change the GST reconciliation table. Test a purchase instead to see a new approved purchase under the books side.

### Test invoice review

1. Upload `sample_invoice.txt` for local text extraction or `sample_invoice.pdf` with Gemini configured.
2. Check the extracted supplier, invoice number, GSTIN, amounts and arithmetic.
3. Create a draft, review it and approve it. It should then appear in recent activity and as a purchase record.

### Additional synthetic test inputs

`test_files/` contains alias/fuzzy-match CSVs, a malformed purchase CSV, an incomplete/mismatched invoice and a sample invoice photo for edge-case testing.

## Automated checks

Activate the project environment through `run.ps1` once, then run:

```powershell
.\.venv\Scripts\python.exe -m unittest -v test_lekhaloom
.\.venv\Scripts\python.exe smoke_check.py
node --check static\app-practical.js
```

The unit tests use a temporary SQLite database. The smoke check starts a temporary local HTTP server and database, then cleans them up; it does not overwrite the user's demo database.

## Local API map

| Route | Purpose |
| --- | --- |
| `GET /api/summary` | Dashboard totals for the current month and open balances |
| `GET /api/balances` | Customer receivables and supplier payables |
| `GET /api/reconciliation` | Compare purchase-book entries with GSTR-2B |
| `POST /api/upload/books` | Validate and import a purchase CSV |
| `POST /api/upload/gstr2b` | Validate and import a GSTR-2B CSV |
| `GET /api/imports` / `POST /api/imports/{id}/restore` | Show or undo the latest file imports |
| `POST /api/invoice` | Extract or parse candidate invoice fields |
| `POST /api/invoice/draft` | Validate invoice values and create a purchase draft |
| `POST /api/chat` | Handle typed conversation and optional Gemini tool calling |
| `WS /ws/voice` | Stream Gemini Live audio/text and local business tool calls |
| `GET /api/vouchers` / `POST /api/vouchers/{id}/approve` | Review and post/reject voucher drafts |
| `GET /api/actions` / `POST /api/actions/{id}` | Review supplier follow-up drafts |
| `GET /api/audit` | Show local change history |
| `POST /api/demo/reset` | Restore synthetic demo data |

## Boundaries and known limitations

- All bundled business records are synthetic. This is a local hackathon demo, not a production-ready accounting platform.
- GST reconciliation is a review aid. It does not file returns, establish ITC eligibility or replace an accountant/CA.
- The surplus tile is sales less recorded operating expenses; it is not net profit. Inventory cost, taxes, drawings and other adjustments are not fully modeled.
- Payables use purchase-register rows and approved purchases. Receivables use posted credit-sale vouchers. Payment/receipt allocation is simplified FIFO by party.
- Gemini Live and Gemini document extraction require internet access, an API key and available model access. The Live API is a preview and voice quality/interrupt behavior must be checked in the target browser and microphone setup.
- No authentication, multi-user access, cloud deployment, bank synchronization, Tally integration, email sending, WhatsApp or Telegram integration is included.
- Do not upload real financial documents unless you understand the Gemini API data terms for your account and model tier.
