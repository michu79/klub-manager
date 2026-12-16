try:
    from .test_csv_parser import parse_bank_csv
    from .bank_dedup import find_duplicates, transaction_fingerprint
    from .bank_matcher import match_transaction
except ImportError:
    from test_csv_parser import parse_bank_csv
    from bank_dedup import find_duplicates, transaction_fingerprint
    from bank_matcher import match_transaction


def build_import_preview(source, players, previously_imported=()):
    """
    Przygotowuje podgląd wszystkich poprawnych wierszy wyciągu.

    Duplikaty z tego samego pliku pozostają widoczne i wskazują
    pierwszy wiersz z tym samym identyfikatorem bankowym.
    Funkcja nie zapisuje danych i nie księguje wpłat.
    """
    parsed = parse_bank_csv(source)

    duplicate_results = find_duplicates(
        parsed["transactions"],
        previously_imported,
    )

    transactions = []
    first_rows_by_id = {}

    for item in duplicate_results:
        transaction = item["transaction"]
        transaction_id = transaction["transaction_id"]
        matching = match_transaction(transaction, players)

        if item["possible_duplicate"]:
            review_status = "duplikat"
        elif matching["status"] == "pewne":
            review_status = "dopasowanie_pewne"
        elif matching["status"] == "do_weryfikacji":
            review_status = "do_weryfikacji"
        else:
            review_status = "brak_dopasowania"

        row_number = None
        for line, first_transaction in parsed.get(
            "transaction_lines", []
        ):
            if first_transaction is transaction:
                row_number = line
                break

        if row_number is None:
            row_number = len(transactions) + 2

        first_rows_by_id.setdefault(transaction_id, row_number)

        transactions.append({
            "transaction": transaction,
            "row_number": row_number,
            "duplicate_of_line": None,
            "fingerprint": item["fingerprint"],
            "possible_duplicate": item["possible_duplicate"],
            "duplicate_source": item["duplicate_source"],
            "matching": matching,
            "review_status": review_status,
            "requires_manual_approval": True,
            "can_be_posted": not item["possible_duplicate"],
        })

    for duplicate in parsed["duplicates"]:
        transaction = duplicate["transaction"]
        matching = match_transaction(transaction, players)

        transactions.append({
            "transaction": transaction,
            "row_number": duplicate["line"],
            "duplicate_of_line": duplicate["duplicate_of_line"],
            "fingerprint": transaction_fingerprint(transaction),
            "possible_duplicate": True,
            "duplicate_source": "current_file",
            "matching": matching,
            "review_status": "duplikat",
            "requires_manual_approval": False,
            "can_be_posted": False,
        })

    transactions.sort(key=lambda item: item["row_number"])

    return {
        "transactions": transactions,
        "errors": parsed["errors"],
        "duplicates_in_file": parsed["duplicates"],
        "summary": {
            "total": len(transactions),
            "dopasowanie_pewne": sum(
                item["review_status"] == "dopasowanie_pewne"
                for item in transactions
            ),
            "do_weryfikacji": sum(
                item["review_status"] == "do_weryfikacji"
                for item in transactions
            ),
            "brak_dopasowania": sum(
                item["review_status"] == "brak_dopasowania"
                for item in transactions
            ),
            "duplikaty": sum(
                item["review_status"] == "duplikat"
                for item in transactions
            ),
            "bledne_wiersze": len(parsed["errors"]),
        },
        "automatic_posting": False,
    }
