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
    db.execute(
        "INSERT INTO test_audit VALUES (?, ?, ?, ?)",
        (action, entity_type, str(entity_id), repr(details))
    )


def load_functions():
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    names = {
        "post_family_payment",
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

    namespace = {
        "datetime": FakeDateTime,
        "audit_log": audit_log,
    }
    exec(
        compile(ast.Module(body=nodes, type_ignores=[]), str(MAIN), "exec"),
        namespace
    )
    return namespace


FUNCTIONS = load_functions()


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
            name TEXT NOT NULL,
            third_child_fee INTEGER DEFAULT 4000,
            archived_at TEXT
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

        CREATE TABLE family_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            payment_date TEXT NOT NULL,
            description TEXT
        );

        CREATE TABLE family_payment_parts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_payment_id INTEGER NOT NULL,
            payment_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            UNIQUE(family_payment_id, player_id),
            UNIQUE(payment_id)
        );
    """)

    db.execute("""
        INSERT INTO families (id, name, third_child_fee)
        VALUES (1, 'Rodzina Testowa', 4000)
    """)

    db.executemany("""
        INSERT INTO players (
            id, first_name, last_name, monthly_fee,
            active, created_at, fee_exempt, contract_signed
        ) VALUES (?, ?, ?, 8000, 1, '2027-01-01', 0, 1)
    """, [
        (1, "Jan", "Testowy"),
        (2, "Adam", "Testowy"),
    ])

    db.executemany("""
        INSERT INTO family_memberships (
            family_id, player_id, position, valid_from, valid_to
        ) VALUES (1, ?, ?, '2027-01-01', NULL)
    """, [(1, 1), (2, 2)])

    db.commit()
    return db


class FamilyPaymentServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = make_db()
        self.post = FUNCTIONS["post_family_payment"]

    def tearDown(self):
        self.db.close()

    def test_payment_is_split_between_two_children(self):
        with self.db:
            payment_id = self.post(
                self.db, 1, 14000, "2027-02-15", "Test rodzinny"
            )

        parent = self.db.execute("""
            SELECT amount FROM family_payments WHERE id=?
        """, (payment_id,)).fetchone()

        parts = self.db.execute("""
            SELECT player_id, amount
            FROM family_payment_parts
            WHERE family_payment_id=?
            ORDER BY player_id
        """, (payment_id,)).fetchall()

        self.assertEqual(parent["amount"], 14000)
        self.assertEqual(
            [(row["player_id"], row["amount"]) for row in parts],
            [(1, 8000), (2, 6000)]
        )

    def test_payment_is_audited(self):
        with self.db:
            payment_id = self.post(
                self.db, 1, 14000, "2027-02-15", "Test audytu"
            )

        audit = self.db.execute("""
            SELECT action, entity_type, entity_id
            FROM test_audit
        """).fetchone()

        self.assertEqual(audit["action"], "family_payment_create")
        self.assertEqual(audit["entity_type"], "family_payment")
        self.assertEqual(audit["entity_id"], str(payment_id))


    def test_edit_rebuilds_family_payment_parts(self):
        with self.db:
            old_id = self.post(
                self.db, 1, 14000, "2027-02-15", "Pierwsza wersja"
            )

        with self.db:
            new_id = self.post(
                self.db, 1, 16000, "2027-02-20",
                "Po korekcie", old_id
            )

        parent_rows = self.db.execute("""
            SELECT id, amount, description
            FROM family_payments
        """).fetchall()

        parts = self.db.execute("""
            SELECT player_id, amount
            FROM family_payment_parts
            WHERE family_payment_id=?
            ORDER BY player_id
        """, (new_id,)).fetchall()

        audit = self.db.execute("""
            SELECT action FROM test_audit ORDER BY rowid DESC LIMIT 1
        """).fetchone()

        self.assertEqual(len(parent_rows), 1)
        self.assertEqual(parent_rows[0]["id"], new_id)
        self.assertEqual(parent_rows[0]["amount"], 16000)
        self.assertEqual(parent_rows[0]["description"], "Po korekcie")
        self.assertEqual(
            [(row["player_id"], row["amount"]) for row in parts],
            [(1, 10000), (2, 6000)]
        )
        self.assertEqual(audit["action"], "family_payment_update")


    def test_membership_starting_mid_month_begins_charges_next_month(self):
        self.db.execute(
            "UPDATE players SET active=0 WHERE id=2"
        )
        self.db.execute("""
            UPDATE family_memberships
            SET valid_from='2027-01-15'
            WHERE player_id=1
        """)

        with self.db:
            self.post(self.db, 1, 8000, "2027-02-15", "Start członkostwa")

        charges = self.db.execute("""
            SELECT month FROM monthly_charges
            WHERE player_id=1 ORDER BY month
        """).fetchall()

        self.assertEqual([row["month"] for row in charges], ["2027-02"])

    def test_ended_membership_does_not_create_later_charges(self):
        self.db.execute(
            "UPDATE players SET active=0 WHERE id=2"
        )
        self.db.execute("""
            UPDATE family_memberships
            SET valid_to='2027-01-31'
            WHERE player_id=1
        """)

        with self.db:
            self.post(self.db, 1, 8000, "2027-03-15", "Koniec członkostwa")

        charges = self.db.execute("""
            SELECT month FROM monthly_charges
            WHERE player_id=1 ORDER BY month
        """).fetchall()

        self.assertEqual([row["month"] for row in charges], ["2027-01"])

    def test_exempt_child_receives_no_charge(self):
        self.db.execute(
            "UPDATE players SET fee_exempt=1 WHERE id=1"
        )

        with self.db:
            payment_id = self.post(
                self.db, 1, 6000, "2027-02-15", "Zwolnienie"
            )

        charges = self.db.execute("""
            SELECT player_id, month FROM monthly_charges
            ORDER BY player_id, month
        """).fetchall()

        parts = self.db.execute("""
            SELECT player_id, amount FROM family_payment_parts
            WHERE family_payment_id=?
        """, (payment_id,)).fetchall()

        self.assertTrue(all(row["player_id"] != 1 for row in charges))
        self.assertEqual(
            [(row["player_id"], row["amount"]) for row in parts],
            [(2, 6000)]
        )

    def test_archived_family_rejects_payment(self):
        self.db.execute("""
            UPDATE families SET archived_at='2027-01-01'
            WHERE id=1
        """)

        with self.assertRaisesRegex(ValueError, "zarchiwizowaną rodzinę"):
            with self.db:
                self.post(self.db, 1, 8000, "2027-02-15", "Test")

        count = self.db.execute(
            "SELECT COUNT(*) FROM family_payments"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_family_without_eligible_children_rejects_payment(self):
        self.db.execute("UPDATE players SET fee_exempt=1")

        with self.assertRaisesRegex(ValueError, "aktywnych zawodników"):
            with self.db:
                self.post(self.db, 1, 8000, "2027-02-15", "Test")

        count = self.db.execute(
            "SELECT COUNT(*) FROM family_payments"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_bank_posted_family_payment_cannot_be_edited(self):
        with self.db:
            payment_id = self.post(
                self.db, 1, 14000, "2027-02-15", "Wpłata bankowa"
            )

        self.db.execute("""
            CREATE TABLE bank_transactions (
                id INTEGER PRIMARY KEY,
                posted_family_payment_id INTEGER,
                posting_status TEXT
            )
        """)
        self.db.execute("""
            INSERT INTO bank_transactions
            (id, posted_family_payment_id, posting_status)
            VALUES (1, ?, 'posted')
        """, (payment_id,))

        with self.assertRaisesRegex(ValueError, "zaksięgowanej z importu bankowego"):
            with self.db:
                self.post(
                    self.db, 1, 16000, "2027-02-20",
                    "Próba zmiany", payment_id
                )

        saved = self.db.execute("""
            SELECT amount, description
            FROM family_payments WHERE id=?
        """, (payment_id,)).fetchone()

        self.assertEqual(saved["amount"], 14000)
        self.assertEqual(saved["description"], "Wpłata bankowa")


    def test_zero_amount_is_rejected_by_service(self):
        with self.assertRaisesRegex(ValueError, "dodatnią"):
            self.post(self.db, 1, 0, "2027-02-15", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM family_payments").fetchone()[0],
            0
        )

    def test_negative_amount_is_rejected_by_service(self):
        with self.assertRaisesRegex(ValueError, "dodatnią"):
            self.post(self.db, 1, -8000, "2027-02-15", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM family_payments").fetchone()[0],
            0
        )

    def test_non_integer_grosz_amount_is_rejected_by_service(self):
        with self.assertRaisesRegex(ValueError, "dodatnią"):
            self.post(self.db, 1, 8000.5, "2027-02-15", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM family_payments").fetchone()[0],
            0
        )

    def test_future_payment_date_is_rejected_by_service(self):
        with self.assertRaisesRegex(ValueError, "datą przyszłą"):
            self.post(self.db, 1, 8000, "2027-12-16", "Test")

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM family_payments").fetchone()[0],
            0
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
