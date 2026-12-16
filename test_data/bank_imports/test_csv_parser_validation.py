import csv
import tempfile
import unittest
from pathlib import Path

from test_csv_parser import parse_bank_csv


FIELDS = [
    "transaction_id",
    "date",
    "amount",
    "sender_name",
    "sender_account",
    "title",
]


class BankCsvValidationTests(unittest.TestCase):
    def test_invalid_transactions(self):
        rows = [
            ["OK1", "2026-12-01", "80.00", "Jan Kowalski", "PL001", "Skladka"],
            ["", "2026-12-01", "80.00", "Jan Kowalski", "PL001", "Brak ID"],
            ["BADDATE", "2026-13-40", "80.00", "Jan Kowalski", "PL001", "Data"],
            ["NEGATIVE", "2026-12-01", "-10.00", "Jan Kowalski", "PL001", "Ujemna"],
            ["DECIMALS", "2026-12-01", "10.123", "Jan Kowalski", "PL001", "Grosze"],
            ["BADAMOUNT", "2026-12-01", "abc", "Jan Kowalski", "PL001", "Kwota"],
            ["OK1", "2026-12-01", "80.00", "Jan Kowalski", "PL001", "Duplikat"],
        ]

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "test.csv"

            with source.open("w", encoding="utf-8", newline="") as file:
                writer = csv.writer(file, delimiter=";")
                writer.writerow(FIELDS)
                writer.writerows(rows)

            result = parse_bank_csv(source)

        self.assertEqual(len(result["transactions"]), 1)
        self.assertEqual(len(result["duplicates"]), 1)
        self.assertEqual(len(result["errors"]), 5)
        self.assertEqual(result["transactions"][0]["amount_grosze"], 8000)

    def test_missing_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "bad.csv"
            source.write_text("date;amount\n2026-12-01;80\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                parse_bank_csv(source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
