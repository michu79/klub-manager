import unittest

from bank_dedup import find_duplicates, transaction_fingerprint


class BankDedupTests(unittest.TestCase):
    def setUp(self):
        self.transaction = {
            "transaction_id": "BANK001",
            "date": "2026-12-01",
            "amount_grosze": 8000,
            "sender_name": "Anna Kowalska",
            "sender_account": "PL001",
            "title": "Skladka Jan Kowalski",
        }

    def test_previously_imported_transaction(self):
        fingerprint = transaction_fingerprint(self.transaction)
        result = find_duplicates([self.transaction], [fingerprint])

        self.assertTrue(result[0]["possible_duplicate"])
        self.assertEqual(result[0]["duplicate_source"], "previous_import")

    def test_duplicate_inside_current_file(self):
        result = find_duplicates(
            [self.transaction, self.transaction],
            [],
        )

        self.assertFalse(result[0]["possible_duplicate"])
        self.assertTrue(result[1]["possible_duplicate"])
        self.assertEqual(result[1]["duplicate_source"], "current_file")

    def test_different_transactions_without_bank_id(self):
        first = dict(self.transaction, transaction_id="")
        second = dict(first, date="2026-12-02")

        result = find_duplicates([first, second], [])

        self.assertFalse(result[0]["possible_duplicate"])
        self.assertFalse(result[1]["possible_duplicate"])

    def test_fingerprint_is_stable(self):
        first = transaction_fingerprint(self.transaction)
        second = transaction_fingerprint(dict(self.transaction))

        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main(verbosity=2)
