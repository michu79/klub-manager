import unittest
from pathlib import Path

from bank_import_preview import build_import_preview


SOURCE = Path(__file__).with_name("przykladowy_wyciag.csv")

PLAYERS = [
    {
        "id": 1,
        "first_name": "Jan",
        "last_name": "Kowalski",
        "parent_name": "Anna Kowalska",
    },
    {
        "id": 2,
        "first_name": "Adam",
        "last_name": "Nowak",
        "parent_name": "Piotr Nowak",
    },
]


class BankImportPreviewTests(unittest.TestCase):
    def test_complete_preview(self):
        result = build_import_preview(SOURCE, PLAYERS)

        self.assertEqual(result["summary"]["total"], 6)
        self.assertEqual(result["summary"]["dopasowanie_pewne"], 3)
        self.assertEqual(result["summary"]["brak_dopasowania"], 2)
        self.assertEqual(result["summary"]["duplikaty"], 1)
        self.assertEqual(result["summary"]["bledne_wiersze"], 0)
        self.assertFalse(result["automatic_posting"])

        duplicate = next(
            item for item in result["transactions"]
            if item["row_number"] == 7
        )
        self.assertEqual(duplicate["transaction"]["transaction_id"], "TEST005")
        self.assertEqual(duplicate["duplicate_of_line"], 6)
        self.assertEqual(duplicate["review_status"], "duplikat")
        self.assertFalse(duplicate["can_be_posted"])
        self.assertFalse(duplicate["requires_manual_approval"])

        for item in result["transactions"]:
            self.assertTrue(item["requires_manual_approval"] or
                            item["review_status"] == "duplikat")

    def test_previous_import_is_marked_as_duplicate(self):
        from bank_dedup import transaction_fingerprint
        from test_csv_parser import parse_bank_csv

        parsed = parse_bank_csv(SOURCE)
        fingerprint = transaction_fingerprint(parsed["transactions"][0])

        result = build_import_preview(
            SOURCE,
            PLAYERS,
            previously_imported=[fingerprint],
        )

        self.assertEqual(
            result["transactions"][0]["review_status"],
            "duplikat",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
