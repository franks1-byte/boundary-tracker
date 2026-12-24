"""
Boundary Tracker - for tricycle, jeepney and multicab operators.

Each day a driver takes a unit and remits a fixed "boundary". This app keeps:

  * the daily remittance per unit (worked / no driver / in the shop)
  * each driver's running balance (kulang carried over, sobra applied to it)
  * repairs, parts, registration and franchise costs per unit
  * net income per unit and per month, days worked, idle days
  * reminders: driver's license expiring and LTO registration month by plate ending

Run:   python boundary.py          (Tkinter app)
       python boundary.py --demo   (prints a sample monthly report)
       python boundary.py --report 2026-12   (prints your own saved month)
Data is saved to boundary_data.json next to this file. Standard library only (Python 3.10+).
"""
from __future__ import annotations

import csv
import io
import json
import math
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

DATA_FILE = Path(__file__).with_name("boundary_data.json")

UNIT_TYPES = {"Tricycle": 450.0, "Jeepney": 1500.0, "Multicab": 900.0}   # default daily boundary
STATUSES = ["Worked", "No driver", "In shop", "Day off"]
EXPENSE_KINDS = ["Repair / labor", "Parts", "Tires", "Change oil", "LTO registration", "Franchise / LTFRB", "Insurance", "Other"]

# LTO renewal month by the last digit of the plate number (1 = January ... 9 = September, 0 = October)
LTO_MONTH = {str(d): (d if d else 10) for d in range(10)}
LTO_EARLY_DAYS = 90   # a registration paid up to this many days before the due month counts for it
MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def peso(x: float) -> str:
    return f"{'-' if x < 0 else ''}P{abs(x):,.2f}"


def check_amount(x: float, what: str) -> float:
    """float() accepts 'nan' and 'inf', which would poison every total."""
    if not math.isfinite(x):
        raise ValueError(f"{what} must be a number.")
    return x


def days(n: int) -> str:
    return f"{n} day{'' if n == 1 else 's'}"


def registration_month(plate: str) -> int | None:
    digits = [c for c in plate if c.isdigit()]
    return LTO_MONTH[digits[-1]] if digits else None


def parse_month(text: str) -> str:
    """'2026-1' or '2026-01' -> '2026-01'. Raises ValueError on anything else."""
    try:
        y, m = (int(x) for x in text.strip().split("-"))
        return date(y, m, 1).strftime("%Y-%m")
    except ValueError:
        raise ValueError("Use a month like 2026-12.") from None


# --------------------------------------------------------------------------- model

@dataclass
class Unit:
    plate: str
    kind: str
    boundary: float
    driver: str = ""          # regular driver's name
    note: str = ""


@dataclass
class Driver:
    name: str
    phone: str = ""
    license_expiry: str = ""   # ISO date


@dataclass
class Remit:
    day: str          # ISO date
    plate: str
    driver: str
    status: str
    due: float        # boundary due that day (0 if not worked)
    paid: float


@dataclass
class Expense:
    day: str
    plate: str
    kind: str
    amount: float
    note: str = ""


@dataclass
class Fleet:
    owner: str = "My fleet"
    units: list[Unit] = field(default_factory=list)
    drivers: list[Driver] = field(default_factory=list)
    remits: list[Remit] = field(default_factory=list)
    expenses: list[Expense] = field(default_factory=list)

    # ---- lookups ----------------------------------------------------------
    def unit(self, plate: str) -> Unit:
        for u in self.units:
            if u.plate == plate:
                return u
        raise ValueError(f"No unit with plate {plate}.")

    def driver(self, name: str) -> Driver:
        for d in self.drivers:
            if d.name == name:
                return d
        raise ValueError(f"No driver named {name}.")

    # ---- editing ----------------------------------------------------------
    def add_unit(self, plate: str, kind: str, boundary: float | None = None, driver: str = "") -> Unit:
        plate = " ".join(plate.upper().split())
        if not plate:
            raise ValueError("Plate number is required.")
        if any(u.plate == plate for u in self.units):
            raise ValueError(f"{plate} is already in the fleet.")
        if kind not in UNIT_TYPES:
            raise ValueError(f"Type must be one of: {', '.join(UNIT_TYPES)}.")
        b = UNIT_TYPES[kind] if boundary is None else boundary
        if check_amount(b, "Boundary") <= 0:
            raise ValueError("Boundary must be above zero.")
        if driver:
            self.driver(driver)
        u = Unit(plate, kind, b, driver)
        self.units.append(u)
        return u

    def add_driver(self, name: str, phone: str = "", license_expiry: str = "") -> Driver:
        name = " ".join(name.split())
        if len(name) < 2:
            raise ValueError("Driver name is required.")
        if any(d.name.lower() == name.lower() for d in self.drivers):
            raise ValueError(f"{name} is already listed.")
        if license_expiry:
            date.fromisoformat(license_expiry)
        d = Driver(name, phone.strip(), license_expiry)
        self.drivers.append(d)
        return d

    def record(self, day: str, plate: str, driver: str, status: str, paid: float) -> Remit:
        """Record one unit's day. Replaces an existing entry for the same unit and day."""
        date.fromisoformat(day)
        u = self.unit(plate)
        if status not in STATUSES:
            raise ValueError(f"Status must be one of: {', '.join(STATUSES)}.")
        if check_amount(paid, "Amount") < 0:
            raise ValueError("Amount can't be negative.")
        if status == "Worked":
            if not driver:
                raise ValueError(f"Who drove {plate}?")
            self.driver(driver)
        elif paid and not driver:
            raise ValueError(f"{plate}: a payment needs a driver (it goes to their balance).")
        # one driver can't be on two units the same day
        if status == "Worked" and any(r.day == day and r.driver == driver and r.plate != plate and r.status == "Worked" for r in self.remits):
            raise ValueError(f"{driver} is already recorded on another unit that day.")
        due = u.boundary if status == "Worked" else 0.0
        r = Remit(day, plate, driver if (status == "Worked" or paid) else "", status, due, paid)
        self.remits = [x for x in self.remits if not (x.day == day and x.plate == plate)] + [r]
        return r

    def pay_balance(self, name: str, amount: float, day: str | None = None) -> Remit:
        """Driver pays an old shortage. Stored as a remittance with no unit and nothing due."""
        self.driver(name)
        if check_amount(amount, "Payment") <= 0:
            raise ValueError("Enter an amount above zero.")
        r = Remit(date.fromisoformat(day).isoformat() if day else date.today().isoformat(), "", name, "Day off", 0.0, amount)
        self.remits.append(r)
        return r

    def add_expense(self, day: str, plate: str, kind: str, amount: float, note: str = "") -> Expense:
        date.fromisoformat(day)
        self.unit(plate)
        if check_amount(amount, "Expense") <= 0:
            raise ValueError("Expense must be above zero.")
        e = Expense(day, plate, kind, amount, note.strip())
        self.expenses.append(e)
        return e

    # ---- numbers ----------------------------------------------------------
    def driver_balance(self, name: str) -> float:
        """Positive = driver still owes (kulang). Negative = advance / sobra."""
        return round(sum(r.due - r.paid for r in self.remits if r.driver == name), 2)

    def driver_ledger(self, name: str) -> list[Remit]:
        return sorted((r for r in self.remits if r.driver == name), key=lambda r: r.day)

    def month_rows(self, ym: str) -> list[dict]:
        """Per-unit summary for a month ('2026-12')."""
        rows = []
        for u in self.units:
            rs = [r for r in self.remits if r.plate == u.plate and r.day.startswith(ym)]
            es = [e for e in self.expenses if e.plate == u.plate and e.day.startswith(ym)]
            worked = sum(1 for r in rs if r.status == "Worked")
            income = sum(r.paid for r in rs)
            due = sum(r.due for r in rs)
            cost = sum(e.amount for e in es)
            rows.append({
                "plate": u.plate, "kind": u.kind, "worked": worked,
                "idle": sum(1 for r in rs if r.status in ("No driver", "In shop")),
                "shop": sum(1 for r in rs if r.status == "In shop"),
                "due": due, "income": income, "short": due - income, "cost": cost, "net": income - cost,
            })
        return rows

    def balance_payments(self, ym: str) -> float:
        """Old balances collected in a month. These belong to a driver, not to a unit."""
        return round(sum(r.paid for r in self.remits if not r.plate and r.day.startswith(ym)), 2)

    def reminders(self, today: date | None = None) -> list[str]:
        today = today or date.today()
        out = []
        for d in self.drivers:
            if d.license_expiry:
                left = (date.fromisoformat(d.license_expiry) - today).days
                if left < 0:
                    out.append(f"{d.name}'s driver's license EXPIRED {days(-left)} ago - don't let them drive.")
                elif left == 0:
                    out.append(f"{d.name}'s driver's license expires TODAY.")
                elif left <= 30:
                    out.append(f"{d.name}'s driver's license expires in {days(left)} ({d.license_expiry}).")
        for u in self.units:
            m = registration_month(u.plate)
            if m and (m == today.month or m == today.month % 12 + 1):
                # due next January while it is still December -> that is next year's registration
                due = date(today.year + (1 if m < today.month else 0), m, 1)
                since = (due - timedelta(days=LTO_EARLY_DAYS)).isoformat()
                if not any(e.plate == u.plate and e.kind == "LTO registration" and since <= e.day <= today.isoformat() for e in self.expenses):
                    out.append(f"{u.plate} LTO registration is due in {MONTHS[m]} (plate ends in {[c for c in u.plate if c.isdigit()][-1]}).")
        for d in self.drivers:
            bal = self.driver_balance(d.name)
            if bal >= 1000:
                out.append(f"{d.name} owes {peso(bal)} in unpaid boundary.")
        return out

    # ---- persistence ------------------------------------------------------
    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @staticmethod
    def from_json(text: str) -> "Fleet":
        d = json.loads(text)
        return Fleet(owner=d.get("owner", "My fleet"),
                     units=[Unit(**x) for x in d.get("units", [])],
                     drivers=[Driver(**x) for x in d.get("drivers", [])],
                     remits=[Remit(**x) for x in d.get("remits", [])],
                     expenses=[Expense(**x) for x in d.get("expenses", [])])


def load(path: Path = DATA_FILE) -> Fleet | None:
    if not path.exists():
        return None
    try:
        return Fleet.from_json(path.read_text(encoding="utf-8"))
    except (ValueError, TypeError, KeyError) as e:
        backup = path.with_suffix(".broken.json")
        path.replace(backup)
        print(f"Saved data could not be read ({e}); moved to {backup.name}.")
        return None


def save(fleet: Fleet, path: Path = DATA_FILE) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(fleet.to_json(), encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------- sample

def sample(today: date | None = None) -> Fleet:
    today = today or date.today()
    f = Fleet(owner="Mang Berto's Units - Carmen, CDO")
    soon = (today + timedelta(days=18)).isoformat()
    for n, p, lic in [("Rolando Ybañez", "09171230001", "2028-03-14"), ("Jayson Pabatao", "09281230002", soon),
                      ("Edgar Cagas", "09391230003", "2027-08-02"), ("Nonoy Salcedo", "09171230004", "2029-01-20"),
                      ("Arnel Dagondon", "09171230005", "2027-11-30")]:
        f.add_driver(n, p, lic)
    f.add_unit("MC 4521", "Tricycle", 450, "Rolando Ybañez")
    f.add_unit("MC 7783", "Tricycle", 450, "Jayson Pabatao")
    f.add_unit("NBK 1240", "Jeepney", 1500, "Edgar Cagas")
    f.add_unit("KAA 3302", "Multicab", 900, "Nonoy Salcedo")
    rnd = 11
    def r():
        nonlocal rnd
        rnd = (rnd * 1103515245 + 12345) % 2**31
        return rnd / 2**31
    for back in range(today.day - 1, -1, -1):
        d = today - timedelta(days=back)
        ds = d.isoformat()
        for u in f.units:
            x = r()
            if u.plate == "NBK 1240" and 8 <= d.day <= 10:
                f.record(ds, u.plate, "", "In shop", 0)
            elif d.weekday() == 6 and x < 0.5:
                f.record(ds, u.plate, "", "Day off", 0)
            elif x < 0.06:
                f.record(ds, u.plate, "", "No driver", 0)
            else:
                drv = u.driver if x > 0.12 else "Arnel Dagondon"
                if any(rr.day == ds and rr.driver == drv for rr in f.remits):
                    drv = u.driver
                short = 0 if r() > 0.18 else round(u.boundary * (0.1 + r() * 0.3) / 10) * 10
                if u.plate == "MC 7783" and d.day % 4 == 0:
                    short = 150   # Jayson is often short
                f.record(ds, u.plate, drv, "Worked", u.boundary - short)
    ym = today.strftime("%Y-%m")
    for day, plate, kind, amt, note in [(3, "MC 4521", "Change oil", 450, "Motul 10W-40"), (8, "NBK 1240", "Repair / labor", 3500, "Clutch overhaul"),
                                        (9, "NBK 1240", "Parts", 6200, "Clutch disc + pressure plate"), (12, "KAA 3302", "Tires", 4800, "2 new tires"),
                                        (15, "MC 7783", "Parts", 850, "Brake shoe"), (20, "MC 4521", "Franchise / LTFRB", 1200, "Franchise renewal")]:
        if day <= today.day:
            f.add_expense(f"{ym}-{day:02d}", plate, kind, amt, note)
    return f


def month_report(f: Fleet, ym: str) -> str:
    rows = f.month_rows(ym)
    y, m = map(int, ym.split("-"))
    lines = [f"{f.owner}", f"MONTHLY REPORT - {MONTHS[m]} {y}", "=" * 78,
             f"{'Unit':<10}{'Type':<10}{'Days':>5}{'Idle':>5}{'Boundary due':>14}{'Remitted':>13}{'Kulang':>10}{'Expenses':>11}{'NET':>12}"]
    for r in rows:
        lines.append(f"{r['plate']:<10}{r['kind']:<10}{r['worked']:>5}{r['idle']:>5}{r['due']:>14,.0f}{r['income']:>13,.0f}{r['short']:>10,.0f}{r['cost']:>11,.0f}{r['net']:>12,.0f}")
    t = {k: sum(r[k] for r in rows) for k in ("worked", "idle", "due", "income", "short", "cost", "net")}
    lines += ["-" * 78, f"{'TOTAL':<20}{t['worked']:>5}{t['idle']:>5}{t['due']:>14,.0f}{t['income']:>13,.0f}{t['short']:>10,.0f}{t['cost']:>11,.0f}{t['net']:>12,.0f}", "",
              f"Old balances collected: {peso(f.balance_payments(ym))}",
              f"Cash in after expenses: {peso(t['net'] + f.balance_payments(ym))}", "",
              "DRIVER BALANCES (positive = still owes)"]
    for d in f.drivers:
        lines.append(f"  {d.name:<22}{peso(f.driver_balance(d.name)):>14}")
    rem = f.reminders()
    if rem:
        lines += ["", "REMINDERS"] + [f"  * {x}" for x in rem]
    return "\n".join(lines)


def month_csv(f: Fleet, ym: str) -> str:
    """The per-unit table as CSV, ready for Excel or Google Sheets."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["Unit", "Type", "Days worked", "Idle days", "Boundary due", "Remitted", "Kulang", "Expenses", "Net"])
    for r in f.month_rows(ym):
        w.writerow([r[k] for k in ("plate", "kind", "worked", "idle", "due", "income", "short", "cost", "net")])
    return out.getvalue()


# --------------------------------------------------------------------------- GUI

def run_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    fleet = load() or sample()
    save(fleet)

    INK, MUTED, BG, CARD, ACCENT, GOOD, BAD = "#1d2430", "#677184", "#eef1f5", "#ffffff", "#1f6feb", "#1f8a4c", "#c2412d"
    root = tk.Tk()
    root.title("Boundary Tracker")
    root.geometry("1180x740")
    root.minsize(980, 620)
    root.configure(bg=BG)
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except tk.TclError:
        pass
    base = ("Segoe UI", 10)
    st.configure(".", font=base, background=BG, foreground=INK)
    st.configure("Title.TLabel", font=("Segoe UI", 16, "bold"))
    st.configure("Sub.TLabel", foreground=MUTED)
    st.configure("Card.TFrame", background=CARD)
    st.configure("K.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI", 9))
    st.configure("V.TLabel", background=CARD, foreground=INK, font=("Segoe UI", 17, "bold"))
    st.configure("Accent.TButton", background=ACCENT, foreground="white", padding=(14, 6), borderwidth=0)
    st.map("Accent.TButton", background=[("active", "#1659c4")])
    st.configure("Treeview", rowheight=26, fieldbackground=CARD, background=CARD)
    st.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
    st.configure("TNotebook.Tab", padding=(14, 6))

    def persist():
        try:
            save(fleet)
        except OSError as e:
            messagebox.showerror("Couldn't save", str(e))

    def num(s: str, what: str) -> float:
        try:
            return float(s.replace(",", "").strip() or "0")
        except ValueError:
            raise ValueError(f"{what} must be a number.") from None

    head = ttk.Frame(root, padding=(16, 12, 16, 4))
    head.pack(fill="x")
    ttk.Label(head, text=fleet.owner, style="Title.TLabel").pack(anchor="w")
    sub = ttk.Label(head, style="Sub.TLabel")
    sub.pack(anchor="w")

    kpi_row = ttk.Frame(root, padding=(16, 6))
    kpi_row.pack(fill="x")
    kpis = []
    for i in range(5):
        fr = ttk.Frame(kpi_row, style="Card.TFrame", padding=(12, 8))
        fr.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
        kpi_row.columnconfigure(i, weight=1)
        k = ttk.Label(fr, style="K.TLabel"); k.pack(anchor="w")
        v = ttk.Label(fr, style="V.TLabel"); v.pack(anchor="w")
        kpis.append((k, v))

    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=16, pady=(8, 16))

    # ---------------- Today tab: one row per unit
    t_today = ttk.Frame(nb, padding=12)
    nb.add(t_today, text="Remittance")
    top = ttk.Frame(t_today)
    top.pack(fill="x")
    ttk.Label(top, text="Date").pack(side="left")
    v_day = tk.StringVar(value=date.today().isoformat())
    ttk.Entry(top, textvariable=v_day, width=12).pack(side="left", padx=(6, 6))
    ttk.Button(top, text="◀", width=3, command=lambda: shift_day(-1)).pack(side="left")
    ttk.Button(top, text="▶", width=3, command=lambda: shift_day(1)).pack(side="left", padx=(2, 12))
    ttk.Button(top, text="Load day", command=lambda: load_day()).pack(side="left")
    day_err = ttk.Label(t_today, foreground=BAD)
    day_err.pack(anchor="w", pady=(6, 0))
    grid = ttk.Frame(t_today)
    grid.pack(fill="x", pady=(6, 0))
    for c, h in enumerate(["Unit", "Boundary", "Driver", "Status", "Remitted (P)", "Kulang / sobra"]):
        ttk.Label(grid, text=h, font=("Segoe UI", 9, "bold"), foreground=MUTED).grid(row=0, column=c, sticky="w", padx=(0, 12), pady=(0, 4))
    row_vars = {}

    def build_rows():
        for w in grid.grid_slaves():
            if int(w.grid_info()["row"]) > 0:
                w.destroy()
        row_vars.clear()
        names = [d.name for d in fleet.drivers]
        for i, u in enumerate(fleet.units, start=1):
            vd, vs, vp, vdiff = tk.StringVar(value=u.driver), tk.StringVar(value="Worked"), tk.StringVar(value=f"{u.boundary:g}"), tk.StringVar()
            ttk.Label(grid, text=f"{u.plate}  ({u.kind})").grid(row=i, column=0, sticky="w", padx=(0, 12), pady=3)
            ttk.Label(grid, text=peso(u.boundary)).grid(row=i, column=1, sticky="w", padx=(0, 12))
            ttk.Combobox(grid, textvariable=vd, values=[""] + names, width=20, state="readonly").grid(row=i, column=2, sticky="w", padx=(0, 12))
            ttk.Combobox(grid, textvariable=vs, values=STATUSES, width=11, state="readonly").grid(row=i, column=3, sticky="w", padx=(0, 12))
            ttk.Entry(grid, textvariable=vp, width=10).grid(row=i, column=4, sticky="w", padx=(0, 12))
            lab = ttk.Label(grid, textvariable=vdiff, width=22)
            lab.grid(row=i, column=5, sticky="w")

            def upd(*_a, u=u, vs=vs, vp=vp, vdiff=vdiff, lab=lab):
                try:
                    paid = float(vp.get().replace(",", "") or 0)
                except ValueError:
                    vdiff.set("not a number"); lab.config(foreground=BAD); return
                due = u.boundary if vs.get() == "Worked" else 0
                d = due - paid
                vdiff.set("exact" if d == 0 else (f"kulang {peso(d)}" if d > 0 else f"sobra {peso(-d)}"))
                lab.config(foreground=GOOD if d <= 0 else BAD)
            for v in (vs, vp):
                v.trace_add("write", upd)

            def on_status(*_a, vs=vs, vp=vp, vd=vd, u=u):
                if vs.get() != "Worked":
                    vp.set("0")
                    if vs.get() != "Worked":
                        vd.set("")
                elif vp.get() in ("", "0"):
                    vp.set(f"{u.boundary:g}"); vd.set(u.driver)
            vs.trace_add("write", on_status)
            upd()
            row_vars[u.plate] = (vd, vs, vp)
        ttk.Button(grid, text="Save day", style="Accent.TButton", command=lambda: save_day()).grid(row=len(fleet.units) + 1, column=4, sticky="w", pady=(10, 0))

    def shift_day(n):
        try:
            v_day.set((date.fromisoformat(v_day.get()) + timedelta(days=n)).isoformat())
        except ValueError:
            v_day.set(date.today().isoformat())
        load_day()

    def load_day():
        try:
            day = date.fromisoformat(v_day.get().strip()).isoformat()
        except ValueError:
            day_err.config(text="Use a date like 2026-12-24."); return
        day_err.config(text="")
        build_rows()
        for r in fleet.remits:
            if r.day == day and r.plate in row_vars:
                vd, vs, vp = row_vars[r.plate]
                vs.set(r.status); vd.set(r.driver); vp.set(f"{r.paid:g}")

    def save_day():
        day = v_day.get().strip()
        try:
            date.fromisoformat(day)
            pending = []
            for plate, (vd, vs, vp) in row_vars.items():
                pending.append((plate, vd.get(), vs.get(), num(vp.get(), f"{plate} amount")))
            drivers = [d for _, d, s, _ in pending if s == "Worked"]
            dup = {d for d in drivers if drivers.count(d) > 1}
            if dup:
                raise ValueError(f"{', '.join(dup)} is on two units the same day.")
            # validate all before saving any
            test = Fleet.from_json(fleet.to_json())
            for p in pending:
                test.remits = [x for x in test.remits if not (x.day == day and x.plate == p[0])]
            for p in pending:
                test.record(day, *p)
        except ValueError as e:
            day_err.config(text=str(e)); return
        fleet.remits = test.remits
        day_err.config(text="")
        persist(); refresh()
        messagebox.showinfo("Saved", f"Remittances for {day} saved.")

    # ---------------- Drivers tab
    t_drv = ttk.Frame(nb, padding=12)
    nb.add(t_drv, text="Drivers")
    dtree = ttk.Treeview(t_drv, columns=("name", "phone", "lic", "days", "bal"), show="headings", height=8)
    for c, t, w, a in [("name", "Driver", 200, "w"), ("phone", "Mobile", 120, "w"), ("lic", "License expiry", 120, "center"), ("days", "Days this month", 120, "e"), ("bal", "Balance (owes)", 140, "e")]:
        dtree.heading(c, text=t); dtree.column(c, width=w, anchor=a)
    dtree.tag_configure("owe", foreground=BAD)
    dtree.pack(fill="x")
    ldg = ttk.Treeview(t_drv, columns=("day", "plate", "status", "due", "paid", "diff"), show="headings", height=9)
    for c, t, w, a in [("day", "Date", 100, "center"), ("plate", "Unit", 100, "w"), ("status", "Status", 100, "w"), ("due", "Due", 100, "e"), ("paid", "Remitted", 100, "e"), ("diff", "Kulang / sobra", 130, "e")]:
        ldg.heading(c, text=t); ldg.column(c, width=w, anchor=a)
    ttk.Label(t_drv, text="Ledger of the selected driver", foreground=MUTED).pack(anchor="w", pady=(10, 2))
    ldg.pack(fill="both", expand=True)
    df = ttk.Frame(t_drv)
    df.pack(fill="x", pady=(8, 0))
    nd, npn, nlic = tk.StringVar(), tk.StringVar(), tk.StringVar()
    for c, (lab, var, w) in enumerate([("Name", nd, 20), ("Mobile", npn, 14), ("License expiry (YYYY-MM-DD)", nlic, 14)]):
        ttk.Label(df, text=lab).grid(row=0, column=c, sticky="w"); ttk.Entry(df, textvariable=var, width=w).grid(row=1, column=c, padx=(0, 10))
    ttk.Button(df, text="Add driver", command=lambda: add_driver()).grid(row=1, column=3)
    ttk.Label(df, text="Driver pays old balance (P)").grid(row=0, column=4, sticky="w", padx=(20, 0))
    vpay = tk.StringVar()
    ttk.Entry(df, textvariable=vpay, width=10).grid(row=1, column=4, sticky="w", padx=(20, 0))
    ttk.Button(df, text="Record payment", command=lambda: pay_balance()).grid(row=1, column=5, padx=(6, 0))
    drv_err = ttk.Label(t_drv, foreground=BAD)
    drv_err.pack(anchor="w")

    def show_ledger(_e=None):
        ldg.delete(*ldg.get_children())
        sel = dtree.selection()
        if not sel:
            return
        name = dtree.item(sel[0], "values")[0]
        for r in reversed(fleet.driver_ledger(name)):
            d = r.due - r.paid
            ldg.insert("", "end", values=(r.day, r.plate or "-", r.status if r.plate else "Balance payment", peso(r.due), peso(r.paid),
                                          "exact" if d == 0 else (f"kulang {peso(d)}" if d > 0 else f"sobra {peso(-d)}")))
    dtree.bind("<<TreeviewSelect>>", show_ledger)

    def add_driver():
        try:
            fleet.add_driver(nd.get(), npn.get(), nlic.get().strip())
        except ValueError as e:
            drv_err.config(text=str(e) if "isoformat" not in str(e) else "Use a date like 2027-05-31."); return
        drv_err.config(text=""); nd.set(""); npn.set(""); nlic.set("")
        persist(); refresh()

    def pay_balance():
        sel = dtree.selection()
        if not sel:
            drv_err.config(text="Select a driver first."); return
        name = dtree.item(sel[0], "values")[0]
        try:
            fleet.pay_balance(name, num(vpay.get(), "Payment"))
        except ValueError as e:
            drv_err.config(text=str(e)); return
        vpay.set(""); drv_err.config(text="")
        persist(); refresh()

    # ---------------- Units & expenses tab
    t_unit = ttk.Frame(nb, padding=12)
    nb.add(t_unit, text="Units & expenses")
    utree = ttk.Treeview(t_unit, columns=("plate", "kind", "bnd", "drv", "lto"), show="headings", height=5)
    for c, t, w, a in [("plate", "Plate", 110, "w"), ("kind", "Type", 100, "w"), ("bnd", "Boundary/day", 120, "e"), ("drv", "Regular driver", 200, "w"), ("lto", "LTO registration month", 170, "w")]:
        utree.heading(c, text=t); utree.column(c, width=w, anchor=a)
    utree.pack(fill="x")
    uf = ttk.Frame(t_unit)
    uf.pack(fill="x", pady=(6, 10))
    up, uk, ub, ud = tk.StringVar(), tk.StringVar(value="Tricycle"), tk.StringVar(), tk.StringVar()
    for c, (lab, w) in enumerate([("Plate", 10), ("Type", 10), ("Boundary", 8), ("Regular driver", 18)]):
        ttk.Label(uf, text=lab).grid(row=0, column=c, sticky="w")
    ttk.Entry(uf, textvariable=up, width=10).grid(row=1, column=0, padx=(0, 8))
    ttk.Combobox(uf, textvariable=uk, values=list(UNIT_TYPES), width=10, state="readonly").grid(row=1, column=1, padx=(0, 8))
    ttk.Entry(uf, textvariable=ub, width=8).grid(row=1, column=2, padx=(0, 8))
    ud_box = ttk.Combobox(uf, textvariable=ud, width=18, state="readonly")
    ud_box.grid(row=1, column=3, padx=(0, 8))
    ttk.Button(uf, text="Add unit", command=lambda: add_unit()).grid(row=1, column=4)
    etree = ttk.Treeview(t_unit, columns=("day", "plate", "kind", "amt", "note"), show="headings", height=7)
    for c, t, w, a in [("day", "Date", 100, "center"), ("plate", "Unit", 100, "w"), ("kind", "Type", 150, "w"), ("amt", "Amount", 110, "e"), ("note", "Note", 260, "w")]:
        etree.heading(c, text=t); etree.column(c, width=w, anchor=a, stretch=(c == "note"))
    ttk.Label(t_unit, text="Expenses", font=("Segoe UI", 10, "bold")).pack(anchor="w")
    etree.pack(fill="both", expand=True)
    ef = ttk.Frame(t_unit)
    ef.pack(fill="x", pady=(6, 0))
    ed, epl, ek, ea, en = tk.StringVar(value=date.today().isoformat()), tk.StringVar(), tk.StringVar(value=EXPENSE_KINDS[0]), tk.StringVar(), tk.StringVar()
    for c, lab in enumerate(["Date", "Unit", "Type", "Amount", "Note"]):
        ttk.Label(ef, text=lab).grid(row=0, column=c, sticky="w")
    ttk.Entry(ef, textvariable=ed, width=11).grid(row=1, column=0, padx=(0, 8))
    epl_box = ttk.Combobox(ef, textvariable=epl, width=10, state="readonly")
    epl_box.grid(row=1, column=1, padx=(0, 8))
    ttk.Combobox(ef, textvariable=ek, values=EXPENSE_KINDS, width=17, state="readonly").grid(row=1, column=2, padx=(0, 8))
    ttk.Entry(ef, textvariable=ea, width=9).grid(row=1, column=3, padx=(0, 8))
    ttk.Entry(ef, textvariable=en, width=24).grid(row=1, column=4, padx=(0, 8))
    ttk.Button(ef, text="Add expense", command=lambda: add_exp()).grid(row=1, column=5)
    unit_err = ttk.Label(t_unit, foreground=BAD)
    unit_err.pack(anchor="w")

    def add_unit():
        try:
            fleet.add_unit(up.get(), uk.get(), num(ub.get(), "Boundary") if ub.get().strip() else None, ud.get())
        except ValueError as e:
            unit_err.config(text=str(e)); return
        unit_err.config(text=""); up.set(""); ub.set("")
        persist(); refresh(); build_rows()

    def add_exp():
        try:
            if not epl.get():
                raise ValueError("Choose the unit.")
            fleet.add_expense(ed.get().strip(), epl.get(), ek.get(), num(ea.get(), "Amount"), en.get())
        except ValueError as e:
            unit_err.config(text=str(e) if "isoformat" not in str(e) else "Use a date like 2026-12-24."); return
        unit_err.config(text=""); ea.set(""); en.set("")
        persist(); refresh()

    # ---------------- Report tab
    t_rep = ttk.Frame(nb, padding=12)
    nb.add(t_rep, text="Monthly report")
    rf = ttk.Frame(t_rep)
    rf.pack(fill="x")
    ttk.Label(rf, text="Month (YYYY-MM)").pack(side="left")
    v_month = tk.StringVar(value=date.today().strftime("%Y-%m"))
    ttk.Entry(rf, textvariable=v_month, width=9).pack(side="left", padx=6)
    ttk.Button(rf, text="Show", command=lambda: show_report()).pack(side="left")
    ttk.Button(rf, text="Export CSV", command=lambda: export_csv()).pack(side="left", padx=6)
    rep = tk.Text(t_rep, font=("Consolas", 10), relief="flat", bg=CARD, padx=12, pady=10, wrap="none")
    rep.pack(fill="both", expand=True, pady=(8, 0))

    def show_report():
        try:
            ym = parse_month(v_month.get())
        except ValueError as e:
            messagebox.showwarning("Month", str(e)); return
        v_month.set(ym)
        rep.config(state="normal"); rep.delete("1.0", "end"); rep.insert("1.0", month_report(fleet, ym)); rep.config(state="disabled")

    def export_csv():
        try:
            ym = parse_month(v_month.get())
        except ValueError as e:
            messagebox.showwarning("Month", str(e)); return
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"boundary-{ym}.csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            Path(path).write_text(month_csv(fleet, ym), encoding="utf-8-sig")   # BOM so Excel reads names with ñ
        except OSError as e:
            messagebox.showerror("Couldn't export", str(e))

    # ---------------- refresh
    def refresh():
        ym = date.today().strftime("%Y-%m")
        rows = fleet.month_rows(ym)
        today = date.today().isoformat()
        tr = [r for r in fleet.remits if r.day == today and r.plate]
        owed = sum(max(0, fleet.driver_balance(d.name)) for d in fleet.drivers)
        vals = [("Remitted today", peso(sum(r.paid for r in tr))),
                ("Units out today", f"{sum(1 for r in tr if r.status == 'Worked')} of {len(fleet.units)}"),
                ("Net this month", peso(sum(r['net'] for r in rows))),
                ("Expenses this month", peso(sum(r['cost'] for r in rows))),
                ("Drivers owe (kulang)", peso(owed))]
        for (k, v), (kl, vl) in zip(vals, kpis):
            kl.config(text=k); vl.config(text=v)
        kpis[4][1].config(foreground=BAD if owed else INK)
        rem = fleet.reminders()
        sub.config(text=("⚠ " + "   ⚠ ".join(rem[:2]) + (f"   (+{len(rem) - 2} more in the report)" if len(rem) > 2 else "")) if rem else "No reminders. All licenses and registrations look fine.",
                   foreground=BAD if rem else MUTED)
        dtree.delete(*dtree.get_children())
        for d in fleet.drivers:
            bal = fleet.driver_balance(d.name)
            days = sum(1 for r in fleet.remits if r.driver == d.name and r.status == "Worked" and r.day.startswith(ym))
            dtree.insert("", "end", values=(d.name, d.phone, d.license_expiry or "-", days, peso(bal)), tags=("owe",) if bal > 0 else ())
        utree.delete(*utree.get_children())
        for u in fleet.units:
            m = registration_month(u.plate)
            utree.insert("", "end", values=(u.plate, u.kind, peso(u.boundary), u.driver or "-", MONTHS[m] if m else "-"))
        ud_box.config(values=[""] + [d.name for d in fleet.drivers])
        epl_box.config(values=[u.plate for u in fleet.units])
        etree.delete(*etree.get_children())
        for e in sorted(fleet.expenses, key=lambda e: e.day, reverse=True):
            etree.insert("", "end", values=(e.day, e.plate, e.kind, peso(e.amount), e.note))
        show_report()

    refresh()
    load_day()
    root.mainloop()


def main(args: list[str]) -> int:
    if "--demo" in args:
        print(month_report(sample(), date.today().strftime("%Y-%m")))
    elif "--report" in args:
        rest = args[args.index("--report") + 1:]
        try:
            ym = parse_month(rest[0]) if rest else date.today().strftime("%Y-%m")
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        fleet = load()
        if fleet is None:
            print("No saved data yet. Open the app first, or try --demo.", file=sys.stderr)
            return 1
        print(month_report(fleet, ym))
    else:
        run_gui()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
