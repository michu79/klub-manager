import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path


REQUIRED_COLUMNS = {
    "transaction_id",
    "date",
    "amount",
    "sender_name",
    "sender_account",
    "title",
}


def parse_bank_csv(source):
    """
    Odczytuje wyciąg bankowy CSV.

    Zwraca słownik zawierający:
    - transactions: poprawne transakcje,
    - duplicates: powtórzone identyfikatory,
    - errors: błędne wiersze.
    """
    source = Path(source)

    transactions = []
    transaction_lines = []
    duplicates = []
    errors = []
    seen = {}

    with source.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, delimiter=";")

        if not REQUIRED_COLUMNS.issubset(reader.fieldnames or []):
            raise ValueError("Nieprawidłowe kolumny CSV.")

        for line, row in enumerate(reader, start=2):
            try:
                transaction_id = (row.get("transaction_id") or "").strip()

                if not transaction_id:
                    raise ValueError("Brak identyfikatora transakcji.")

                date_value = (row.get("date") or "").strip()

                if not date_value:
                    raise ValueError("Brak daty transakcji.")

                try:
                    payment_date = datetime.strptime(
                        date_value,
                        "%Y-%m-%d",
                    ).date()
                except ValueError:
                    raise ValueError(
                        "Nieprawidłowa data. Oczekiwany format: RRRR-MM-DD "
                        "(np. 2026-12-16)."
                    )

                amount = Decimal(
                    (row.get("amount") or "").strip().replace(",", ".")
                )

                if not amount.is_finite() or amount <= 0:
                    raise ValueError("Kwota musi być dodatnia.")

                if amount.as_tuple().exponent < -2:
                    raise ValueError(
                        "Kwota ma więcej niż dwa miejsca po przecinku."
                    )

                transaction = {
                    "transaction_id": transaction_id,
                    "date": payment_date.isoformat(),
                    "amount_grosze": int(amount * 100),
                    "sender_name": (row.get("sender_name") or "").strip(),
                    "sender_account": (row.get("sender_account") or "").strip(),
                    "title": (row.get("title") or "").strip(),
                }

                if transaction_id in seen:
                    duplicates.append({
                        "line": line,
                        "transaction_id": transaction_id,
                        "duplicate_of_line": seen[transaction_id],
                        "transaction": transaction,
                    })
                    continue

                seen[transaction_id] = line
                transactions.append(transaction)
                transaction_lines.append((line, transaction))

            except (ValueError, InvalidOperation) as exc:
                errors.append({
                    "line": line,
                    "message": str(exc),
                    "raw_data": row,
                })

    return {
        "transactions": transactions,
        "transaction_lines": transaction_lines,
        "duplicates": duplicates,
        "errors": errors,
    }


if __name__ == "__main__":
    source = Path(__file__).with_name("przykladowy_wyciag.csv")
    result = parse_bank_csv(source)

    print(f"Poprawne transakcje: {len(result['transactions'])}")
    print(f"Duplikaty w pliku: {len(result['duplicates'])}")
    print(f"Błędy danych: {len(result['errors'])}")

    for item in result["transactions"]:
        print(item)

    for item in result["duplicates"]:
        print(
            f"DUPLIKAT: wiersz {item['line']}, "
            f"ID {item['transaction_id']}"
        )

    for item in result["errors"]:
        print(f"BŁĄD: wiersz {item['line']}: {item['message']}")
