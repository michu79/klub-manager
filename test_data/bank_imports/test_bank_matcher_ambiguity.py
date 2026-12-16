import unittest

from bank_matcher import match_transaction


class BankMatcherAmbiguityTests(unittest.TestCase):
    def test_two_players_with_same_name_require_verification(self):
        players = [
            {"id": 10, "first_name": "Jan", "last_name": "Kowalski"},
            {"id": 20, "first_name": "Jan", "last_name": "Kowalski"},
        ]

        result = match_transaction(
            {"title": "Skladka Jan Kowalski", "sender_name": "Anna Kowalska"},
            players,
        )

        self.assertEqual(result["status"], "do_weryfikacji")
        self.assertEqual(len(result["candidates"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
