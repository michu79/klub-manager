import ast
import sqlite3
import unittest
from datetime import datetime as RealDateTime
from pathlib import Path


MAIN = Path("klub_manager/app/main.py")


class FakeDateTime:
    @staticmethod
    def now():
        return RealDateTime(2027, 12, 15)

    @staticmethod
    def strptime(value, fmt):
        return RealDateTime.strptime(value, fmt)


def audit_log(db, action, entity_type, entity_id=None, details=None):
    db.execute("""
        CREATE TABLE IF NOT EXISTS test_audit (
            action TEXT,
            entity_type TEXT,
            entity_id TEXT,
            details TEXT
        )
    """)
    db.execute("""
        INSERT INTO test_audit VALUES (?, ?, ?, ?)
    """, (action, entity_type, str(entity_id), repr(details)))


def load_real_functions():
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    names = {
        "post_individual_payment",
        "ensure_monthly_charge",
        "monthly_fee_for",
    }
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    found = {node.name for node in nodes}
    if found != names:
        raise RuntimeError(f"Brak funkcji: {names - found}")

    module = ast.Module(body=nodes, type_ignores=[])
    namespace = {
        "datetime": FakeDateTime,
        "audit_log": audit_log,
    }
    exec(compile(module, str(MAIN), "exec"), namespace)
    return namespace


FUNCTIONS = load_real_functions()


def make_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")

    db.executescript("""
        CREATE TABLE players (
            id INTEGER PRIMARY KEY,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            monthly_fee INTEGER DEFAULT 8000,
            active INTEGER DEFAULT 1,
            created_at TEXT,
            fee_exempt INTEGER DEFAULT 0,
            fee_exempt_type TEXT DEFAULT 'permanent',
            fee_exempt_until TEXT,
            contract_signed INTEGER DEFAULT 0
        );

        CREATE TABLE families (
            id INTEGER PRIMARY KEY,
            third_child_fee INTEGER DEFAULT 4000
        );

        CREATE TABLE family_memberships (
            id INTEGER PRIMARY KEY,
            family_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            valid_from TEXT NOT NULL,
            valid_to TEXT
        );

        CREATE TABLE monthly_charges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id INTEGER NOT NULL,
            month TEXT NOT NULL,
            amount INTEGER NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(player_id, month)
        );

        CREATE TABLE payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            payment_date TEXT NOT NULL,
            description TEXT
        );

        CREATE TABLE payment_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payment_id INTEGER NOT NULL,
            charge_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            UNIQUE(payment_id, charge_id)
        );
    """)

    db.execute("""
        INSERT INTO players (
            id, first_name, last_name, monthly_fee,
            active, created_at, fee_exempt, contract_signed
        ) VALUES (1, 'Jan', 'Testowy', 8000, 1, '2027-01-01', 0, 0)
    """)
    db.commit()
    return db


class IndividualPaymentServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = make_db()
        self.post = FUNCTIONS["post_individual_payment"]

    def tearDown(self):
        self.db.close()

    def test_payment_allocated_to_oldest_two_months(self):
        with self.db:
            payment_id = self.post(
                self.db, 1, 16000, "2027-02-15", "Test"
            )

        rows = self.db.execute("""
            SELECT mc.month, pa.amount
            FROM payment_allocations pa
            JOIN monthly_charges mc ON mc.id=pa.charge_id
            WHERE pa.payment_id=?
            ORDER BY mc.month
        """, (payment_id,)).fetchall()

        self.assertEqual(
            [(r["month"], r["amount"]) for r in rows],
            [("2027-01", 8000), ("2027-02", 8000)]
        )

    def test_overpayment_allocated_to_next_month(self):
        with self.db:
            payment_id = self.post(
                self.db, 1, 20000, "2027-02-15", "Nadpłata"
            )

        rows = self.db.execute("""
            SELECT mc.month, pa.amount
            FROM payment_allocations pa
            JOIN monthly_charges mc ON mc.id=pa.charge_id
            WHERE pa.payment_id=?
            ORDER BY mc.month
        """, (payment_id,)).fetchall()

        self.assertEqual(
            [(r["month"], r["amount"]) for r in rows],
            [
                ("2027-01", 8000),
                ("2027-02", 8000),
                ("2027-03", 4000),
            ]
        )

    def test_payment_is_saved_and_audited(self):
        with self.db:
            payment_id = self.post(
                self.db, 1, 8000, "2027-01-15", "Test audytu"
            )

        payment = self.db.execute(
            "SELECT * FROM payments WHERE id=?", (payment_id,)
        ).fetchone()
        event = self.db.execute(
            "SELECT * FROM test_audit WHERE entity_id=?",
            (str(payment_id),)
        ).fetchone()

        self.assertIsNotNone(payment)
        self.assertIsNotNone(event)
        self.assertEqual(event["action"], "payment_create")

    def test_unknown_player_rejected_without_payment(self):
        with self.assertRaisesRegex(ValueError, "Nie znaleziono zawodnika"):
            with self.db:
                self.post(
                    self.db, 999, 8000, "2027-01-15", "Test"
                )

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            0
        )

    def test_zero_amount_rejected(self):
        with self.assertRaisesRegex(ValueError, "dodatnią liczbą całkowitą groszy"):
            with self.db:
                self.post(
                    self.db, 1, 0, "2027-01-15", "Test"
                )

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            0
        )


    def test_negative_amount_rejected(self):
        with self.assertRaisesRegex(ValueError, "dodatnią"):
            with self.db:
                self.post(self.db, 1, -8000, "2027-01-15", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            0
        )

    def test_non_integer_amount_rejected(self):
        with self.assertRaisesRegex(ValueError, "dodatnią"):
            with self.db:
                self.post(self.db, 1, 8000.5, "2027-01-15", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            0
        )

    def test_invalid_date_format_rejected(self):
        with self.assertRaisesRegex(ValueError, "Wymagany format"):
            with self.db:
                self.post(self.db, 1, 8000, "15-01-2027", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            0
        )

    def test_future_date_rejected(self):
        with self.assertRaisesRegex(ValueError, "datą przyszłą"):
            with self.db:
                self.post(self.db, 1, 8000, "2027-12-16", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0],
            0
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
