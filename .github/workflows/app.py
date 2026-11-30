"""Job Manager - offline desktop program (Tkinter + SQLite). Start with:  python app.py"""
import datetime
import glob
import os
import sys
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

BASE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
sys.path.insert(0, BASE)

import docs  # noqa: E402
from dialogs import (DeliveryDialog, InvoiceDialog, JobDialog, PODialog, ReceiveDialog, WarrantyDialog,  # noqa: E402
                     client_form, client_opts, item_form, payment_dialog, vendor_form, vendor_opts)
from store import Store, StoreError, check_date, num, today  # noqa: E402
from ui_base import APP_TITLE, FormDialog, Table, guard, open_file  # noqa: E402

DATA_DIR = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA_DIR, "jobmanager.db")
DOC_DIR = os.path.join(DATA_DIR, "documents")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")


def pick_job(parent, s, only_open=True, title="Choose the job"):
    opts = [(r["id"], "%s | %s | %s" % (r["job_no"], r["cname"], r["title"] or "")) for r in
            s.q("SELECT j.id,j.job_no,j.title,c.name AS cname FROM jobs j JOIN clients c ON c.id=j.client_id "
                "%s ORDER BY j.id DESC" % ("WHERE j.status='Open'" if only_open else ""))]
    if not opts:
        messagebox.showinfo(APP_TITLE, "There are no jobs yet. Register a job first.", parent=parent)
        return None
    d = FormDialog(parent, title, [("job", "Job", "combo", opts)], {}, ok_text="Continue").run()
    return d["job"] if d else None


class Page(ttk.Frame):
    title = ""

    def __init__(self, app):
        super().__init__(app.content, padding=12)
        self.app, self.s = app, app.s
        head = ttk.Frame(self)
        head.pack(fill="x")
        ttk.Label(head, text=self.title, font=("TkDefaultFont", 16, "bold")).pack(side="left")
        self.bar = ttk.Frame(self)
        self.bar.pack(fill="x", pady=(8, 8))

    def button(self, text, cmd, side="left", pad=(0, 6)):
        b = ttk.Button(self.bar, text=text, command=cmd)
        b.pack(side=side, padx=pad)
        return b

    def refresh(self):
        pass


# ================================================================= dashboard
class DashboardPage(Page):
    title = "Dashboard"

    def __init__(self, app):
        super().__init__(app)
        self.cards = {}
        grid = ttk.Frame(self)
        grid.pack(fill="x")
        spec = [("open_jobs", "Open jobs"), ("needs_po", "Jobs needing a purchase order"),
                ("on_order", "Jobs waiting for vendor goods"), ("open_pos", "Purchase orders not yet received"),
                ("receivable", "Clients owe us"), ("payable", "We owe vendors"), ("low_stock", "Items at / below minimum")]
        for i, (k, label) in enumerate(spec):
            f = tk.Frame(grid, bg="white", highlightbackground="#d0d4dc", highlightthickness=1, padx=14, pady=8)
            f.grid(row=i // 4, column=i % 4, padx=5, pady=5, sticky="nsew")
            grid.columnconfigure(i % 4, weight=1)
            v = tk.Label(f, text="0", font=("TkDefaultFont", 18, "bold"), bg="white", fg="#1a4a85")
            v.pack(anchor="w")
            tk.Label(f, text=label, bg="white", fg="#555").pack(anchor="w")
            self.cards[k] = v
        ttk.Label(self, text="Jobs that need attention (double-click to open)", font=("TkDefaultFont", 11, "bold")
                  ).pack(anchor="w", pady=(14, 4))
        self.table = Table(self, [("no", "Job", 90, "w"), ("client", "Client", 180, "w"), ("title", "Title", 220, "w"),
                                  ("st", "Stock status", 130, "w"), ("po", "Purchase orders", 220, "w"),
                                  ("due", "Due", 90, "w")], on_open=self.open_job, search=False, height=12)
        self.table.pack(fill="both", expand=True)

    def open_job(self):
        i = self.table.selected_id()
        if i:
            self.app.job(i)

    def refresh(self):
        s = self.s
        d = s.dashboard()
        cur = s.setting("currency")
        for k, v in d.items():
            self.cards[k].config(text=("%s %s" % (s.money(v), cur)) if k in ("receivable", "payable") else str(v))
        rows = []
        for j in s.q("SELECT j.*, c.name AS cname FROM jobs j JOIN clients c ON c.id=j.client_id "
                     "WHERE j.status='Open' ORDER BY j.date, j.id"):
            st = s.job_stock_status(j["id"])
            if st == "Delivered" or st == "No items":
                continue
            tag = "bad" if st.startswith("NEEDS") else "warn" if st.startswith("On order") else "good"
            rows.append((j["id"], (j["job_no"], j["cname"], j["title"] or "", st, s.job_po_text(j["id"]),
                                   j["due_date"] or ""), tag))
        self.table.load(rows)


# ================================================================= jobs
class JobsPage(Page):
    title = "Job register"
    FILTERS = ["All jobs", "Open jobs", "Needs purchase order", "Waiting for vendor goods", "Ready to deliver",
               "Delivered", "Not invoiced yet", "Unpaid balance", "Closed / cancelled"]

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New job", self.app.job)
        self.button("Open job", self.open)
        self.button("Delete", self.delete, pad=(0, 18))
        self.button("Delivery note", self.dn)
        self.button("Invoice", self.inv)
        self.button("Warranty", self.wc)
        self.button("Client payment", self.pay)
        self.table = Table(self, [
            ("no", "Job no.", 80, "w"), ("date", "Date", 85, "w"), ("client", "Client", 160, "w"),
            ("title", "Title", 170, "w"), ("st", "Stock status", 115, "w"), ("po", "Purchase orders (vendor ref)", 200, "w"),
            ("tot", "Total", 85, "e"), ("rec", "Received", 85, "e"), ("bal", "Balance", 85, "e"),
            ("bill", "Billing", 105, "w"), ("status", "Status", 70, "w")], on_open=self.open)
        self.filter = tk.StringVar(value=self.FILTERS[0])
        ttk.Label(self.table.top, text="Show:").pack(side="left", padx=(16, 4))
        cb = ttk.Combobox(self.table.top, textvariable=self.filter, values=self.FILTERS, state="readonly", width=24)
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        f = self.filter.get()
        rows = []
        for j in s.q("SELECT j.*, c.name AS cname FROM jobs j JOIN clients c ON c.id=j.client_id ORDER BY j.id DESC"):
            opn = j["status"] == "Open"
            st = s.job_stock_status(j["id"]) if opn else "-"
            billed, rec = s.job_billed(j["id"]), s.job_received(j["id"])
            total = billed or s.job_value(j["id"])
            bill = s.job_billing_status(j["id"])
            if f == "Open jobs" and not opn:
                continue
            if f == "Needs purchase order" and not st.startswith("NEEDS"):
                continue
            if f == "Waiting for vendor goods" and not st.startswith("On order"):
                continue
            if f == "Ready to deliver" and not st.startswith("Ready"):
                continue
            if f == "Delivered" and st != "Delivered":
                continue
            if f == "Not invoiced yet" and not (bill.startswith("Not invoiced") and j["status"] != "Cancelled"):
                continue
            if f == "Unpaid balance" and not (billed and rec < billed - 0.005):
                continue
            if f == "Closed / cancelled" and opn:
                continue
            tag = None if not opn else "bad" if st.startswith("NEEDS") else "warn" if st.startswith("On order") \
                else "good" if st.startswith("Ready") else None
            if not opn:
                tag = "dim"
            rows.append((j["id"], (j["job_no"], j["date"], j["cname"], j["title"] or "", st, s.job_po_text(j["id"]),
                                   s.money(total), s.money(rec), s.money(total - rec), bill, j["status"]), tag))
        self.table.load(rows)

    def open(self):
        i = self.table.selected_id()
        if i:
            self.app.job(i)

    def _need(self):
        i = self.table.selected_id()
        if not i:
            messagebox.showinfo(APP_TITLE, "Select a job in the list first.")
        return i

    @guard
    def delete(self):
        i = self._need()
        if i and messagebox.askyesno(APP_TITLE, "Delete this job and its lines? This cannot be undone."):
            self.s.delete("jobs", i)
            self.s.reallocate_all()
            self.app.refresh()

    def dn(self):
        i = self._need()
        if i:
            DeliveryDialog(self, self.app, i).run()
            self.app.refresh()

    def inv(self):
        i = self._need()
        if i:
            InvoiceDialog(self, self.app, job_id=i).run()
            self.app.refresh()

    def wc(self):
        i = self._need()
        if i:
            WarrantyDialog(self, self.app, job_id=i).run()
            self.app.refresh()

    def pay(self):
        i = self._need()
        if i:
            j = self.s.get("jobs", i)
            payment_dialog(self, self.app, "IN", prefill={"client_id": j["client_id"], "job_id": i})
            self.app.refresh()


# ================================================================= purchase orders
class POPage(Page):
    title = "Purchase orders (to vendors)"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New purchase order", lambda: self.app.po())
        self.button("Open / edit", self.open)
        self.button("Receive goods", self.receive)
        self.button("Pay vendor", self.pay)
        self.button("Open PDF", self.pdf)
        self.button("Delete", self.delete)
        self.table = Table(self, [
            ("no", "PO no.", 80, "w"), ("date", "Date", 85, "w"), ("vendor", "Vendor", 160, "w"),
            ("ref", "Vendor order no.", 120, "w"), ("jobs", "For job(s)", 150, "w"), ("st", "Status", 80, "w"),
            ("tot", "Total", 90, "e"), ("paid", "Paid", 90, "e"), ("bal", "Still owed", 90, "e")], on_open=self.open)
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for p in s.q("SELECT p.*, v.name AS vname FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id "
                     "ORDER BY p.id DESC"):
            jobs = ", ".join(r[0] for r in s.q(
                "SELECT DISTINCT j.job_no FROM po_lines pl JOIN job_items ji ON ji.id=pl.job_item_id "
                "JOIN jobs j ON j.id=ji.job_id WHERE pl.po_id=? ORDER BY j.job_no", (p["id"],)))
            tot, paid = s.po_total(p["id"]), s.po_paid(p["id"])
            tag = {"Ordered": "warn", "Partial": "warn", "Received": "good", "Cancelled": "dim"}.get(p["status"])
            rows.append((p["id"], (p["po_no"], p["date"], p["vname"], p["vendor_ref"] or "", jobs, p["status"],
                                   s.money(tot), s.money(paid), s.money(tot - paid)), tag))
        self.table.load(rows)

    def _need(self):
        i = self.table.selected_id()
        if not i:
            messagebox.showinfo(APP_TITLE, "Select a purchase order first.")
        return i

    def open(self):
        i = self._need()
        if i:
            self.app.po(i)

    @guard
    def receive(self):
        i = self._need()
        if i:
            ReceiveDialog(self, self.s, i).run()
            self.app.refresh()

    def pay(self):
        i = self._need()
        if i:
            p = self.s.get("purchase_orders", i)
            payment_dialog(self, self.app, "OUT", prefill={"vendor_id": p["vendor_id"], "po_id": i})
            self.app.refresh()

    def pdf(self):
        i = self._need()
        if i:
            self.app.open_pdf("po", i)

    @guard
    def delete(self):
        i = self._need()
        if i and messagebox.askyesno(APP_TITLE, "Delete this purchase order?"):
            self.s.delete_po(i)
            self.app.refresh()


# ================================================================= payments
class PaymentsPage(Page):
    title = "Payments"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ Payment received from client", lambda: self.new("IN"))
        self.button("+ Payment to vendor", lambda: self.new("OUT"))
        self.button("Edit", self.edit, pad=(12, 6))
        self.button("Delete", self.delete)
        self.table = Table(self, [
            ("d", "Date", 85, "w"), ("no", "No.", 80, "w"), ("type", "Type", 90, "w"), ("who", "Client / vendor", 190, "w"),
            ("job", "Job", 80, "w"), ("doc", "Invoice / PO", 90, "w"), ("amt", "Amount", 100, "e"),
            ("m", "Method", 100, "w"), ("ref", "Reference", 150, "w")], on_open=self.edit)
        self.mode = tk.StringVar(value="All")
        ttk.Label(self.table.top, text="Show:").pack(side="left", padx=(16, 4))
        cb = ttk.Combobox(self.table.top, textvariable=self.mode, state="readonly", width=18,
                          values=["All", "Received from clients", "Paid to vendors"])
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for p in s.q("SELECT * FROM payments ORDER BY date DESC, id DESC"):
            if self.mode.get().startswith("Received") and p["direction"] != "IN":
                continue
            if self.mode.get().startswith("Paid") and p["direction"] != "OUT":
                continue
            who = s.get("clients", p["client_id"])["name"] if p["client_id"] else (
                s.get("vendors", p["vendor_id"])["name"] if p["vendor_id"] else "")
            job = s.get("jobs", p["job_id"])["job_no"] if p["job_id"] else ""
            doc = s.get("invoices", p["invoice_id"])["inv_no"] if p["invoice_id"] else (
                s.get("purchase_orders", p["po_id"])["po_no"] if p["po_id"] else "")
            rows.append((p["id"], (p["date"], p["pay_no"] or "", "Received" if p["direction"] == "IN" else "Paid out",
                                   who, job, doc, s.money(p["amount"]), p["method"] or "", p["reference"] or ""),
                         "good" if p["direction"] == "IN" else "warn"))
        self.table.load(rows)

    def new(self, direction):
        payment_dialog(self, self.app, direction)
        self.app.refresh()

    def edit(self):
        i = self.table.selected_id()
        if i:
            payment_dialog(self, self.app, self.s.get("payments", i)["direction"], pid=i)
            self.app.refresh()

    @guard
    def delete(self):
        i = self.table.selected_id()
        if i and messagebox.askyesno(APP_TITLE, "Delete this payment?"):
            self.s.delete("payments", i)
            self.app.refresh()


# ================================================================= documents
class InvoicesPage(Page):
    title = "Invoices"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New invoice", self.new)
        self.button("Open / edit", self.edit)
        self.button("Open PDF", self.pdf)
        self.button("Record payment", self.pay)
        self.button("Delete", self.delete)
        self.table = Table(self, [
            ("no", "Invoice no.", 90, "w"), ("date", "Date", 85, "w"), ("client", "Client", 170, "w"),
            ("job", "Job", 80, "w"), ("tot", "Total", 95, "e"), ("paid", "Paid", 95, "e"), ("bal", "Balance", 95, "e"),
            ("due", "Due", 85, "w"), ("st", "Status", 80, "w")], on_open=self.edit)
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for i in s.q("SELECT i.*, c.name AS cname FROM invoices i JOIN clients c ON c.id=i.client_id ORDER BY i.id DESC"):
            tot = s.invoice_totals(i["id"])["total"]
            paid = s.invoice_paid(i["id"])
            bal = tot - paid
            st = "Paid" if bal <= 0.005 else ("Overdue" if i["due_date"] and i["due_date"] < today() else "Unpaid")
            job = s.get("jobs", i["job_id"])["job_no"] if i["job_id"] else ""
            rows.append((i["id"], (i["inv_no"], i["date"], i["cname"], job, s.money(tot), s.money(paid), s.money(bal),
                                   i["due_date"] or "", st), {"Paid": "good", "Overdue": "bad"}.get(st, "warn")))
        self.table.load(rows)

    def new(self):
        jid = None
        if messagebox.askyesno(APP_TITLE, "Create the invoice from a registered job?\n\nYes = choose a job\n"
                                          "No = blank invoice"):
            jid = pick_job(self, self.s, only_open=False)
            if not jid:
                return
        InvoiceDialog(self, self.app, job_id=jid).run()
        self.app.refresh()

    def edit(self):
        i = self.table.selected_id()
        if i:
            InvoiceDialog(self, self.app, inv_id=i).run()
            self.app.refresh()

    def pdf(self):
        i = self.table.selected_id()
        if i:
            self.app.open_pdf("inv", i)

    def pay(self):
        i = self.table.selected_id()
        if i:
            inv = self.s.get("invoices", i)
            payment_dialog(self, self.app, "IN", prefill={"client_id": inv["client_id"], "invoice_id": i,
                                                          "job_id": inv["job_id"]})
            self.app.refresh()

    @guard
    def delete(self):
        i = self.table.selected_id()
        if i and messagebox.askyesno(APP_TITLE, "Delete this invoice?"):
            self.s.delete("invoices", i)
            self.app.refresh()


class DeliveryPage(Page):
    title = "Delivery notes"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New delivery note", self.new)
        self.button("Open PDF", self.pdf)
        self.button("Delete (returns goods to stock)", self.delete)
        self.table = Table(self, [("no", "Delivery note", 100, "w"), ("date", "Date", 90, "w"),
                                  ("client", "Client", 200, "w"), ("job", "Job", 90, "w"), ("items", "Items", 300, "w"),
                                  ("by", "Delivered by", 120, "w")], on_open=self.pdf)
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for d in s.q("SELECT d.*, c.name AS cname, j.job_no FROM delivery_notes d JOIN clients c ON c.id=d.client_id "
                     "JOIN jobs j ON j.id=d.job_id ORDER BY d.id DESC"):
            items = "; ".join("%s x%g" % (l["description"], l["qty"]) for l in
                              s.q("SELECT * FROM delivery_lines WHERE dn_id=?", (d["id"],)))
            rows.append((d["id"], (d["dn_no"], d["date"], d["cname"], d["job_no"], items, d["delivered_by"] or ""), None))
        self.table.load(rows)

    def new(self):
        jid = pick_job(self, self.s)
        if jid:
            DeliveryDialog(self, self.app, jid).run()
            self.app.refresh()

    def pdf(self):
        i = self.table.selected_id()
        if i:
            self.app.open_pdf("dn", i)

    @guard
    def delete(self):
        i = self.table.selected_id()
        if i and messagebox.askyesno(APP_TITLE, "Delete this delivery note? The goods go back to stock and the job "
                                                "shows them as not delivered."):
            self.s.delete_delivery(i)
            self.app.refresh()


class WarrantyPage(Page):
    title = "Warranty certificates"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New warranty", self.new)
        self.button("Open / edit", self.edit)
        self.button("Open PDF", self.pdf)
        self.button("Delete", self.delete)
        self.table = Table(self, [("no", "Certificate", 100, "w"), ("date", "Issued", 90, "w"),
                                  ("client", "Client", 190, "w"), ("job", "Job", 80, "w"), ("m", "Months", 60, "e"),
                                  ("exp", "Expires", 90, "w"), ("items", "Items", 280, "w")], on_open=self.edit)
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for w in s.q("SELECT w.*, c.name AS cname FROM warranties w JOIN clients c ON c.id=w.client_id ORDER BY w.id DESC"):
            job = s.get("jobs", w["job_id"])["job_no"] if w["job_id"] else ""
            items = "; ".join(l["description"] for l in s.q("SELECT * FROM warranty_lines WHERE warranty_id=?", (w["id"],)))
            rows.append((w["id"], (w["cert_no"], w["date"], w["cname"], job, w["months"], w["expiry"], items),
                         "bad" if w["expiry"] < today() else None))
        self.table.load(rows)

    def new(self):
        jid = pick_job(self, self.s, only_open=False)
        if jid:
            WarrantyDialog(self, self.app, job_id=jid).run()
            self.app.refresh()

    def edit(self):
        i = self.table.selected_id()
        if i:
            WarrantyDialog(self, self.app, wid=i).run()
            self.app.refresh()

    def pdf(self):
        i = self.table.selected_id()
        if i:
            self.app.open_pdf("wc", i)

    @guard
    def delete(self):
        i = self.table.selected_id()
        if i and messagebox.askyesno(APP_TITLE, "Delete this warranty certificate?"):
            self.s.delete("warranties", i)
            self.app.refresh()


# ================================================================= statements
class StatementPage(Page):
    title = "Client balance statement"

    def __init__(self, app):
        super().__init__(app)
        self.clients = []
        ttk.Label(self.bar, text="Client:").pack(side="left")
        self.cb = ttk.Combobox(self.bar, state="readonly", width=34)
        self.cb.pack(side="left", padx=6)
        self.cb.bind("<<ComboboxSelected>>", lambda e: self.show())
        self.v_from, self.v_to = tk.StringVar(), tk.StringVar(value=today())
        ttk.Label(self.bar, text="From (blank = all):").pack(side="left", padx=(12, 2))
        ttk.Entry(self.bar, textvariable=self.v_from, width=12).pack(side="left")
        ttk.Label(self.bar, text="To:").pack(side="left", padx=(8, 2))
        ttk.Entry(self.bar, textvariable=self.v_to, width=12).pack(side="left")
        ttk.Button(self.bar, text="Show", command=self.show).pack(side="left", padx=8)
        ttk.Button(self.bar, text="Create PDF statement", command=self.pdf).pack(side="left")
        self.table = Table(self, [("d", "Date", 90, "w"), ("ref", "Ref", 90, "w"), ("desc", "Description", 330, "w"),
                                  ("deb", "Charges", 100, "e"), ("cr", "Payments", 100, "e"), ("bal", "Balance", 110, "e")],
                           search=False, height=14)
        self.table.pack(fill="both", expand=True)
        self.info = tk.StringVar()
        ttk.Label(self, textvariable=self.info, font=("TkDefaultFont", 11, "bold")).pack(anchor="w", pady=(8, 0))
        self.age = tk.StringVar()
        ttk.Label(self, textvariable=self.age, foreground="#555").pack(anchor="w")

    def refresh(self):
        keep = self.client_id()
        self.clients = client_opts(self.s)
        self.cb["values"] = [c[1] for c in self.clients]
        ids = [c[0] for c in self.clients]
        if keep in ids:
            self.cb.current(ids.index(keep))
        self.show()

    def select_client(self, cid):
        self.refresh()
        ids = [c[0] for c in self.clients]
        if cid in ids:
            self.cb.current(ids.index(cid))
        self.show()

    def client_id(self):
        i = self.cb.current()
        return self.clients[i][0] if 0 <= i < len(self.clients) else None

    def _dates(self):
        return check_date(self.v_from.get(), "From date", True), check_date(self.v_to.get(), "To date", True) or today()

    @guard
    def show(self):
        cid = self.client_id()
        if not cid:
            self.table.load([])
            self.info.set("Choose a client.")
            self.age.set("")
            return
        f, t = self._dates()
        st = self.s.statement(cid, f, t)
        m = self.s.money
        rows = [("o", ("", "", "Opening balance", "", "", m(st["opening"])), "dim")]
        for i, e in enumerate(st["rows"]):
            rows.append((i, (e["date"], e["ref"], e["desc"], m(e["debit"]) if e["debit"] else "",
                             m(e["credit"]) if e["credit"] else "", m(e["balance"])), None))
        self.table.load(rows)
        self.info.set("Balance due: %s %s" % (m(st["closing"]), self.s.setting("currency")))
        self.age.set("Ageing:   " + "     ".join("%s: %s" % (k, m(v)) for k, v in st["aging"].items()))

    @guard
    def pdf(self):
        cid = self.client_id()
        if not cid:
            messagebox.showinfo(APP_TITLE, "Choose a client first.")
            return
        f, t = self._dates()
        open_file(docs.statement(self.s, cid, f, t, DOC_DIR))


# ================================================================= masters
class ClientsPage(Page):
    title = "Clients"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New client", self.new)
        self.button("Edit", self.edit)
        self.button("Delete", self.delete)
        self.button("Balance statement", self.statement, pad=(18, 6))
        self.button("Record payment", self.pay)
        self.table = Table(self, [("n", "Client", 220, "w"), ("p", "Phone", 120, "w"), ("e", "Email", 180, "w"),
                                  ("jobs", "Open jobs", 80, "e"), ("bal", "Balance owed", 110, "e")], on_open=self.edit)
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for c in s.q("SELECT * FROM clients ORDER BY name COLLATE NOCASE"):
            bal = s.client_balance(c["id"])
            rows.append((c["id"], (c["name"], c["phone"] or "", c["email"] or "",
                                   s.val("SELECT COUNT(*) FROM jobs WHERE client_id=? AND status='Open'", (c["id"],)),
                                   s.money(bal)), "warn" if bal > 0.005 else None))
        self.table.load(rows)

    def new(self):
        client_form(self.app, self)
        self.app.refresh()

    def edit(self):
        i = self.table.selected_id()
        if i:
            client_form(self.app, self, i)
            self.app.refresh()

    @guard
    def delete(self):
        i = self.table.selected_id()
        if i and messagebox.askyesno(APP_TITLE, "Delete this client?"):
            self.s.delete("clients", i)
            self.app.refresh()

    def statement(self):
        i = self.table.selected_id()
        if i:
            self.app.show("statement")
            self.app.pages["statement"].select_client(i)

    def pay(self):
        i = self.table.selected_id()
        if i:
            payment_dialog(self, self.app, "IN", prefill={"client_id": i})
            self.app.refresh()


class VendorsPage(Page):
    title = "Vendors"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New vendor", self.new)
        self.button("Edit", self.edit)
        self.button("Delete", self.delete)
        self.button("New purchase order", self.po, pad=(18, 6))
        self.button("Pay vendor", self.pay)
        self.table = Table(self, [("n", "Vendor", 220, "w"), ("p", "Phone", 120, "w"), ("e", "Email", 180, "w"),
                                  ("bal", "We owe", 110, "e")], on_open=self.edit)
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for v in s.q("SELECT * FROM vendors ORDER BY name COLLATE NOCASE"):
            bal = s.vendor_balance(v["id"])
            rows.append((v["id"], (v["name"], v["phone"] or "", v["email"] or "", s.money(bal)),
                         "warn" if bal > 0.005 else None))
        self.table.load(rows)

    def new(self):
        vendor_form(self.app, self)
        self.app.refresh()

    def edit(self):
        i = self.table.selected_id()
        if i:
            vendor_form(self.app, self, i)
            self.app.refresh()

    @guard
    def delete(self):
        i = self.table.selected_id()
        if i and messagebox.askyesno(APP_TITLE, "Delete this vendor?"):
            self.s.delete("vendors", i)
            self.app.refresh()

    def po(self):
        i = self.table.selected_id()
        self.app.po(None, {"vendor_id": i, "lines": []} if i else None)

    def pay(self):
        i = self.table.selected_id()
        if i:
            payment_dialog(self, self.app, "OUT", prefill={"vendor_id": i})
            self.app.refresh()


class ItemsPage(Page):
    title = "Items & stock"

    def __init__(self, app):
        super().__init__(app)
        self.button("+ New item", self.new)
        self.button("Edit", self.edit)
        self.button("Delete", self.delete)
        self.button("Adjust stock (+/-)", self.adjust, pad=(18, 6))
        self.table = Table(self, [("c", "Code", 80, "w"), ("n", "Item", 200, "w"), ("u", "Unit", 50, "w"),
                                  ("st", "In stock", 70, "e"), ("r", "Reserved", 70, "e"), ("a", "Free", 70, "e"),
                                  ("m", "Minimum", 70, "e"), ("cost", "Cost", 85, "e"), ("pr", "Price", 85, "e"),
                                  ("v", "Usual vendor", 150, "w")], on_open=self.edit)
        self.table.pack(fill="both", expand=True)

    def refresh(self):
        s = self.s
        rows = []
        for i in s.q("SELECT i.*, v.name AS vname FROM items i LEFT JOIN vendors v ON v.id=i.vendor_id "
                     "ORDER BY i.name COLLATE NOCASE"):
            if i["track_stock"]:
                res, free = s.reserved(i["id"]), s.available(i["id"])
                low = (i["min_qty"] or 0) > 0 and (i["stock_qty"] or 0) <= i["min_qty"]
                vals = ("%g" % (i["stock_qty"] or 0), "%g" % res, "%g" % free, "%g" % (i["min_qty"] or 0))
            else:
                vals, low = ("service", "", "", ""), False
            rows.append((i["id"], (i["code"] or "", i["name"], i["unit"] or "") + vals +
                         (s.money(i["cost"]), s.money(i["price"]), i["vname"] or ""), "warn" if low else None))
        self.table.load(rows)

    def new(self):
        item_form(self.app, self)
        self.app.refresh()

    def edit(self):
        i = self.table.selected_id()
        if i:
            item_form(self.app, self, i)
            self.app.refresh()

    @guard
    def delete(self):
        i = self.table.selected_id()
        if i and messagebox.askyesno(APP_TITLE, "Delete this item?"):
            self.s.delete("items", i)
            self.app.refresh()

    @guard
    def adjust(self):
        i = self.table.selected_id()
        if not i:
            return
        it = self.s.get("items", i)
        v = simpledialog.askfloat(APP_TITLE, "%s - in stock now: %g\n\nQuantity to ADD (use a minus sign to remove):" % (
            it["name"], it["stock_qty"] or 0), parent=self)
        if v:
            self.s.adjust_stock(i, v)
            self.app.refresh()


# ================================================================= settings
class SettingsPage(Page):
    title = "Settings"
    KINDS = [("job", "Jobs"), ("po", "Purchase orders"), ("dn", "Delivery notes"), ("inv", "Invoices"),
             ("wc", "Warranty certificates"), ("rv", "Receipts (money in)"), ("pv", "Vouchers (money out)")]

    def __init__(self, app):
        super().__init__(app)
        s = self.s
        g = ttk.Frame(self)
        g.pack(fill="x")
        self.v = {}
        simple = [("company_name", "Company name"), ("company_phone", "Phone"), ("company_email", "Email"),
                  ("company_tax_no", "Tax / VAT no."), ("currency", "Currency (shown on documents)"),
                  ("default_tax_rate", "Default tax % on invoices"), ("default_warranty_months", "Default warranty (months)")]
        for r, (k, lab) in enumerate(simple):
            ttk.Label(g, text=lab).grid(row=r, column=0, sticky="e", padx=4, pady=2)
            self.v[k] = tk.StringVar()
            ttk.Entry(g, textvariable=self.v[k], width=36).grid(row=r, column=1, sticky="w")
        self.t = {}
        for r, (k, lab, h) in enumerate([("company_address", "Company address", 3), ("invoice_terms",
                                                                                      "Invoice terms / bank details", 4),
                                         ("warranty_terms", "Warranty terms", 5)], len(simple)):
            ttk.Label(g, text=lab).grid(row=r, column=0, sticky="ne", padx=4, pady=2)
            self.t[k] = tk.Text(g, width=70, height=h, wrap="word")
            self.t[k].grid(row=r, column=1, columnspan=3, sticky="w", pady=2)
        n = ttk.LabelFrame(g, text=" Document numbering (prefix and next number) ", padding=8)
        n.grid(row=0, column=2, rowspan=7, padx=20, sticky="n")
        self.num = {}
        for r, (k, lab) in enumerate(self.KINDS):
            ttk.Label(n, text=lab).grid(row=r, column=0, sticky="e", padx=4, pady=2)
            p, nx = tk.StringVar(), tk.StringVar()
            ttk.Entry(n, textvariable=p, width=8).grid(row=r, column=1)
            ttk.Entry(n, textvariable=nx, width=7).grid(row=r, column=2, padx=4)
            self.num[k] = (p, nx)
        b = ttk.Frame(self)
        b.pack(fill="x", pady=12)
        ttk.Button(b, text="Save settings", command=self.save).pack(side="left")
        ttk.Button(b, text="Backup data now", command=self.backup).pack(side="left", padx=10)
        ttk.Button(b, text="Open data folder", command=lambda: open_file(DATA_DIR)).pack(side="left")
        ttk.Button(b, text="Open PDF folder", command=lambda: open_file(DOC_DIR)).pack(side="left", padx=10)
        ttk.Label(self, text="All your data is in the 'data' folder next to this program (jobmanager.db). "
                             "The backup copy (data/backups/jobmanager_backup.db) is refreshed automatically every day and whenever you close the program - always the same file.", foreground="#555"
                  ).pack(anchor="w")

    def refresh(self):
        s = self.s
        for k, v in self.v.items():
            v.set(s.setting(k))
        for k, t in self.t.items():
            t.delete("1.0", "end")
            t.insert("1.0", s.setting(k))
        for k, (p, n) in self.num.items():
            p.set(s.setting("prefix_" + k))
            n.set(s.setting("next_" + k))

    @guard
    def save(self):
        s = self.s
        for k, v in self.v.items():
            s.set_setting(k, v.get().strip())
        for k, t in self.t.items():
            s.set_setting(k, t.get("1.0", "end").strip())
        for k, (p, n) in self.num.items():
            s.set_setting("prefix_" + k, p.get().strip())
            s.set_setting("next_" + k, int(num(n.get(), 1)))
        messagebox.showinfo(APP_TITLE, "Settings saved.")

    @guard
    def backup(self):
        messagebox.showinfo(APP_TITLE, "Backup saved:\n%s" % self.s.backup(BACKUP_DIR))


# ================================================================= main window
class App(tk.Tk):
    NAV = [("dashboard", "Dashboard", DashboardPage), ("jobs", "Job register", JobsPage),
           ("po", "Purchase orders", POPage), ("payments", "Payments", PaymentsPage),
           ("delivery", "Delivery notes", DeliveryPage), ("invoices", "Invoices", InvoicesPage),
           ("warranty", "Warranties", WarrantyPage), ("statement", "Client statements", StatementPage),
           ("clients", "Clients", ClientsPage), ("vendors", "Vendors", VendorsPage),
           ("items", "Items & stock", ItemsPage), ("settings", "Settings", SettingsPage)]

    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1260x760")
        self.minsize(1000, 600)
        try:
            from ctypes import windll
            windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        os.makedirs(DOC_DIR, exist_ok=True)
        self.s = Store(DB_PATH)
        self.auto_backup()
        st = ttk.Style(self)
        try:
            st.theme_use("vista" if "vista" in st.theme_names() else "clam")
        except tk.TclError:
            pass
        st.configure("Treeview", rowheight=24)
        st.configure("Nav.TButton", anchor="w", padding=(12, 8))
        side = tk.Frame(self, bg="#1f2a44", width=190)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Label(side, text="JOB MANAGER", bg="#1f2a44", fg="white", font=("TkDefaultFont", 13, "bold"),
                 pady=16).pack(fill="x")
        self.content = ttk.Frame(self)
        self.content.pack(side="left", fill="both", expand=True)
        self.pages, self.nav_btns = {}, {}
        for key, label, cls in self.NAV:
            b = tk.Button(side, text="  " + label, anchor="w", bg="#1f2a44", fg="white", activebackground="#33446e",
                          activeforeground="white", relief="flat", bd=0, padx=10, pady=9, font=("TkDefaultFont", 10),
                          command=lambda k=key: self.show(k))
            b.pack(fill="x")
            self.nav_btns[key] = b
            self.pages[key] = cls(self)
        self.current = None
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.show("dashboard")

    def auto_backup(self, force=False):
        """Updates the one backup file: once a day at start-up, and every time the program is closed."""
        try:
            f = os.path.join(BACKUP_DIR, "jobmanager_backup.db")
            fresh = os.path.exists(f) and datetime.date.fromtimestamp(os.path.getmtime(f)) == datetime.date.today()
            if force or not fresh:
                self.s.backup(BACKUP_DIR)
        except Exception:
            pass

    def on_close(self):
        self.auto_backup(force=True)
        self.destroy()

    def show(self, key):
        if self.current:
            self.pages[self.current].pack_forget()
            self.nav_btns[self.current].config(bg="#1f2a44")
        self.current = key
        self.nav_btns[key].config(bg="#3d5a99")
        self.pages[key].pack(fill="both", expand=True)
        self.pages[key].refresh()

    def refresh(self):
        if self.current:
            self.pages[self.current].refresh()

    # ----- openers used by several pages
    def job(self, job_id=None):
        JobDialog(self, self, job_id).run()
        self.refresh()

    def po(self, po_id=None, prefill=None):
        PODialog(self, self, po_id, prefill).run()
        self.refresh()

    @guard
    def open_pdf(self, kind, rec_id):
        make = {"dn": docs.delivery_note, "inv": docs.invoice, "wc": docs.warranty, "po": docs.purchase_order}[kind]
        open_file(make(self.s, rec_id, DOC_DIR))


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
