import hashlib
import json


def transaction_fingerprint(transaction):
    """
    Tworzy stabilny identyfikator transakcji.

    Preferuje identyfikator nadany przez bank.
    Jeśli go brakuje, wykorzystuje zestaw danych przelewu.
    """
    transaction_id = str(
        transaction.get("transaction_id") or ""
    ).strip()

    if transaction_id:
        identity = {
            "type": "bank_id",
            "value": transaction_id,
        }
    else:
        identity = {
            "type": "content",
            "date": str(transaction.get("date") or "").strip(),
            "amount_grosze": int(transaction.get("amount_grosze") or 0),
            "sender_name": str(
                transaction.get("sender_name") or ""
            ).strip().casefold(),
            "sender_account": str(
                transaction.get("sender_account") or ""
            ).strip().replace(" ", "").upper(),
            "title": str(
                transaction.get("title") or ""
            ).strip().casefold(),
        }

    payload = json.dumps(
        identity,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def find_duplicates(transactions, previously_imported):
    """
    Porównuje transakcje z aktualnego pliku z wcześniejszymi importami.

    Zwraca listę wyników:
    - transaction: oryginalna transakcja,
    - fingerprint: identyfikator porównawczy,
    - possible_duplicate: czy taki identyfikator już istnieje.

    Funkcja niczego nie zapisuje ani nie usuwa.
    """
    known = set(previously_imported)
    seen_in_file = set()
    results = []

    for transaction in transactions:
        fingerprint = transaction_fingerprint(transaction)

        already_imported = fingerprint in known
        repeated_in_file = fingerprint in seen_in_file

        results.append({
            "transaction": transaction,
            "fingerprint": fingerprint,
            "possible_duplicate": already_imported or repeated_in_file,
            "duplicate_source": (
                "previous_import"
                if already_imported
                else "current_file"
                if repeated_in_file
                else None
            ),
        })

        seen_in_file.add(fingerprint)

    return results
