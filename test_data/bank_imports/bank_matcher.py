import re
import unicodedata


def normalize(value):
    """Normalizacja tekstu do porównywania nazw."""
    value = str(value or "").casefold().replace("ł", "l")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(
        char for char in value
        if not unicodedata.combining(char)
    )
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def contains_name(text, name):
    """Sprawdza, czy pełna znormalizowana nazwa występuje w tekście."""
    normalized_text = normalize(text)
    normalized_name = normalize(name)

    if not normalized_name:
        return False

    return f" {normalized_name} " in f" {normalized_text} "


def match_transaction(transaction, players):
    """
    Wyszukuje kandydatów do przelewu.

    players: lista słowników z polami:
        id, first_name, last_name, parent_name

    Funkcja wyłącznie sugeruje dopasowanie.
    Nie zapisuje danych i nie księguje wpłat.
    """
    title = transaction.get("title", "")
    sender = transaction.get("sender_name", "")

    candidates = []

    for player in players:
        full_name = (
            f"{player.get('first_name', '')} "
            f"{player.get('last_name', '')}"
        ).strip()

        score = 0
        reasons = []

        if contains_name(title, full_name):
            score = 100
            reasons.append("Pełne imię i nazwisko zawodnika w tytule")

        if contains_name(sender, full_name):
            if score < 75:
                score = 75
            reasons.append("Nadawca ma imię i nazwisko zawodnika")

        parent_name = player.get("parent_name", "")

        if parent_name and normalize(sender) == normalize(parent_name):
            if score < 65:
                score = 65
            reasons.append("Nazwa nadawcy zgodna z rodzicem zawodnika")

        if score:
            if score >= 100:
                confidence = "pewne"
            else:
                confidence = "niepewne"

            candidates.append({
                "player_id": player.get("id"),
                "player_name": full_name,
                "score": score,
                "confidence": confidence,
                "reasons": reasons,
            })

    candidates.sort(
        key=lambda item: (-item["score"], item["player_name"])
    )

    if not candidates:
        status = "nieznalezione"
    elif (
        candidates[0]["score"] >= 100
        and sum(
            item["score"] == candidates[0]["score"]
            for item in candidates
        ) == 1
    ):
        status = "pewne"
    else:
        status = "do_weryfikacji"

    return {
        "status": status,
        "candidates": candidates,
    }
