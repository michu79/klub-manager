import hashlib
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bank_import_preview import build_import_preview


BASE = Path(__file__).parent
SCHEMA = BASE / "bank_import_schema.sql"
SOURCE_CSV = BASE / "przykladowy_wyciag.csv"


class BankImportPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp.name)
        self.source_copy = self.temp_path / "przykladowy_wyciag.csv"
        shutil.copyfile(SOURCE_CSV, self.source_copy)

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

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_csv_preview_and_database_save(self):
        original_bytes = self.source_copy.read_bytes()
        file_hash = hashlib.sha256(original_bytes).hexdigest()

        preview = build_import_preview(
            self.source_copy,
            players=[],
        )

        self.assertEqual(preview["summary"]["total"], 6)
        self.assertEqual(preview["summary"]["duplikaty"], 1)
        self.assertEqual(preview["errors"], [])
        self.assertFalse(preview["automatic_posting"])

        cursor = self.db.execute("""
            INSERT INTO bank_imports(
                filename, file_path, file_sha256,
                source_format, imported_by, transaction_count
            ) VALUES (?, ?, ?, 'csv', 1, ?)
        """, (
            self.source_copy.name,
            str(self.source_copy),
            file_hash,
            len(preview["transactions"]),
        ))
        import_id = cursor.lastrowid

        saved_ids_by_line = {}

        for item in preview["transactions"]:
            transaction = item["transaction"]
            duplicate_line = item["duplicate_of_line"]
            duplicate_id = (
                saved_ids_by_line.get(duplicate_line)
                if duplicate_line is not None
                else None
            )

            status = (
                "duplicate"
                if item["review_status"] == "duplikat"
                else "pending"
            )

            cursor = self.db.execute("""
                INSERT INTO bank_transactions(
                    import_id, row_number, bank_transaction_id,
                    fingerprint, payment_date, amount,
                    sender_name, sender_account, title,
                    review_status, duplicate_of_transaction_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                import_id,
                item["row_number"],
                transaction["transaction_id"],
                item["fingerprint"],
                transaction["date"],
                transaction["amount_grosze"],
                transaction["sender_name"],
                transaction["sender_account"],
                transaction["title"],
                status,
                duplicate_id,
            ))

            saved_ids_by_line[item["row_number"]] = cursor.lastrowid

        self.db.commit()

        rows = self.db.execute("""
            SELECT row_number, bank_transaction_id, amount,
                   review_status, posting_status,
                   duplicate_of_transaction_id,
                   posted_payment_id, posted_family_payment_id
            FROM bank_transactions
            WHERE import_id=?
            ORDER BY row_number
        """, (import_id,)).fetchall()

        self.assertEqual(len(rows), 6)
        self.assertEqual(
            [row[0] for row in rows],
            [2, 3, 4, 5, 6, 7],
        )

        duplicate = rows[-1]
        original = rows[-2]

        self.assertEqual(duplicate[1], "TEST005")
        self.assertEqual(duplicate[3], "duplicate")
        self.assertEqual(duplicate[4], "not_posted")
        self.assertEqual(duplicate[5], saved_ids_by_line[6])
        self.assertEqual(original[1], "TEST005")
        self.assertIsNone(original[5])

        for row in rows:
            self.assertEqual(row[4], "not_posted")
            self.assertIsNone(row[6])
            self.assertIsNone(row[7])

        import_row = self.db.execute("""
            SELECT filename, file_path, file_sha256, transaction_count
            FROM bank_imports WHERE id=?
        """, (import_id,)).fetchone()

        self.assertEqual(import_row[0], "przykladowy_wyciag.csv")
        self.assertTrue(Path(import_row[1]).is_file())
        self.assertEqual(import_row[2], file_hash)
        self.assertEqual(import_row[3], 6)
        self.assertEqual(self.source_copy.read_bytes(), original_bytes)

        self.assertEqual(
            self.db.execute("PRAGMA foreign_key_check").fetchall(),
            [],
        )

        print("Zapisane wiersze:", len(rows))
        print("Duplikat wiersza 7 wskazuje rekord z wiersza 6.")
        print("Plik źródłowy zachowany, SHA256 zgodny.")
        print("Automatyczne księgowanie: brak.")
        print("Kontrola kluczy obcych: OK")


if __name__ == "__main__":
    unittest.main(verbosity=2)
