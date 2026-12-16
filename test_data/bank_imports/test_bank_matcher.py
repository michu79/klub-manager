import unittest

from bank_matcher import match_transaction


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


class BankMatcherTests(unittest.TestCase):
    def test_player_name_in_title(self):
        result = match_transaction(
            {"title": "Skladka Jan Kowalski", "sender_name": "Anna Kowalska"},
            PLAYERS,
        )
        self.assertEqual(result["status"], "pewne")
        self.assertEqual(result["candidates"][0]["player_id"], 1)

    def test_parent_as_sender(self):
        result = match_transaction(
            {"title": "Skladka za grudzien", "sender_name": "Piotr Nowak"},
            PLAYERS,
        )
        self.assertEqual(result["status"], "do_weryfikacji")
        self.assertEqual(result["candidates"][0]["player_id"], 2)

    def test_no_match(self):
        result = match_transaction(
            {"title": "Wplata", "sender_name": "Tomasz Zielinski"},
            PLAYERS,
        )
        self.assertEqual(result["status"], "nieznalezione")
        self.assertEqual(result["candidates"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
