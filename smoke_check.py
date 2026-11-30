"""Loopback end-to-end smoke check isolated in a temporary SQLite database."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT=Path(__file__).parent
BASE="http://127.0.0.1:8765"
TEMP_DIR=tempfile.TemporaryDirectory(prefix="lekhaloom-smoke-")
DB=Path(TEMP_DIR.name)/"lekhaloom-smoke.db"
INVALID=Path(TEMP_DIR.name)/"smoke-invalid.csv"
server_env=os.environ.copy(); server_env["LEKHALOOM_DB"]=str(DB); server_env["GEMINI_API_KEY"]=""
server=subprocess.Popen([sys.executable,"-m","uvicorn","app:app","--host","127.0.0.1","--port","8765"],cwd=ROOT,env=server_env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)

def request(path,payload=None,method=None,headers=None):
    data=json.dumps(payload).encode() if payload is not None else None
    req=urllib.request.Request(BASE+path,data=data,headers=headers or ({"Content-Type":"application/json"} if payload is not None else {}),method=method)
    try:
        with urllib.request.urlopen(req,timeout=5) as response:
            raw=response.read()
            return response.status,json.loads(raw) if "application/json" in response.headers.get("Content-Type","") else raw
    except urllib.error.HTTPError as error:
        raw=error.read()
        try: body=json.loads(raw)
        except Exception: body=raw
        return error.code,body

def upload(path,file_path):
    boundary="----LekhaLoomSmokeBoundary"
    content=Path(file_path).read_bytes()
    body=(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{Path(file_path).name}\"\r\nContent-Type: text/plain\r\n\r\n".encode()+content+f"\r\n--{boundary}--\r\n".encode())
    return http_bytes(path,body,boundary)

def http_bytes(path,body,boundary):
    req=urllib.request.Request(BASE+path,data=body,headers={"Content-Type":f"multipart/form-data; boundary={boundary}"},method="POST")
    try:
        with urllib.request.urlopen(req,timeout=10) as response: return response.status,json.loads(response.read())
    except urllib.error.HTTPError as error: return error.code,json.loads(error.read())

created_actions=[]
try:
    for _ in range(60):
        if server.poll() is not None:
            err = server.stderr.read() if server.stderr else ""
            raise RuntimeError(f"Demo server exited before startup: {err}")
        try:
            status,page=request("/")
            break
        except (OSError,urllib.error.URLError): time.sleep(.5)
    else: raise RuntimeError("Loopback server did not become ready")
    assert status==200 and b"LekhaLoom" in page
    status,summary=request("/api/summary")
    assert status==200 and summary["receivables"]>0 and summary["payables"]>0
    status,balance=request("/api/balances")
    assert status==200 and round(balance["receivables"]["total"])==29500
    status,chat=request("/api/chat",{"message":"Which customers are overdue?"})
    assert status==200 and "22,000" in chat["answer"]

    status,invoice=upload("/api/invoice",ROOT/"sample_invoice.txt")
    x=invoice["extracted"]
    assert status==200 and invoice["ready"] and invoice["arithmetic_ok"] and x["invoice_no"]=="GE-2403" and x["gstin"]=="27AABCU9603R1ZM" and x["total"]==17700, json.dumps({"status":status,"invoice":invoice},ensure_ascii=False)
    status,draft=request("/api/invoice/draft",x)
    assert status==200 and draft["kind"]=="purchase" and sum(line["debit"] for line in draft["journal"])==17700
    status,edited_inv=request(f"/api/vouchers/{draft['id']}",{"party":x["supplier"],"amount":17700,"taxable":15000,"tax":2700,"date":draft["date"],"description":"Invoice review · GE-2403"},method="PUT")
    assert status==200 and edited_inv["amount"]==17700
    status,posted=request(f"/api/vouchers/{draft['id']}/approve",{"approved":True})
    assert status==200 and posted["status"]=="posted"
    status,rows=request("/api/vouchers")
    journal=next(row["journal"] for row in rows if row["id"]==draft["id"])
    assert round(sum(x["debit"] for x in journal),2)==round(sum(x["credit"] for x in journal),2)==17700
    status,records=request("/api/reconciliation")
    invoice_record=next(row for row in records if row.get("invoice_no")=="GE-2403")
    assert invoice_record["source"]=="manual" and invoice_record["status"]=="Books only"

    status,books=upload("/api/upload/books",ROOT/"sample_purchase_register.csv")
    assert status==200 and books["count"]==3
    status,same_file=upload("/api/upload/gstr2b",ROOT/"sample_purchase_register.csv")
    assert status==400 and "already imported as Purchase register" in same_file["detail"]
    INVALID.write_text("supplier,invoice_no,total\n, ,1000\n",encoding="utf-8")
    status,bad=upload("/api/upload/books",INVALID)
    assert status==400
    status,records=request("/api/reconciliation")
    assert status==200 and sum(row["source"]=="books" for row in records)==3
    status,gst=upload("/api/upload/gstr2b",ROOT/"sample_gstr2b.csv")
    assert status==200 and gst["count"]==3
    status,records=request("/api/reconciliation")
    assert status==200
    statuses=[row["status"] for row in records]
    assert sum(status=="Matched" for status in statuses)==1, statuses
    assert sum(status=="Books only" for status in statuses)==2, statuses
    assert sum(status=="GSTR-2B only" for status in statuses)==1, statuses
    gupta=next(row for row in records if row.get("invoice_no")=="GE-2401")
    assert gupta["difference"]==600 and "differs" in gupta["status"], gupta
    status,investigate=request("/api/chat",{"message":"Gupta Electricals ka mismatch check karo","session_id":"smoke-1"})
    assert status==200 and investigate["type"]=="reconciliation" and investigate["investigation"]["difference"]==600
    status,action=request("/api/supplier-message",{"invoice_no":"GE-2401"})
    assert status==200 and "23,600.00" in action["body"] and "23,000.00" in action["body"]
    created_actions.append(action["id"])
    status,result=request(f"/api/actions/{action['id']}",{"status":"reviewed"},method="POST")
    assert status==200 and result["status"]=="reviewed"
    status,undo=request(f"/api/imports/{books['import_id']}/restore",{},method="POST")
    assert status==200
    status,undo=request(f"/api/imports/{gst['import_id']}/restore",{},method="POST")
    assert status==200

    status,ask_party=request("/api/chat",{"message":"I paid 10,000 rupees","session_id":"smoke-slot"})
    assert status==200 and ask_party["type"]=="clarification"
    status,slot_done=request("/api/chat",{"message":"Sharma Traders","session_id":"smoke-slot"})
    assert status==200 and slot_done["type"]=="draft" and slot_done["draft"]["amount"]==10000 and slot_done["draft"]["party"]=="Sharma Traders"
    status,inv_ref=request("/api/chat",{"message":"Paid Sharma Traders against ST-88 for 10,000 rupees","session_id":"smoke-ref"})
    assert status==200 and inv_ref["type"]=="draft" and inv_ref["draft"]["amount"]==10000 and inv_ref["draft"]["party"]=="Sharma Traders"

    status,txn=request("/api/chat",{"message":"I paid 10k to Sharma Traders"})
    assert status==200 and txn["type"]=="draft" and txn["draft"]["amount"]==10000 and txn["draft"]["party"]=="Sharma Traders"
    edited={"party":"Sharma Traders","amount":11000,"date":txn["draft"]["date"],"description":"Supplier payment corrected after review"}
    status,updated=request(f"/api/vouchers/{txn['draft']['id']}",edited,method="PUT")
    assert status==200 and updated["amount"]==11000
    status,approved=request(f"/api/vouchers/{txn['draft']['id']}/approve",{"approved":True})
    assert status==200 and approved["status"]=="posted"
    status,duplicate_approval=request(f"/api/vouchers/{txn['draft']['id']}/approve",{"approved":True})
    assert status==409
    status,summary=request("/api/summary")
    assert status==200 and summary["payments"]>=16000
    status,reset=request("/api/demo/reset",{},method="POST")
    assert status==200 and reset["ok"]
    print("PASS: dashboard, invoice extraction/draft/posting, balanced journal, open balances, CSV validation/undo, GST mismatch, discrepancy investigation, multi-turn slot filling, supplier follow-up, editable payment draft, repeat-post guard, demo reset")
finally:
    server.terminate()
    try: server.wait(timeout=5)
    except subprocess.TimeoutExpired: server.kill()
    TEMP_DIR.cleanup()
