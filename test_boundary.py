"""Tests for boundary.py - run with: python -m unittest test_boundary.py"""
import contextlib
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from boundary import Fleet, load, main, month_csv, month_report, parse_month, registration_month, sample, save


def fleet():
    f = Fleet(owner="Test")
    f.add_driver("Ana Cruz", "0917", "2027-06-30")
    f.add_driver("Ben Lim")
    f.add_unit("mc  1234", "Tricycle", 400, "Ana Cruz")
    f.add_unit("NBK 5670", "Jeepney")
    return f


class Setup(unittest.TestCase):
    def test_plate_is_normalized_and_default_boundary(self):
        f = fleet()
        self.assertEqual(f.units[0].plate, "MC 1234")
        self.assertEqual(f.unit("NBK 5670").boundary, 1500)

    def test_rejects_bad_setup(self):
        f = fleet()
        for bad in [lambda: f.add_unit("MC 1234", "Tricycle"), lambda: f.add_unit("X 1", "Bus"),
                    lambda: f.add_unit("X 2", "Tricycle", -5), lambda: f.add_unit("X 3", "Tricycle", None, "Nobody"),
                    lambda: f.add_driver("ana cruz"), lambda: f.add_driver("Cy", license_expiry="06/30/2027")]:
            with self.assertRaises(ValueError):
                bad()

    def test_lto_month_from_last_digit(self):
        self.assertEqual(registration_month("MC 1234"), 4)
        self.assertEqual(registration_month("NBK 5670"), 10)
        self.assertEqual(registration_month("ABC 9"), 9)
        self.assertIsNone(registration_month("NOPLATE"))


class Remittance(unittest.TestCase):
    def test_short_and_over_go_to_driver_balance(self):
        f = fleet()
        f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", 350)   # kulang 50
        f.record("2026-12-02", "MC 1234", "Ana Cruz", "Worked", 420)   # sobra 20
        self.assertEqual(f.driver_balance("Ana Cruz"), 30)

    def test_same_day_replaces_entry(self):
        f = fleet()
        f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", 300)
        f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", 400)
        self.assertEqual(len(f.remits), 1)
        self.assertEqual(f.driver_balance("Ana Cruz"), 0)

    def test_not_worked_means_nothing_due(self):
        f = fleet()
        r = f.record("2026-12-01", "NBK 5670", "", "In shop", 0)
        self.assertEqual(r.due, 0)

    def test_rules(self):
        f = fleet()
        f.record("2026-12-01", "MC 1234", "Ben Lim", "Worked", 400)
        with self.assertRaises(ValueError):
            f.record("2026-12-01", "NBK 5670", "Ben Lim", "Worked", 1500)   # same driver, two units
        with self.assertRaises(ValueError):
            f.record("2026-12-01", "NBK 5670", "", "Worked", 1500)          # no driver
        with self.assertRaises(ValueError):
            f.record("2026-12-01", "NBK 5670", "Ana Cruz", "Worked", -1)
        with self.assertRaises(ValueError):
            f.record("2026-12-01", "ZZZ 1", "Ana Cruz", "Worked", 1)
        with self.assertRaises(ValueError):
            f.record("Dec 1", "NBK 5670", "Ana Cruz", "Worked", 1)


    def test_balance_payment(self):
        f = fleet()
        f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", 300)
        f.pay_balance("Ana Cruz", 60, "2026-12-05")
        self.assertEqual(f.driver_balance("Ana Cruz"), 40)
        f.record("2026-12-05", "MC 1234", "Ana Cruz", "Worked", 400)   # saving that day keeps the payment
        self.assertEqual(f.driver_balance("Ana Cruz"), 40)
        for name, amount in [("Nobody", 50), ("Ana Cruz", 0), ("Ana Cruz", float("nan"))]:
            with self.assertRaises(ValueError):
                f.pay_balance(name, amount)

    def test_rejects_nan_and_infinity(self):
        f = fleet()
        for bad in (float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", bad)
            with self.assertRaises(ValueError):
                f.add_expense("2026-12-01", "MC 1234", "Parts", bad)
            with self.assertRaises(ValueError):
                f.add_unit("X 9", "Tricycle", bad)
        self.assertEqual((f.remits, f.expenses), ([], []))


class Reports(unittest.TestCase):
    def test_month_rows(self):
        f = fleet()
        f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", 400)
        f.record("2026-12-02", "MC 1234", "Ana Cruz", "Worked", 300)
        f.record("2026-12-03", "MC 1234", "", "No driver", 0)
        f.record("2026-11-30", "MC 1234", "Ana Cruz", "Worked", 400)   # other month
        f.add_expense("2026-12-02", "MC 1234", "Parts", 250)
        row = f.month_rows("2026-12")[0]
        self.assertEqual((row["worked"], row["idle"], row["due"], row["income"], row["short"], row["cost"], row["net"]),
                         (2, 1, 800, 700, 100, 250, 450))

    def test_report_counts_old_balances_collected(self):
        f = fleet()
        f.record("2026-11-28", "MC 1234", "Ana Cruz", "Worked", 100)   # kulang 300
        f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", 400)
        f.pay_balance("Ana Cruz", 250, "2026-12-02")
        self.assertEqual((f.balance_payments("2026-11"), f.balance_payments("2026-12")), (0, 250))
        text = month_report(f, "2026-12")
        self.assertIn("Old balances collected: P250.00", text)
        self.assertIn("Cash in after expenses: P650.00", text)

    def test_csv_export(self):
        f = fleet()
        f.record("2026-12-01", "MC 1234", "Ana Cruz", "Worked", 350)
        lines = month_csv(f, "2026-12").splitlines()
        self.assertEqual(lines[1], "MC 1234,Tricycle,1,0,400,350,50,0,350")
        self.assertEqual(len(lines), 3)

    def test_parse_month(self):
        self.assertEqual(parse_month(" 2026-1 "), "2026-01")   # must not match October to December
        self.assertEqual(parse_month("2026-12"), "2026-12")
        for bad in ["2026", "2026-13", "Dec 2026", ""]:
            with self.assertRaises(ValueError):
                parse_month(bad)

    def test_reminders(self):
        f = fleet()
        f.add_driver("Cy Uy", license_expiry="2026-12-10")
        rem = " ".join(f.reminders(date(2026, 12, 24)))
        self.assertIn("Cy Uy's driver's license EXPIRED", rem)
        self.assertNotIn("Ana Cruz", rem)
        rem_mar = " ".join(f.reminders(date(2026, 3, 5)))
        self.assertIn("MC 1234 LTO registration is due in April", rem_mar)
        f.add_expense("2026-03-20", "MC 1234", "LTO registration", 1800)
        self.assertNotIn("MC 1234", " ".join(f.reminders(date(2026, 3, 25))))

    def test_january_registration_is_reminded_in_december(self):
        f = fleet()
        f.add_unit("KAA 3301", "Multicab")
        f.add_expense("2026-01-15", "KAA 3301", "LTO registration", 2000)   # this year's, already used up
        self.assertIn("KAA 3301 LTO registration is due in January", " ".join(f.reminders(date(2026, 12, 5))))
        f.add_expense("2026-12-20", "KAA 3301", "LTO registration", 2000)   # paid early for 2027
        self.assertNotIn("KAA 3301", " ".join(f.reminders(date(2026, 12, 24))))
        self.assertNotIn("KAA 3301", " ".join(f.reminders(date(2027, 1, 10))))

    def test_license_wording_around_the_expiry_date(self):
        f = Fleet()
        f.add_driver("Cy Uy", license_expiry="2026-12-10")
        for day, text in [(9, "expires in 1 day ("), (10, "expires TODAY"), (11, "EXPIRED 1 day ago"), (12, "EXPIRED 2 days ago")]:
            self.assertIn(text, f.reminders(date(2026, 12, day))[0])

    def test_sample_is_consistent(self):
        f = sample(date(2026, 12, 24))
        rows = f.month_rows("2026-12")
        total_short = sum(r["short"] for r in rows)
        total_bal = sum(f.driver_balance(d.name) for d in f.drivers)
        self.assertAlmostEqual(total_short, total_bal)
        jeep = next(r for r in rows if r["plate"] == "NBK 1240")
        self.assertEqual(jeep["shop"], 3)


class Persistence(unittest.TestCase):
    def test_round_trip(self):
        f = sample(date(2026, 12, 24))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "f.json"
            save(f, p)
            g = load(p)
        self.assertEqual(len(g.remits), len(f.remits))
        self.assertEqual(g.driver_balance("Jayson Pabatao"), f.driver_balance("Jayson Pabatao"))

    def test_broken_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "f.json"
            p.write_text("[oops", encoding="utf-8")
            self.assertIsNone(load(p))
            self.assertTrue((Path(d) / "f.broken.json").exists())


class CommandLine(unittest.TestCase):
    def run_main(self, *args, data=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("boundary.load", return_value=data), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_report(self):
        code, out, _ = self.run_main("--report", "2026-12", data=fleet())
        self.assertEqual(code, 0)
        self.assertIn("MONTHLY REPORT - December 2026", out)

    def test_report_errors(self):
        self.assertEqual(self.run_main("--report", "Dec", data=fleet())[0], 2)
        self.assertEqual(self.run_main("--report")[0], 1)


if __name__ == "__main__":
    unittest.main()
