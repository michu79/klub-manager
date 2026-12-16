import sqlite3
import unittest
from pathlib import Path


SCHEMA = Path(__file__).with_name("bank_import_schema.sql")


class BankImportSchemaTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("PRAGMA foreign_keys=ON")

        self.db.executescript("""
            CREATE TABLE users (id INTEGER PRIMARY KEY);
            CREATE TABLE players (id INTEGER PRIMARY KEY);
            CREATE TABLE families (id INTEGER PRIMARY KEY);
            CREATE TABLE payments (id INTEGER PRIMARY KEY);
            CREATE TABLE family_payments (id INTEGER PRIMARY KEY);
        """)

        self.db.executescript(SCHEMA.read_text(encoding="utf-8"))

        self.db.execute("INSERT INTO users(id) VALUES (1)")
        self.db.execute("INSERT INTO players(id) VALUES (1)")
        self.db.execute("INSERT INTO payments(id) VALUES (1)")

        self.db.execute("""
            INSERT INTO bank_imports(
                id, filename, file_path, file_sha256, imported_by
            ) VALUES (1, 'test.csv', '/tmp/test.csv', 'hash-test', 1)
        """)

        self.db.execute("""
            INSERT INTO bank_transactions(
                id, import_id, row_number, bank_transaction_id,
                fingerprint, payment_date, amount, review_status
            ) VALUES (
                1, 1, 2, 'BANK001', 'fp-original',
                '2026-12-01', 8000, 'pending'
            )
        """)
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def insert_duplicate(self):
        self.db.execute("""
            INSERT INTO bank_transactions(
                import_id, row_number, bank_transaction_id,
                fingerprint, payment_date, amount,
                review_status, duplicate_of_transaction_id
            ) VALUES (
                1, 3, 'BANK001', 'fp-duplicate',
                '2026-12-01', 8000, 'duplicate', 1
            )
        """)
        self.db.commit()

    def test_valid_duplicate_is_saved(self):
        self.insert_duplicate()
        row = self.db.execute("""
            SELECT review_status, posting_status,
                   duplicate_of_transaction_id
            FROM bank_transactions WHERE row_number=3
        """).fetchone()

        self.assertEqual(row, ("duplicate", "not_posted", 1))

    def test_duplicate_without_original_reference_is_blocked(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""
                INSERT INTO bank_transactions(
                    import_id, row_number, fingerprint,
                    payment_date, amount, review_status
                ) VALUES (1, 3, 'fp-bad', '2026-12-01', 8000, 'duplicate')
            """)

    def test_duplicate_cannot_be_approved(self):
        self.insert_duplicate()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""
                UPDATE bank_transactions
                SET review_status='approved'
                WHERE row_number=3
            """)

    def test_duplicate_cannot_be_detached(self):
        self.insert_duplicate()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""
                UPDATE bank_transactions
                SET duplicate_of_transaction_id=NULL
                WHERE row_number=3
            """)

    def test_duplicate_cannot_be_posted(self):
        self.insert_duplicate()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""
                UPDATE bank_transactions
                SET posting_status='posted',
                    posted_payment_id=1,
                    selected_player_id=1,
                    posted_at='2026-12-15T12:00:00'
                WHERE row_number=3
            """)

    def test_duplicate_cannot_be_deleted(self):
        self.insert_duplicate()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""
                DELETE FROM bank_transactions WHERE row_number=3
            """)

        row = self.db.execute("""
            SELECT id FROM bank_transactions WHERE row_number=3
        """).fetchone()
        self.assertIsNotNone(row)

    def test_regular_transaction_can_be_approved_and_posted(self):
        self.db.execute("""
            UPDATE bank_transactions
            SET review_status='approved',
                selected_player_id=1
            WHERE id=1
        """)
        self.db.execute("""
            UPDATE bank_transactions
            SET posting_status='posted',
                posted_payment_id=1,
                posted_at='2026-12-15T12:00:00'
            WHERE id=1
        """)
        self.db.commit()

        row = self.db.execute("""
            SELECT review_status, posting_status
            FROM bank_transactions WHERE id=1
        """).fetchone()
        self.assertEqual(row, ("approved", "posted"))



    def test_regular_transaction_cannot_be_deleted(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM bank_transactions WHERE id=1")

        row = self.db.execute(
            "SELECT id FROM bank_transactions WHERE id=1"
        ).fetchone()
        self.assertIsNotNone(row)

    def test_import_cannot_be_deleted(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM bank_imports WHERE id=1")

        row = self.db.execute(
            "SELECT id FROM bank_imports WHERE id=1"
        ).fetchone()
        self.assertIsNotNone(row)

    def test_import_source_fields_cannot_be_changed(self):
        updates = (
            "filename='changed.csv'",
            "file_path='/tmp/changed.csv'",
            "file_sha256='changed-hash'",
            "source_format='mt940'",
            "imported_at='2026-12-16 12:00:00'",
            "imported_by=NULL",
        )
        for update in updates:
            with self.subTest(update=update):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.db.execute(
                        f"UPDATE bank_imports SET {update} WHERE id=1"
                    )
                self.db.rollback()

    def test_import_status_and_count_can_be_updated(self):
        self.db.execute("""
            UPDATE bank_imports
            SET status='partially_reviewed', transaction_count=5
            WHERE id=1
        """)
        row = self.db.execute("""
            SELECT status, transaction_count
            FROM bank_imports WHERE id=1
        """).fetchone()
        self.assertEqual(row, ("partially_reviewed", 5))


if __name__ == "__main__":
    unittest.main(verbosity=2)
