# Boundary Tracker (Python)

A desktop app for tricycle, jeepney and multicab operators. Drivers remit a fixed daily **boundary**; this app keeps track of who paid what, who is short (*kulang*), what each unit really earns after repairs, and what's coming due.

## Features

- **Daily remittance sheet** — one row per unit: driver, status (Worked / No driver / In shop / Day off), amount remitted, and an instant *kulang / sobra / exact* label. Validates before saving: a driver can't be on two units the same day, a worked unit needs a driver, and money can't be recorded with no driver.
- **Driver balances** — shortages carry over and extra payments reduce them. Record a payment on an old balance. Full ledger per driver.
- **Units & expenses** — plate (normalized), type, boundary, regular driver, and **LTO registration month from the last digit of the plate** (1 = January … 0 = October). Log repairs, parts, tires, change oil, registration, franchise and insurance per unit.
- **Monthly report** — per unit: days worked, idle days, boundary due, remitted, kulang, expenses and **net income**, plus old balances collected and driver balances. **Export CSV** opens in Excel or Google Sheets.
- **Reminders** — driver's licenses expiring within 30 days (or already expired), LTO registration due this month or next, including next January while it is still December (until paid), and drivers who owe ₱1,000 or more.
- Data saved to `boundary_data.json` (written safely through a temp file; a damaged file is moved aside).

## Run

Python 3.10+, standard library only (Tkinter).

```bash
python boundary.py          # open the app (sample fleet on first run)
python boundary.py --demo   # print this month's sample report
python boundary.py --report 2026-12   # print your own saved month
python -m unittest test_boundary.py   # 21 tests
```

## Sample report

```
Unit      Type       Days Idle  Boundary due     Remitted    Kulang   Expenses         NET
MC 4521   Tricycle     20    1         9,000        8,790       210      1,650       7,140
NBK 1240  Jeepney      15    6        22,500       21,800       700      9,700      12,100
...
REMINDERS
  * Jayson Pabatao's driver's license expires in 18 days.
  * MC 4521 LTO registration is due in January (plate ends in 1).
```

---
Made by John Francis
