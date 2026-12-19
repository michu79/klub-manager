from flask import Flask, render_template, request, redirect, url_for, flash, send_from_directory, session, abort
from jinja2 import pass_context
import sqlite3
import csv
import json
import re
import os
import uuid
import secrets
import hmac
import hashlib
import base64
import urllib.request
import urllib.error
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import threading
import time
from werkzeug.utils import secure_filename

app = Flask(__name__)

APP_VERSION = "1.3.49"

@app.context_processor
def inject_app_version():
    return {"app_version": APP_VERSION}


POLISH_ALPHABET = "aąbcćdeęfghijklłmnńoóprsśtuwyzźż"


def polish_sort_key(value):
    value = (value or "").casefold()
    return tuple(POLISH_ALPHABET.index(ch) if ch in POLISH_ALPHABET else len(POLISH_ALPHABET) + ord(ch) for ch in value)


POLISH_MONTHS = [
    "styczeń", "luty", "marzec", "kwiecień", "maj", "czerwiec",
    "lipiec", "sierpień", "wrzesień", "październik", "listopad", "grudzień"
]


def build_month_options(current_month):
    year, number = map(int, current_month.split("-"))
    current_index = year * 12 + number - 1
    start_index = 2026 * 12 + 10  # listopad 2026
    end_index = current_index + 12

    options = []
    for index in range(start_index, end_index + 1):
        y, m = divmod(index, 12)
        summer_break = m + 1 in (7, 8)
        label = f"{POLISH_MONTHS[m]} {y}"
        if summer_break:
            label += " — przerwa wakacyjna"

        options.append({
            "value": f"{y:04d}-{m + 1:02d}",
            "label": label,
            "is_summer_break": summer_break
        })
    return options


def build_monthly_sms_message(month):
    """Buduje dokładną treść automatycznego przypomnienia SMS."""
    month_number = int(month[5:7])
    return (
        f"LUKS Orzeł Lipno: Przypominamy o nieopłaconej "
        f"składce za {POLISH_MONTHS[month_number - 1]}. "
        "Prosimy o uregulowanie należności. "
        "W razie dokonania wpłaty prosimy zignorować wiadomość. Dziękujemy!"
    )

DATA = "/data"
OPTIONS_FILE = os.path.join(DATA, "options.json")

def load_addon_options():
    try:
        with open(OPTIONS_FILE, encoding="utf-8") as f:
            options = json.load(f)
        return options if isinstance(options, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}

ADDON_OPTIONS = load_addon_options()
SMS_ENABLED = bool(ADDON_OPTIONS.get("sms_enabled", False))
SMS_API_URL = str(ADDON_OPTIONS.get("sms_api_url", "http://10.0.102.39:5000")).rstrip("/")
SMS_API_USERNAME = str(ADDON_OPTIONS.get("sms_api_username", ""))
SMS_API_PASSWORD = str(ADDON_OPTIONS.get("sms_api_password", ""))


def normalize_sms_phone(value):
    """Normalizuje polski numer telefonu do formatu +48XXXXXXXXX."""
    if not value:
        return None

    digits = re.sub(r"\D", "", str(value))

    if digits.startswith("0048"):
        digits = digits[4:]
    elif digits.startswith("48") and len(digits) == 11:
        digits = digits[2:]

    if len(digits) != 9:
        return None

    return "+48" + digits


def normalize_incoming_sms_phone(value):
    """Normalizuje numer zagraniczny do formatu międzynarodowego E.164."""
    if not value:
        return None

    raw = str(value).strip()
    if raw.startswith("00"):
        raw = "+" + raw[2:]

    digits = re.sub(r"\D", "", raw)

    if not raw.startswith("+") or not 8 <= len(digits) <= 15:
        return None

    if digits.startswith("0"):
        return None

    return "+" + digits




def get_sms_recipients(
    group_name=None,
    player_ids=None,
    include_players=True,
    include_coaches=False,
    coach_ids=None,
    coach_group_name=None,
):
    """Łączy odbiorców SMS po znormalizowanym numerze telefonu."""
    recipients = {}

    def add_unique(target, value):
        if value and value not in target:
            target.append(value)

    def get_recipient(phone):
        if phone not in recipients:
            recipients[phone] = {
                "phone": phone,
                "player_ids": [],
                "player_names": [],
                "parent_names": [],
                "coach_ids": [],
                "coach_names": [],
                "contact_names": [],
                "groups": [],
            }
        return recipients[phone]

    if include_players:
        explicit = player_ids is not None
        selected = list(dict.fromkeys(
            int(v) for v in (player_ids or [])
            if str(v).isdigit()
        ))

        if not explicit or selected:
            query = """
                SELECT p.id, p.first_name, p.last_name,
                       p.parent_name, p.group_name, p.phone
                FROM players p
                WHERE p.active=1
                  AND p.sms_notifications=1
                  AND p.phone IS NOT NULL
                  AND TRIM(p.phone)<>''
            """
            params = []

            if group_name:
                query += """
                    AND (
                        TRIM(COALESCE(p.group_name,''))=?
                        OR EXISTS (
                            SELECT 1 FROM player_groups pg
                            WHERE pg.player_id=p.id
                              AND TRIM(pg.group_name)=?
                        )
                    )
                """
                params.extend([group_name, group_name])

            if explicit:
                query += " AND p.id IN (" + ",".join(
                    "?" for _ in selected
                ) + ")"
                params.extend(selected)

            query += " ORDER BY p.last_name, p.first_name"

            with connect() as db:
                rows = db.execute(query, params).fetchall()

            for row in rows:
                phone = normalize_sms_phone(row["phone"])
                if not phone:
                    continue

                recipient = get_recipient(phone)
                player_name = (
                    f'{row["first_name"]} {row["last_name"]}'.strip()
                )
                parent_name = str(row["parent_name"] or "").strip()

                add_unique(recipient["player_ids"], row["id"])
                add_unique(recipient["player_names"], player_name)
                add_unique(
                    recipient["contact_names"],
                    parent_name or player_name
                )

                if parent_name:
                    add_unique(recipient["parent_names"], parent_name)

                if group_name:
                    add_unique(recipient["groups"], group_name)
                elif row["group_name"]:
                    add_unique(recipient["groups"], row["group_name"])

    if include_coaches:
        explicit = coach_ids is not None
        selected = list(dict.fromkeys(
            int(v) for v in (coach_ids or [])
            if str(v).isdigit()
        ))

        if not explicit or selected:
            if coach_group_name:
                query = """
                    SELECT DISTINCT c.id, c.first_name, c.last_name,
                           c.phone, cg.group_name
                    FROM coaches c
                    JOIN coach_groups cg ON cg.coach_id=c.id
                    WHERE c.active=1
                      AND c.phone IS NOT NULL
                      AND TRIM(c.phone)<>''
                      AND TRIM(cg.group_name)=?
                """
                params = [coach_group_name]
            else:
                query = """
                    SELECT c.id, c.first_name, c.last_name,
                           c.phone, NULL AS group_name
                    FROM coaches c
                    WHERE c.active=1
                      AND c.phone IS NOT NULL
                      AND TRIM(c.phone)<>''
                """
                params = []

            if explicit:
                query += " AND c.id IN (" + ",".join(
                    "?" for _ in selected
                ) + ")"
                params.extend(selected)

            query += " ORDER BY c.last_name, c.first_name"

            with connect() as db:
                rows = db.execute(query, params).fetchall()

            for row in rows:
                phone = normalize_sms_phone(row["phone"])
                if not phone:
                    continue

                recipient = get_recipient(phone)
                coach_name = (
                    f'{row["first_name"]} {row["last_name"]}'.strip()
                )

                add_unique(recipient["coach_ids"], row["id"])
                add_unique(recipient["coach_names"], coach_name)
                add_unique(
                    recipient["contact_names"],
                    coach_name + " (trener)"
                )

                if row["group_name"]:
                    add_unique(recipient["groups"], row["group_name"])

    return list(recipients.values())


def sms_gateway_request(method, path, payload=None):
    """Wykonuje uwierzytelnione żądanie do Gammu SMS Gateway."""
    if not SMS_ENABLED:
        raise RuntimeError("Moduł SMS jest wyłączony.")

    if not SMS_API_USERNAME or not SMS_API_PASSWORD:
        raise RuntimeError("Brak loginu lub hasła do bramki SMS.")

    url = SMS_API_URL + "/" + path.lstrip("/")
    credentials = f"{SMS_API_USERNAME}:{SMS_API_PASSWORD}".encode("utf-8")
    authorization = base64.b64encode(credentials).decode("ascii")

    data = None
    headers = {
        "Authorization": "Basic " + authorization,
        "Accept": "application/json",
    }

    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request_obj = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method=method.upper(),
    )

    try:
        with urllib.request.urlopen(request_obj, timeout=80) as response:
            body = response.read().decode("utf-8", errors="replace")
            if not body.strip():
                return None
            return json.loads(body)
    except urllib.error.HTTPError as e:
        raise RuntimeError(
            f"Bramka SMS zwróciła błąd HTTP {e.code}."
        ) from None
    except urllib.error.URLError as e:
        raise RuntimeError(
            "Nie można połączyć się z bramką SMS."
        ) from None
    except json.JSONDecodeError:
        raise RuntimeError("Bramka SMS zwróciła nieprawidłową odpowiedź.") from None

def send_sms_message(phone, message, source="manual"):
    """Wysyła pojedynczy SMS i zapisuje wynik w historii."""
    normalized_phone = normalize_sms_phone(phone)
    message = str(message or "").strip()

    if not normalized_phone:
        raise ValueError("Nieprawidłowy numer telefonu.")
    if not message:
        raise ValueError("Treść SMS nie może być pusta.")

    now = datetime.now(ZoneInfo("Europe/Warsaw")).isoformat(
        timespec="seconds"
    )

    with connect() as db:
        cursor = db.execute("""
            INSERT INTO sms_messages
            (direction, phone, message, status, source, created_at)
            VALUES ('outgoing', ?, ?, 'pending', ?, ?)
        """, (normalized_phone, message, source, now))
        message_id = cursor.lastrowid

    try:
        response = sms_gateway_request(
            "POST",
            "/sms",
            {
                "number": normalized_phone,
                "text": message,
                "unicode": any(ord(char) > 127 for char in message),
                "flash": False,
            },
        )

        if not isinstance(response, dict) or response.get("status") != 200:
            gateway_message = (
                response.get("message", "Nieznany błąd bramki.")
                if isinstance(response, dict)
                else "Nieprawidłowa odpowiedź bramki."
            )
            raise RuntimeError(str(gateway_message)[:500])

        sent_at = datetime.now(ZoneInfo("Europe/Warsaw")).isoformat(
            timespec="seconds"
        )

        with connect() as db:
            db.execute("""
                UPDATE sms_messages
                SET status = 'sent', sent_at = ?
                WHERE id = ?
            """, (sent_at, message_id))

        return {
            "id": message_id,
            "status": "sent",
            "gateway_response": response,
        }

    except Exception as exc:
        error_message = str(exc)[:500]

        with connect() as db:
            db.execute("""
                UPDATE sms_messages
                SET status = 'failed', error = ?
                WHERE id = ?
            """, (error_message, message_id))

        raise




def process_monthly_sms_reminders(now=None):
    """Wysyła najwyżej jedno automatyczne przypomnienie na numer i miesiąc."""
    if not SMS_ENABLED:
        return 0

    now = now or datetime.now(ZoneInfo("Europe/Warsaw"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("Europe/Warsaw"))
    now = now.astimezone(ZoneInfo("Europe/Warsaw"))

    month = now.strftime("%Y-%m")

    # W lipcu i sierpniu nie wysyłamy przypomnień o składkach.
    if now.month in (7, 8):
        return 0

    if month < "2027-01":
        return 0

    with connect() as db:
        settings = db.execute("""
            SELECT reminders_enabled, payment_day, reminder_day
            FROM sms_settings WHERE id=1
        """).fetchone()

        if not settings or not settings["reminders_enabled"]:
            return 0

        payment_day = int(settings["payment_day"])
        reminder_day = int(settings["reminder_day"])

        # Dostosowanie dni 29–31 do długości bieżącego miesiąca.
        next_month = (
            datetime(now.year + (now.month == 12),
                     1 if now.month == 12 else now.month + 1, 1)
        )
        last_day = (next_month - timedelta(days=1)).day
        effective_payment_day = min(payment_day, last_day)
        effective_reminder_day = min(reminder_day, last_day)

        if effective_reminder_day <= effective_payment_day:
            return 0
        if now.day < effective_reminder_day or now.hour < 9:
            return 0

        eligible = db.execute("""
            SELECT id
            FROM players
            WHERE active=1
              AND monthly_fee>0
              AND (created_at IS NULL OR substr(created_at, 1, 7)<=?)
        """, (month,)).fetchall()

        for player in eligible:
            ensure_monthly_charge(db, player["id"], month)

        rows = db.execute("""
            SELECT p.id, p.first_name, p.last_name, p.phone,
                   mc.amount AS required,
                   COALESCE(SUM(pa.amount), 0) AS paid
            FROM players p
            JOIN monthly_charges mc
              ON mc.player_id=p.id AND mc.month=?
            LEFT JOIN payment_allocations pa ON pa.charge_id=mc.id
            WHERE p.active=1
              AND p.sms_notifications=1
              AND p.monthly_fee>0
              AND p.phone IS NOT NULL
              AND TRIM(p.phone)<>''
              AND mc.month>='2027-01'
              AND (p.created_at IS NULL OR substr(p.created_at, 1, 7)<=?)
              AND (
                  p.fee_exempt=0
                  OR (
                      COALESCE(p.fee_exempt_type, 'permanent')<>'permanent'
                      AND p.fee_exempt_until IS NOT NULL
                      AND mc.month > p.fee_exempt_until
                  )
              )
            GROUP BY p.id, mc.id
            HAVING mc.amount > COALESCE(SUM(pa.amount), 0)
            ORDER BY p.last_name, p.first_name
        """, (month, month)).fetchall()

        recipients = {}
        for row in rows:
            phone = normalize_sms_phone(row["phone"])
            if not phone:
                continue
            recipients.setdefault(phone, []).append(
                f'{row["first_name"]} {row["last_name"]}'
            )

    message = build_monthly_sms_message(month)

    sent = 0
    for phone in recipients:
        created_at = now.isoformat(timespec="seconds")

        # Rezerwacja numeru przed wysyłką chroni przed duplikatami po restarcie.
        with connect() as db:
            cursor = db.execute("""
                INSERT OR IGNORE INTO sms_monthly_reminders
                    (month, phone, status, created_at, updated_at)
                VALUES (?, ?, 'pending', ?, ?)
            """, (month, phone, created_at, created_at))

            if cursor.rowcount != 1:
                continue

        try:
            result = send_sms_message(
                phone, message, source="monthly_reminder"
            )
            with connect() as db:
                db.execute("""
                    UPDATE sms_monthly_reminders
                    SET status='sent', sms_message_id=?,
                        updated_at=?, error=NULL
                    WHERE month=? AND phone=?
                """, (result["id"], datetime.now(
                    ZoneInfo("Europe/Warsaw")
                ).isoformat(timespec="seconds"), month, phone))
            sent += 1

        except Exception as exc:
            with connect() as db:
                db.execute("""
                    UPDATE sms_monthly_reminders
                    SET status='failed', error=?, updated_at=?
                    WHERE month=? AND phone=?
                """, (str(exc)[:500], datetime.now(
                    ZoneInfo("Europe/Warsaw")
                ).isoformat(timespec="seconds"), month, phone))
            print("BŁĄD PRZYPOMNIENIA SMS:", phone, repr(exc))

    return sent


def sync_incoming_sms():
    """Pobiera wyłącznie odebrane SMS-y i zapisuje je bez duplikatów."""
    messages = sms_gateway_request("GET", "/sms")

    if messages is None:
        return 0
    if not isinstance(messages, list):
        raise RuntimeError("Nieprawidłowa lista SMS zwrócona przez bramkę.")

    imported = 0

    for item in messages:
        if not isinstance(item, dict):
            continue

        gateway_state = str(item.get("State") or "").strip().lower()

        # Pomijamy wiadomości wysłane i nieznane statusy.
        if gateway_state not in ("unread", "read"):
            continue

        phone = normalize_incoming_sms_phone(item.get("Number"))
        message = str(item.get("Text") or "").strip()
        gateway_date = str(item.get("Date") or "").strip()

        if not phone or not message or not gateway_date:
            continue

        try:
            parsed_date = datetime.fromisoformat(gateway_date)
            if parsed_date.tzinfo is None:
                parsed_date = parsed_date.replace(
                    tzinfo=ZoneInfo("Europe/Warsaw")
                )
            created_at = parsed_date.astimezone(
                ZoneInfo("Europe/Warsaw")
            ).isoformat(timespec="seconds")
        except ValueError:
            continue

        indexes = item.get("Indexes") or item.get("indexes") or []
        if not isinstance(indexes, list):
            indexes = []
        clean_indexes = []
        for value in indexes:
            try:
                index = int(value)
            except (TypeError, ValueError):
                continue
            if index > 0 and index not in clean_indexes:
                clean_indexes.append(index)
        sim_indexes_json = (
            json.dumps(sorted(clean_indexes), separators=(",", ":"))
            if clean_indexes else None
        )

        # Status pomijamy w odcisku, aby Read i UnRead oznaczały ten sam SMS.
        fingerprint_data = json.dumps(
            [gateway_date, phone, message],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        gateway_id = "incoming:" + hashlib.sha256(
            fingerprint_data.encode("utf-8")
        ).hexdigest()

        with connect() as db:
            cursor = db.execute("""
                INSERT OR IGNORE INTO sms_messages
                (direction, phone, message, status, gateway_id,
                 source, created_at, sent_at, sim_indexes, sim_date)
                VALUES ('incoming', ?, ?, 'received', ?,
                        'sms_gateway', ?, ?, ?, ?)
            """, (
                phone, message, gateway_id, created_at, created_at,
                sim_indexes_json, gateway_date
            ))
            imported += cursor.rowcount

            # Uaktualniamy mapowanie indeksow dla juz znanych wiadomosci.
            # Nie przywracamy mapowania po potwierdzonym usunieciu z SIM.
            if sim_indexes_json:
                db.execute("""
                    UPDATE sms_messages
                    SET sim_indexes = ?, sim_date = ?
                    WHERE gateway_id = ?
                      AND direction = 'incoming'
                      AND sim_deleted_at IS NULL
                """, (sim_indexes_json, gateway_date, gateway_id))

    return imported


DB = os.environ.get("KLUB_MANAGER_DB", os.path.join(DATA, "klub_manager.db"))
PHOTOS = os.path.join(DATA, "photos")
CONTRACTS = os.path.join(DATA, "contracts")
COACH_PHOTOS = os.path.join(DATA, "coaches_photos")
COACH_LICENSES = os.path.join(DATA, "coaches_licenses")
BANK_IMPORTS = os.path.join(DATA, "bank_imports")
GRANTS = os.path.join(DATA, "grants")
GRANT_INVOICES = os.path.join(GRANTS, "invoices")
GRANT_REPORTS = os.path.join(GRANTS, "reports")
GRANT_ATTACHMENTS = os.path.join(GRANTS, "attachments")
GRANT_PROOFS = os.path.join(GRANTS, "proofs")

os.makedirs(GRANTS, exist_ok=True)
os.makedirs(GRANT_INVOICES, exist_ok=True)
os.makedirs(GRANT_REPORTS, exist_ok=True)
os.makedirs(GRANT_ATTACHMENTS, exist_ok=True)
os.makedirs(GRANT_PROOFS, exist_ok=True)
os.makedirs(BANK_IMPORTS, exist_ok=True)
os.makedirs(PHOTOS, exist_ok=True)
os.makedirs(CONTRACTS, exist_ok=True)
os.makedirs(COACH_PHOTOS, exist_ok=True)
os.makedirs(COACH_LICENSES, exist_ok=True)

app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

key_file = os.path.join(DATA, "secret_key")
if os.path.exists(key_file):
    with open(key_file) as f:
        app.secret_key = f.read()
else:
    app.secret_key = secrets.token_hex(32)
    with open(key_file, "w") as f:
        f.write(app.secret_key)

def connect():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db

def audit_log(db, action, entity_type, entity_id=None, details=None):
    """Zapisuje zdarzenie audytowe w bieżącej transakcji."""
    try:
        now = datetime.now(ZoneInfo("Europe/Warsaw")).isoformat(
            timespec="seconds"
        )
        details_json = (
            json.dumps(details, ensure_ascii=False, default=str)
            if details is not None else None
        )

        db.execute("""
            INSERT INTO audit_log (
                created_at, user_id, username, role,
                action, entity_type, entity_id,
                details, ip_address, endpoint
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            now,
            session.get("user_id"),
            session.get("username"),
            session.get("role"),
            action,
            entity_type,
            str(entity_id) if entity_id is not None else None,
            details_json,
            request.remote_addr,
            request.endpoint
        ))
    except Exception as e:
        print("Błąd zapisu dziennika audytowego:", repr(e))
        raise




def normalize_import_name(value):
    value = value.strip()
    value = value.replace("Ĺ\u0081", "Ł").replace("Ĺ", "Ł")

    if any(marker in value for marker in ("Ĺ", "Ä", "Å", "Ã")):
        for encoding in ("cp1252", "cp1250", "latin1"):
            try:
                repaired = value.encode(encoding).decode("utf-8")
                if repaired != value:
                    value = repaired
                    break
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue

    return value.title()


def parse_pzpn_import(raw_text):
    parsed = []
    errors = []

    for line_number, original in enumerate(raw_text.splitlines(), 1):
        line = original.strip().strip("|").strip()
        if not line:
            continue

        # Pomijaj nagłówki kopiowane z Excela lub systemu PZPN.
        header = line.casefold()
        if "nazwisk" in header and (
            "numer ewidencyjny" in header or "data urodzenia" in header
        ):
            continue

        row = None

        if "," in line:
            try:
                fields = next(csv.reader([line]))
                fields = [field.strip() for field in fields]
                if len(fields) >= 5:
                    row = {
                        "last_name": fields[0],
                        "first_name": fields[1],
                        "pzpn_number": fields[2],
                        "birth_date": fields[3],
                        "registration_date": fields[4],
                    }
            except csv.Error:
                row = None

        if row is None:
            match = re.match(
                r"^\s*(?:\d+\s*[.)]\s*)?(.*?)\s+"
                r"(\d{5,10})\s+"
                r"(\d{4}-\d{2}-\d{2})\s+"
                r"(\d{4}-\d{2}-\d{2})\b",
                line
            )
            if not match:
                continue

            name_parts = match.group(1).split()
            if len(name_parts) < 2:
                errors.append(f"Wiersz {line_number}: nie można odczytać imienia i nazwiska.")
                continue

            row = {
                "last_name": name_parts[0],
                "first_name": " ".join(name_parts[1:]),
                "pzpn_number": match.group(2),
                "birth_date": match.group(3),
                "registration_date": match.group(4),
            }

        row["last_name"] = normalize_import_name(row["last_name"])
        row["first_name"] = normalize_import_name(row["first_name"])
        row["pzpn_number"] = row["pzpn_number"].strip()

        try:
            datetime.strptime(row["birth_date"], "%Y-%m-%d")
            datetime.strptime(row["registration_date"], "%Y-%m-%d")
        except (ValueError, TypeError):
            errors.append(f"Wiersz {line_number}: nieprawidłowy format daty.")
            continue

        if not row["last_name"] or not row["first_name"]:
            errors.append(f"Wiersz {line_number}: brak imienia lub nazwiska.")
            continue

        if not re.fullmatch(r"\d{5,10}", row["pzpn_number"]):
            errors.append(f"Wiersz {line_number}: nieprawidłowy numer PZPN.")
            continue

        parsed.append(row)

    return parsed, errors


def init_db():
    with connect() as db:
        db.execute("""
        CREATE TABLE IF NOT EXISTS players (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            birth_date TEXT,
            group_name TEXT,
            parent_name TEXT,
            phone TEXT,
            email TEXT,
            monthly_fee INTEGER DEFAULT 8000,
            photo TEXT,
            active INTEGER DEFAULT 1,
            created_at TEXT
        )
        """)
        columns = {r["name"] for r in db.execute("PRAGMA table_info(players)")}
        migrations = {
            "created_at": "TEXT",
            "photo": "TEXT",
            "active": "INTEGER DEFAULT 1",
            "fee_exempt": "INTEGER DEFAULT 0",
            "fee_exempt_type": "TEXT DEFAULT 'permanent'",
            "fee_exempt_until": "TEXT",
            "fee_exempt_reason": "TEXT",
            "contract_signed": "INTEGER DEFAULT 0",
            "contract_file": "TEXT",
            "contract_filename": "TEXT",
            "pzpn_number": "TEXT",
            "pzpn_registration_date": "TEXT",
            "sms_notifications": "INTEGER NOT NULL DEFAULT 1"
        }
        for name, definition in migrations.items():
            if name not in columns:
                db.execute(f"ALTER TABLE players ADD COLUMN {name} {definition}")

        db.execute("""
        CREATE TABLE IF NOT EXISTS families (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            third_child_fee INTEGER NOT NULL DEFAULT 4000,
            created_at TEXT
        )
        """)

        family_columns = {
            r["name"] for r in db.execute("PRAGMA table_info(families)")
        }
        if "archived_at" not in family_columns:
            db.execute("ALTER TABLE families ADD COLUMN archived_at TEXT")

        db.execute("""
        CREATE TABLE IF NOT EXISTS family_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL UNIQUE,
            position INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY(family_id) REFERENCES families(id),
            FOREIGN KEY(player_id) REFERENCES players(id),
            UNIQUE(family_id, position)
        )
        """)

        db.execute("""
        CREATE TABLE IF NOT EXISTS family_memberships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            valid_from TEXT NOT NULL,
            valid_to TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(family_id) REFERENCES families(id),
            FOREIGN KEY(player_id) REFERENCES players(id),
            CHECK(valid_to IS NULL OR valid_to >= valid_from)
        )
        """)

        db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_family_memberships_active_player
        ON family_memberships(player_id) WHERE valid_to IS NULL
        """)

        db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_family_memberships_active_position
        ON family_memberships(family_id, position) WHERE valid_to IS NULL
        """)

        db.execute("""
        CREATE INDEX IF NOT EXISTS idx_family_memberships_dates
        ON family_memberships(player_id, valid_from, valid_to)
        """)

        db.execute("""
        CREATE TABLE IF NOT EXISTS family_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            payment_date TEXT NOT NULL,
            description TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(family_id) REFERENCES families(id),
            CHECK(amount > 0)
        )
        """)

        db.execute("""
        CREATE TABLE IF NOT EXISTS family_payment_parts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            family_payment_id INTEGER NOT NULL,
            payment_id INTEGER NOT NULL UNIQUE,
            player_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            FOREIGN KEY(family_payment_id) REFERENCES family_payments(id),
            FOREIGN KEY(payment_id) REFERENCES payments(id),
            FOREIGN KEY(player_id) REFERENCES players(id),
            UNIQUE(family_payment_id, player_id),
            CHECK(amount > 0)
        )
        """)

        db.execute("""
        CREATE INDEX IF NOT EXISTS idx_family_payments_family_date
        ON family_payments(family_id, payment_date, id)
        """)

        db.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            payment_date TEXT NOT NULL,
            description TEXT,
            FOREIGN KEY(player_id) REFERENCES players(id)
        )
        """)

        db.execute("""
        CREATE TABLE IF NOT EXISTS monthly_charges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id INTEGER NOT NULL,
            month TEXT NOT NULL,
            amount INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(player_id, month),
            FOREIGN KEY(player_id) REFERENCES players(id)
        )
        """)

        db.execute("""
        CREATE TABLE IF NOT EXISTS payment_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payment_id INTEGER NOT NULL,
            charge_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            FOREIGN KEY(payment_id) REFERENCES payments(id),
            FOREIGN KEY(charge_id) REFERENCES monthly_charges(id),
            UNIQUE(payment_id, charge_id)
        )
        """)

        db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'viewer')),
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # Kartoteka trenerów – moduł 1.2.0
        db.execute("""
        CREATE TABLE IF NOT EXISTS coaches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            phone TEXT,
            email TEXT,
            photo TEXT,
            hourly_rate INTEGER NOT NULL DEFAULT 0 CHECK(hourly_rate >= 0),
            license_type TEXT NOT NULL DEFAULT 'Brak licencji',
            license_number TEXT,
            license_obtained_date TEXT,
            license_expiry_date TEXT,
            license_file TEXT,
            license_filename TEXT,
            additional_qualifications TEXT,
            additional_info TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT
        )
        """)

        coach_columns = {
            r["name"] for r in db.execute("PRAGMA table_info(coaches)")
        }
        if "last_attendance_group" not in coach_columns:
            db.execute(
                "ALTER TABLE coaches ADD COLUMN last_attendance_group TEXT"
            )

        # Powiązanie trenerów z istniejącymi grupami zawodników.
        db.execute("""
        CREATE TABLE IF NOT EXISTS coach_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            coach_id INTEGER NOT NULL,
            group_name TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(coach_id) REFERENCES coaches(id),
            UNIQUE(coach_id, group_name)
        )
        """)

        db.execute("""
        CREATE INDEX IF NOT EXISTS idx_coaches_active
        ON coaches(active, last_name, first_name)
        """)

        db.execute("""
        CREATE INDEX IF NOT EXISTS idx_coach_groups_group
        ON coach_groups(group_name)
        """)

        # Migracja kont: dodanie roli trenera i powiązania z kartoteką.
        user_columns = {
            r["name"] for r in db.execute("PRAGMA table_info(users)")
        }
        user_sql = db.execute("""
            SELECT sql FROM sqlite_master
            WHERE type='table' AND name='users'
        """).fetchone()["sql"]

        if "trainer" not in user_sql or "coach_id" not in user_columns:
            db.execute("""
                CREATE TABLE users_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin', 'viewer', 'trainer')),
                    coach_id INTEGER UNIQUE,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(coach_id) REFERENCES coaches(id)
                )
            """)
            old_columns = user_columns
            coach_expr = "coach_id" if "coach_id" in old_columns else "NULL"
            db.execute(f"""
                INSERT INTO users_new
                    (id, username, password_hash, role, coach_id, active, created_at)
                SELECT id, username, password_hash, role, {coach_expr}, active, created_at
                FROM users
            """)
            db.execute("DROP TABLE users")
            db.execute("ALTER TABLE users_new RENAME TO users")

        # Jedno przypisanie grupy na zawodnika.
        db.execute("""
            CREATE TABLE IF NOT EXISTS player_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player_id INTEGER NOT NULL,
                group_name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(player_id) REFERENCES players(id),
                UNIQUE(player_id, group_name)
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_player_groups_group
            ON player_groups(group_name)
        """)

        single_group_index = db.execute("""
            SELECT 1 FROM sqlite_master
            WHERE type = 'index'
            AND name = 'idx_player_groups_one_group_per_player'
        """).fetchone()

        if not single_group_index:
            ambiguous = db.execute("""
                SELECT p.id, p.first_name, p.last_name,
                       COUNT(pg.id) AS group_count
                FROM players p
                JOIN player_groups pg ON pg.player_id = p.id
                WHERE p.group_name IS NULL OR TRIM(p.group_name) = ''
                GROUP BY p.id
                HAVING COUNT(pg.id) > 1
            """).fetchall()

            if ambiguous:
                raise RuntimeError(
                    "Migracja grup przerwana: zawodnicy bez grupy "
                    "w players.group_name mają wiele przypisań w player_groups."
                )

            # Jeśli stare pole jest puste, zachowaj istniejące przypisanie.
            db.execute("""
                UPDATE players
                SET group_name = (
                    SELECT pg.group_name
                    FROM player_groups pg
                    WHERE pg.player_id = players.id
                    ORDER BY pg.id
                    LIMIT 1
                )
                WHERE (group_name IS NULL OR TRIM(group_name) = '')
                AND EXISTS (
                    SELECT 1 FROM player_groups pg
                    WHERE pg.player_id = players.id
                )
            """)

            # Pole players.group_name rozstrzyga, którą grupę zachować.
            db.execute("""
                DELETE FROM player_groups
                WHERE NOT EXISTS (
                    SELECT 1 FROM players p
                    WHERE p.id = player_groups.player_id
                    AND TRIM(p.group_name) = TRIM(player_groups.group_name)
                )
            """)

            # Uzupełnij brakujące pojedyncze przypisania.
            db.execute("""
                INSERT OR IGNORE INTO player_groups (player_id, group_name)
                SELECT id, TRIM(group_name)
                FROM players
                WHERE group_name IS NOT NULL AND TRIM(group_name) != ''
            """)

            db.execute("""
                CREATE UNIQUE INDEX idx_player_groups_one_group_per_player
                ON player_groups(player_id)
            """)

        # Harmonogram stałych terminów treningowych grup.
        db.execute("""
            CREATE TABLE IF NOT EXISTS training_schedule (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL,
                weekday INTEGER NOT NULL CHECK(weekday BETWEEN 0 AND 6),
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK(start_time < end_time),
                UNIQUE(group_name, weekday, start_time)
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_training_schedule_group_day
            ON training_schedule(group_name, weekday, start_time)
        """)

        # Konkretne treningi wynikające z harmonogramu.
        db.execute("""
            CREATE TABLE IF NOT EXISTS training_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                schedule_id INTEGER,
                group_name TEXT NOT NULL,
                training_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'scheduled'
                    CHECK(status IN ('scheduled', 'cancelled')),
                created_by_coach_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT,
                CHECK(start_time < end_time),
                UNIQUE(group_name, training_date, start_time),
                FOREIGN KEY(schedule_id)
                    REFERENCES training_schedule(id) ON DELETE SET NULL,
                FOREIGN KEY(created_by_coach_id)
                    REFERENCES coaches(id) ON DELETE SET NULL
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_training_sessions_date_group
            ON training_sessions(training_date, group_name)
        """)

        # Obecność zawodników na konkretnym treningu.
        # is_guest=1 oznacza gościa dopisanego tylko do tego treningu.
        db.execute("""
            CREATE TABLE IF NOT EXISTS training_attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                player_id INTEGER NOT NULL,
                status TEXT NOT NULL
                    CHECK(status IN ('present', 'absent', 'excused')),
                is_guest INTEGER NOT NULL DEFAULT 0
                    CHECK(is_guest IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT,
                UNIQUE(session_id, player_id),
                FOREIGN KEY(session_id)
                    REFERENCES training_sessions(id) ON DELETE CASCADE,
                FOREIGN KEY(player_id)
                    REFERENCES players(id) ON DELETE RESTRICT
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_training_attendance_player
            ON training_attendance(player_id, session_id)
        """)

        # Konfiguracja sezonu i roczników grup treningowych.
        db.execute("""
            CREATE TABLE IF NOT EXISTS age_group_season (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                season_start_year INTEGER NOT NULL,
                season_end_year INTEGER NOT NULL
            )
        """)
        db.execute("""
            INSERT OR IGNORE INTO age_group_season
                (id, season_start_year, season_end_year)
            VALUES (1, 2026, 2027)
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS age_group_ranges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL UNIQUE,
                sport TEXT NOT NULL,
                year_from INTEGER,
                year_to INTEGER,
                sort_order INTEGER NOT NULL DEFAULT 0,
                CHECK (
                    (sport = 'football' AND (year_from IS NOT NULL OR year_to IS NOT NULL))
                    OR
                    (sport = 'volleyball' AND year_from IS NULL AND year_to IS NULL)
                ),
                CHECK (year_from IS NULL OR year_to IS NULL OR year_from <= year_to)
            )
        """)

        if not db.execute(
            "SELECT 1 FROM age_group_ranges LIMIT 1"
        ).fetchone():
            db.executemany("""
                INSERT INTO age_group_ranges
                    (group_name, sport, year_from, year_to, sort_order)
                VALUES (?, ?, ?, ?, ?)
            """, [
                ("Trampkarz", "football", 2012, 2013, 1),
                ("Młodzik", "football", 2014, 2015, 2),
                ("Orlik E1", "football", 2016, 2016, 3),
                ("Orlik E2", "football", 2017, 2017, 4),
                ("Żak", "football", 2018, 2019, 5),
                ("Skrzat", "football", 2020, None, 6),
                ("Siatkówka", "volleyball", None, None, 7),
            ])

        age_ranges_sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='age_group_ranges'"
        ).fetchone()["sql"]

        if "(sport = 'football' AND year_from IS NOT NULL)" in age_ranges_sql:
            db.execute("""
                CREATE TABLE age_group_ranges_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_name TEXT NOT NULL UNIQUE,
                    sport TEXT NOT NULL,
                    year_from INTEGER,
                    year_to INTEGER,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    CHECK (
                        (sport = 'football' AND (year_from IS NOT NULL OR year_to IS NOT NULL))
                        OR
                        (sport = 'volleyball' AND year_from IS NULL AND year_to IS NULL)
                    ),
                    CHECK (year_from IS NULL OR year_to IS NULL OR year_from <= year_to)
                )
            """)
            db.execute("""
                INSERT INTO age_group_ranges_new
                    (id, group_name, sport, year_from, year_to, sort_order)
                SELECT id, group_name, sport, year_from, year_to, sort_order
                FROM age_group_ranges
            """)
            db.execute("DROP TABLE age_group_ranges")
            db.execute("ALTER TABLE age_group_ranges_new RENAME TO age_group_ranges")

        db.execute("""
            INSERT OR IGNORE INTO age_group_ranges
                (group_name, sport, year_from, year_to, sort_order)
            VALUES ('Senior', 'football', NULL, 2010, 0)
        """)

        # Jednorazowe przeniesienie obecnego hasła do konta admin.
        if not db.execute(
            "SELECT id FROM users WHERE username='admin'"
        ).fetchone():
            try:
                with open("/share/password.hash") as password_file:
                    legacy_hash = password_file.read().strip()
                salt, digest = legacy_hash.split(":", 1)
                if len(salt) == 32 and len(digest) == 64:
                    db.execute("""
                        INSERT INTO users (username, password_hash, role)
                        VALUES ('admin', ?, 'admin')
                    """, (legacy_hash,))
            except Exception as e:
                print("Nie udało się przenieść hasła administratora:", repr(e))



        # Dziennik audytowy – historia operacji administratorów
        db.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                user_id INTEGER,
                username TEXT,
                role TEXT,
                action TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id TEXT,
                details TEXT,
                ip_address TEXT,
                endpoint TEXT
            )
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_audit_log_created_at
            ON audit_log(created_at DESC)
        """)

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_audit_log_entity
            ON audit_log(entity_type, entity_id)
        """)

        # Historia wiadomości SMS – niezależna od dziennika audytowego.
        db.execute("""
            CREATE TABLE IF NOT EXISTS sms_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                direction TEXT NOT NULL,
                phone TEXT NOT NULL,
                message TEXT NOT NULL,
                status TEXT NOT NULL,
                gateway_id TEXT,
                source TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                sent_at TEXT
            )
        """)

        sms_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(sms_messages)")
        }
        sms_migrations = {
            "sim_indexes": "TEXT",
            "sim_date": "TEXT",
            "sim_deleted_at": "TEXT",
        }
        for column_name, column_type in sms_migrations.items():
            if column_name not in sms_columns:
                db.execute(
                    f"ALTER TABLE sms_messages ADD COLUMN {column_name} {column_type}"
                )

        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_sms_messages_created
            ON sms_messages(created_at DESC)
        """)

        db.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_sms_messages_gateway_id
            ON sms_messages(gateway_id)
            WHERE gateway_id IS NOT NULL
        """)

        # Jeden automatyczny SMS na numer w danym miesiącu.
        db.execute("""
            CREATE TABLE IF NOT EXISTS sms_monthly_reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month TEXT NOT NULL,
                phone TEXT NOT NULL,
                status TEXT NOT NULL,
                sms_message_id INTEGER,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(month, phone),
                FOREIGN KEY(sms_message_id) REFERENCES sms_messages(id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS sms_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                reminders_enabled INTEGER NOT NULL DEFAULT 0,
                payment_day INTEGER NOT NULL DEFAULT 10,
                reminder_day INTEGER NOT NULL DEFAULT 20
            )
        """)
        db.execute("""
            INSERT OR IGNORE INTO sms_settings
                (id, reminders_enabled, payment_day, reminder_day)
            VALUES (1, 0, 10, 20)
        """)


        db.execute("""
            CREATE TABLE IF NOT EXISTS club_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                created_by TEXT,
                updated_by TEXT
            )
        """)

        # Schemat importu bankowego – bezpieczna inicjalizacja tabel i triggerów.
        bank_schema_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "bank_import_schema.sql"
        )
        with open(bank_schema_path, encoding="utf-8") as schema_file:
            bank_schema_sql = schema_file.read()

        db.executescript("BEGIN;\n" + bank_schema_sql + "\nCOMMIT;")

        # Schemat modułu Dotacje i konkursy.
        grant_schema_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "grant_schema.sql"
        )
        with open(grant_schema_path, encoding="utf-8") as schema_file:
            grant_schema_sql = schema_file.read()

        db.executescript("BEGIN;\n" + grant_schema_sql + "\nCOMMIT;")

        grant_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(grants)")
        }
        if "report_days" not in grant_columns:
            db.execute("ALTER TABLE grants ADD COLUMN report_days INTEGER")
        if "report_days_as_of" not in grant_columns:
            db.execute("ALTER TABLE grants ADD COLUMN report_days_as_of TEXT")
            db.execute("""
                UPDATE grants
                SET report_days_as_of = substr(COALESCE(updated_at, created_at), 1, 10)
                WHERE report_days IS NOT NULL
            """)


def get_sms_group_roster(group_name):
    """Zwraca widoczną listę zawodników i rodziców danej grupy."""
    roster = []

    with connect() as db:
        players = db.execute("""
            SELECT p.id, p.first_name, p.last_name,
                   p.parent_name, p.phone
            FROM players p
            WHERE p.active=1
              AND p.sms_notifications=1
              AND p.phone IS NOT NULL
              AND TRIM(p.phone)<>''
              AND (
                  TRIM(COALESCE(p.group_name,''))=?
                  OR EXISTS (
                      SELECT 1 FROM player_groups pg
                      WHERE pg.player_id=p.id
                        AND TRIM(pg.group_name)=?
                  )
              )
            ORDER BY p.last_name, p.first_name
        """, (group_name, group_name)).fetchall()



    for row in players:
        phone = normalize_sms_phone(row["phone"])
        if not phone:
            continue

        player_name = f'{row["first_name"]} {row["last_name"]}'.strip()
        parent_name = str(row["parent_name"] or "").strip()

        roster.append({
            "token": f'player:{row["id"]}',
            "type": "player",
            "name": parent_name or player_name,
            "detail": (
                f"Zawodnik: {player_name}"
                if parent_name else "Zawodnik / rodzic"
            ),
            "phone": phone,
        })



    return roster


@app.route("/sms/settings", methods=["GET", "POST"])
def sms_settings():
    if session.get("role") != "admin":
        abort(403)

    with connect() as db:
        if request.method == "POST":
            try:
                payment_day = int(request.form.get("payment_day", ""))
                reminder_day = int(request.form.get("reminder_day", ""))
                reminders_enabled = 1 if request.form.get("reminders_enabled") == "1" else 0

                if not 1 <= payment_day <= 31:
                    raise ValueError("Dzień terminu płatności musi być w zakresie 1–31.")
                if not 1 <= reminder_day <= 31:
                    raise ValueError("Dzień przypomnienia musi być w zakresie 1–31.")
                if reminder_day <= payment_day:
                    raise ValueError("Dzień przypomnienia musi być późniejszy niż termin płatności.")

                db.execute("""
                    UPDATE sms_settings
                    SET reminders_enabled=?, payment_day=?, reminder_day=?
                    WHERE id=1
                """, (reminders_enabled, payment_day, reminder_day))
                flash("Ustawienia SMS zostały zapisane.", "success")

            except (ValueError, TypeError) as error:
                flash(str(error), "error")

            return redirect(url_for("sms_settings"))

        settings = db.execute("""
            SELECT reminders_enabled, payment_day, reminder_day
            FROM sms_settings WHERE id=1
        """).fetchone()

    preview_now = datetime.now(ZoneInfo("Europe/Warsaw"))
    preview_month = preview_now.strftime("%Y-%m")
    preview_message = build_monthly_sms_message(preview_month)

    return render_template(
        "sms_settings.html",
        settings=settings,
        preview_message=preview_message
    )



@app.route("/sms/send", methods=["GET", "POST"])
def sms_send():
    if session.get("role") != "admin":
        abort(403)

    with connect() as db:
        groups = db.execute("""
            SELECT group_name FROM (
                SELECT DISTINCT TRIM(group_name) AS group_name
                FROM players
                WHERE active=1 AND group_name IS NOT NULL
                  AND TRIM(group_name)<>''
                UNION
                SELECT DISTINCT TRIM(pg.group_name)
                FROM player_groups pg
                JOIN players p ON p.id=pg.player_id
                WHERE p.active=1
            )
            WHERE group_name IS NOT NULL AND group_name<>''
            ORDER BY group_name
        """).fetchall()

        players = db.execute("""
            SELECT id, first_name, last_name, group_name, phone
            FROM players
            WHERE active=1
              AND sms_notifications=1
              AND phone IS NOT NULL
              AND TRIM(phone)<>''
            ORDER BY group_name, last_name, first_name
        """).fetchall()

        coaches = db.execute("""
            SELECT id, first_name, last_name, phone
            FROM coaches
            WHERE active=1
              AND phone IS NOT NULL
              AND TRIM(phone)<>''
            ORDER BY last_name, first_name
        """).fetchall()

    group_names = [r["group_name"] for r in groups]

    if request.method == "GET":
        group_roster = {
            name: get_sms_group_roster(name)
            for name in group_names
        }
        return render_template(
            "sms_send.html",
            groups=group_names,
            players=players,
            coaches=coaches,
            group_roster=group_roster,
        )

    mode = request.form.get("recipient_mode", "")
    message = request.form.get("message", "").strip()
    group_name = None
    player_ids = []
    coach_ids = []

    if not message:
        flash("Wpisz treść wiadomości SMS.", "error")
        return redirect(url_for("sms_send"))

    if mode == "group":
        group_name = request.form.get("group_name", "").strip()

        if group_name not in group_names:
            flash("Wybierz prawidłową grupę.", "error")
            return redirect(url_for("sms_send"))

        for token in request.form.getlist("group_recipient_ids"):
            if not token.startswith("player:"):
                continue

            value = token.split(":", 1)[1]
            if value.isdigit():
                player_ids.append(int(value))

        player_ids = list(dict.fromkeys(player_ids))

        recipients = get_sms_recipients(
            group_name=group_name,
            player_ids=player_ids,
            include_players=True,
            include_coaches=False,
        )

    elif mode == "players":
        player_ids = request.form.getlist("player_ids")
        recipients = get_sms_recipients(player_ids=player_ids)

    elif mode == "coaches":
        coach_ids = request.form.getlist("coach_ids")
        coach_ids = list(dict.fromkeys(
            int(value) for value in coach_ids if str(value).isdigit()
        ))

        recipients = get_sms_recipients(
            include_players=False,
            include_coaches=True,
            coach_ids=coach_ids,
        )

    else:
        flash("Wybierz grupę, zawodników albo trenerów.", "error")
        return redirect(url_for("sms_send"))

    if not recipients:
        flash("Nie zaznaczono żadnego prawidłowego odbiorcy.", "error")
        return redirect(url_for("sms_send"))

    confirmation_id = secrets.token_urlsafe(24)

    session["sms_confirmation"] = {
        "id": confirmation_id,
        "mode": mode,
        "message": message,
        "group_name": group_name,
        "player_ids": player_ids,
        "coach_ids": coach_ids,
    }

    return render_template(
        "sms_send_preview.html",
        recipients=recipients,
        message=message,
        mode=mode,
        group_name=group_name,
        player_ids=player_ids,
        coach_ids=coach_ids,
        confirmation_id=confirmation_id,
    )



@app.route("/sms/send/confirm", methods=["POST"])
def sms_send_confirm():
    if session.get("role") != "admin":
        abort(403)

    if not SMS_ENABLED:
        flash("Moduł SMS jest wyłączony. Włącz go w konfiguracji dodatku.", "error")
        return redirect(url_for("sms_send"))

    confirmation_id = request.form.get("confirmation_id", "")
    pending = session.pop("sms_confirmation", None)

    if (
        not pending
        or not pending.get("id")
        or not hmac.compare_digest(pending["id"], confirmation_id)
    ):
        abort(400, "Potwierdzenie wysyłki jest nieaktualne. Przygotuj podgląd ponownie.")

    mode = pending["mode"]
    message = pending["message"]
    group_name = pending.get("group_name")
    player_ids = pending.get("player_ids", [])
    coach_ids = pending.get("coach_ids", [])

    if not message:
        abort(400, "Treść SMS jest pusta.")

    if mode == "group" and group_name and player_ids:
        recipients = get_sms_recipients(
            group_name=group_name,
            player_ids=player_ids,
            include_players=True,
            include_coaches=False,
        )
    elif mode == "players" and player_ids:
        recipients = get_sms_recipients(player_ids=player_ids)
    elif mode == "coaches" and coach_ids:
        recipients = get_sms_recipients(
            include_players=False,
            include_coaches=True,
            coach_ids=coach_ids,
        )
    else:
        abort(400, "Nieprawidłowy wybór odbiorców.")

    if not recipients:
        abort(400, "Brak prawidłowych odbiorców.")

    sent = 0
    failed = 0

    for recipient in recipients:
        try:
            send_sms_message(recipient["phone"], message, source="manual")
            sent += 1
        except Exception:
            failed += 1

    flash(
        f"Wysyłka zakończona. Przyjęte przez bramkę: {sent}, błędy: {failed}.",
        "success" if failed == 0 else "warning",
    )
    return redirect(url_for("sms_history"))


@app.route("/sms/retry/<int:message_id>", methods=["POST"])
def sms_retry(message_id):
    if session.get("role") != "admin":
        abort(403)

    if not SMS_ENABLED:
        flash("Moduł SMS jest wyłączony.", "error")
        return redirect(url_for("sms_history"))

    with connect() as db:
        original = db.execute("""
            SELECT id, direction, phone, message, status
            FROM sms_messages
            WHERE id = ?
        """, (message_id,)).fetchone()

        if not original or original["direction"] != "outgoing":
            abort(404)

        if original["status"] != "failed":
            flash("Można ponawiać wyłącznie wiadomości ze statusem Błąd.", "error")
            return redirect(url_for("sms_history"))

        eligible_phones = db.execute("""
            SELECT phone FROM players
            WHERE active = 1 AND sms_notifications = 1
              AND phone IS NOT NULL AND TRIM(phone) <> ''
            UNION
            SELECT phone FROM coaches
            WHERE active = 1
              AND phone IS NOT NULL AND TRIM(phone) <> ''
        """).fetchall()

        eligible = any(
            normalize_sms_phone(row["phone"]) == original["phone"]
            for row in eligible_phones
        )

        if not eligible:
            flash("Brak aktywnego zawodnika z włączonymi powiadomieniami dla tego numeru.", "error")
            return redirect(url_for("sms_history"))

        updated = db.execute("""
            UPDATE sms_messages
            SET status = 'retrying'
            WHERE id = ? AND status = 'failed' AND direction = 'outgoing'
        """, (message_id,))

        if updated.rowcount != 1:
            flash("Ta wiadomość jest już ponawiana lub zmienił się jej status.", "warning")
            return redirect(url_for("sms_history"))

        phone = original["phone"]
        message = original["message"]

    try:
        send_sms_message(phone, message, source=f"retry:{message_id}")
        with connect() as db:
            db.execute("""
                UPDATE sms_messages SET status = 'retried'
                WHERE id = ? AND status = 'retrying'
            """, (message_id,))
        flash("Ponowienie przyjęte przez bramkę SMS.", "success")
    except Exception:
        with connect() as db:
            db.execute("""
                UPDATE sms_messages SET status = 'failed'
                WHERE id = ? AND status = 'retrying'
            """, (message_id,))
        flash("Ponowienie nie powiodło się. Szczegóły zapisano w historii SMS.", "error")

    return redirect(url_for("sms_history"))


@app.route("/sms")
def sms_history():
    def format_sms_datetime(value):
        raw = str(value or "").strip()
        if not raw:
            return "—"
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(
                    tzinfo=ZoneInfo("Europe/Warsaw")
                )
            else:
                parsed = parsed.astimezone(
                    ZoneInfo("Europe/Warsaw")
                )
            return parsed.strftime("%d.%m.%Y %H:%M")
        except (ValueError, TypeError):
            return raw

    def sms_error_summary(value):
        raw = str(value or "").strip()
        if not raw:
            return "—"

        lower = raw.lower()

        cms = re.search(
            r"\+(?:CMS|CME) ERROR:\s*([^\r\n]*)",
            raw,
            re.IGNORECASE
        )

        if cms:
            detail = cms.group(1).strip()
            if "operation not allowed" in detail.lower():
                return "Modem odrzucił wysłanie SMS (operation not allowed)."
            if detail:
                return "Błąd modemu: " + detail[:120]
            return "Modem zgłosił błąd wysyłania SMS."

        if "timed out" in lower or "timeout" in lower:
            return "Przekroczono czas oczekiwania na odpowiedź bramki."

        if "nieprawidlowy utf-8" in lower or "ucs2" in lower:
            return "Wiadomość zawiera nieobsługiwane znaki lub przekracza limit."

        if "wysylanie przerwane" in lower:
            return "Wysyłanie przerwane podczas transmisji części SMS."

        clean = " ".join(raw.split())
        return clean if len(clean) <= 160 else clean[:157] + "..."

    def sms_source_label(value):
        source = str(value or "").strip()
        labels = {
            "gammu_gateway": "Bramka SMS",
            "sms_gateway": "Bramka SMS",
            "manual": "Ręcznie",
            "monthly_reminder": "Przypomnienie o składce",
        }
        if source.startswith("retry:"):
            return "Ponowienie wysyłki"
        return labels.get(source, source or "—")

    if session.get("role") != "admin":
        abort(403)

    page = max(1, request.args.get("page", 1, type=int))
    per_page = 50
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    phone = request.args.get("phone", "").strip()
    status = request.args.get("status", "").strip()
    direction = request.args.get("direction", "").strip()

    conditions = []
    params = []

    for value, expression in (
        (date_from, "date(created_at) >= date(?)"),
        (date_to, "date(created_at) <= date(?)"),
        (phone, "phone LIKE ?"),
        (status, "status = ?"),
        (direction, "direction = ?"),
    ):
        if value:
            conditions.append(expression)
            params.append("%" + value + "%" if expression == "phone LIKE ?" else value)

    where = " WHERE " + " AND ".join(conditions) if conditions else ""

    with connect() as db:
        total = db.execute(
            "SELECT COUNT(*) FROM sms_messages" + where, params
        ).fetchone()[0]

        rows = db.execute(
            "SELECT * FROM sms_messages" + where +
            " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]
        ).fetchall()

        direction_counts = {
            str(item["direction"]): int(item["amount"])
            for item in db.execute("""
                SELECT direction, COUNT(*) AS amount
                FROM sms_messages
                GROUP BY direction
            """).fetchall()
        }
        total_all = sum(direction_counts.values())
        player_contact_rows = db.execute("""
            SELECT phone, parent_name, first_name, last_name
            FROM players
            WHERE phone IS NOT NULL AND TRIM(phone) <> ''
        """).fetchall()

        coach_contact_rows = db.execute("""
            SELECT phone, first_name, last_name
            FROM coaches
            WHERE phone IS NOT NULL AND TRIM(phone) <> ''
        """).fetchall()

    contact_labels = {}

    def add_contact(phone_value, name, detail=""):
        phone_key = (
            normalize_sms_phone(phone_value)
            or normalize_incoming_sms_phone(phone_value)
        )

        if not phone_key or not name:
            return

        item = contact_labels.setdefault(
            phone_key,
            {"names": [], "details": []}
        )

        if name not in item["names"]:
            item["names"].append(name)

        if detail and detail not in item["details"]:
            item["details"].append(detail)

    for item in player_contact_rows:
        player_name = (
            f'{item["first_name"]} {item["last_name"]}'.strip()
        )
        parent_name = str(item["parent_name"] or "").strip()

        add_contact(
            item["phone"],
            parent_name or player_name,
            f"Zawodnik: {player_name}" if parent_name else "",
        )

    for item in coach_contact_rows:
        coach_name = (
            f'{item["first_name"]} {item["last_name"]}'.strip()
        )
        add_contact(
            item["phone"],
            coach_name + " (trener)",
            "Trener",
        )

    def resolve_sms_contact(value):
        key = (
            normalize_sms_phone(value)
            or normalize_incoming_sms_phone(value)
        )
        return contact_labels.get(key) if key else None


    return render_template(
        "sms_history.html",
        rows=rows,
        page=page,
        total=total,
        pages=max(1, (total + per_page - 1) // per_page),
        date_from=date_from,
        date_to=date_to,
        phone=phone,
        status=status,
        direction=direction,
        direction_counts=direction_counts,
        total_all=total_all,
        format_sms_datetime=format_sms_datetime,
        sms_error_summary=sms_error_summary,
        sms_source_label=sms_source_label,
        resolve_sms_contact=resolve_sms_contact,
    )


@app.route("/sms/mark-read/<int:message_id>", methods=["POST"])
def sms_mark_read(message_id):
    if session.get("role") != "admin":
        abort(403)

    with connect() as db:
        result = db.execute("""
            UPDATE sms_messages
            SET status='read'
            WHERE id=?
              AND direction='incoming'
              AND status='received'
        """, (message_id,))

    if result.rowcount:
        flash("Wiadomość SMS oznaczona jako przeczytana.", "success")
    else:
        flash("Wiadomość nie jest już nowa albo nie istnieje.", "warning")

    return redirect(url_for(
        "sms_history",
        page=request.form.get("page", 1, type=int),
        date_from=request.form.get("date_from", ""),
        date_to=request.form.get("date_to", ""),
        phone=request.form.get("phone", ""),
        status=request.form.get("status", ""),
        direction=request.form.get("direction", "incoming"),
    ))


@app.route("/sms/delete-from-sim/<int:message_id>", methods=["POST"])
def sms_delete_from_sim(message_id):
    """Usuwa wskazany SMS z karty SIM, zachowujac historie w bazie."""
    if session.get("role") != "admin":
        abort(403)

    redirect_args = {
        "page": request.form.get("page", 1, type=int),
        "date_from": request.form.get("date_from", ""),
        "date_to": request.form.get("date_to", ""),
        "phone": request.form.get("phone", ""),
        "status": request.form.get("status", ""),
        "direction": request.form.get("direction", "incoming"),
    }

    with connect() as db:
        row = db.execute("""
            SELECT id, direction, phone, message, sim_indexes, sim_date,
                   sim_deleted_at
            FROM sms_messages WHERE id = ?
        """, (message_id,)).fetchone()

    if not row or row["direction"] != "incoming":
        flash("Nie znaleziono odebranej wiadomości SMS.", "error")
        return redirect(url_for("sms_history", **redirect_args))

    if row["sim_deleted_at"]:
        flash("Ta wiadomość została już usunięta z karty SIM. Historia pozostaje w Klub Managerze.", "warning")
        return redirect(url_for("sms_history", **redirect_args))

    try:
        indexes = json.loads(row["sim_indexes"] or "[]")
    except (TypeError, ValueError):
        indexes = []

    if (not isinstance(indexes, list) or not indexes or not row["sim_date"]):
        flash("Brak aktualnych indeksów tej wiadomości na karcie SIM. Wykonaj synchronizację SMS.", "warning")
        return redirect(url_for("sms_history", **redirect_args))

    try:
        response = sms_gateway_request(
            "POST",
            "/sms/delete",
            {
                "number": row["phone"],
                "date": row["sim_date"],
                "text": row["message"],
                "indexes": indexes,
            },
        )

        if not isinstance(response, dict):
            raise RuntimeError("Bramka zwróciła nieprawidłową odpowiedź usuwania.")

        result_status = str(response.get("status") or "").lower()
        deleted_count = int(response.get("deleted") or 0)
        now = datetime.now(ZoneInfo("Europe/Warsaw")).isoformat(timespec="seconds")

        if result_status == "success" and deleted_count == len(indexes):
            with connect() as db:
                db.execute("""
                    UPDATE sms_messages
                    SET sim_indexes = NULL, sim_deleted_at = ?
                    WHERE id = ?
                """, (now, message_id))
            flash("Wiadomość została usunięta z karty SIM. Historia pozostaje w Klub Managerze.", "success")

        elif result_status == "partial":
            with connect() as db:
                db.execute("""
                    UPDATE sms_messages
                    SET sim_indexes = NULL, sim_deleted_at = ?
                    WHERE id = ?
                """, ("PARTIAL:" + now, message_id))
            flash(
                f"Usuwanie częściowe: usunięto {deleted_count} z {len(indexes)} segmentów. Niektóre segmenty mogą nadal znajdować się na karcie SIM. Historia została zachowana.",
                "warning",
            )

        else:
            detail = str(response.get("message") or "Bramka nie potwierdziła usunięcia.")
            flash(detail[:300], "error")

    except Exception as exc:
        flash("Nie udało się usunąć SMS z karty SIM: " + str(exc)[:250], "error")

    return redirect(url_for("sms_history", **redirect_args))



AUDIT_FIELD_LABELS = {
    "username": "Konto użytkownika",
    "reason": "Powód",
    "player": "Zawodnik",
    "player_id": "ID zawodnika",
    "first_name": "Imię",
    "last_name": "Nazwisko",
    "birth_date": "Data urodzenia",
    "pzpn_number": "Numer PZPN",
    "pzpn_registration_date": "Data rejestracji PZPN",
    "group": "Grupa",
    "group_before": "Grupa przed zmianą",
    "group_after": "Grupa po zmianie",
    "parent_name": "Rodzic / opiekun",
    "phone": "Telefon",
    "email": "E-mail",
    "monthly_fee": "Miesięczna składka",
    "fee_exempt": "Zwolnienie ze składki",
    "fee_exempt_type": "Rodzaj zwolnienia",
    "fee_exempt_until": "Zwolnienie do",
    "fee_exempt_reason": "Powód zwolnienia",
    "sms_notifications": "Powiadomienia SMS",
    "amount": "Kwota",
    "payment_date": "Data wpłaty",
    "family": "Rodzina",
    "family_id": "ID rodziny",
    "name": "Nazwa",
    "third_child_fee": "Składka za trzecie dziecko",
    "effective_from": "Obowiązuje od",
    "parts": "Podział wpłaty",
    "payment_id": "ID wpłaty",
    "position": "Pozycja",
    "matched_by": "Sposób dopasowania",
    "personal_data_updated": "Zaktualizowano dane osobowe",
    "active_before": "Aktywność przed zmianą",
    "active_after": "Aktywność po zmianie",
    "archived_at_before": "Archiwizacja przed zmianą",
    "archived_at_after": "Archiwizacja po zmianie",
    "signed_before": "Umowa podpisana wcześniej",
    "signed_after": "Umowa podpisana po zmianie",
    "document_before": "Dokument wcześniej",
    "document_after": "Dokument po zmianie",
    "file_added_or_replaced": "Dodano lub zastąpiono plik",
    "fee_exempt_until": "Zwolnienie do",
    "before": "Przed zmianą",
    "after": "Po zmianie",
}

def audit_detail_lines(value, prefix=""):
    lines = []
    if isinstance(value, dict):
        for key, item in value.items():
            label = AUDIT_FIELD_LABELS.get(key, key.replace("_", " ").capitalize())
            if key == "before":
                label = "Przed zmianą"
            elif key == "after":
                label = "Po zmianie"
            child_prefix = f"{prefix} · {label}" if prefix else label
            if isinstance(item, (dict, list)):
                lines.extend(audit_detail_lines(item, child_prefix))
            else:
                lines.append((child_prefix, audit_detail_value(key, item)))
    elif isinstance(value, list):
        for index, item in enumerate(value, 1):
            child_prefix = f"{prefix} · Pozycja {index}"
            if isinstance(item, (dict, list)):
                lines.extend(audit_detail_lines(item, child_prefix))
            else:
                lines.append((child_prefix, audit_detail_value("", item)))
    else:
        lines.append((prefix or "Informacja", audit_detail_value("", value)))
    return lines

def audit_detail_value(key, value):
    if value is None or value == "":
        return "—"
    if key in ("amount", "monthly_fee", "third_child_fee"):
        try:
            amount = Decimal(str(value)) / Decimal("100")
            return f"{amount:,.2f} zł".replace(",", "X").replace(".", ",").replace("X", " ")
        except Exception:
            pass
    if isinstance(value, bool):
        return "Tak" if value else "Nie"
    if key in ("active_before", "active_after") and value in (0, 1):
        return "Tak" if value else "Nie"
    return str(value)


@app.route("/admin/audit-log")
def admin_audit_log():
    if session.get("role") != "admin":
        abort(403)

    page = max(1, request.args.get("page", 1, type=int))
    per_page = 50
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    username = request.args.get("username", "").strip()
    action = request.args.get("action", "").strip()
    entity_type = request.args.get("entity_type", "").strip()

    conditions = []
    params = []

    for field, value, expression in (
        ("date_from", date_from, "date(created_at) >= date(?)"),
        ("date_to", date_to, "date(created_at) <= date(?)"),
        ("username", username, "username LIKE ?"),
        ("action", action, "action = ?"),
        ("entity_type", entity_type, "entity_type = ?"),
    ):
        if value:
            conditions.append(expression)
            params.append("%" + value + "%" if field == "username" else value)

    where = " WHERE " + " AND ".join(conditions) if conditions else ""

    with connect() as db:
        total = db.execute(
            "SELECT COUNT(*) FROM audit_log" + where, params
        ).fetchone()[0]

        rows = db.execute(
            "SELECT * FROM audit_log" + where +
            " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]
        ).fetchall()

        actions = db.execute(
            "SELECT DISTINCT action FROM audit_log ORDER BY action"
        ).fetchall()
        entity_types = db.execute(
            "SELECT DISTINCT entity_type FROM audit_log ORDER BY entity_type"
        ).fetchall()

    audit_rows = []
    for row in rows:
        try:
            details = json.loads(row["details"]) if row["details"] else None
        except (TypeError, ValueError):
            details = None
        audit_rows.append({
            "row": row,
            "details": audit_detail_lines(details) if details is not None else [],
            "has_details": details is not None,
        })

    return render_template(
        "audit_log.html",
        rows=audit_rows,
        page=page,
        total=total,
        pages=max(1, (total + per_page - 1) // per_page),
        date_from=date_from,
        date_to=date_to,
        username=username,
        action=action,
        entity_type=entity_type,
        actions=[r[0] for r in actions],
        entity_types=[r[0] for r in entity_types],
    )



@app.route("/admin/bank-import", methods=["GET", "POST"])
def bank_import():
    if session.get("role") != "admin":
        abort(403)

    from bank_import_csv import parse_bank_csv
    from bank_dedup import transaction_fingerprint
    from bank_matcher import match_transaction

    if request.method == "POST":
        uploaded = request.files.get("statement")
        if not uploaded or not uploaded.filename:
            flash("Wybierz plik CSV do importu.", "error")
            return redirect(url_for("bank_import"))

        # Oryginalną nazwę zachowujemy w historii; nigdy nie używamy
        # jej jako ścieżki zapisu na dysku.
        original_filename = uploaded.filename.strip()
        if (
            not original_filename
            or not original_filename.lower().endswith(".csv")
            or "/" in original_filename
            or "\\" in original_filename
            or any(ord(char) < 32 for char in original_filename)
        ):
            flash("Wybierz prawidłowy plik CSV.", "error")
            return redirect(url_for("bank_import"))

        content = uploaded.read()
        if not content:
            flash("Wybrany plik jest pusty.", "error")
            return redirect(url_for("bank_import"))
        if len(content) > 10 * 1024 * 1024:
            flash("Plik przekracza limit 10 MB.", "error")
            return redirect(url_for("bank_import"))

        file_sha256 = hashlib.sha256(content).hexdigest()

        with connect() as db:
            existing = db.execute(
                "SELECT id FROM bank_imports WHERE file_sha256=?",
                (file_sha256,)
            ).fetchone()

        if existing:
            flash(
                f"Ten plik został już zaimportowany (import #{existing['id']}).",
                "error"
            )
            return redirect(url_for("bank_import"))

        stored_filename = f"{uuid.uuid4().hex}.csv"
        stored_path = os.path.join(BANK_IMPORTS, stored_filename)

        try:
            with open(stored_path, "xb") as target:
                target.write(content)

            parsed = parse_bank_csv(stored_path)

            if (
                not parsed["transactions"]
                and not parsed["duplicates"]
                and not parsed["errors"]
            ):
                raise ValueError("Plik nie zawiera żadnych wierszy transakcji.")

            records = [
                (line, transaction, None)
                for line, transaction in parsed["transaction_lines"]
            ]
            records.extend(
                (
                    item["line"],
                    item["transaction"],
                    item["duplicate_of_line"]
                )
                for item in parsed["duplicates"]
            )
            records.sort(key=lambda item: item[0])

            with connect() as db:
                db.execute("BEGIN")

                # Ponowna kontrola SHA-256 wewnątrz transakcji.
                existing = db.execute(
                    "SELECT id FROM bank_imports WHERE file_sha256=?",
                    (file_sha256,)
                ).fetchone()
                if existing:
                    raise ValueError(
                        f"Ten plik jest już w bazie (import #{existing['id']})."
                    )

                players = [
                    dict(row) for row in db.execute("""
                        SELECT id, first_name, last_name, parent_name
                        FROM players
                        WHERE active=1
                        ORDER BY last_name, first_name
                    """).fetchall()
                ]

                cursor = db.execute("""
                    INSERT INTO bank_imports (
                        filename, file_path, file_sha256,
                        source_format, imported_by, status,
                        transaction_count
                    )
                    VALUES (?, ?, ?, 'csv', ?, 'imported', ?)
                """, (
                    original_filename,
                    stored_filename,
                    file_sha256,
                    session.get("user_id"),
                    len(records)
                ))
                import_id = cursor.lastrowid

                line_to_id = {}
                saved_count = 0
                duplicate_count = 0
                possible_duplicate_count = 0

                for line, transaction, duplicate_line in records:
                    fingerprint = transaction_fingerprint(transaction)
                    bank_id = transaction["transaction_id"]

                    previous = db.execute("""
                        SELECT id
                        FROM bank_transactions
                        WHERE bank_transaction_id=?
                          AND review_status <> 'duplicate'
                        ORDER BY id
                        LIMIT 1
                    """, (bank_id,)).fetchone()

                    duplicate_of_id = None
                    if duplicate_line is not None:
                        duplicate_of_id = line_to_id.get(duplicate_line)
                        if duplicate_of_id is None:
                            raise ValueError(
                                f"Nie znaleziono pierwszego wiersza "
                                f"duplikatu (wiersz {line})."
                            )
                    elif previous:
                        duplicate_of_id = previous["id"]

                    match = match_transaction(transaction, players)
                    candidates = match.get("candidates", [])
                    suggested_player_id = None
                    if match.get("status") == "pewne" and candidates:
                        suggested_player_id = candidates[0]["player_id"]

                    if duplicate_of_id is not None:
                        review_status = "duplicate"
                        duplicate_count += 1
                    else:
                        review_status = "pending"
                        possible = db.execute("""
                            SELECT id FROM bank_transactions
                            WHERE fingerprint=?
                            LIMIT 1
                        """, (fingerprint,)).fetchone()
                        if possible:
                            possible_duplicate_count += 1

                    cursor = db.execute("""
                        INSERT INTO bank_transactions (
                            import_id, row_number, bank_transaction_id,
                            fingerprint, payment_date, amount,
                            sender_name, sender_account, title,
                            suggested_player_id, review_status,
                            posting_status, duplicate_of_transaction_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                ?, 'not_posted', ?)
                    """, (
                        import_id,
                        line,
                        bank_id,
                        fingerprint,
                        transaction["date"],
                        transaction["amount_grosze"],
                        transaction["sender_name"],
                        transaction["sender_account"],
                        transaction["title"],
                        suggested_player_id,
                        review_status,
                        duplicate_of_id
                    ))

                    line_to_id[line] = cursor.lastrowid
                    saved_count += 1

                for error in parsed["errors"]:
                    db.execute("""
                        INSERT INTO bank_import_errors (
                            import_id, row_number, error_message, raw_data
                        )
                        VALUES (?, ?, ?, ?)
                    """, (
                        import_id,
                        error["line"],
                        error["message"],
                        json.dumps(
                            error.get("raw_data", {}),
                            ensure_ascii=False
                        )
                    ))

                audit_log(
                    db,
                    "bank_import_create",
                    "bank_import",
                    import_id,
                    {
                        "filename": original_filename,
                        "transaction_count": saved_count,
                        "duplicate_count": duplicate_count,
                        "possible_duplicate_count": possible_duplicate_count,
                        "parser_errors": len(parsed["errors"]),
                        "sha256": file_sha256
                    }
                )

            message = (
                f"Import #{import_id} zapisany. "
                f"Transakcje: {saved_count}, duplikaty: {duplicate_count}."
            )
            if parsed["errors"]:
                message += (
                    f" Błędne wiersze pominięte w bazie: "
                    f"{len(parsed['errors'])} — oryginalny plik zachowano."
                )
            if possible_duplicate_count:
                message += (
                    f" Możliwe powtórzenia do ręcznej kontroli: "
                    f"{possible_duplicate_count}."
                )

            flash(message, "success")
            return redirect(url_for("bank_import"))

        except Exception as exc:
            # Nie usuwamy przesłanego wyciągu nawet wtedy, gdy import
            # nie powiedzie się. Oryginał może być potrzebny do analizy.
            flash(
                f"Import nie został zapisany: {exc} "
                f"Plik źródłowy zachowano w katalogu importów.",
                "error"
            )
            return redirect(url_for("bank_import"))

    with connect() as db:
        imports = db.execute("""
            SELECT bi.id, bi.filename, bi.imported_at,
                   bi.status, bi.transaction_count,
                   u.username AS imported_by_name,
                   COUNT(bt.id) AS saved_count,
                   SUM(CASE WHEN bt.review_status='duplicate'
                            THEN 1 ELSE 0 END) AS duplicate_count,
                   SUM(CASE WHEN bt.review_status='pending'
                            THEN 1 ELSE 0 END) AS pending_count,
                   (
                       SELECT COUNT(*)
                       FROM bank_import_errors bie
                       WHERE bie.import_id=bi.id
                   ) AS error_count
            FROM bank_imports bi
            LEFT JOIN users u ON u.id=bi.imported_by
            LEFT JOIN bank_transactions bt ON bt.import_id=bi.id
            GROUP BY bi.id
            ORDER BY bi.imported_at DESC, bi.id DESC
            LIMIT 100
        """).fetchall()

    return render_template("bank_import.html", imports=imports)


@app.route("/admin/bank-import/<int:import_id>")
def bank_import_detail(import_id):
    if session.get("role") != "admin":
        abort(403)

    with connect() as db:
        bank_import = db.execute("""
            SELECT bi.*, u.username AS imported_by_name
            FROM bank_imports bi
            LEFT JOIN users u ON u.id=bi.imported_by
            WHERE bi.id=?
        """, (import_id,)).fetchone()

        if not bank_import:
            abort(404)

        transactions = db.execute("""
            SELECT bt.*,
                   COALESCE(sp.first_name || ' ' || sp.last_name, sf.name)
                       AS suggested_match_name,
                   COALESCE(cp.first_name || ' ' || cp.last_name, cf.name)
                       AS selected_match_name,
                   original.row_number AS original_row_number
            FROM bank_transactions bt
            LEFT JOIN players sp ON sp.id=bt.suggested_player_id
            LEFT JOIN families sf ON sf.id=bt.suggested_family_id
            LEFT JOIN players cp ON cp.id=bt.selected_player_id
            LEFT JOIN families cf ON cf.id=bt.selected_family_id
            LEFT JOIN bank_transactions original
                ON original.id=bt.duplicate_of_transaction_id
            WHERE bt.import_id=?
            ORDER BY bt.row_number
        """, (import_id,)).fetchall()

        errors = db.execute("""
            SELECT row_number, error_message, raw_data
            FROM bank_import_errors
            WHERE import_id=?
            ORDER BY row_number
        """, (import_id,)).fetchall()

    return render_template(
        "bank_import_detail.html",
        bank_import=bank_import,
        transactions=transactions,
        errors=errors
    )


@app.before_request
def csrf_check():
    if request.method == "POST":
        token = session.get("_csrf")
        submitted = request.form.get("_csrf", "")
        if not token or not hmac.compare_digest(token, submitted):
            abort(400, "Nieprawidłowy token formularza. Odśwież stronę.")

VIEWER_ENDPOINTS = {
    "dashboard",
    "monthly_report",
    "unpaid_fees",
    "families",
    "players",
    "player_detail",
    "photo",
    "coaches",
    "coach_detail",
    "coach_photo",
    "logout",
    "club_notes",
    "club_note_edit",
    "club_note_add",
    "club_note_toggle",
    "club_note_delete",
    "grants_list",
    "grant_detail",
}

TRAINER_ENDPOINTS = {
    "trainer_dashboard",
    "trainer_schedule",
    "trainer_attendance",
    "trainer_attendance_report",
    "logout",
    "club_notes",
    "club_note_edit",
    "club_note_add",
    "club_note_toggle",
    "club_note_delete",
}


@app.before_request
def require_login():
    if request.endpoint in ("login", "static"):
        return

    if not session.get("authenticated"):
        return redirect(url_for("login"))

    role = session.get("role")

    if role == "admin":
        return

    if role == "trainer":
        if not session.get("coach_id"):
            session.clear()
            return redirect(url_for("login"))

        if request.endpoint not in TRAINER_ENDPOINTS:
            abort(403)

        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.endpoint not in (
                "logout",
                "trainer_schedule",
                "trainer_attendance",
                "club_note_add",
                "club_note_edit",
                "club_note_toggle",
                "club_note_delete",
            ):
                abort(403)

        return

    if role != "viewer":
        session.clear()
        abort(403)

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.endpoint not in (
            "logout",
            "club_note_add",
            "club_note_edit",
            "club_note_toggle",
            "club_note_delete",
        ):
            abort(403)

    if request.endpoint not in VIEWER_ENDPOINTS:
        abort(403)


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("authenticated") and session.get("role"):
        if session.get("role") == "trainer":
            if session.get("coach_id"):
                return redirect(url_for("trainer_dashboard"))
            session.clear()
        else:
            return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        init_db()

        with connect() as db:
            user = db.execute("""
                SELECT u.id, u.username, u.password_hash,
                       u.role, u.coach_id,
                       c.active AS coach_active
                FROM users u
                LEFT JOIN coaches c ON c.id = u.coach_id
                WHERE u.username = ? AND u.active = 1
            """, (username,)).fetchone()

        authenticated_user = False

        if user:
            try:
                salt, expected = user["password_hash"].split(":", 1)
                actual = hashlib.pbkdf2_hmac(
                    "sha256", password.encode(), salt.encode(), 300000
                ).hex()
                authenticated_user = hmac.compare_digest(actual, expected)
            except Exception:
                authenticated_user = False

        if authenticated_user:
            if user["role"] == "trainer":
                if not user["coach_id"] or user["coach_active"] != 1:
                    with connect() as db:
                        audit_log(
                            db, "login_failed", "user", user["id"],
                            {"username": username, "reason": "inactive_coach"}
                        )
                    flash(
                        "Konto trenera nie ma przypisanej aktywnej kartoteki.",
                        "error"
                    )
                    return render_template("login.html")

            session.clear()
            session["authenticated"] = True
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]

            if user["role"] == "trainer":
                session["coach_id"] = user["coach_id"]

            session["_csrf"] = secrets.token_urlsafe(32)

            with connect() as db:
                audit_log(
                    db, "login_success", "user", user["id"],
                    {"username": user["username"]}
                )

            if user["role"] == "trainer":
                return redirect(url_for("trainer_dashboard"))

            return redirect(url_for("dashboard"))

        with connect() as db:
            audit_log(
                db, "login_failed", "user", None,
                {"username": username}
            )

        flash("Nieprawidłowy login lub hasło.", "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    with connect() as db:
        audit_log(
            db,
            "logout",
            "user",
            session.get("user_id"),
            {"username": session.get("username")}
        )

    session.clear()
    return redirect(url_for("login"))


@app.context_processor
def common():
    session.setdefault("_csrf", secrets.token_urlsafe(32))

    new_sms_count = 0
    if session.get("role") == "admin":
        try:
            with connect() as db:
                new_sms_count = db.execute("""
                    SELECT COUNT(*) FROM sms_messages
                    WHERE direction='incoming' AND status='received'
                """).fetchone()[0]
        except sqlite3.Error:
            pass

    group_labels = {}
    try:
        with connect() as db:
            rows = db.execute("""
                SELECT group_name, sport, year_from, year_to
                FROM age_group_ranges
            """).fetchall()

        for row in rows:
            name = row["group_name"]

            if row["sport"] == "volleyball":
                group_labels[name] = name
            elif row["year_from"] is None and row["year_to"] is not None:
                group_labels[name] = f"{name} ({row['year_to']} i starsi)"
            elif row["year_to"] is None and row["year_from"] is not None:
                group_labels[name] = f"{name} ({row['year_from']}+)"
            elif row["year_from"] == row["year_to"]:
                group_labels[name] = f"{name} ({row['year_from']})"
            elif row["year_from"] is not None and row["year_to"] is not None:
                group_labels[name] = f"{name} ({row['year_from']}–{row['year_to']})"
            else:
                group_labels[name] = name
    except sqlite3.Error:
        pass

    return {
        "csrf_token": session["_csrf"],
        "is_admin": session.get("role") == "admin",
        "group_labels": group_labels,
        "new_sms_count": new_sms_count,
    }


@app.template_filter("group_label")
@pass_context
def group_label(context, value):
    if not value:
        return value or "—"

    labels = context.get("group_labels", {})

    if value in labels:
        return labels[value]

    if isinstance(value, str) and ", " in value:
        return ", ".join(
            labels.get(group.strip(), group.strip())
            for group in value.split(", ")
        )

    return value

@app.route("/users", methods=["GET", "POST"])
def users():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "")
        coach_value = request.form.get("coach_id", "").strip()

        coach_id = None

        if not (3 <= len(username) <= 32) or not all(
            c.isalnum() or c in "._-" for c in username
        ):
            flash("Login musi mieć 3–32 znaki: litery, cyfry, kropka, myślnik lub podkreślenie.", "error")
        elif len(password) < 8:
            flash("Hasło musi mieć co najmniej 8 znaków.", "error")
        elif role not in ("admin", "viewer", "trainer"):
            flash("Nieprawidłowa rola konta.", "error")
        else:
            try:
                with connect() as db:
                    if role == "trainer":
                        if not coach_value:
                            raise ValueError("Wybierz kartotekę trenera.")

                        try:
                            coach_id = int(coach_value)
                        except ValueError:
                            raise ValueError("Nieprawidłowa kartoteka trenera.")

                        coach = db.execute("""
                            SELECT id FROM coaches
                            WHERE id = ? AND active = 1
                        """, (coach_id,)).fetchone()

                        if not coach:
                            raise ValueError("Wybrany trener nie istnieje lub jest nieaktywny.")

                        linked = db.execute("""
                            SELECT id FROM users WHERE coach_id = ?
                        """, (coach_id,)).fetchone()

                        if linked:
                            raise ValueError("Ten trener ma już przypisane konto.")
                    else:
                        coach_id = None

                    salt = secrets.token_hex(16)
                    digest = hashlib.pbkdf2_hmac(
                        "sha256", password.encode(), salt.encode(), 300000
                    ).hex()

                    db.execute("""
                        INSERT INTO users
                            (username, password_hash, role, coach_id)
                        VALUES (?, ?, ?, ?)
                    """, (username, salt + ":" + digest, role, coach_id))

                flash("Konto zostało utworzone.", "success")

            except ValueError as e:
                flash(str(e), "error")
            except sqlite3.IntegrityError:
                flash("Login lub kartoteka trenera są już przypisane do innego konta.", "error")

        return redirect(url_for("users"))

    with connect() as db:
        accounts = db.execute("""
            SELECT u.id, u.username, u.role, u.coach_id,
                   u.active, u.created_at,
                   CASE
                       WHEN c.id IS NOT NULL
                       THEN c.first_name || ' ' || c.last_name
                       ELSE NULL
                   END AS coach_name
            FROM users u
            LEFT JOIN coaches c ON c.id = u.coach_id
            ORDER BY u.username
        """).fetchall()

        available_coaches = db.execute("""
            SELECT c.id, c.first_name, c.last_name
            FROM coaches c
            WHERE c.active = 1
              AND NOT EXISTS (
                  SELECT 1 FROM users u WHERE u.coach_id = c.id
              )
            ORDER BY c.last_name, c.first_name
        """).fetchall()

    return render_template(
        "users.html",
        accounts=accounts,
        available_coaches=available_coaches
    )


@app.route("/users/<int:user_id>/password", methods=["POST"])
def user_password(user_id):
    password = request.form.get("password", "")

    if len(password) < 8:
        flash("Hasło musi mieć co najmniej 8 znaków.", "error")
        return redirect(url_for("users"))

    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 300000
    ).hex()

    with connect() as db:
        result = db.execute("""
            UPDATE users SET password_hash = ? WHERE id = ?
        """, (salt + ":" + digest, user_id))

    if result.rowcount:
        flash("Hasło zostało zmienione.", "success")
    else:
        flash("Nie znaleziono konta.", "error")

    return redirect(url_for("users"))


@app.route("/users/<int:user_id>/toggle", methods=["POST"])
def user_toggle(user_id):
    if user_id == session.get("user_id"):
        flash("Nie możesz zablokować własnego konta.", "error")
        return redirect(url_for("users"))

    with connect() as db:
        target = db.execute(
            "SELECT id, role, active FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()

        if not target:
            flash("Nie znaleziono konta.", "error")
        elif target["role"] == "admin" and target["active"]:
            active_admins = db.execute("""
                SELECT COUNT(*) FROM users
                WHERE role = 'admin' AND active = 1
            """).fetchone()[0]

            if active_admins <= 1:
                flash("Nie można zablokować ostatniego aktywnego administratora.", "error")
            else:
                db.execute(
                    "UPDATE users SET active = 0 WHERE id = ?",
                    (user_id,)
                )
                flash("Konto administratora zostało zablokowane.", "success")
        else:
            new_status = 0 if target["active"] else 1
            db.execute(
                "UPDATE users SET active = ? WHERE id = ?",
                (new_status, user_id)
            )
            flash("Status konta został zmieniony.", "success")

    return redirect(url_for("users"))


@app.template_filter("money")
def money(value):
    return f"{(value or 0) / 100:.2f} zł".replace(".", ",")

def save_photo(file):
    if not file or not file.filename:
        return None

    filename = secure_filename(file.filename)
    ext = os.path.splitext(filename)[1].lower()

    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        raise ValueError("Dozwolone zdjęcia: JPG, PNG i WEBP.")

    header = file.stream.read(12)
    file.stream.seek(0)

    valid = (
        header.startswith(b"\xff\xd8\xff")
        or header.startswith(b"\x89PNG\r\n\x1a\n")
        or (header.startswith(b"RIFF") and header[8:12] == b"WEBP")
    )
    if not valid:
        raise ValueError("Plik nie jest prawidłowym zdjęciem.")

    new_name = uuid.uuid4().hex + ext
    file.save(os.path.join(PHOTOS, new_name))
    return new_name

def save_grant_document(file, document_type):
    """Bezpieczny zapis dokumentów modułu Dotacje i konkursy."""
    if not file or not file.filename:
        return None

    directories = {
        "invoice": GRANT_INVOICES,
        "report": GRANT_REPORTS,
        "attachment": GRANT_ATTACHMENTS,
        "proof": GRANT_PROOFS,
    }

    if document_type not in directories:
        raise ValueError("Nieprawidłowy rodzaj dokumentu.")

    original = secure_filename(file.filename)
    ext = os.path.splitext(original)[1].lower()

    if ext not in (".pdf", ".jpg", ".jpeg", ".png"):
        raise ValueError("Dokument musi być plikiem PDF, JPG lub PNG.")

    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)

    if size <= 0 or size > 10 * 1024 * 1024:
        raise ValueError("Dokument musi mieć maksymalnie 10 MB.")

    header = file.stream.read(12)
    file.stream.seek(0)

    valid = (
        (ext == ".pdf" and header.startswith(b"%PDF-"))
        or (ext in (".jpg", ".jpeg") and header.startswith(bytes([255, 216, 255])))
        or (ext == ".png" and header.startswith(bytes([137, 80, 78, 71, 13, 10, 26, 10])))
    )

    if not valid:
        raise ValueError("Zawartość pliku nie odpowiada jego formatowi.")

    directory = directories[document_type]
    os.makedirs(directory, exist_ok=True)

    new_name = uuid.uuid4().hex + ext
    file.save(os.path.join(directory, new_name))

    return new_name, original or ("dokument" + ext)


def save_contract(file):
    if not file or not file.filename:
        return None

    original = secure_filename(file.filename)
    ext = os.path.splitext(original)[1].lower()

    if ext not in (".pdf", ".jpg", ".jpeg", ".png"):
        raise ValueError("Umowa musi być plikiem PDF, JPG lub PNG.")

    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)

    if size <= 0 or size > 10 * 1024 * 1024:
        raise ValueError("Umowa musi mieć maksymalnie 10 MB.")

    header = file.stream.read(12)
    file.stream.seek(0)

    valid = (
        (ext == ".pdf" and header.startswith(b"%PDF-"))
        or (ext in (".jpg", ".jpeg") and header.startswith(b"\\xff\\xd8\\xff"))
        or (ext == ".png" and header.startswith(b"\\x89PNG\\r\\n\\x1a\\n"))
    )

    if not valid:
        raise ValueError("Zawartość pliku nie odpowiada jego formatowi.")

    os.makedirs(CONTRACTS, exist_ok=True)
    new_name = uuid.uuid4().hex + ext
    file.save(os.path.join(CONTRACTS, new_name))

    return new_name, original or ("umowa" + ext)



def save_coach_photo(file):
    if not file or not file.filename:
        return None

    filename = secure_filename(file.filename)
    ext = os.path.splitext(filename)[1].lower()

    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        raise ValueError("Zdjęcie trenera musi być JPG, PNG lub WEBP.")

    header = file.stream.read(12)
    file.stream.seek(0)

    valid = (
        header.startswith(bytes([255, 216, 255]))
        or header.startswith(bytes([137, 80, 78, 71, 13, 10, 26, 10]))
        or (header.startswith(b"RIFF") and header[8:12] == b"WEBP")
    )

    if not valid:
        raise ValueError("Plik nie jest prawidłowym zdjęciem.")

    os.makedirs(COACH_PHOTOS, exist_ok=True)
    new_name = uuid.uuid4().hex + ext
    file.save(os.path.join(COACH_PHOTOS, new_name))
    return new_name


def save_coach_license(file):
    if not file or not file.filename:
        return None

    original = secure_filename(file.filename)
    ext = os.path.splitext(original)[1].lower()

    if ext not in (".pdf", ".jpg", ".jpeg", ".png"):
        raise ValueError("Licencja musi być plikiem PDF, JPG lub PNG.")

    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)

    if size <= 0 or size > 10 * 1024 * 1024:
        raise ValueError("Dokument licencji musi mieć maksymalnie 10 MB.")

    header = file.stream.read(12)
    file.stream.seek(0)

    valid = (
        (ext == ".pdf" and header.startswith(b"%PDF-"))
        or (ext in (".jpg", ".jpeg") and header.startswith(bytes([255, 216, 255])))
        or (ext == ".png" and header.startswith(bytes([137, 80, 78, 71, 13, 10, 26, 10])))
    )

    if not valid:
        raise ValueError("Zawartość pliku nie odpowiada jego formatowi.")

    os.makedirs(COACH_LICENSES, exist_ok=True)
    new_name = uuid.uuid4().hex + ext
    file.save(os.path.join(COACH_LICENSES, new_name))

    return new_name, original or ("licencja" + ext)


def get_player(player_id):
    with connect() as db:
        player = db.execute(
            "SELECT * FROM players WHERE id=?", (player_id,)
        ).fetchone()
    if not player:
        abort(404)
    return player


def get_coach(coach_id):
    with connect() as db:
        coach = db.execute(
            "SELECT * FROM coaches WHERE id=?", (coach_id,)
        ).fetchone()
    if not coach:
        abort(404)
    return coach


def ensure_monthly_charge(db, player_id, month):
    """Bezpiecznie tworzy lub aktualizuje naliczenie według aktualnej stawki."""
    # Nie tworzymy ani nie modyfikujemy wakacyjnych naliczeń.
    if month[5:7] in ("07", "08"):
        return

    fee = monthly_fee_for(db, player_id, month)

    existing = db.execute("""
        SELECT id, amount FROM monthly_charges
        WHERE player_id=? AND month=?
    """, (player_id, month)).fetchone()

    if existing is None:
        if fee > 0:
            db.execute("""
                INSERT INTO monthly_charges (player_id, month, amount)
                VALUES (?, ?, ?)
            """, (player_id, month, fee))
        return

    # Nie zmieniamy historycznych naliczeń.
    if month < datetime.now().strftime("%Y-%m"):
        return

    allocated = db.execute("""
        SELECT COALESCE(SUM(amount), 0)
        FROM payment_allocations
        WHERE charge_id=?
    """, (existing["id"],)).fetchone()[0]

    # Każde naliczenie z przypisaną wpłatą pozostaje nietknięte.
    if int(allocated or 0) != 0:
        return

    if int(existing["amount"]) != fee:
        db.execute("""
            UPDATE monthly_charges SET amount=? WHERE id=?
        """, (fee, existing["id"]))


def monthly_fee_for(db, player_id, month):
    """Zwraca miesięczną składkę w groszach z uwzględnieniem promocji rodzinnej."""
    if month[5:7] in ("07", "08"):
        return 0

    player = db.execute("""
        SELECT id, monthly_fee, active, fee_exempt, fee_exempt_type,
               fee_exempt_until, contract_signed
        FROM players WHERE id=?
    """, (player_id,)).fetchone()

    if not player or not player["active"] or month < "2027-01":
        return 0

    if player["fee_exempt"]:
        exempt_type = player["fee_exempt_type"] or "permanent"
        exempt_until = player["fee_exempt_until"]
        if exempt_type == "permanent" or not exempt_until or month <= exempt_until:
            return 0

    individual_fee = int(player["monthly_fee"] or 0)

    # Bez podpisanej umowy zawodnik płaci normalną składkę
    # i nie zajmuje miejsca w kolejności promocyjnej.
    if not player["contract_signed"]:
        return individual_fee

    month_start = month + "-01"

    membership = db.execute("""
        SELECT fm.family_id, f.third_child_fee
        FROM family_memberships fm
        JOIN families f ON f.id=fm.family_id
        WHERE fm.player_id=?
          AND fm.valid_from <= ?
          AND (fm.valid_to IS NULL OR fm.valid_to >= ?)
        LIMIT 1
    """, (player_id, month_start, month_start)).fetchone()

    if not membership:
        return individual_fee

    eligible = db.execute("""
        SELECT fm.player_id
        FROM family_memberships fm
        JOIN players p ON p.id=fm.player_id
        WHERE fm.family_id=?
          AND fm.valid_from <= ?
          AND (fm.valid_to IS NULL OR fm.valid_to >= ?)
          AND p.active=1
          AND p.contract_signed=1
          AND (
              p.fee_exempt=0
              OR (
                  COALESCE(p.fee_exempt_type, 'permanent')<>'permanent'
                  AND p.fee_exempt_until IS NOT NULL
                  AND ? > p.fee_exempt_until
              )
          )
        ORDER BY fm.position, fm.player_id
    """, (
        membership["family_id"], month_start, month_start, month
    )).fetchall()

    eligible_ids = [row["player_id"] for row in eligible]

    if player_id not in eligible_ids:
        return individual_fee

    position = eligible_ids.index(player_id)

    if position == 0:
        return 8000
    if position == 1:
        return 6000
    if position == 2:
        return int(membership["third_child_fee"] or 0)

    return 0

@app.route("/trener")
def trainer_dashboard():
    coach_id = session.get("coach_id")
    if not coach_id:
        abort(403)

    with connect() as db:
        coach = db.execute("""
            SELECT id, first_name, last_name
            FROM coaches
            WHERE id = ? AND active = 1
        """, (coach_id,)).fetchone()

        if not coach:
            abort(403)

        groups = db.execute("""
            SELECT cg.group_name,
                   COUNT(DISTINCT CASE
                       WHEN p.active = 1 THEN pg.player_id
                   END) AS player_count
            FROM coach_groups cg
            LEFT JOIN player_groups pg
                ON pg.group_name = cg.group_name
            LEFT JOIN players p
                ON p.id = pg.player_id
            WHERE cg.coach_id = ?
            GROUP BY cg.group_name
            ORDER BY cg.group_name
        """, (coach_id,)).fetchall()

    return render_template(
        "trainer_dashboard.html",
        coach=coach,
        groups=groups
    )



@app.route("/trener/raport-frekwencji")
def trainer_attendance_report():
    coach_id = session.get("coach_id")
    if not coach_id:
        abort(403)

    now = datetime.now(ZoneInfo("Europe/Warsaw"))
    year_options = list(range(2025, max(2030, now.year + 3) + 1))
    selected_year_raw = request.args.get("year", str(now.year)).strip()
    selected_month_raw = request.args.get("month", str(now.month)).strip()

    try:
        selected_year = int(selected_year_raw)
        selected_month_number = int(selected_month_raw)
        if selected_year not in year_options or not 1 <= selected_month_number <= 12:
            abort(400)
        month_date = datetime(selected_year, selected_month_number, 1).date()
    except ValueError:
        abort(400)

    selected_month = month_date.strftime("%Y-%m")
    month_names = [
        "Styczeń", "Luty", "Marzec", "Kwiecień",
        "Maj", "Czerwiec", "Lipiec", "Sierpień",
        "Wrzesień", "Październik", "Listopad", "Grudzień"
    ]
    selected_month_label = month_names[selected_month_number - 1]

    view = request.args.get("view", "month").strip()
    if view not in ("month", "year"):
        abort(400)

    month_start = month_date.replace(day=1)
    if month_start.month == 12:
        next_month = month_start.replace(
            year=month_start.year + 1, month=1
        )
    else:
        next_month = month_start.replace(month=month_start.month + 1)

    start_date = month_start.isoformat()
    end_date = next_month.isoformat()

    with connect() as db:
        coach = db.execute("""
            SELECT id, first_name, last_name
            FROM coaches
            WHERE id=? AND active=1
        """, (coach_id,)).fetchone()

        if not coach:
            abort(403)

        groups = [
            row["group_name"] for row in db.execute("""
                SELECT group_name
                FROM coach_groups
                WHERE coach_id=?
                ORDER BY group_name
            """, (coach_id,)).fetchall()
        ]

        selected_group = request.args.get("group", "").strip()
        if not selected_group and groups:
            selected_group = groups[0]

        if selected_group and selected_group not in groups:
            abort(403)

        players = []
        session_count = 0
        totals = {
            "present": 0,
            "absent": 0,
            "excused": 0
        }

        if selected_group:
            session_count = db.execute("""
                SELECT COUNT(*)
                FROM training_sessions
                WHERE group_name=?
                  AND status='scheduled'
                  AND training_date>=?
                  AND training_date<?
            """, (selected_group, start_date, end_date)).fetchone()[0]

            rows = db.execute("""
                SELECT
                    p.id,
                    p.first_name,
                    p.last_name,
                    SUM(CASE
                        WHEN ts.id IS NOT NULL AND ta.status='present'
                        THEN 1 ELSE 0
                    END) AS present,
                    SUM(CASE
                        WHEN ts.id IS NOT NULL AND ta.status='absent'
                        THEN 1 ELSE 0
                    END) AS absent,
                    SUM(CASE
                        WHEN ts.id IS NOT NULL AND ta.status='excused'
                        THEN 1 ELSE 0
                    END) AS excused
                FROM players p
                JOIN player_groups pg
                    ON pg.player_id=p.id
                LEFT JOIN training_attendance ta
                    ON ta.player_id=p.id
                   AND ta.is_guest=0
                LEFT JOIN training_sessions ts
                    ON ts.id=ta.session_id
                   AND ts.group_name=pg.group_name
                   AND ts.status='scheduled'
                   AND ts.training_date>=?
                   AND ts.training_date<?
                WHERE pg.group_name=?
                  AND p.active=1
                GROUP BY p.id, p.first_name, p.last_name
                ORDER BY p.last_name, p.first_name
            """, (start_date, end_date, selected_group)).fetchall()

            for row in rows:
                player = dict(row)
                for key in totals:
                    player[key] = int(player[key] or 0)
                    totals[key] += player[key]

                denominator = player["present"] + player["absent"]
                player["percentage"] = (
                    round(player["present"] * 100 / denominator, 1)
                    if denominator else None
                )
                players.append(player)

        denominator = totals["present"] + totals["absent"]
        group_percentage = (
            round(totals["present"] * 100 / denominator, 1)
            if denominator else None
        )


    with connect() as annual_db:
        annual_players = []
        annual_totals = {"present": 0, "absent": 0, "excused": 0}
        annual_session_counts = [0] * 12
        annual_session_count = 0
        annual_group_percentage = None

        if selected_group:
            year_start = f"{selected_year}-01-01"
            year_end = f"{selected_year + 1}-01-01"

            session_rows = annual_db.execute("""
                SELECT CAST(strftime('%m', training_date) AS INTEGER) AS month,
                       COUNT(*) AS amount
                FROM training_sessions
                WHERE group_name=?
                  AND status='scheduled'
                  AND training_date>=?
                  AND training_date<?
                GROUP BY strftime('%m', training_date)
            """, (selected_group, year_start, year_end)).fetchall()

            for row in session_rows:
                annual_session_counts[row["month"] - 1] = row["amount"]

            annual_session_count = sum(annual_session_counts)

            rows_year = annual_db.execute("""
                SELECT
                    p.id,
                    p.first_name,
                    p.last_name,
                    strftime('%m', ts.training_date) AS month,
                    SUM(CASE WHEN ts.id IS NOT NULL AND ta.status='present'
                        THEN 1 ELSE 0 END) AS present,
                    SUM(CASE WHEN ts.id IS NOT NULL AND ta.status='absent'
                        THEN 1 ELSE 0 END) AS absent,
                    SUM(CASE WHEN ts.id IS NOT NULL AND ta.status='excused'
                        THEN 1 ELSE 0 END) AS excused
                FROM players p
                JOIN player_groups pg ON pg.player_id=p.id
                LEFT JOIN training_attendance ta
                    ON ta.player_id=p.id AND ta.is_guest=0
                LEFT JOIN training_sessions ts
                    ON ts.id=ta.session_id
                   AND ts.group_name=pg.group_name
                   AND ts.status='scheduled'
                   AND ts.training_date>=?
                   AND ts.training_date<?
                WHERE pg.group_name=?
                  AND p.active=1
                GROUP BY p.id, p.first_name, p.last_name,
                         strftime('%m', ts.training_date)
                ORDER BY p.last_name, p.first_name
            """, (year_start, year_end, selected_group)).fetchall()

            by_player = {}

            for row in rows_year:
                pid = row["id"]
                if pid not in by_player:
                    by_player[pid] = {
                        "id": pid,
                        "first_name": row["first_name"],
                        "last_name": row["last_name"],
                        "months": [
                            {"present": 0, "absent": 0, "excused": 0,
                             "percentage": None}
                            for _ in range(12)
                        ],
                        "present": 0,
                        "absent": 0,
                        "excused": 0,
                        "percentage": None
                    }

                if row["month"] is None:
                    continue

                player = by_player[pid]
                month = player["months"][int(row["month"]) - 1]

                for key in ("present", "absent", "excused"):
                    amount = int(row[key] or 0)
                    month[key] += amount
                    player[key] += amount
                    annual_totals[key] += amount

            for player in by_player.values():
                for month in player["months"]:
                    denominator = month["present"] + month["absent"]
                    if denominator:
                        month["percentage"] = round(
                            month["present"] * 100 / denominator, 1
                        )

                denominator = player["present"] + player["absent"]
                if denominator:
                    player["percentage"] = round(
                        player["present"] * 100 / denominator, 1
                    )

                annual_players.append(player)

            denominator = annual_totals["present"] + annual_totals["absent"]
            if denominator:
                annual_group_percentage = round(
                    annual_totals["present"] * 100 / denominator, 1
                )

    return render_template(
        "trainer_attendance_report.html",
        coach=coach,
        groups=groups,
        selected_group=selected_group,
        selected_month=selected_month,
        view=view,
        annual_players=annual_players,
        annual_totals=annual_totals,
        annual_session_counts=annual_session_counts,
        annual_session_count=annual_session_count,
        annual_group_percentage=annual_group_percentage,
        selected_year=selected_year,
        selected_month_number=selected_month_number,
        selected_month_label=selected_month_label,
        year_options=year_options,
        month_names=month_names,
        session_count=session_count,
        players=players,
        totals=totals,
        group_percentage=group_percentage
    )

def trainer_placeholder_page(page_title):
    coach_id = session.get("coach_id")
    if not coach_id:
        abort(403)

    group_name = request.args.get("group", "").strip()

    with connect() as db:
        if group_name:
            allowed = db.execute("""
                SELECT 1 FROM coach_groups
                WHERE coach_id = ? AND group_name = ?
            """, (coach_id, group_name)).fetchone()

            if not allowed:
                abort(403)

    return render_template(
        "trainer_placeholder.html",
        page_title=page_title,
        group_name=group_name
    )


WEEKDAYS = (
    "Poniedziałek", "Wtorek", "Środa", "Czwartek",
    "Piątek", "Sobota", "Niedziela"
)


def schedule_page(is_trainer=False):
    coach_id = session.get("coach_id") if is_trainer else None

    with connect() as db:
        if is_trainer:
            coach = db.execute(
                "SELECT id FROM coaches WHERE id=? AND active=1",
                (coach_id,)
            ).fetchone()
            if not coach:
                abort(403)

            groups = {
                row["group_name"] for row in db.execute("""
                    SELECT group_name FROM coach_groups
                    WHERE coach_id=? ORDER BY group_name
                """, (coach_id,)).fetchall()
            }
        else:
            groups = {
                row["group_name"] for row in db.execute("""
                    SELECT DISTINCT group_name FROM player_groups
                    WHERE TRIM(group_name) != ''
                    UNION
                    SELECT DISTINCT TRIM(group_name) FROM players
                    WHERE active=1 AND group_name IS NOT NULL
                      AND TRIM(group_name) != ''
                """).fetchall()
            }

        selected_group = request.values.get("group", "").strip()

        if selected_group and selected_group not in groups:
            abort(403 if is_trainer else 400)

        if request.method == "POST":
            action = request.form.get("action", "")
            schedule_id = request.form.get("schedule_id", "").strip()

            if action == "delete":
                try:
                    schedule_id = int(schedule_id)
                except ValueError:
                    abort(400)

                existing = db.execute(
                    "SELECT * FROM training_schedule WHERE id=?",
                    (schedule_id,)
                ).fetchone()

                if not existing:
                    abort(404)
                if existing["group_name"] not in groups:
                    abort(403)

                db.execute(
                    "DELETE FROM training_schedule WHERE id=?",
                    (schedule_id,)
                )
                flash("Termin treningu został usunięty.", "success")

            elif action in ("create", "update"):
                group_name = request.form.get("group_name", "").strip()

                if group_name not in groups:
                    abort(403 if is_trainer else 400)

                try:
                    weekday = int(request.form.get("weekday", ""))
                    start_time = request.form.get("start_time", "").strip()
                    end_time = request.form.get("end_time", "").strip()

                    if not 0 <= weekday <= 6:
                        raise ValueError("Wybierz prawidłowy dzień tygodnia.")

                    start = datetime.strptime(start_time, "%H:%M")
                    end = datetime.strptime(end_time, "%H:%M")

                    if end <= start:
                        raise ValueError("Godzina zakończenia musi być późniejsza od rozpoczęcia.")

                    editing_id = None
                    if action == "update":
                        try:
                            editing_id = int(schedule_id)
                        except ValueError:
                            abort(400)

                        existing = db.execute(
                            "SELECT * FROM training_schedule WHERE id=?",
                            (editing_id,)
                        ).fetchone()

                        if not existing:
                            abort(404)
                        if existing["group_name"] not in groups:
                            abort(403)

                    overlap = db.execute("""
                        SELECT id FROM training_schedule
                        WHERE group_name=? AND weekday=?
                          AND start_time < ? AND end_time > ?
                          AND (? IS NULL OR id != ?)
                        LIMIT 1
                    """, (
                        group_name, weekday, end_time, start_time,
                        editing_id, editing_id
                    )).fetchone()

                    if overlap:
                        raise ValueError(
                            "Ten termin nakłada się na inny trening tej grupy."
                        )

                    if action == "create":
                        db.execute("""
                            INSERT INTO training_schedule
                                (group_name, weekday, start_time, end_time)
                            VALUES (?, ?, ?, ?)
                        """, (group_name, weekday, start_time, end_time))
                        flash("Termin treningu został dodany.", "success")
                    else:
                        db.execute("""
                            UPDATE training_schedule
                            SET group_name=?, weekday=?, start_time=?, end_time=?
                            WHERE id=?
                        """, (
                            group_name, weekday, start_time,
                            end_time, editing_id
                        ))
                        flash("Termin treningu został zapisany.", "success")

                except ValueError as e:
                    flash(str(e), "error")
                except sqlite3.IntegrityError:
                    flash("Taki termin już istnieje.", "error")
            else:
                abort(400)

            endpoint = "trainer_schedule" if is_trainer else "admin_schedule"
            return redirect(url_for(
                endpoint,
                group=request.form.get("group", "").strip()
            ))

        if groups:
            placeholders = ",".join("?" for _ in groups)
            params = list(sorted(groups))
            query = f"""
                SELECT * FROM training_schedule
                WHERE group_name IN ({placeholders})
            """
            if selected_group:
                query += " AND group_name=?"
                params.append(selected_group)
            query += " ORDER BY weekday, start_time, group_name"
            schedules = db.execute(query, params).fetchall()
        else:
            schedules = []

    return render_template(
        "schedule.html",
        is_trainer=is_trainer,
        groups=sorted(groups),
        selected_group=selected_group,
        schedules=schedules,
        weekdays=WEEKDAYS
    )


@app.route("/admin/age-groups", methods=["GET", "POST"])
def admin_age_groups():
    with connect() as db:
        if request.method == "POST":
            try:
                season_start = int(request.form.get("season_start_year", ""))
                season_end = int(request.form.get("season_end_year", ""))

                if season_start < 2000 or season_start > 2100:
                    raise ValueError("Nieprawidłowy rok rozpoczęcia sezonu.")
                if season_end != season_start + 1:
                    raise ValueError("Sezon musi obejmować dwa kolejne lata.")

                rows = db.execute("""
                    SELECT id, sport FROM age_group_ranges ORDER BY sort_order, id
                """).fetchall()

                updates = []
                names = set()

                for row in rows:
                    group_id = row["id"]
                    name = request.form.get(
                        f"group_name_{group_id}", ""
                    ).strip()

                    if not name:
                        raise ValueError("Nazwa grupy nie może być pusta.")
                    if name.casefold() in names:
                        raise ValueError("Nazwy grup muszą być unikalne.")
                    names.add(name.casefold())

                    if row["sport"] == "football":
                        year_from_raw = request.form.get(
                            f"year_from_{group_id}", ""
                        ).strip()
                        year_to_raw = request.form.get(
                            f"year_to_{group_id}", ""
                        ).strip()

                        year_from = int(year_from_raw) if year_from_raw else None
                        year_to = int(year_to_raw) if year_to_raw else None

                        if year_from is None and year_to is None:
                            raise ValueError(
                                f"Podaj przynajmniej jeden rocznik dla grupy {name}."
                            )
                        if year_from is not None and not 2000 <= year_from <= 2100:
                            raise ValueError(f"Nieprawidłowy rocznik grupy {name}.")
                        if year_to is not None and not 2000 <= year_to <= 2100:
                            raise ValueError(f"Nieprawidłowy rocznik grupy {name}.")
                        if year_from is not None and year_to is not None and year_from > year_to:
                            raise ValueError(f"Nieprawidłowy zakres roczników grupy {name}.")
                    else:
                        year_from = None
                        year_to = None

                    updates.append((name, year_from, year_to, group_id))

                db.execute("SAVEPOINT age_group_config")

                db.execute("""
                    UPDATE age_group_season
                    SET season_start_year=?, season_end_year=?
                    WHERE id=1
                """, (season_start, season_end))

                # Tymczasowe nazwy pozwalają bezpiecznie zamieniać nazwy grup miejscami.
                for name, year_from, year_to, group_id in updates:
                    db.execute(
                        "UPDATE age_group_ranges SET group_name=? WHERE id=?",
                        (f"__temp_age_group_{group_id}__", group_id)
                    )

                db.executemany("""
                    UPDATE age_group_ranges
                    SET group_name=?, year_from=?, year_to=?
                    WHERE id=?
                """, updates)

                db.execute("RELEASE SAVEPOINT age_group_config")
                flash("Konfiguracja sezonu i roczników została zapisana.", "success")

            except (ValueError, TypeError) as error:
                flash(str(error), "error")

            except sqlite3.IntegrityError:
                db.execute("ROLLBACK TO SAVEPOINT age_group_config")
                db.execute("RELEASE SAVEPOINT age_group_config")
                flash("Nie można zapisać konfiguracji — sprawdź unikalność nazw.", "error")

            return redirect(url_for("admin_age_groups"))

        season = db.execute("""
            SELECT season_start_year, season_end_year
            FROM age_group_season WHERE id=1
        """).fetchone()

        groups = db.execute("""
            SELECT * FROM age_group_ranges
            ORDER BY sort_order, id
        """).fetchall()

    return render_template(
        "age_groups.html",
        season=season,
        groups=groups
    )


@app.route("/harmonogram", methods=["GET", "POST"])
def admin_schedule():
    return schedule_page(is_trainer=False)


@app.route("/trener/harmonogram", methods=["GET", "POST"])
def trainer_schedule():
    return schedule_page(is_trainer=True)


@app.route("/trener/frekwencja", methods=["GET", "POST"])
def trainer_attendance():
    coach_id = session.get("coach_id")
    if not coach_id:
        abort(403)

    today = datetime.now(ZoneInfo("Europe/Warsaw")).date().isoformat()
    if request.method == "POST":
        selected_date = request.form.get("date", today).strip()
        selected_group = request.form.get("group", "").strip()
        selected_guest_group = request.form.get("guest_group", "").strip()
    else:
        selected_date = request.args.get("date", today).strip()
        selected_group = request.args.get("group", "").strip()
        selected_guest_group = request.args.get("guest_group", "").strip()
    selected_session_id = None

    try:
        training_day = datetime.strptime(selected_date, "%Y-%m-%d").date()
    except ValueError:
        abort(400)

    allowed_statuses = {"present", "absent", "excused"}

    with connect() as db:
        coach = db.execute("""
            SELECT id, last_attendance_group
            FROM coaches WHERE id=? AND active=1
        """, (coach_id,)).fetchone()

        if not coach:
            abort(403)

        groups = [
            row["group_name"] for row in db.execute("""
                SELECT group_name FROM coach_groups
                WHERE coach_id=? ORDER BY group_name
            """, (coach_id,)).fetchall()
        ]

        if not selected_group:
            saved_group = coach["last_attendance_group"]
            if saved_group in groups:
                selected_group = saved_group
            elif groups:
                selected_group = groups[0]

        if selected_group and selected_group not in groups:
            abort(403)

        guest_groups = [
            row["group_name"] for row in db.execute("""
                SELECT DISTINCT pg.group_name
                FROM player_groups pg
                JOIN players p ON p.id=pg.player_id
                WHERE p.active=1 AND pg.group_name != ?
                ORDER BY pg.group_name
            """, (selected_group,)).fetchall()
        ]

        if selected_guest_group not in guest_groups:
            if selected_guest_group:
                abort(400)
            selected_guest_group = guest_groups[0] if guest_groups else ""

        if selected_group and selected_group != coach["last_attendance_group"]:
            db.execute("""
                UPDATE coaches
                SET last_attendance_group=?
                WHERE id=?
            """, (selected_group, coach_id))

        if request.method == "POST":
            action = request.form.get("action", "")

            if not selected_group:
                abort(400)

            if action == "create_session":
                try:
                    schedule_id = int(request.form.get("schedule_id", ""))
                except ValueError:
                    abort(400)

                schedule = db.execute("""
                    SELECT * FROM training_schedule
                    WHERE id=? AND group_name=?
                """, (schedule_id, selected_group)).fetchone()

                if not schedule:
                    abort(403)

                if schedule["weekday"] != training_day.weekday():
                    abort(400)

                try:
                    cursor = db.execute("""
                        INSERT INTO training_sessions
                            (schedule_id, group_name, training_date,
                             start_time, end_time, created_by_coach_id)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (
                        schedule_id, selected_group, selected_date,
                        schedule["start_time"], schedule["end_time"],
                        coach_id
                    ))
                    selected_session_id = cursor.lastrowid
                    flash("Trening został utworzony.", "success")
                except sqlite3.IntegrityError:
                    flash("Trening dla tego terminu i daty już istnieje.", "error")

            elif action in ("save_attendance", "cancel_session", "restore_session", "add_guest"):
                try:
                    selected_session_id = int(
                        request.form.get("session_id", "")
                    )
                except ValueError:
                    abort(400)

                training = db.execute("""
                    SELECT * FROM training_sessions
                    WHERE id=? AND group_name=?
                """, (selected_session_id, selected_group)).fetchone()

                if not training:
                    abort(404)

                if training["training_date"] != selected_date:
                    abort(400)

                if action == "cancel_session":
                    db.execute("""
                        UPDATE training_sessions
                        SET status='cancelled', updated_at=CURRENT_TIMESTAMP
                        WHERE id=?
                    """, (selected_session_id,))
                    flash("Trening został oznaczony jako odwołany.", "success")

                elif action == "restore_session":
                    if training["status"] != "cancelled":
                        abort(400)

                    db.execute("""
                        UPDATE training_sessions
                        SET status='scheduled', updated_at=CURRENT_TIMESTAMP
                        WHERE id=? AND group_name=? AND training_date=?
                    """, (selected_session_id, selected_group, selected_date))
                    flash("Trening został przywrócony do harmonogramu.", "success")

                elif action == "save_attendance":
                    if training["status"] == "cancelled":
                        abort(400)

                    players = db.execute("""
                        SELECT p.id
                        FROM players p
                        JOIN player_groups pg ON pg.player_id=p.id
                        WHERE pg.group_name=? AND p.active=1
                    """, (selected_group,)).fetchall()

                    attendance_data = []

                    for player in players:
                        player_id = player["id"]
                        status = request.form.get(
                            f"status_{player_id}", ""
                        ).strip()

                        # Puste pola pomijamy — wcześniejsze wpisy pozostają bez zmian.
                        if not status:
                            continue

                        if status not in allowed_statuses:
                            abort(400)

                        attendance_data.append((player_id, status))

                    for player_id, status in attendance_data:
                        db.execute("""
                            INSERT INTO training_attendance
                                (session_id, player_id, status, is_guest)
                            VALUES (?, ?, ?, 0)
                            ON CONFLICT(session_id, player_id)
                            DO UPDATE SET
                                status=excluded.status,
                                is_guest=0,
                                updated_at=CURRENT_TIMESTAMP
                        """, (selected_session_id, player_id, status))

                    flash("Frekwencja została zapisana.", "success")

                elif action == "add_guest":
                    if training["status"] == "cancelled":
                        abort(400)

                    try:
                        player_id = int(request.form.get("player_id", ""))
                    except ValueError:
                        abort(400)

                    status = request.form.get("guest_status", "").strip()
                    if status not in allowed_statuses:
                        abort(400)

                    guest = db.execute("""
                        SELECT p.id FROM players p
                        WHERE p.id=? AND p.active=1
                          AND EXISTS (
                              SELECT 1 FROM player_groups pg
                              WHERE pg.player_id=p.id AND pg.group_name=?
                          )
                    """, (player_id, selected_guest_group)).fetchone()

                    if not guest:
                        abort(404)

                    member = db.execute("""
                        SELECT 1 FROM player_groups
                        WHERE player_id=? AND group_name=?
                    """, (player_id, selected_group)).fetchone()

                    if member:
                        abort(400)

                    db.execute("""
                        INSERT INTO training_attendance
                            (session_id, player_id, status, is_guest)
                        VALUES (?, ?, ?, 1)
                        ON CONFLICT(session_id, player_id)
                        DO UPDATE SET
                            status=excluded.status,
                            is_guest=1,
                            updated_at=CURRENT_TIMESTAMP
                    """, (selected_session_id, player_id, status))

                    flash("Gość został dopisany do treningu.", "success")

            else:
                abort(400)

            return redirect(url_for(
                "trainer_attendance",
                group=selected_group,
                date=selected_date,
                session_id=selected_session_id,
                guest_group=selected_guest_group
            ))

        schedules = db.execute("""
            SELECT * FROM training_schedule
            WHERE group_name=? AND weekday=?
            ORDER BY start_time
        """, (selected_group, training_day.weekday())).fetchall() if selected_group else []

        sessions = db.execute("""
            SELECT * FROM training_sessions
            WHERE group_name=? AND training_date=?
            ORDER BY start_time
        """, (selected_group, selected_date)).fetchall() if selected_group else []

        # Widok tygodniowy: poniedzialek - niedziela.
        week_start = training_day - timedelta(days=training_day.weekday())
        week_end = week_start + timedelta(days=6)

        weekly_days = []

        if selected_group:
            all_schedules = db.execute("""
                SELECT * FROM training_schedule
                WHERE group_name=?
                ORDER BY weekday, start_time
            """, (selected_group,)).fetchall()

            week_sessions = db.execute("""
                SELECT * FROM training_sessions
                WHERE group_name=? AND training_date BETWEEN ? AND ?
                ORDER BY training_date, start_time
            """, (
                selected_group,
                week_start.isoformat(),
                week_end.isoformat()
            )).fetchall()

            for offset in range(7):
                day = week_start + timedelta(days=offset)
                weekly_days.append({
                    "date": day.isoformat(),
                    "weekday": day.weekday(),
                    "label": WEEKDAYS[day.weekday()],
                    "schedules": [
                        item for item in all_schedules
                        if item["weekday"] == day.weekday()
                    ],
                    "sessions": [
                        item for item in week_sessions
                        if item["training_date"] == day.isoformat()
                    ]
                })

        if request.method == "GET":
            raw_session_id = request.args.get("session_id", "").strip()
            if raw_session_id:
                try:
                    selected_session_id = int(raw_session_id)
                except ValueError:
                    abort(400)
            elif sessions:
                selected_session_id = sessions[0]["id"]

        selected_session = None
        attendance_players = []
        guest_players = []
        other_players = []

        if selected_session_id is not None:
            selected_session = db.execute("""
                SELECT * FROM training_sessions
                WHERE id=? AND group_name=? AND training_date=?
            """, (
                selected_session_id, selected_group, selected_date
            )).fetchone()

            if not selected_session:
                abort(404)

            attendance_players = db.execute("""
                SELECT p.id, p.first_name, p.last_name, ta.status
                FROM players p
                JOIN player_groups pg ON pg.player_id=p.id
                LEFT JOIN training_attendance ta
                    ON ta.player_id=p.id AND ta.session_id=?
                WHERE pg.group_name=? AND p.active=1
                ORDER BY p.last_name, p.first_name
            """, (selected_session_id, selected_group)).fetchall()

            guest_players = db.execute("""
                SELECT p.id, p.first_name, p.last_name, ta.status
                FROM training_attendance ta
                JOIN players p ON p.id=ta.player_id
                WHERE ta.session_id=? AND ta.is_guest=1
                ORDER BY p.last_name, p.first_name
            """, (selected_session_id,)).fetchall()

            if selected_session["status"] != "cancelled":
                other_players = db.execute("""
                    SELECT DISTINCT p.id, p.first_name, p.last_name
                    FROM players p
                    JOIN player_groups pg ON pg.player_id=p.id
                    WHERE p.active=1 AND pg.group_name=?
                      AND NOT EXISTS (
                          SELECT 1 FROM player_groups own
                          WHERE own.player_id=p.id AND own.group_name=?
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM training_attendance ta
                          WHERE ta.session_id=? AND ta.player_id=p.id
                      )
                    ORDER BY p.last_name, p.first_name
                """, (selected_guest_group, selected_group, selected_session_id)).fetchall()

    return render_template(
        "trainer_attendance.html",
        weekdays=WEEKDAYS,
        groups=groups,
        selected_group=selected_group,
        selected_date=selected_date,
        schedules=schedules,
        sessions=sessions,
        week_start=week_start.isoformat(),
        week_end=week_end.isoformat(),
        previous_week=(week_start - timedelta(days=7)).isoformat(),
        next_week=(week_start + timedelta(days=7)).isoformat(),
        weekly_days=weekly_days,
        selected_session=selected_session,
        attendance_players=attendance_players,
        guest_players=guest_players,
        other_players=other_players,
        guest_groups=guest_groups,
        selected_guest_group=selected_guest_group
    )


@app.route("/notatnik")
def club_notes():
    init_db()
    with connect() as db:
        notes = db.execute("""
            SELECT * FROM club_notes
            ORDER BY completed ASC, updated_at DESC, id DESC
        """).fetchall()

    return render_template("notebook.html", notes=notes)


@app.route("/notatnik/dodaj", methods=["POST"])
def club_note_add():
    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()

    if not title:
        flash("Wpisz tytuł sprawy.", "error")
        return redirect(url_for("club_notes"))

    now = datetime.now(ZoneInfo("Europe/Warsaw")).isoformat(timespec="seconds")
    username = session.get("username", "Nieznany")

    init_db()
    with connect() as db:
        cursor = db.execute("""
            INSERT INTO club_notes
                (title, content, completed, created_at, updated_at,
                 created_by, updated_by)
            VALUES (?, ?, 0, ?, ?, ?, ?)
        """, (title, content, now, now, username, username))
        audit_log(
            db, "club_note_create", "club_note", cursor.lastrowid,
            {"title": title}
        )

    flash("Dodano nowy wpis.")
    return redirect(url_for("club_notes"))


@app.route("/notatnik/<int:note_id>/edytuj", methods=["GET", "POST"])
def club_note_edit(note_id):
    init_db()

    with connect() as db:
        note = db.execute(
            "SELECT * FROM club_notes WHERE id = ?", (note_id,)
        ).fetchone()

        if not note:
            abort(404)

        if request.method == "POST":
            title = request.form.get("title", "").strip()
            content = request.form.get("content", "").strip()

            if not title:
                flash("Tytuł sprawy nie może być pusty.", "error")
                return redirect(url_for("club_note_edit", note_id=note_id))

            now = datetime.now(ZoneInfo("Europe/Warsaw")).isoformat(timespec="seconds")
            db.execute("""
                UPDATE club_notes
                SET title = ?, content = ?, updated_at = ?, updated_by = ?
                WHERE id = ?
            """, (
                title, content, now,
                session.get("username", "Nieznany"), note_id
            ))
            audit_log(
                db, "club_note_update", "club_note", note_id,
                {"title": title}
            )

    if request.method == "POST":
        flash("Zapisano zmiany.")
        return redirect(url_for("club_notes"))

    return render_template("notebook_edit.html", note=note)


@app.route("/notatnik/<int:note_id>/status", methods=["POST"])
def club_note_toggle(note_id):
    init_db()
    now = datetime.now(ZoneInfo("Europe/Warsaw")).isoformat(timespec="seconds")

    with connect() as db:
        note = db.execute(
            "SELECT completed FROM club_notes WHERE id = ?", (note_id,)
        ).fetchone()

        if not note:
            abort(404)

        new_status = 0 if note["completed"] else 1
        db.execute("""
            UPDATE club_notes
            SET completed = ?, updated_at = ?, updated_by = ?
            WHERE id = ?
        """, (
            new_status, now,
            session.get("username", "Nieznany"), note_id
        ))
        audit_log(
            db, "club_note_toggle", "club_note", note_id,
            {"completed": bool(new_status)}
        )

    return redirect(url_for("club_notes"))


@app.route("/notatnik/<int:note_id>/usun", methods=["POST"])
def club_note_delete(note_id):
    init_db()
    with connect() as db:
        note = db.execute(
            "SELECT title FROM club_notes WHERE id = ?", (note_id,)
        ).fetchone()
        if not note:
            abort(404)

        db.execute(
            "DELETE FROM club_notes WHERE id = ?", (note_id,)
        )
        audit_log(
            db, "club_note_delete", "club_note", note_id,
            {"title": note["title"]}
        )

    flash("Usunięto wpis.")
    return redirect(url_for("club_notes"))


@app.route("/dotacje")
def grants_list():
    if session.get("role") not in ("admin", "viewer"):
        abort(403)

    init_db()
    with connect() as db:
        grants = db.execute("""
            SELECT g.*,
                   COALESCE((
                       SELECT SUM(gi.amount)
                       FROM grant_income gi
                       WHERE gi.grant_id = g.id
                   ), 0) AS total_income
            FROM grants g
            ORDER BY
                CASE WHEN g.status = 'closed' THEN 1 ELSE 0 END,
                g.application_deadline IS NULL,
                g.application_deadline,
                g.id DESC
        """).fetchall()

    today = datetime.now(ZoneInfo("Europe/Warsaw")).date()
    prepared_grants = []

    for row in grants:
        grant = dict(row)
        grant["calculated_report_deadline"] = None
        grant["report_days_left"] = None

        if grant.get("report_days_as_of") and grant.get("report_days") is not None:
            try:
                base_date = datetime.strptime(
                    grant["report_days_as_of"], "%Y-%m-%d"
                ).date()
                deadline = base_date + timedelta(days=int(grant["report_days"]))
                grant["calculated_report_deadline"] = deadline.isoformat()
                grant["report_days_left"] = (deadline - today).days
            except (ValueError, TypeError):
                pass

        prepared_grants.append(grant)

    return render_template("grants.html", grants=prepared_grants)


@app.route("/dotacje/dodaj", methods=["GET", "POST"])
def grant_add():
    if session.get("role") != "admin":
        abort(403)

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Podaj nazwę dotacji lub konkursu.", "error")
            return render_template("grant_edit.html", grant=None)

        try:
            def amount_to_grosze(value):
                raw = (value or "").strip().replace(",", ".")
                if not raw:
                    return 0
                amount_decimal = Decimal(raw) * 100
                if not amount_decimal.is_finite() or amount_decimal < 0:
                    raise ValueError("Kwota musi być prawidłową liczbą nieujemną.")
                if amount_decimal != amount_decimal.to_integral_value():
                    raise ValueError("Kwota może mieć maksymalnie dwa miejsca po przecinku.")
                return int(amount_decimal)

            requested_amount = amount_to_grosze(request.form.get("requested_amount"))
            project_value = amount_to_grosze(request.form.get("project_value"))
            awarded_amount = amount_to_grosze(request.form.get("awarded_amount"))

            report_days_raw = request.form.get("report_days", "").strip()
            try:
                report_days = int(report_days_raw) if report_days_raw else None
            except ValueError:
                raise ValueError("Czas na złożenie sprawozdania musi być liczbą całkowitą.")
            if report_days is not None and not 0 <= report_days <= 3650:
                raise ValueError("Czas na złożenie sprawozdania musi wynosić od 0 do 3650 dni.")
            report_days_as_of = (
                datetime.now(ZoneInfo("Europe/Warsaw")).date().isoformat()
                if report_days is not None else None
            )

            status = request.form.get("status", "draft")
            allowed_statuses = {
                "draft", "submitted", "awarded", "rejected",
                "in_progress", "settlement", "closed"
            }
            if status not in allowed_statuses:
                raise ValueError("Nieprawidłowy status dotacji.")

            init_db()
            with connect() as db:
                now = datetime.now().isoformat(timespec="seconds")
                cursor = db.execute("""
                    INSERT INTO grants (
                        name, organizer, competition_name, description,
                        application_open_at, application_deadline,
                        offer_submitted_at, requested_amount, project_value,
                        awarded_amount, implementation_start, implementation_end,
                        report_deadline, report_days, report_days_as_of,
                        status, notes, created_at, updated_at, created_by, updated_by
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    name,
                    request.form.get("organizer", "").strip(),
                    request.form.get("competition_name", "").strip(),
                    request.form.get("description", "").strip(),
                    request.form.get("application_open_at") or None,
                    request.form.get("application_deadline") or None,
                    request.form.get("offer_submitted_at") or None,
                    requested_amount,
                    project_value,
                    awarded_amount,
                    request.form.get("implementation_start") or None,
                    request.form.get("implementation_end") or None,
                    request.form.get("report_deadline") or None,
                    report_days,
                    report_days_as_of,
                    status,
                    request.form.get("notes", "").strip(),
                    now,
                    now,
                    session.get("username", ""),
                    session.get("username", "")
                ))
                grant_id = cursor.lastrowid
                audit_log(
                    db, "grant_create", "grant", grant_id,
                    {"name": name}
                )

            flash("Dodano dotację lub konkurs.", "success")
            return redirect(url_for("grants_list"))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")
            return render_template("grant_edit.html", grant=None)

    return render_template("grant_edit.html", grant=None)


@app.route("/dotacje/<int:grant_id>/edytuj", methods=["GET", "POST"])
def grant_edit(grant_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()

    with connect() as db:
        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (grant_id,)
        ).fetchone()

    if not grant:
        abort(404)

    grant = dict(grant)

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("Podaj nazwę dotacji lub konkursu.", "error")
            return render_template("grant_edit.html", grant=request.form)

        try:
            def amount_to_grosze(value):
                raw = (value or "").strip().replace(",", ".")
                if not raw:
                    return 0
                amount_decimal = Decimal(raw) * 100
                if not amount_decimal.is_finite() or amount_decimal < 0:
                    raise ValueError("Kwota musi być prawidłową liczbą nieujemną.")
                if amount_decimal != amount_decimal.to_integral_value():
                    raise ValueError("Kwota może mieć maksymalnie dwa miejsca po przecinku.")
                return int(amount_decimal)

            requested_amount = amount_to_grosze(request.form.get("requested_amount"))
            project_value = amount_to_grosze(request.form.get("project_value"))
            awarded_amount = amount_to_grosze(request.form.get("awarded_amount"))

            report_days_raw = request.form.get("report_days", "").strip()
            try:
                report_days = int(report_days_raw) if report_days_raw else None
            except ValueError:
                raise ValueError("Czas na złożenie sprawozdania musi być liczbą całkowitą.")
            if report_days is not None and not 0 <= report_days <= 3650:
                raise ValueError("Czas na złożenie sprawozdania musi wynosić od 0 do 3650 dni.")
            if report_days is None:
                report_days_as_of = None
            elif (
                report_days != grant.get("report_days")
                or not grant.get("report_days_as_of")
            ):
                report_days_as_of = datetime.now(
                    ZoneInfo("Europe/Warsaw")
                ).date().isoformat()
            else:
                report_days_as_of = grant["report_days_as_of"]

            status = request.form.get("status", "draft")
            allowed_statuses = {
                "draft", "submitted", "awarded", "rejected",
                "in_progress", "settlement", "closed"
            }
            if status not in allowed_statuses:
                raise ValueError("Nieprawidłowy status dotacji.")

            now = datetime.now().isoformat(timespec="seconds")
            with connect() as db:
                db.execute("""
                    UPDATE grants SET
                        name = ?, organizer = ?, competition_name = ?,
                        description = ?, application_open_at = ?,
                        application_deadline = ?, offer_submitted_at = ?,
                        requested_amount = ?, project_value = ?,
                        awarded_amount = ?, implementation_start = ?,
                        implementation_end = ?, report_deadline = report_deadline,
                        report_days = ?, report_days_as_of = ?,
                        status = ?, notes = ?, updated_at = ?, updated_by = ?
                    WHERE id = ?
                """, (
                    name,
                    request.form.get("organizer", "").strip(),
                    request.form.get("competition_name", "").strip(),
                    request.form.get("description", "").strip(),
                    request.form.get("application_open_at") or None,
                    request.form.get("application_deadline") or None,
                    request.form.get("offer_submitted_at") or None,
                    requested_amount,
                    project_value,
                    awarded_amount,
                    request.form.get("implementation_start") or None,
                    request.form.get("implementation_end") or None,
                    report_days,
                    report_days_as_of,
                    status,
                    request.form.get("notes", "").strip(),
                    now,
                    session.get("username", ""),
                    grant_id
                ))
                audit_log(
                    db, "grant_update", "grant", grant_id,
                    {"name": name}
                )

            flash("Zapisano zmiany w dotacji.", "success")
            return redirect(url_for("grant_detail", grant_id=grant_id))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")
            return render_template("grant_edit.html", grant=request.form)

    return render_template("grant_edit.html", grant=grant)


@app.route("/dotacje/<int:grant_id>/wplyw", methods=["GET", "POST"])
def grant_income_add(grant_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()

    with connect() as db:
        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (grant_id,)
        ).fetchone()

        if not grant:
            abort(404)

        if request.method == "POST":
            source = request.form.get("source", "manual")
            now = datetime.now().isoformat(timespec="seconds")

            try:
                if source == "bank":
                    raw_id = request.form.get("bank_transaction_id", "").strip()
                    if not raw_id.isdigit():
                        raise ValueError("Wybierz przelew z listy.")

                    transaction = db.execute("""
                        SELECT bt.*
                        FROM bank_transactions bt
                        WHERE bt.id = ?
                          AND bt.review_status IN ('pending', 'approved')
                          AND NOT EXISTS (
                              SELECT 1 FROM grant_income gi
                              WHERE gi.bank_transaction_id = bt.id
                          )
                    """, (int(raw_id),)).fetchone()

                    if not transaction:
                        raise ValueError(
                            "Ten przelew jest niedostępny lub został już przypisany."
                        )

                    received_at = transaction["payment_date"]
                    amount = transaction["amount"]
                    description = " | ".join(
                        part for part in (
                            transaction["sender_name"],
                            transaction["title"]
                        ) if part
                    )

                    cursor = db.execute("""
                        INSERT INTO grant_income (
                            grant_id, received_at, amount, source,
                            bank_transaction_id, description,
                            created_at, created_by
                        )
                        VALUES (?, ?, ?, 'bank', ?, ?, ?, ?)
                    """, (
                        grant_id, received_at, amount,
                        transaction["id"], description,
                        now, session.get("username", "")
                    ))

                elif source == "manual":
                    received_at = request.form.get("received_at", "").strip()
                    if not received_at:
                        raise ValueError("Podaj datę wpływu.")

                    raw_amount = request.form.get("amount", "").strip().replace(",", ".")
                    amount_decimal = Decimal(raw_amount) * 100
                    if (
                        not amount_decimal.is_finite()
                        or amount_decimal <= 0
                        or amount_decimal != amount_decimal.to_integral_value()
                    ):
                        raise ValueError(
                            "Kwota musi być dodatnia i mieć maksymalnie dwa miejsca po przecinku."
                        )

                    amount = int(amount_decimal)
                    description = request.form.get("description", "").strip()

                    cursor = db.execute("""
                        INSERT INTO grant_income (
                            grant_id, received_at, amount, source,
                            description, created_at, created_by
                        )
                        VALUES (?, ?, ?, 'manual', ?, ?, ?)
                    """, (
                        grant_id, received_at, amount, description,
                        now, session.get("username", "")
                    ))
                else:
                    raise ValueError("Nieprawidłowy rodzaj wpływu.")

                audit_log(
                    db, "grant_income_create", "grant_income",
                    cursor.lastrowid,
                    {"grant_id": grant_id, "source": source, "amount": amount}
                )

                flash("Dodano wpływ do dotacji.", "success")
                return redirect(url_for("grant_detail", grant_id=grant_id))

            except (ValueError, InvalidOperation) as e:
                flash(str(e), "error")

        bank_transactions = db.execute("""
            SELECT bt.*
            FROM bank_transactions bt
            WHERE bt.review_status IN ('pending', 'approved')
              AND NOT EXISTS (
                  SELECT 1 FROM grant_income gi
                  WHERE gi.bank_transaction_id = bt.id
              )
            ORDER BY bt.payment_date DESC, bt.id DESC
        """).fetchall()

    return render_template(
        "grant_income_edit.html",
        grant=grant,
        bank_transactions=bank_transactions,
        today=datetime.now().strftime("%Y-%m-%d")
    )




@app.route("/dotacje/wplyw/<int:income_id>/edytuj", methods=["GET", "POST"])
def grant_income_edit(income_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()

    with connect() as db:
        income = db.execute(
            "SELECT * FROM grant_income WHERE id = ?", (income_id,)
        ).fetchone()

        if not income or income["source"] != "manual":
            abort(404)

        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (income["grant_id"],)
        ).fetchone()

        if not grant:
            abort(404)

        if request.method == "POST":
            try:
                received_at = request.form.get("received_at", "").strip()
                if not received_at:
                    raise ValueError("Podaj datę wpływu.")

                raw_amount = request.form.get("amount", "").strip().replace(",", ".")
                amount_decimal = Decimal(raw_amount) * 100
                if (
                    not amount_decimal.is_finite()
                    or amount_decimal <= 0
                    or amount_decimal != amount_decimal.to_integral_value()
                ):
                    raise ValueError(
                        "Kwota musi być dodatnia i mieć maksymalnie dwa miejsca po przecinku."
                    )

                amount = int(amount_decimal)
                description = request.form.get("description", "").strip()

                db.execute("""
                    UPDATE grant_income
                    SET received_at = ?,
                        amount = ?,
                        description = ?
                    WHERE id = ? AND source = 'manual'
                """, (received_at, amount, description, income_id))

                audit_log(
                    db, "grant_income_update", "grant_income",
                    income_id,
                    {
                        "grant_id": income["grant_id"],
                        "source": "manual",
                        "amount": amount
                    }
                )

                flash("Zapisano zmiany wpływu.", "success")
                return redirect(url_for("grant_detail", grant_id=grant["id"]))

            except (ValueError, InvalidOperation, sqlite3.Error) as e:
                if isinstance(e, sqlite3.Error):
                    flash("Nie udało się zapisać zmian wpływu w bazie danych.", "error")
                else:
                    flash(str(e), "error")

    return render_template(
        "grant_income_edit.html",
        grant=grant,
        income=income,
        bank_transactions=[],
        today=datetime.now().strftime("%Y-%m-%d")
    )


@app.route("/dotacje/<int:grant_id>/faktura", methods=["GET", "POST"])
def grant_invoice_add(grant_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    with connect() as db:
        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (grant_id,)
        ).fetchone()

        if not grant:
            abort(404)

        if request.method == "POST":
            stored_filename = None

            try:
                def parse_invoice_amount(raw, required=False):
                    raw = (raw or "").strip().replace(",", ".")
                    if not raw:
                        if required:
                            raise ValueError("Podaj kwotę brutto.")
                        return None

                    value = Decimal(raw) * 100
                    if (
                        not value.is_finite()
                        or value < 0
                        or value != value.to_integral_value()
                    ):
                        raise ValueError(
                            "Kwota musi być nieujemna i mieć maksymalnie dwa miejsca po przecinku."
                        )
                    return int(value)

                gross_amount = parse_invoice_amount(
                    request.form.get("gross_amount"), required=True
                )
                net_amount = parse_invoice_amount(
                    request.form.get("net_amount")
                )

                invoice_number = request.form.get("invoice_number", "").strip()
                supplier = request.form.get("supplier", "").strip()
                issue_date = request.form.get("issue_date", "").strip() or None
                due_date = request.form.get("due_date", "").strip() or None
                category = request.form.get("category", "").strip()
                description = request.form.get("description", "").strip()

                document = request.files.get("document")
                saved_document = save_grant_document(document, "invoice")
                if saved_document:
                    stored_filename, original_filename = saved_document
                else:
                    original_filename = None

                now = datetime.now().isoformat(timespec="seconds")
                cursor = db.execute("""
                    INSERT INTO grant_invoices (
                        grant_id, invoice_number, supplier,
                        issue_date, due_date, gross_amount, net_amount,
                        description, category, status, stored_filename,
                        original_filename, created_at, updated_at,
                        created_by
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unpaid', ?, ?, ?, ?, ?)
                """, (
                    grant_id, invoice_number, supplier,
                    issue_date, due_date, gross_amount, net_amount,
                    description, category, stored_filename,
                    original_filename, now, now,
                    session.get("username", "")
                ))

                audit_log(
                    db, "grant_invoice_create", "grant_invoice",
                    cursor.lastrowid,
                    {
                        "grant_id": grant_id,
                        "invoice_number": invoice_number,
                        "gross_amount": gross_amount
                    }
                )

                flash("Dodano fakturę do dotacji.", "success")
                return redirect(url_for("grant_detail", grant_id=grant_id))

            except (ValueError, InvalidOperation, sqlite3.Error) as e:
                if stored_filename:
                    try:
                        os.remove(os.path.join(GRANT_INVOICES, stored_filename))
                    except OSError:
                        pass

                if isinstance(e, sqlite3.Error):
                    flash("Nie udało się zapisać faktury w bazie danych.", "error")
                else:
                    flash(str(e), "error")

    return render_template("grant_invoice_edit.html", grant=grant)


@app.route("/dotacje/faktura/<int:invoice_id>/edytuj", methods=["GET", "POST"])
def grant_invoice_edit(invoice_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    old_filename = None
    new_filename = None

    with connect() as db:
        invoice = db.execute(
            "SELECT * FROM grant_invoices WHERE id = ?",
            (invoice_id,)
        ).fetchone()

        if not invoice:
            abort(404)

        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?",
            (invoice["grant_id"],)
        ).fetchone()

        if request.method == "POST":
            try:
                def parse_invoice_amount(raw, required=False):
                    raw = (raw or "").strip().replace(",", ".")
                    if not raw:
                        if required:
                            raise ValueError("Podaj kwotę brutto.")
                        return None
                    value = Decimal(raw) * 100
                    if (
                        not value.is_finite()
                        or value < 0
                        or value != value.to_integral_value()
                    ):
                        raise ValueError(
                            "Kwota musi być nieujemna i mieć maksymalnie dwa miejsca po przecinku."
                        )
                    return int(value)

                gross_amount = parse_invoice_amount(
                    request.form.get("gross_amount"), required=True
                )
                net_amount = parse_invoice_amount(
                    request.form.get("net_amount")
                )

                status = request.form.get("status", "").strip()
                if status not in ("unpaid", "paid", "cancelled"):
                    raise ValueError("Nieprawidłowy status faktury.")

                paid_at = request.form.get("paid_at", "").strip() or None
                if status == "paid" and not paid_at:
                    paid_at = datetime.now().strftime("%Y-%m-%d")
                if status != "paid":
                    paid_at = None

                document = request.files.get("document")
                saved_document = save_grant_document(document, "invoice")
                stored_filename = invoice["stored_filename"]
                original_filename = invoice["original_filename"]

                if saved_document:
                    new_filename, original_filename = saved_document
                    stored_filename = new_filename
                    old_filename = invoice["stored_filename"]

                now = datetime.now().isoformat(timespec="seconds")

                db.execute("""
                    UPDATE grant_invoices
                    SET invoice_number = ?,
                        supplier = ?,
                        issue_date = ?,
                        due_date = ?,
                        gross_amount = ?,
                        net_amount = ?,
                        description = ?,
                        category = ?,
                        status = ?,
                        paid_at = ?,
                        stored_filename = ?,
                        original_filename = ?,
                        updated_at = ?
                    WHERE id = ?
                """, (
                    request.form.get("invoice_number", "").strip(),
                    request.form.get("supplier", "").strip(),
                    request.form.get("issue_date", "").strip() or None,
                    request.form.get("due_date", "").strip() or None,
                    gross_amount,
                    net_amount,
                    request.form.get("description", "").strip(),
                    request.form.get("category", "").strip(),
                    status,
                    paid_at,
                    stored_filename,
                    original_filename,
                    now,
                    invoice_id
                ))

                audit_log(
                    db, "grant_invoice_update", "grant_invoice",
                    invoice_id,
                    {
                        "grant_id": invoice["grant_id"],
                        "invoice_number": request.form.get("invoice_number", "").strip(),
                        "status": status,
                        "gross_amount": gross_amount
                    }
                )

                flash("Zapisano zmiany faktury.", "success")
            except (ValueError, InvalidOperation, sqlite3.Error) as e:
                if new_filename:
                    try:
                        os.remove(os.path.join(GRANT_INVOICES, new_filename))
                    except OSError:
                        pass
                if isinstance(e, sqlite3.Error):
                    flash("Nie udało się zapisać zmian faktury w bazie danych.", "error")
                else:
                    flash(str(e), "error")
                return render_template(
                    "grant_invoice_edit.html",
                    grant=grant,
                    invoice=invoice
                )

    if request.method == "GET":
        return render_template(
            "grant_invoice_edit.html",
            grant=grant,
            invoice=invoice
        )

    if old_filename:
        try:
            os.remove(os.path.join(GRANT_INVOICES, old_filename))
        except OSError:
            pass

    return redirect(url_for("grant_detail", grant_id=grant["id"]))


@app.route("/dotacje/<int:grant_id>/wydatek", methods=["GET", "POST"])
def grant_expense_add(grant_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()

    with connect() as db:
        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (grant_id,)
        ).fetchone()

        if not grant:
            abort(404)

        if request.method == "POST":
            try:
                expense_date = request.form.get("expense_date", "").strip()
                description = request.form.get("description", "").strip()
                category = request.form.get("category", "").strip()
                raw_amount = request.form.get("amount", "").strip().replace(",", ".")

                if not expense_date:
                    raise ValueError("Podaj datę wydatku.")
                if not description:
                    raise ValueError("Podaj opis wydatku.")

                amount_decimal = Decimal(raw_amount) * 100
                if (
                    not amount_decimal.is_finite()
                    or amount_decimal <= 0
                    or amount_decimal != amount_decimal.to_integral_value()
                ):
                    raise ValueError(
                        "Kwota musi być dodatnia i mieć maksymalnie dwa miejsca po przecinku."
                    )

                amount = int(amount_decimal)
                raw_invoice_id = request.form.get("invoice_id", "").strip()
                invoice_id = None

                if raw_invoice_id:
                    if not raw_invoice_id.isdigit():
                        raise ValueError("Nieprawidłowa faktura.")

                    invoice_id = int(raw_invoice_id)
                    invoice = db.execute("""
                        SELECT id
                        FROM grant_invoices
                        WHERE id = ?
                          AND grant_id = ?
                          AND status != 'cancelled'
                    """, (invoice_id, grant_id)).fetchone()

                    if not invoice:
                        raise ValueError(
                            "Wybrana faktura nie istnieje, należy do innej dotacji lub jest anulowana."
                        )

                now = datetime.now().isoformat(timespec="seconds")
                cursor = db.execute("""
                    INSERT INTO grant_expenses (
                        grant_id, invoice_id, expense_date,
                        description, category, amount,
                        created_at, created_by
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    grant_id, invoice_id, expense_date,
                    description, category, amount,
                    now, session.get("username", "")
                ))

                audit_log(
                    db, "grant_expense_create", "grant_expense",
                    cursor.lastrowid,
                    {
                        "grant_id": grant_id,
                        "invoice_id": invoice_id,
                        "amount": amount,
                        "description": description
                    }
                )

                flash("Dodano wydatek do dotacji.", "success")
                return redirect(url_for("grant_detail", grant_id=grant_id))

            except (ValueError, InvalidOperation, sqlite3.Error) as e:
                if isinstance(e, sqlite3.Error):
                    flash("Nie udało się zapisać wydatku w bazie danych.", "error")
                else:
                    flash(str(e), "error")

        invoices = db.execute("""
            SELECT id, invoice_number, supplier, gross_amount
            FROM grant_invoices
            WHERE grant_id = ? AND status != 'cancelled'
            ORDER BY issue_date DESC, id DESC
        """, (grant_id,)).fetchall()

    return render_template(
        "grant_expense_edit.html",
        grant=grant,
        invoices=invoices,
        today=datetime.now().strftime("%Y-%m-%d")
    )


@app.route("/dotacje/wydatek/<int:expense_id>/edytuj", methods=["GET", "POST"])
def grant_expense_edit(expense_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()

    with connect() as db:
        expense = db.execute("""
            SELECT e.*, g.name AS grant_name
            FROM grant_expenses e
            JOIN grants g ON g.id = e.grant_id
            WHERE e.id = ?
        """, (expense_id,)).fetchone()

        if not expense:
            abort(404)

        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (expense["grant_id"],)
        ).fetchone()

        if request.method == "POST":
            try:
                expense_date = request.form.get("expense_date", "").strip()
                description = request.form.get("description", "").strip()
                category = request.form.get("category", "").strip()
                raw_amount = request.form.get("amount", "").strip().replace(",", ".")

                if not expense_date:
                    raise ValueError("Podaj datę wydatku.")
                if not description:
                    raise ValueError("Podaj opis wydatku.")

                amount_decimal = Decimal(raw_amount) * 100
                if (
                    not amount_decimal.is_finite()
                    or amount_decimal <= 0
                    or amount_decimal != amount_decimal.to_integral_value()
                ):
                    raise ValueError(
                        "Kwota musi być dodatnia i mieć maksymalnie dwa miejsca po przecinku."
                    )

                amount = int(amount_decimal)
                raw_invoice_id = request.form.get("invoice_id", "").strip()
                invoice_id = None

                if raw_invoice_id:
                    if not raw_invoice_id.isdigit():
                        raise ValueError("Nieprawidłowa faktura.")

                    invoice_id = int(raw_invoice_id)
                    invoice = db.execute("""
                        SELECT id
                        FROM grant_invoices
                        WHERE id = ?
                          AND grant_id = ?
                          AND status != 'cancelled'
                    """, (invoice_id, expense["grant_id"])).fetchone()

                    if not invoice:
                        raise ValueError(
                            "Wybrana faktura nie istnieje, należy do innej dotacji lub jest anulowana."
                        )

                now = datetime.now().isoformat(timespec="seconds")
                db.execute("""
                    UPDATE grant_expenses
                    SET invoice_id = ?,
                        expense_date = ?,
                        description = ?,
                        category = ?,
                        amount = ?
                    WHERE id = ?
                """, (
                    invoice_id, expense_date, description,
                    category, amount, expense_id
                ))

                audit_log(
                    db, "grant_expense_update", "grant_expense",
                    expense_id,
                    {
                        "grant_id": expense["grant_id"],
                        "invoice_id": invoice_id,
                        "amount": amount,
                        "description": description
                    }
                )

                flash("Zapisano zmiany wydatku.", "success")
                return redirect(url_for(
                    "grant_detail", grant_id=expense["grant_id"]
                ))

            except (ValueError, InvalidOperation, sqlite3.Error) as e:
                if isinstance(e, sqlite3.Error):
                    flash("Nie udało się zapisać zmian wydatku.", "error")
                else:
                    flash(str(e), "error")

                expense = dict(expense)
                expense.update({
                    "expense_date": request.form.get("expense_date", ""),
                    "description": request.form.get("description", ""),
                    "category": request.form.get("category", ""),
                    "amount": int(amount_decimal) if "amount_decimal" in locals()
                              and amount_decimal.is_finite()
                              and amount_decimal >= 0
                              else expense["amount"],
                    "invoice_id": request.form.get("invoice_id") or None
                })

        invoices = db.execute("""
            SELECT id, invoice_number, supplier, gross_amount
            FROM grant_invoices
            WHERE grant_id = ? AND status != 'cancelled'
            ORDER BY issue_date DESC, id DESC
        """, (expense["grant_id"],)).fetchall()

    return render_template(
        "grant_expense_edit_form.html",
        grant=grant,
        expense=expense,
        invoices=invoices
    )


@app.route("/dotacje/wydatek/<int:expense_id>/usun", methods=["POST"])
def grant_expense_delete(expense_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()

    with connect() as db:
        expense = db.execute(
            "SELECT * FROM grant_expenses WHERE id = ?", (expense_id,)
        ).fetchone()

        if not expense:
            abort(404)

        grant_id = expense["grant_id"]

        audit_log(
            db, "grant_expense_delete", "grant_expense",
            expense_id,
            {
                "grant_id": grant_id,
                "invoice_id": expense["invoice_id"],
                "expense_date": expense["expense_date"],
                "description": expense["description"],
                "category": expense["category"],
                "amount": expense["amount"]
            }
        )

        db.execute(
            "DELETE FROM grant_expenses WHERE id = ?", (expense_id,)
        )

    flash("Usunięto wydatek.", "success")
    return redirect(url_for("grant_detail", grant_id=grant_id))


@app.route("/dotacje/faktura/<int:invoice_id>/pobierz")
def grant_invoice_download(invoice_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    with connect() as db:
        invoice = db.execute("""
            SELECT stored_filename, original_filename
            FROM grant_invoices
            WHERE id = ?
        """, (invoice_id,)).fetchone()

    if not invoice or not invoice["stored_filename"]:
        abort(404)

    return send_from_directory(
        GRANT_INVOICES,
        invoice["stored_filename"],
        as_attachment=True,
        download_name=invoice["original_filename"] or "faktura"
    )


@app.route("/dotacje/<int:grant_id>/sprawozdanie", methods=["GET", "POST"])
def grant_report_add(grant_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    with connect() as db:
        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (grant_id,)
        ).fetchone()

        if not grant:
            abort(404)

        if request.method == "POST":
            stored_filename = None
            confirmation_filename = None

            try:
                report_type = request.form.get("report_type", "final").strip()
                if report_type not in (
                    "partial", "final", "correction", "supplement"
                ):
                    raise ValueError("Nieprawidłowy rodzaj sprawozdania.")

                status = request.form.get("status", "to_prepare").strip()
                if status not in (
                    "to_prepare", "in_progress", "submitted",
                    "accepted", "correction_required"
                ):
                    raise ValueError("Nieprawidłowy status sprawozdania.")

                title = request.form.get("title", "").strip()
                if not title:
                    raise ValueError("Podaj nazwę sprawozdania.")

                due_date = request.form.get("due_date", "").strip() or None
                submitted_at = request.form.get("submitted_at", "").strip() or None
                information = request.form.get("information", "").strip()

                saved_report = save_grant_document(
                    request.files.get("report_file"), "report"
                )
                if saved_report:
                    stored_filename, original_filename = saved_report
                else:
                    original_filename = None

                saved_confirmation = save_grant_document(
                    request.files.get("confirmation_file"), "proof"
                )
                if saved_confirmation:
                    confirmation_filename, confirmation_original_filename = saved_confirmation
                else:
                    confirmation_original_filename = None

                now = datetime.now().isoformat(timespec="seconds")
                cursor = db.execute("""
                    INSERT INTO grant_reports (
                        grant_id, report_type, title, due_date, submitted_at,
                        status, information, stored_filename, original_filename,
                        confirmation_filename, confirmation_original_filename,
                        created_at, updated_at, created_by, updated_by
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    grant_id, report_type, title, due_date, submitted_at,
                    status, information, stored_filename, original_filename,
                    confirmation_filename, confirmation_original_filename,
                    now, now, session.get("username", ""),
                    session.get("username", "")
                ))

                audit_log(
                    db, "grant_report_create", "grant_report",
                    cursor.lastrowid,
                    {
                        "grant_id": grant_id,
                        "title": title,
                        "report_type": report_type,
                        "status": status
                    }
                )

                flash("Dodano sprawozdanie.", "success")
                return redirect(url_for("grant_detail", grant_id=grant_id))

            except (ValueError, sqlite3.Error) as e:
                for directory, filename in (
                    (GRANT_REPORTS, stored_filename),
                    (GRANT_PROOFS, confirmation_filename)
                ):
                    if filename:
                        try:
                            os.remove(os.path.join(directory, filename))
                        except OSError:
                            pass

                if isinstance(e, sqlite3.Error):
                    flash("Nie udało się zapisać sprawozdania w bazie danych.", "error")
                else:
                    flash(str(e), "error")

    return render_template(
        "grant_report_edit.html", grant=grant, report=None
    )


@app.route("/dotacje/sprawozdanie/<int:report_id>/edytuj", methods=["GET", "POST"])
def grant_report_edit(report_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    old_report_filename = None
    old_confirmation_filename = None
    new_report_filename = None
    new_confirmation_filename = None

    with connect() as db:
        report = db.execute(
            "SELECT * FROM grant_reports WHERE id = ?", (report_id,)
        ).fetchone()

        if not report:
            abort(404)

        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (report["grant_id"],)
        ).fetchone()

        if request.method == "POST":
            try:
                report_type = request.form.get("report_type", "").strip()
                if report_type not in (
                    "partial", "final", "correction", "supplement"
                ):
                    raise ValueError("Nieprawidłowy rodzaj sprawozdania.")

                status = request.form.get("status", "").strip()
                if status not in (
                    "to_prepare", "in_progress", "submitted",
                    "accepted", "correction_required"
                ):
                    raise ValueError("Nieprawidłowy status sprawozdania.")

                title = request.form.get("title", "").strip()
                if not title:
                    raise ValueError("Podaj nazwę sprawozdania.")

                due_date = request.form.get("due_date", "").strip() or None
                submitted_at = request.form.get("submitted_at", "").strip() or None
                information = request.form.get("information", "").strip()

                stored_filename = report["stored_filename"]
                original_filename = report["original_filename"]
                confirmation_filename = report["confirmation_filename"]
                confirmation_original_filename = report["confirmation_original_filename"]

                saved_report = save_grant_document(
                    request.files.get("report_file"), "report"
                )
                if saved_report:
                    new_report_filename, new_original = saved_report
                    old_report_filename = stored_filename
                    stored_filename = new_report_filename
                    original_filename = new_original

                saved_confirmation = save_grant_document(
                    request.files.get("confirmation_file"), "proof"
                )
                if saved_confirmation:
                    new_confirmation_filename, new_confirmation_original = saved_confirmation
                    old_confirmation_filename = confirmation_filename
                    confirmation_filename = new_confirmation_filename
                    confirmation_original_filename = new_confirmation_original

                now = datetime.now().isoformat(timespec="seconds")

                db.execute("""
                    UPDATE grant_reports
                    SET report_type = ?,
                        title = ?,
                        due_date = ?,
                        submitted_at = ?,
                        status = ?,
                        information = ?,
                        stored_filename = ?,
                        original_filename = ?,
                        confirmation_filename = ?,
                        confirmation_original_filename = ?,
                        updated_at = ?,
                        updated_by = ?
                    WHERE id = ?
                """, (
                    report_type, title, due_date, submitted_at,
                    status, information, stored_filename, original_filename,
                    confirmation_filename, confirmation_original_filename,
                    now, session.get("username", ""), report_id
                ))

                audit_log(
                    db, "grant_report_update", "grant_report",
                    report_id,
                    {
                        "grant_id": report["grant_id"],
                        "title": title,
                        "report_type": report_type,
                        "status": status
                    }
                )

                flash("Zapisano zmiany sprawozdania.", "success")

            except (ValueError, sqlite3.Error) as e:
                db.rollback()

                for directory, filename in (
                    (GRANT_REPORTS, new_report_filename),
                    (GRANT_PROOFS, new_confirmation_filename)
                ):
                    if filename:
                        try:
                            os.remove(os.path.join(directory, filename))
                        except OSError:
                            pass

                if isinstance(e, sqlite3.Error):
                    flash("Nie udało się zapisać zmian sprawozdania.", "error")
                else:
                    flash(str(e), "error")

                return render_template(
                    "grant_report_edit.html",
                    grant=grant,
                    report=report
                )

    if request.method == "GET":
        return render_template(
            "grant_report_edit.html",
            grant=grant,
            report=report
        )

    for directory, filename in (
        (GRANT_REPORTS, old_report_filename),
        (GRANT_PROOFS, old_confirmation_filename)
    ):
        if filename:
            try:
                os.remove(os.path.join(directory, filename))
            except OSError:
                pass

    return redirect(url_for("grant_detail", grant_id=grant["id"]))


@app.route("/dotacje/sprawozdanie/<int:report_id>/pobierz")
def grant_report_download(report_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    with connect() as db:
        report = db.execute(
            "SELECT stored_filename, original_filename "
            "FROM grant_reports WHERE id = ?",
            (report_id,)
        ).fetchone()

    if not report or not report["stored_filename"]:
        abort(404)

    return send_from_directory(
        GRANT_REPORTS,
        report["stored_filename"],
        as_attachment=True,
        download_name=report["original_filename"] or report["stored_filename"]
    )


@app.route("/dotacje/sprawozdanie/<int:report_id>/potwierdzenie")
def grant_report_confirmation_download(report_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    with connect() as db:
        report = db.execute(
            "SELECT confirmation_filename, confirmation_original_filename "
            "FROM grant_reports WHERE id = ?",
            (report_id,)
        ).fetchone()

    if not report or not report["confirmation_filename"]:
        abort(404)

    return send_from_directory(
        GRANT_PROOFS,
        report["confirmation_filename"],
        as_attachment=True,
        download_name=(
            report["confirmation_original_filename"]
            or report["confirmation_filename"]
        )
    )



@app.route("/dotacje/<int:grant_id>/dokument", methods=["POST"])
def grant_attachment_add(grant_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    stored_filename = None

    try:
        title = request.form.get("title", "").strip()
        document_type = request.form.get("document_type", "other").strip()

        allowed_types = (
            "announcement", "application", "agreement",
            "invoice_other", "correspondence", "other"
        )
        if not title:
            raise ValueError("Podaj tytuł dokumentu.")
        if document_type not in allowed_types:
            raise ValueError("Nieprawidłowy rodzaj dokumentu.")

        saved = save_grant_document(
            request.files.get("document"), "attachment"
        )
        if not saved:
            raise ValueError("Wybierz plik dokumentu.")

        stored_filename, original_filename = saved
        now = datetime.now().isoformat(timespec="seconds")

        with connect() as db:
            grant = db.execute(
                "SELECT id FROM grants WHERE id = ?", (grant_id,)
            ).fetchone()
            if not grant:
                abort(404)

            cursor = db.execute("""
                INSERT INTO grant_attachments (
                    grant_id, title, document_type, stored_filename,
                    original_filename, uploaded_at, uploaded_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                grant_id, title, document_type, stored_filename,
                original_filename, now, session.get("username", "")
            ))

            audit_log(
                db, "grant_attachment_create", "grant_attachment",
                cursor.lastrowid,
                {
                    "grant_id": grant_id,
                    "title": title,
                    "document_type": document_type,
                    "original_filename": original_filename
                }
            )

        flash("Dodano dokument.", "success")

    except (ValueError, sqlite3.Error) as e:
        if stored_filename:
            try:
                os.remove(os.path.join(GRANT_ATTACHMENTS, stored_filename))
            except OSError:
                pass
        flash(
            str(e) if isinstance(e, ValueError)
            else "Nie udało się zapisać dokumentu.",
            "error"
        )

    return redirect(url_for("grant_detail", grant_id=grant_id))


@app.route("/dotacje/dokument/<int:attachment_id>")
def grant_attachment_download(attachment_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()
    with connect() as db:
        attachment = db.execute(
            "SELECT * FROM grant_attachments WHERE id = ?",
            (attachment_id,)
        ).fetchone()

    if not attachment:
        abort(404)

    return send_from_directory(
        GRANT_ATTACHMENTS,
        attachment["stored_filename"],
        as_attachment=True,
        download_name=attachment["original_filename"] or "dokument"
    )


@app.route("/dotacje/<int:grant_id>/przypomnienie", methods=["POST"])
def grant_reminder_add(grant_id):
    if session.get("role") != "admin":
        abort(403)

    init_db()

    try:
        reminder_type = request.form.get("reminder_type", "custom").strip()
        remind_on = request.form.get("remind_on", "").strip()
        message = request.form.get("message", "").strip()
        repeat_annually = 1 if request.form.get("repeat_annually") == "1" else 0

        allowed_types = (
            "application_annual", "application_deadline",
            "report_deadline", "invoice_due", "custom"
        )
        if reminder_type not in allowed_types:
            raise ValueError("Nieprawidłowy rodzaj przypomnienia.")
        if not remind_on:
            raise ValueError("Podaj termin przypomnienia.")
        try:
            datetime.strptime(remind_on, "%Y-%m-%d")
        except ValueError:
            raise ValueError("Nieprawidłowa data przypomnienia.")
        if not message:
            raise ValueError("Podaj treść przypomnienia.")

        now = datetime.now().isoformat(timespec="seconds")

        with connect() as db:
            grant = db.execute(
                "SELECT id FROM grants WHERE id = ?", (grant_id,)
            ).fetchone()
            if not grant:
                abort(404)

            cursor = db.execute("""
                INSERT INTO grant_reminders (
                    grant_id, reminder_type, remind_on, message,
                    repeat_annually, status, created_at, updated_at,
                    created_by
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """, (
                grant_id, reminder_type, remind_on, message,
                repeat_annually, now, now, session.get("username", "")
            ))

            audit_log(
                db, "grant_reminder_create", "grant_reminder",
                cursor.lastrowid,
                {
                    "grant_id": grant_id,
                    "reminder_type": reminder_type,
                    "remind_on": remind_on,
                    "message": message,
                    "repeat_annually": repeat_annually
                }
            )

        flash("Dodano przypomnienie.", "success")

    except (ValueError, sqlite3.Error) as e:
        flash(
            str(e) if isinstance(e, ValueError)
            else "Nie udało się zapisać przypomnienia.",
            "error"
        )

    return redirect(url_for("grant_detail", grant_id=grant_id))


@app.route("/dotacje/<int:grant_id>")
def grant_detail(grant_id):
    if session.get("role") not in ("admin", "viewer"):
        abort(403)

    init_db()
    with connect() as db:
        grant = db.execute(
            "SELECT * FROM grants WHERE id = ?", (grant_id,)
        ).fetchone()

        if not grant:
            abort(404)

        grant = dict(grant)
        grant["calculated_report_deadline"] = None
        grant["report_days_left"] = None

        if grant.get("report_days_as_of") and grant.get("report_days") is not None:
            try:
                base_date = datetime.strptime(
                    grant["report_days_as_of"], "%Y-%m-%d"
                ).date()
                deadline = base_date + timedelta(days=int(grant["report_days"]))
                today = datetime.now(ZoneInfo("Europe/Warsaw")).date()

                grant["calculated_report_deadline"] = deadline.isoformat()
                grant["report_days_left"] = (deadline - today).days
            except (ValueError, TypeError):
                pass

        income = db.execute("""
            SELECT * FROM grant_income
            WHERE grant_id = ?
            ORDER BY received_at DESC, id DESC
        """, (grant_id,)).fetchall()

        invoices = db.execute("""
            SELECT * FROM grant_invoices
            WHERE grant_id = ?
            ORDER BY issue_date DESC, id DESC
        """, (grant_id,)).fetchall()

        expenses = db.execute("""
            SELECT e.*, i.invoice_number
            FROM grant_expenses e
            LEFT JOIN grant_invoices i ON i.id = e.invoice_id
            WHERE e.grant_id = ?
            ORDER BY e.expense_date DESC, e.id DESC
        """, (grant_id,)).fetchall()

        reports = db.execute("""
            SELECT * FROM grant_reports
            WHERE grant_id = ?
            ORDER BY due_date, id
        """, (grant_id,)).fetchall()

        attachments = db.execute("""
            SELECT * FROM grant_attachments
            WHERE grant_id = ?
            ORDER BY uploaded_at DESC, id DESC
        """, (grant_id,)).fetchall()

        reminders = db.execute("""
            SELECT * FROM grant_reminders
            WHERE grant_id = ?
            ORDER BY remind_on, id
        """, (grant_id,)).fetchall()

        totals = db.execute("""
            SELECT
                COALESCE((SELECT SUM(amount) FROM grant_income
                          WHERE grant_id = ?), 0) AS total_income,
                COALESCE((SELECT SUM(gross_amount) FROM grant_invoices
                          WHERE grant_id = ? AND status != 'cancelled'), 0) AS total_invoices,
                COALESCE((SELECT SUM(amount) FROM grant_expenses
                          WHERE grant_id = ?), 0) AS total_expenses
        """, (grant_id, grant_id, grant_id)).fetchone()

    return render_template(
        "grant_detail.html",
        grant=grant,
        income=income,
        invoices=invoices,
        expenses=expenses,
        reports=reports,
        attachments=attachments,
        reminders=reminders,
        totals=totals
    )


@app.route("/")
def dashboard():
    init_db()
    current_month = datetime.now().strftime("%Y-%m")

    with connect() as db:
        # Nalicz brakujące składki do bieżącego miesiąca.
        eligible = db.execute("""
            SELECT id, created_at, monthly_fee
            FROM players
            WHERE active=1
        """).fetchall()

        for player in eligible:
            month = (player["created_at"] or
                     datetime.now().isoformat())[:7]

            while month <= current_month:
                ensure_monthly_charge(db, player["id"], month)

                year, number = map(int, month.split("-"))
                if number == 12:
                    month = f"{year + 1:04d}-01"
                else:
                    month = f"{year:04d}-{number + 1:02d}"

        count = db.execute("""
            SELECT COUNT(*) FROM players WHERE active=1
        """).fetchone()[0]

        fee_check_month = max(current_month, "2027-01")
        paying_players = sum(
            1 for row in db.execute(
                "SELECT id FROM players WHERE active=1"
            ).fetchall()
            if monthly_fee_for(db, row["id"], fee_check_month) > 0
        )

        groups = db.execute("""
            SELECT COUNT(DISTINCT group_name) FROM players
            WHERE active=1 AND group_name IS NOT NULL AND group_name != ''
        """).fetchone()[0]

        group_counts = db.execute("""
            SELECT TRIM(group_name) AS group_name,
                   COUNT(*) AS player_count
            FROM players
            WHERE active=1
              AND group_name IS NOT NULL
              AND TRIM(group_name) != ''
            GROUP BY TRIM(group_name)
            ORDER BY
                CASE
                    WHEN TRIM(group_name) LIKE 'Skrzat%' THEN 1
                    WHEN TRIM(group_name) LIKE 'Żak%' THEN 2
                    WHEN TRIM(group_name) LIKE 'Orlik E2%' THEN 3
                    WHEN TRIM(group_name) LIKE 'Orlik E1%' THEN 4
                    WHEN TRIM(group_name) LIKE 'Młodzik%' THEN 5
                    WHEN TRIM(group_name) LIKE 'Trampkarz%' THEN 6
                    WHEN TRIM(group_name) LIKE 'Senior%' THEN 7
                    WHEN TRIM(group_name) LIKE 'Siatkówka%' THEN 8
                    ELSE 9
                END,
                TRIM(group_name)
        """).fetchall()

        payments_month = db.execute("""
            SELECT COALESCE(SUM(amount), 0)
            FROM payments
            WHERE substr(payment_date, 1, 7)=?
        """, (current_month,)).fetchone()[0]

        # Wpłaty rodzinne liczymy jako jedną transakcję,
        # a nie jako kilka technicznych wpłat dziecięcych.
        payments_count = db.execute("""
            SELECT
                (
                    SELECT COUNT(*)
                    FROM payments p
                    WHERE substr(p.payment_date, 1, 7)=?
                      AND NOT EXISTS (
                          SELECT 1
                          FROM family_payment_parts fpp
                          WHERE fpp.payment_id=p.id
                      )
                )
                +
                (
                    SELECT COUNT(*)
                    FROM family_payments fp
                    WHERE substr(fp.payment_date, 1, 7)=?
                )
        """, (current_month, current_month)).fetchone()[0]

        # Ostatnia wpłata może być indywidualna albo rodzinna.
        last_payment = db.execute("""
            SELECT payment_date, amount
            FROM (
                SELECT p.payment_date, p.amount,
                       p.id AS sort_id, 0 AS payment_type
                FROM payments p
                WHERE substr(p.payment_date, 1, 7)=?
                  AND NOT EXISTS (
                      SELECT 1
                      FROM family_payment_parts fpp
                      WHERE fpp.payment_id=p.id
                  )

                UNION ALL

                SELECT fp.payment_date, fp.amount,
                       fp.id AS sort_id, 1 AS payment_type
                FROM family_payments fp
                WHERE substr(fp.payment_date, 1, 7)=?
            )
            ORDER BY payment_date DESC, payment_type DESC, sort_id DESC
            LIMIT 1
        """, (current_month, current_month)).fetchone()

        current_charges = db.execute("""
            SELECT mc.amount,
                   COALESCE(SUM(pa.amount), 0) AS paid
            FROM monthly_charges mc
            JOIN players p ON p.id=mc.player_id
            LEFT JOIN payment_allocations pa ON pa.charge_id=mc.id
            WHERE mc.month=?
              AND mc.month>='2027-01'
              AND substr(mc.month, 6, 2) NOT IN ('07', '08')
              AND p.active=1
              AND p.monthly_fee>0
              AND (
                  p.fee_exempt=0
                  OR (
                      COALESCE(p.fee_exempt_type, 'permanent')<>'permanent'
                      AND p.fee_exempt_until IS NOT NULL
                      AND mc.month > p.fee_exempt_until
                  )
              )
            GROUP BY mc.id
        """, (current_month,)).fetchall()

        paid_current = sum(
            1 for c in current_charges
            if c["paid"] >= c["amount"]
        )

        due_rows = db.execute("""
            SELECT p.id, p.first_name, p.last_name,
                   mc.month, mc.amount,
                   COALESCE((
                       SELECT SUM(pa.amount)
                       FROM payment_allocations pa
                       WHERE pa.charge_id=mc.id
                   ), 0) AS paid
            FROM players p
            JOIN monthly_charges mc ON mc.player_id=p.id
            WHERE p.active=1
              AND p.monthly_fee>0
              AND mc.month>='2027-01'
              AND mc.month<=?
              AND substr(mc.month, 6, 2) NOT IN ('07', '08')
              AND (
                  p.fee_exempt=0
                  OR (
                      COALESCE(p.fee_exempt_type, 'permanent')<>'permanent'
                      AND p.fee_exempt_until IS NOT NULL
                      AND mc.month > p.fee_exempt_until
                  )
              )
            ORDER BY p.last_name, p.first_name, mc.month
        """, (current_month,)).fetchall()

        arrears_map = {}
        arrears_total = 0

        for r in due_rows:
            remaining = max(0, int(r["amount"]) - int(r["paid"]))
            if remaining <= 0:
                continue

            pid = r["id"]
            if pid not in arrears_map:
                arrears_map[pid] = {
                    "first_name": r["first_name"],
                    "last_name": r["last_name"],
                    "arrears": 0,
                    "months": []
                }

            arrears_map[pid]["arrears"] += remaining
            arrears_map[pid]["months"].append(r["month"])
            arrears_total += remaining

        arrears_list = sorted(
            arrears_map.values(),
            key=lambda p: (p["last_name"], p["first_name"])
        )

        recent = db.execute("""
            SELECT * FROM players ORDER BY id DESC LIMIT 5
        """).fetchall()

        tender_rows = db.execute("""
            SELECT id, name, organizer, competition_name,
                   application_open_at, application_deadline
            FROM grants
            WHERE (application_open_at IS NOT NULL
                   OR application_deadline IS NOT NULL)
              AND status NOT IN ('rejected', 'closed')
            ORDER BY application_open_at, application_deadline, id
        """).fetchall()

        today = datetime.now(ZoneInfo("Europe/Warsaw")).date()
        grant_tenders = []
        for row in tender_rows:
            tender = dict(row)
            try:
                open_date = (
                    datetime.strptime(str(tender["application_open_at"])[:10], "%Y-%m-%d").date()
                    if tender.get("application_open_at") else None
                )
                deadline = (
                    datetime.strptime(str(tender["application_deadline"])[:10], "%Y-%m-%d").date()
                    if tender.get("application_deadline") else None
                )
            except ValueError:
                continue

            if deadline and deadline < today:
                continue
            if not open_date and not deadline:
                continue

            if open_date and today < open_date:
                tender["tender_status"] = "Nabór rozpocznie się"
                tender["tender_days"] = (open_date - today).days
            else:
                tender["tender_status"] = "Trwa nabór"
                tender["tender_days"] = (deadline - today).days if deadline else None

            grant_tenders.append(tender)


    return render_template(
        "dashboard.html",
        players=count,
        paying_players=paying_players,
        groups=groups,
        group_counts=group_counts,
        recent=recent,
        payments_month=payments_month,
        payments_count=payments_count,
        last_payment=last_payment,
        arrears_total=arrears_total,
        paid_current=paid_current,
        arrears_count=len(arrears_list),
        arrears_list=arrears_list,
        current_month=current_month,
        grant_tenders=grant_tenders,
    )

@app.route("/monthly-report")
def monthly_report():
    init_db()
    current_month = datetime.now().strftime("%Y-%m")

    # Lista miesięcy od listopada 2026 do 12 miesięcy naprzód.
    month_options = build_month_options(current_month)

    selected_month = request.args.get("month", current_month)
    allowed_months = [item["value"] for item in month_options]

    if selected_month not in allowed_months:
        selected_month = current_month

    with connect() as db:
        # Uzupełnij naliczenia do wybranego miesiąca.
        eligible = db.execute("""
            SELECT id, created_at, monthly_fee
            FROM players
            WHERE active=1
        """).fetchall()

        for player in eligible:
            month = max(
                "2027-01",
                (player["created_at"] or datetime.now().isoformat())[:7]
            )

            while month <= selected_month:
                ensure_monthly_charge(db, player["id"], month)

                y, m = map(int, month.split("-"))
                if m == 12:
                    month = f"{y + 1:04d}-01"
                else:
                    month = f"{y:04d}-{m + 1:02d}"

        rows = db.execute("""
            SELECT mc.id, mc.player_id,
                   p.first_name, p.last_name,
                   mc.amount,
                   COALESCE(SUM(pa.amount), 0) AS paid
            FROM monthly_charges mc
            JOIN players p ON p.id=mc.player_id
            LEFT JOIN payment_allocations pa ON pa.charge_id=mc.id
            WHERE mc.month=?
              AND mc.month>='2027-01'
              AND substr(mc.month, 6, 2) NOT IN ('07', '08')
              AND p.active=1
              AND p.monthly_fee>0
              AND (
                  p.fee_exempt=0
                  OR (
                      COALESCE(p.fee_exempt_type, 'permanent')<>'permanent'
                      AND p.fee_exempt_until IS NOT NULL
                      AND mc.month > p.fee_exempt_until
                  )
              )
            GROUP BY mc.id
            ORDER BY p.last_name, p.first_name
        """, (selected_month,)).fetchall()

        received = db.execute("""
            SELECT COALESCE(SUM(amount), 0)
            FROM payments
            WHERE substr(payment_date, 1, 7)=?
        """, (selected_month,)).fetchone()[0]

    # Przerwa wakacyjna: raport pokazuje 0 zł, bez naruszania historii.
    if selected_month[5:7] in ("07", "08"):
        rows = []
        received = 0

    required = sum(int(row["amount"]) for row in rows)
    allocated = sum(int(row["paid"]) for row in rows)
    arrears_list = []

    for row in rows:
        remaining = max(0, int(row["amount"]) - int(row["paid"]))
        if remaining > 0:
            arrears_list.append({
                "first_name": row["first_name"],
                "last_name": row["last_name"],
                "amount": remaining
            })

    arrears = sum(item["amount"] for item in arrears_list)

    return render_template(
        "monthly_report.html",
        month_options=month_options,
        selected_month=selected_month,
        current_month=current_month,
        required=required,
        received=int(received or 0),
        allocated=allocated,
        arrears=arrears,
        arrears_list=arrears_list
    )



@app.route("/unpaid-fees")
def unpaid_fees():
    init_db()
    current_month = datetime.now().strftime("%Y-%m")

    month_options = build_month_options(current_month)

    selected_month = request.args.get("month", current_month)
    selected_group = request.args.get("group", "").strip()
    allowed_months = [item["value"] for item in month_options]

    if selected_month not in allowed_months:
        selected_month = current_month

    with connect() as db:
        groups = db.execute("""
            SELECT DISTINCT group_name
            FROM players
            WHERE active=1
              AND group_name IS NOT NULL
              AND TRIM(group_name) != ''
            ORDER BY group_name
        """).fetchall()

        group_options = [row["group_name"] for row in groups]

        if selected_group not in group_options:
            selected_group = ""

        # Dla bieżącego i przyszłych miesięcy aktualizujemy
        # wyłącznie naliczenia bez przypisanych wpłat.
        if selected_month >= current_month and selected_month >= "2027-01":
            eligible = db.execute("""
                SELECT id
                FROM players
                WHERE active=1
                  AND monthly_fee>0
                  AND (created_at IS NULL OR substr(created_at, 1, 7)<=?)
            """, (selected_month,)).fetchall()

            for player in eligible:
                ensure_monthly_charge(db, player["id"], selected_month)

        rows = db.execute("""
            SELECT p.id, p.first_name, p.last_name, p.group_name,
                   mc.amount AS required,
                   COALESCE(SUM(pa.amount), 0) AS paid
            FROM players p
            JOIN monthly_charges mc
                ON mc.player_id=p.id AND mc.month=?
            LEFT JOIN payment_allocations pa ON pa.charge_id=mc.id
            WHERE p.active=1
              AND p.monthly_fee>0
              AND mc.month>='2027-01'
              AND substr(mc.month, 6, 2) NOT IN ('07', '08')
              AND (
                  p.fee_exempt=0
                  OR (
                      COALESCE(p.fee_exempt_type, 'permanent')<>'permanent'
                      AND p.fee_exempt_until IS NOT NULL
                      AND mc.month > p.fee_exempt_until
                  )
              )
              AND (p.created_at IS NULL OR substr(p.created_at, 1, 7)<=?)
              AND (? = '' OR p.group_name = ?)
            GROUP BY p.id, mc.id
            ORDER BY p.last_name, p.first_name
        """, (selected_month, selected_month, selected_group, selected_group)).fetchall()

    # Przerwa wakacyjna: nie pokazujemy historycznych naliczeń jako zaległości.
    if selected_month[5:7] in ("07", "08"):
        rows = []

    players_with_arrears = []
    required_total = 0
    paid_total = 0
    arrears_total = 0

    for row in rows:
        required = int(row["required"] or 0)
        paid = int(row["paid"] or 0)
        remaining = max(0, required - paid)

        required_total += required
        paid_total += min(paid, required)
        arrears_total += remaining

        if remaining > 0:
            players_with_arrears.append({
                "id": row["id"],
                "first_name": row["first_name"],
                "last_name": row["last_name"],
                "group_name": row["group_name"],
                "required": required,
                "paid": paid,
                "remaining": remaining
            })

    return render_template(
        "unpaid_fees.html",
        month_options=month_options,
        selected_month=selected_month,
        group_options=group_options,
        selected_group=selected_group,
        required_total=required_total,
        paid_total=paid_total,
        arrears_total=arrears_total,
        arrears_count=len(players_with_arrears),
        players=players_with_arrears
    )

@app.route("/families", methods=["GET", "POST"])
def families():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        third_fee = request.form.get("third_child_fee", "4000")

        if not name:
            flash("Podaj nazwę rodziny.", "error")
            return redirect(url_for("families"))

        if third_fee not in ("0", "4000"):
            flash("Nieprawidłowa stawka trzeciego dziecka.", "error")
            return redirect(url_for("families"))

        with connect() as db:
            db.execute("""
                INSERT INTO families (name, third_child_fee, created_at)
                VALUES (?, ?, ?)
            """, (name, int(third_fee), datetime.now().isoformat(timespec="seconds")))

        flash("Rodzina została utworzona.", "success")
        return redirect(url_for("families"))

    with connect() as db:
        family_rows = db.execute("""
            SELECT f.*,
                   COUNT(fm.player_id) AS member_count,
                   EXISTS(
                       SELECT 1 FROM family_memberships h
                       WHERE h.family_id=f.id
                   ) AS has_membership_history,
                   EXISTS(
                       SELECT 1 FROM family_payments fp
                       WHERE fp.family_id=f.id
                   ) AS has_payments,
                   EXISTS(
                       SELECT 1 FROM family_memberships future
                       WHERE future.family_id=f.id
                         AND (future.valid_to IS NULL OR future.valid_to >= ?)
                   ) AS has_current_or_future_members
            FROM families f
            LEFT JOIN family_memberships fm
                ON fm.family_id = f.id AND fm.valid_to IS NULL
            WHERE f.archived_at IS NULL
            GROUP BY f.id
            ORDER BY f.name
        """, (datetime.now().date().isoformat(),)).fetchall()

        archived_family_rows = db.execute("""
            SELECT f.*,
                   EXISTS(
                       SELECT 1 FROM family_memberships h
                       WHERE h.family_id=f.id
                   ) AS has_membership_history,
                   EXISTS(
                       SELECT 1 FROM family_payments fp
                       WHERE fp.family_id=f.id
                   ) AS has_payments
            FROM families f
            WHERE f.archived_at IS NOT NULL
            ORDER BY f.name
        """).fetchall()

        members = db.execute("""
            SELECT fm.family_id, fm.position, fm.valid_from,
                   p.id, p.first_name, p.last_name, p.active,
                   p.contract_signed, p.group_name
            FROM family_memberships fm
            JOIN players p ON p.id = fm.player_id
            WHERE fm.valid_to IS NULL
            ORDER BY fm.family_id, fm.position
        """).fetchall()

        all_players = db.execute("""
            SELECT p.id, p.first_name, p.last_name, p.group_name,
                   p.active, p.contract_signed,
                   fm.family_id AS assigned_family_id,
                   fm.position AS family_position
            FROM players p
            LEFT JOIN family_memberships fm
                ON fm.player_id = p.id AND fm.valid_to IS NULL
            ORDER BY p.last_name, p.first_name
        """).fetchall()

        family_payments = db.execute("""
            SELECT fp.*,
                   COALESCE(
                       GROUP_CONCAT(
                           p.first_name || ' ' || p.last_name || ': ' ||
                           printf('%.2f', fpp.amount / 100.0) || ' zł',
                           '; '
                       ),
                       ''
                   ) AS distribution
            FROM family_payments fp
            LEFT JOIN family_payment_parts fpp
                ON fpp.family_payment_id = fp.id
            LEFT JOIN players p ON p.id = fpp.player_id
            GROUP BY fp.id
            ORDER BY fp.payment_date DESC, fp.id DESC
        """).fetchall()

    return render_template(
        "families.html",
        families=family_rows,
        archived_families=archived_family_rows,
        members=members,
        all_players=all_players,
        family_payments=family_payments,
        today=datetime.now().date().isoformat()
    )


@app.route("/families/<int:family_id>/edit", methods=["POST"])
def family_edit(family_id):
    name = request.form.get("name", "").strip()
    third_fee = request.form.get("third_child_fee", "")

    if not name:
        flash("Nazwa rodziny nie może być pusta.", "error")
        return redirect(url_for("families"))

    if third_fee not in ("0", "4000"):
        flash("Nieprawidłowa stawka trzeciego dziecka.", "error")
        return redirect(url_for("families"))

    try:
        with connect() as db:
            family = db.execute(
                "SELECT id, name, third_child_fee, archived_at FROM families WHERE id=?",
                (family_id,)
            ).fetchone()

            if not family or family["archived_at"]:
                raise ValueError("Nie znaleziono aktywnej rodziny.")

            duplicate = db.execute("""
                SELECT id FROM families
                WHERE lower(name)=lower(?) AND id!=?
            """, (name, family_id)).fetchone()

            if duplicate:
                raise ValueError("Rodzina o takiej nazwie już istnieje.")

            before = {
                "name": family["name"],
                "third_child_fee": family["third_child_fee"],
            }
            after = {
                "name": name,
                "third_child_fee": int(third_fee),
            }

            db.execute("""
                UPDATE families
                SET name=?, third_child_fee=?
                WHERE id=?
            """, (name, int(third_fee), family_id))

            if before != after:
                audit_log(
                    db, "family_update", "family", family_id,
                    {"before": before, "after": after}
                )

        flash("Dane rodziny zostały zaktualizowane.", "success")
    except ValueError as e:
        flash(str(e), "error")
    except Exception as e:
        flash(f"Nie udało się edytować rodziny: {e}", "error")

    return redirect(url_for("families"))


@app.route("/families/<int:family_id>/delete", methods=["POST"])
def family_delete(family_id):
    try:
        with connect() as db:
            family = db.execute(
                "SELECT id, name, third_child_fee, archived_at FROM families WHERE id=?",
                (family_id,)
            ).fetchone()

            if not family or family["archived_at"]:
                raise ValueError("Nie znaleziono aktywnej rodziny.")

            has_memberships = db.execute("""
                SELECT 1 FROM family_memberships
                WHERE family_id=? LIMIT 1
            """, (family_id,)).fetchone()

            has_legacy_members = db.execute("""
                SELECT 1 FROM family_members
                WHERE family_id=? LIMIT 1
            """, (family_id,)).fetchone()

            has_payments = db.execute("""
                SELECT 1 FROM family_payments
                WHERE family_id=? LIMIT 1
            """, (family_id,)).fetchone()

            if has_memberships or has_legacy_members or has_payments:
                raise ValueError(
                    "Nie można usunąć rodziny z historią przypisań lub wpłat. "
                    "Taką rodzinę można zarchiwizować."
                )

            audit_log(
                db, "family_delete", "family", family_id,
                {
                    "name": family["name"],
                    "third_child_fee": family["third_child_fee"],
                }
            )

            db.execute("DELETE FROM families WHERE id=?", (family_id,))

        flash("Pusta rodzina została usunięta.", "success")
    except ValueError as e:
        flash(str(e), "error")
    except Exception as e:
        flash(f"Nie udało się usunąć rodziny: {e}", "error")

    return redirect(url_for("families"))


@app.route("/families/<int:family_id>/archive", methods=["POST"])
def family_archive(family_id):
    try:
        today = datetime.now().date().isoformat()

        with connect() as db:
            family = db.execute(
                "SELECT id, name, archived_at FROM families WHERE id=?",
                (family_id,)
            ).fetchone()

            if not family or family["archived_at"]:
                raise ValueError("Nie znaleziono aktywnej rodziny.")

            future_members = db.execute("""
                SELECT 1 FROM family_memberships
                WHERE family_id=?
                  AND (valid_to IS NULL OR valid_to >= ?)
                LIMIT 1
            """, (family_id, today)).fetchone()

            if future_members:
                raise ValueError(
                    "Najpierw usuń lub zakończ aktualne i przyszłe przypisania "
                    "zawodników. Zmiany składu obowiązują od następnego miesiąca."
                )

            archived_at = datetime.now().isoformat(timespec="seconds")

            db.execute("""
                UPDATE families
                SET archived_at=?
                WHERE id=?
            """, (archived_at, family_id))

            audit_log(
                db, "family_archive", "family", family_id,
                {
                    "name": family["name"],
                    "archived_at_before": None,
                    "archived_at_after": archived_at,
                }
            )

        flash("Rodzina została zarchiwizowana. Jej historia pozostała w bazie.", "success")
    except ValueError as e:
        flash(str(e), "error")
    except Exception as e:
        flash(f"Nie udało się zarchiwizować rodziny: {e}", "error")

    return redirect(url_for("families"))


@app.route("/families/<int:family_id>/restore", methods=["POST"])
def family_restore(family_id):
    try:
        with connect() as db:
            family = db.execute(
                "SELECT id, name, archived_at FROM families WHERE id=?",
                (family_id,)
            ).fetchone()

            if not family or not family["archived_at"]:
                raise ValueError("Nie znaleziono zarchiwizowanej rodziny.")

            db.execute("""
                UPDATE families
                SET archived_at=NULL
                WHERE id=?
            """, (family_id,))

            audit_log(
                db, "family_restore", "family", family_id,
                {
                    "name": family["name"],
                    "archived_at_before": family["archived_at"],
                    "archived_at_after": None,
                }
            )

        flash("Rodzina została przywrócona.", "success")
    except ValueError as e:
        flash(str(e), "error")
    except Exception as e:
        flash(f"Nie udało się przywrócić rodziny: {e}", "error")

    return redirect(url_for("families"))


@app.route("/families/<int:family_id>/members", methods=["POST"])
def family_members_save(family_id):
    raw_ids = request.form.getlist("player_ids")

    try:
        player_ids = [int(value) for value in raw_ids]

        if len(player_ids) != len(set(player_ids)):
            raise ValueError("Zawodnik został wybrany więcej niż raz.")

        positions = {}
        for player_id in player_ids:
            position = int(request.form.get(f"position_{player_id}", ""))
            if position < 1:
                raise ValueError("Kolejność musi być większa od zera.")
            positions[player_id] = position

        if sorted(positions.values()) != list(range(1, len(player_ids) + 1)):
            raise ValueError("Kolejność musi wynosić 1, 2, 3 itd., bez powtórzeń.")

        today = datetime.now().date()
        next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        valid_from = next_month.isoformat()
        valid_to = (next_month - timedelta(days=1)).isoformat()

        with connect() as db:
            family = db.execute(
                "SELECT id, name, archived_at FROM families WHERE id=?",
                (family_id,)
            ).fetchone()

            if not family:
                raise ValueError("Nie znaleziono wybranej rodziny.")
            if family["archived_at"]:
                raise ValueError("Nie można zmieniać składu zarchiwizowanej rodziny.")

            if player_ids:
                placeholders = ",".join("?" for _ in player_ids)

                found = db.execute(
                    f"SELECT id FROM players WHERE id IN ({placeholders})",
                    player_ids
                ).fetchall()

                if len(found) != len(player_ids):
                    raise ValueError("Nie znaleziono jednego z wybranych zawodników.")

                other_family = db.execute(
                    f"""
                    SELECT p.first_name, p.last_name, f.name
                    FROM family_memberships fm
                    JOIN players p ON p.id=fm.player_id
                    JOIN families f ON f.id=fm.family_id
                    WHERE fm.family_id != ?
                      AND fm.player_id IN ({placeholders})
                      AND fm.valid_from <= ?
                      AND (fm.valid_to IS NULL OR fm.valid_to >= ?)
                    LIMIT 1
                    """,
                    [family_id] + player_ids + [valid_from, valid_from]
                ).fetchone()

                if other_family:
                    raise ValueError(
                        f"{other_family['first_name']} {other_family['last_name']} "
                        f"jest już przypisany do rodziny „{other_family['name']}”. "
                        "Najpierw zaplanuj usunięcie go z tamtej rodziny."
                    )

            # Sprawdzamy skład, który będzie obowiązywał od następnego miesiąca.
            planned_rows = db.execute("""
                SELECT player_id, position
                FROM family_memberships
                WHERE family_id=?
                  AND valid_from <= ?
                  AND (valid_to IS NULL OR valid_to >= ?)
            """, (family_id, valid_from, valid_from)).fetchall()

            planned = {row["player_id"]: row["position"] for row in planned_rows}

            if planned == positions:
                flash("Skład rodziny bez zmian. Historia nie została zmodyfikowana.", "success")
                return redirect(url_for("families"))

            # Pobieramy skład obowiązujący dzisiaj.
            current_rows = db.execute("""
                SELECT id, player_id, position
                FROM family_memberships
                WHERE family_id=?
                  AND valid_from <= ?
                  AND (valid_to IS NULL OR valid_to >= ?)
            """, (family_id, today.isoformat(), today.isoformat())).fetchall()

            current = {
                row["player_id"]: row
                for row in current_rows
            }

            # Usuwamy wyłącznie przyszłe plany tej rodziny.
            db.execute("""
                DELETE FROM family_memberships
                WHERE family_id=? AND valid_from > ?
            """, (family_id, today.isoformat()))

            # Zachowujemy dotychczasową historię do końca bieżącego miesiąca.
            for player_id, row in current.items():
                if positions.get(player_id) == row["position"]:
                    # Ten sam zawodnik na tej samej pozycji pozostaje w rodzinie.
                    db.execute("""
                        UPDATE family_memberships
                        SET valid_to=NULL
                        WHERE id=?
                    """, (row["id"],))
                else:
                    # Usunięcie lub zmiana kolejności od następnego miesiąca.
                    db.execute("""
                        UPDATE family_memberships
                        SET valid_to=?
                        WHERE id=?
                    """, (valid_to, row["id"]))

            # Dodajemy tylko nowe przypisania lub zmienione pozycje.
            for player_id, position in positions.items():
                old = current.get(player_id)

                if old is not None and old["position"] == position:
                    continue

                db.execute("""
                    INSERT INTO family_memberships
                    (family_id, player_id, position, valid_from)
                    VALUES (?, ?, ?, ?)
                """, (family_id, player_id, position, valid_from))

            audit_log(
                db, "family_members_update", "family", family_id,
                {
                    "family": family["name"],
                    "effective_from": valid_from,
                    "before": [
                        {"player_id": player_id, "position": position}
                        for player_id, position in sorted(planned.items())
                    ],
                    "after": [
                        {"player_id": player_id, "position": position}
                        for player_id, position in sorted(positions.items())
                    ],
                }
            )

        flash(
            f"Skład rodziny zapisany. Nowy skład obowiązuje od {valid_from}. "
            "Historia wcześniejszych przypisań została zachowana.",
            "success"
        )

    except ValueError as e:
        flash(str(e), "error")
    except Exception as e:
        flash(f"Nie udało się zapisać składu rodziny: {e}", "error")

    return redirect(url_for("families"))


@app.route("/families/<int:family_id>/payments/<int:payment_id>/edit", methods=["GET"])
def family_payment_edit(family_id, payment_id):
    with connect() as db:
        payment = db.execute("""
            SELECT * FROM family_payments
            WHERE id=? AND family_id=?
        """, (payment_id, family_id)).fetchone()

        family = db.execute("""
            SELECT id, name FROM families WHERE id=?
        """, (family_id,)).fetchone()

    if payment is None or family is None:
        abort(404)

    return render_template(
        "family_payment_edit.html",
        payment=payment,
        family=family,
        today=datetime.now().date().isoformat()
    )


@app.route("/families/<int:family_id>/payments/<int:payment_id>/delete", methods=["POST"])
def family_payment_delete(family_id, payment_id):
    try:
        with connect() as db:
            payment = db.execute("""
                SELECT * FROM family_payments
                WHERE id=? AND family_id=?
            """, (payment_id, family_id)).fetchone()

            if payment is None:
                abort(404)

            bank_table_exists = db.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='bank_transactions'
            """).fetchone()

            if bank_table_exists:
                bank_payment = db.execute("""
                    SELECT id FROM bank_transactions
                    WHERE posted_family_payment_id=?
                      AND posting_status='posted'
                    LIMIT 1
                """, (payment_id,)).fetchone()

                if bank_payment:
                    raise ValueError(
                        "Nie można usunąć wpłaty rodzinnej zaksięgowanej "
                        "z importu bankowego."
                    )

            family = db.execute(
                "SELECT name FROM families WHERE id=?",
                (family_id,)
            ).fetchone()

            child_payments = db.execute("""
                SELECT payment_id, player_id, amount
                FROM family_payment_parts
                WHERE family_payment_id=?
            """, (payment_id,)).fetchall()

            audit_log(
                db, "family_payment_delete", "family_payment", payment_id,
                {
                    "family_id": family_id,
                    "family": family["name"] if family else None,
                    "amount": payment["amount"],
                    "payment_date": payment["payment_date"],
                    "parts": [
                        {
                            "payment_id": part["payment_id"],
                            "player_id": part["player_id"],
                            "amount": part["amount"],
                        }
                        for part in child_payments
                    ],
                }
            )

            for child_payment in child_payments:
                db.execute("""
                    DELETE FROM payment_allocations WHERE payment_id=?
                """, (child_payment["payment_id"],))

            db.execute("""
                DELETE FROM family_payment_parts
                WHERE family_payment_id=?
            """, (payment_id,))

            for child_payment in child_payments:
                db.execute("""
                    DELETE FROM payments WHERE id=?
                """, (child_payment["payment_id"],))

            db.execute("""
                DELETE FROM family_payments WHERE id=?
            """, (payment_id,))

        flash("Wpłata rodzinna została usunięta. Składki ponownie są nierozliczone.", "success")

    except Exception as e:
        if getattr(e, "code", None) == 404:
            raise
        flash(f"Nie udało się usunąć wpłaty rodzinnej: {e}", "error")


    return redirect(url_for("families"))


def post_family_payment(db, family_id, amount, payment_date, description="", edit_payment_id=None):
    """Księguje wpłatę rodzinną i rozdziela ją na należności dzieci."""
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise ValueError("Kwota wpłaty musi być dodatnią liczbą całkowitą groszy.")

    try:
        parsed_date = datetime.strptime(payment_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError("Nieprawidłowa data wpłaty. Wymagany format RRRR-MM-DD.")

    if parsed_date > datetime.now().date():
        raise ValueError("Data wpłaty nie może być datą przyszłą.")

    payment_month = parsed_date.strftime("%Y-%m")
    def next_month(month):
        year, number = map(int, month.split('-'))
        if number == 12:
            return f'{year + 1:04d}-01'
        return f'{year:04d}-{number + 1:02d}'

    if edit_payment_id is not None:
        bank_table_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bank_transactions'"
        ).fetchone()

        if bank_table_exists:
            bank_payment = db.execute(
                "SELECT id FROM bank_transactions "
                "WHERE posted_family_payment_id=? AND posting_status='posted' LIMIT 1",
                (edit_payment_id,)
            ).fetchone()

            if bank_payment:
                raise ValueError(
                    "Nie można edytować wpłaty rodzinnej zaksięgowanej "
                    "z importu bankowego."
                )

        old_payment = db.execute('\n                    SELECT * FROM family_payments\n                    WHERE id=? AND family_id=?\n                ', (edit_payment_id, family_id)).fetchone()
        if old_payment is None:
            raise ValueError('Nie znaleziono wpłaty rodzinnej.')
        old_parts = db.execute('\n                    SELECT player_id, amount\n                    FROM family_payment_parts\n                    WHERE family_payment_id=?\n                ', (edit_payment_id,)).fetchall()
        child_payment_ids = db.execute('\n                    SELECT payment_id FROM family_payment_parts\n                    WHERE family_payment_id=?\n                ', (edit_payment_id,)).fetchall()
        for child_payment in child_payment_ids:
            db.execute('\n                        DELETE FROM payment_allocations WHERE payment_id=?\n                    ', (child_payment['payment_id'],))
        db.execute('\n                    DELETE FROM family_payment_parts\n                    WHERE family_payment_id=?\n                ', (edit_payment_id,))
        for child_payment in child_payment_ids:
            db.execute('DELETE FROM payments WHERE id=?', (child_payment['payment_id'],))
        db.execute('\n                    DELETE FROM family_payments WHERE id=?\n                ', (edit_payment_id,))
    family = db.execute('\n                SELECT id, name, archived_at\n                FROM families\n                WHERE id=?\n            ', (family_id,)).fetchone()
    if not family:
        raise ValueError('Nie znaleziono rodziny.')
    if family['archived_at']:
        raise ValueError('Nie można przyjmować wpłat na zarchiwizowaną rodzinę.')
    rows = db.execute('\n                SELECT fm.player_id, fm.position,\n                       fm.valid_from, fm.valid_to,\n                       p.first_name, p.last_name,\n                       p.created_at, p.active, p.fee_exempt\n                FROM family_memberships fm\n                JOIN players p ON p.id=fm.player_id\n                WHERE fm.family_id=?\n                  AND p.active=1\n                  AND p.fee_exempt=0\n                ORDER BY fm.position, fm.player_id\n            ', (family_id,)).fetchall()
    ranges = {}
    for row in rows:
        start = row['valid_from'][:7]
        if row['valid_from'][8:10] != '01':
            start = next_month(start)
        created = (row['created_at'] or '2026-12-01')[:7]
        start = max(start, created)
        end = row['valid_to'][:7] if row['valid_to'] else None
        if end and start > end:
            continue
        ranges.setdefault(row['player_id'], []).append({'start': start, 'end': end, 'position': row['position'], 'first_name': row['first_name'], 'last_name': row['last_name']})
    if not ranges:
        raise ValueError('Rodzina nie ma aktywnych zawodników uprawnionych do rozliczenia.')

    def membership_for_month(player_id, month):
        for item in ranges.get(player_id, []):
            if item['start'] <= month and (item['end'] is None or item['end'] >= month):
                return item
        return None

    def get_charge_rows():
        ids = list(ranges)
        placeholders = ','.join(('?' for _ in ids))
        result = db.execute(f'\n                    SELECT mc.id, mc.player_id, mc.month, mc.amount,\n                           mc.amount - COALESCE(SUM(pa.amount), 0) AS balance\n                    FROM monthly_charges mc\n                    LEFT JOIN payment_allocations pa ON pa.charge_id=mc.id\n                    WHERE mc.player_id IN ({placeholders})\n                    GROUP BY mc.id\n                ', ids).fetchall()
        eligible = []
        for charge in result:
            membership = membership_for_month(charge['player_id'], charge['month'])
            if membership:
                eligible.append({'id': charge['id'], 'player_id': charge['player_id'], 'month': charge['month'], 'balance': max(0, int(charge['balance'])), 'position': membership['position']})
        return sorted(eligible, key=lambda c: (c['month'], c['position'], c['player_id']))
    first_month = min((item['start'] for player_ranges in ranges.values() for item in player_ranges))
    generated_until = max(first_month, payment_month)
    month = first_month
    while month <= generated_until:
        for player_id in ranges:
            if membership_for_month(player_id, month):
                ensure_monthly_charge(db, player_id, month)
        month = next_month(month)
    charges = get_charge_rows()
    outstanding = sum((c['balance'] for c in charges))
    attempts = 0
    while outstanding < amount and attempts < 120:
        month = next_month(generated_until)
        generated_until = month
        attempts += 1
        for player_id in ranges:
            if membership_for_month(player_id, month):
                ensure_monthly_charge(db, player_id, month)
        charges = get_charge_rows()
        outstanding = sum((c['balance'] for c in charges))
        if not any((membership_for_month(pid, next_month(month)) and monthly_fee_for(db, pid, next_month(month)) > 0 for pid in ranges)):
            if outstanding < amount:
                break
    remaining = amount
    allocations_by_player = {}
    allocations = []
    for charge in charges:
        if remaining <= 0:
            break
        allocated = min(remaining, charge['balance'])
        if allocated <= 0:
            continue
        allocations.append({'player_id': charge['player_id'], 'charge_id': charge['id'], 'amount': allocated})
        allocations_by_player[charge['player_id']] = allocations_by_player.get(charge['player_id'], 0) + allocated
        remaining -= allocated
    if not allocations_by_player:
        raise ValueError('Nie znaleziono składek rodzinnych, do których można przypisać wpłatę.')
    first_player_id = next(iter(allocations_by_player))
    allocations_by_player[first_player_id] += remaining
    cursor = db.execute('\n                INSERT INTO family_payments\n                (family_id, amount, payment_date, description)\n                VALUES (?, ?, ?, ?)\n            ', (family_id, amount, payment_date, description))
    family_payment_id = cursor.lastrowid
    for player_id, child_amount in allocations_by_player.items():
        player_description = f"Wpłata rodzinna #{family_payment_id} – {family['name']}"
        if description:
            player_description += f': {description}'
        payment_cursor = db.execute('\n                    INSERT INTO payments\n                    (player_id, amount, payment_date, description)\n                    VALUES (?, ?, ?, ?)\n                ', (player_id, child_amount, payment_date, player_description))
        payment_id = payment_cursor.lastrowid
        db.execute('\n                    INSERT INTO family_payment_parts\n                    (family_payment_id, payment_id, player_id, amount)\n                    VALUES (?, ?, ?, ?)\n                ', (family_payment_id, payment_id, player_id, child_amount))
        for allocation in allocations:
            if allocation['player_id'] != player_id:
                continue
            db.execute('\n                        INSERT INTO payment_allocations\n                        (payment_id, charge_id, amount)\n                        VALUES (?, ?, ?)\n                    ', (payment_id, allocation['charge_id'], allocation['amount']))
    saved_total = sum(allocations_by_player.values())
    if saved_total != amount:
        raise ValueError('Błąd kontroli sumy wpłaty rodzinnej.')
    new_parts = [{'player_id': player_id, 'amount': child_amount} for player_id, child_amount in allocations_by_player.items()]
    if edit_payment_id is not None:
        audit_log(db, 'family_payment_update', 'family_payment', family_payment_id, {'family_id': family_id, 'family': family['name'], 'before': {'amount': old_payment['amount'], 'payment_date': old_payment['payment_date'], 'parts': [{'player_id': part['player_id'], 'amount': part['amount']} for part in old_parts]}, 'after': {'amount': amount, 'payment_date': payment_date, 'parts': new_parts}})
    else:
        audit_log(db, 'family_payment_create', 'family_payment', family_payment_id, {'family_id': family_id, 'family': family['name'], 'amount': amount, 'payment_date': payment_date, 'parts': new_parts})
    return family_payment_id



@app.route("/families/<int:family_id>/payments/new", methods=["POST"])
def family_payment_new(family_id):
    try:
        raw_amount = request.form.get("amount", "").strip().replace(",", ".")
        amount_decimal = Decimal(raw_amount) * 100

        if not amount_decimal.is_finite():
            raise ValueError("Nieprawidłowa kwota.")
        if amount_decimal != amount_decimal.to_integral_value():
            raise ValueError("Kwota może mieć maksymalnie dwa miejsca po przecinku.")

        amount = int(amount_decimal)
        if amount <= 0:
            raise ValueError("Kwota wpłaty musi być większa od zera.")

        payment_date = request.form.get("payment_date", "").strip()
        parsed_date = datetime.strptime(payment_date, "%Y-%m-%d").date()
        if parsed_date > datetime.now().date():
            raise ValueError("Data wpłaty nie może być datą przyszłą.")

        description = request.form.get("description", "").strip()
        edit_payment_id = request.form.get("edit_payment_id", "").strip()
        edit_payment_id = int(edit_payment_id) if edit_payment_id else None

        with connect() as db:
            post_family_payment(
                db, family_id, amount, payment_date,
                description, edit_payment_id
            )

        if edit_payment_id is not None:
            flash(
                "Wpłata rodzinna została zaktualizowana i ponownie rozdzielona na składki dzieci.",
                "success"
            )
        else:
            flash(
                "Wpłata rodzinna została zapisana i rozdzielona na składki dzieci.",
                "success"
            )

    except (ValueError, InvalidOperation) as e:
        flash(str(e), "error")
    except Exception as e:
        flash(f"Nie udało się zapisać wpłaty rodzinnej: {e}", "error")

    return redirect(url_for("families"))



@app.route("/players")
def players():
    search = request.args.get("q", "").strip()
    with connect() as db:
        rows = db.execute("""
            SELECT * FROM players
            WHERE active=1 AND (
                first_name LIKE ? OR last_name LIKE ? OR group_name LIKE ?
            )
        """, (f"%{search}%", f"%{search}%", f"%{search}%")).fetchall()
    rows = sorted(
        rows,
        key=lambda p: (polish_sort_key(p["last_name"]), polish_sort_key(p["first_name"]))
    )
    return render_template("players.html", players=rows, search=search)

@app.route("/coaches")
def coaches():
    search = request.args.get("q", "").strip()
    show_inactive = request.args.get("inactive") == "1"

    with connect() as db:
        rows = db.execute("""
            SELECT c.*,
                   GROUP_CONCAT(cg.group_name, ', ') AS groups
            FROM coaches c
            LEFT JOIN coach_groups cg ON cg.coach_id = c.id
            WHERE c.active = ?
              AND (
                  c.first_name LIKE ?
                  OR c.last_name LIKE ?
                  OR c.license_type LIKE ?
                  OR cg.group_name LIKE ?
              )
            GROUP BY c.id
            ORDER BY c.last_name, c.first_name
        """, (
            0 if show_inactive else 1,
            f"%{search}%", f"%{search}%",
            f"%{search}%", f"%{search}%"
        )).fetchall()

    return render_template(
        "coaches.html",
        coaches=rows,
        search=search,
        show_inactive=show_inactive
    )



COACH_LICENSE_TYPES = [
    "Brak licencji",
    "UEFA C",
    "UEFA B",
    "UEFA A",
    "UEFA Pro",
    "UEFA B Youth",
    "UEFA A Youth",
    "Inna",
]


def coach_form_data(coach=None):
    with connect() as db:
        groups = db.execute("""
            SELECT DISTINCT group_name
            FROM players
            WHERE active=1
              AND group_name IS NOT NULL
              AND TRIM(group_name) != ''
            ORDER BY group_name
        """).fetchall()

        assigned = db.execute(
            "SELECT group_name FROM coach_groups WHERE coach_id=? ORDER BY group_name",
            (coach["id"],)
        ).fetchall() if coach else []

    return {
        "coach": coach,
        "group_options": [row["group_name"] for row in groups],
        "assigned_groups": [row["group_name"] for row in assigned],
        "license_types": COACH_LICENSE_TYPES,
    }


@app.route("/coaches/new", methods=["GET", "POST"])
def coach_new():
    if request.method == "POST":
        photo = None
        license_file = None
        try:
            first = request.form.get("first_name", "").strip()
            last = request.form.get("last_name", "").strip()
            if not first or not last:
                raise ValueError("Imię i nazwisko są wymagane.")

            rate_value = Decimal(request.form.get("hourly_rate", "0").replace(",", "."))
            if not rate_value.is_finite():
                raise ValueError("Podaj prawidłową stawkę godzinową.")
            if rate_value < 0:
                raise ValueError("Stawka godzinowa nie może być ujemna.")
            if rate_value != rate_value.quantize(Decimal("0.01")):
                raise ValueError("Stawka może mieć maksymalnie dwa miejsca po przecinku.")
            rate = int(rate_value * 100)

            license_type = request.form.get("license_type", "Brak licencji")
            if license_type not in COACH_LICENSE_TYPES:
                raise ValueError("Nieprawidłowy rodzaj licencji.")

            with connect() as db:
                available = {
                    row["group_name"] for row in db.execute("""
                        SELECT DISTINCT group_name FROM players
                        WHERE active=1 AND group_name IS NOT NULL
                          AND TRIM(group_name) != ''
                    """).fetchall()
                }

                selected = list(dict.fromkeys(request.form.getlist("groups")))
                if not set(selected).issubset(available):
                    raise ValueError("Wybrano nieprawidłową grupę treningową.")

            photo = save_coach_photo(request.files.get("photo"))
            license_file = save_coach_license(request.files.get("license_file"))

            with connect() as db:
                cur = db.execute("""
                    INSERT INTO coaches (
                        first_name, last_name, phone, email, photo, hourly_rate,
                        license_type, license_number, license_obtained_date,
                        license_expiry_date, license_file, license_filename,
                        additional_qualifications, additional_info, active,
                        created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)
                """, (
                    first, last,
                    request.form.get("phone", "").strip(),
                    request.form.get("email", "").strip(),
                    photo, rate, license_type,
                    request.form.get("license_number", "").strip(),
                    request.form.get("license_obtained_date", "").strip(),
                    request.form.get("license_expiry_date", "").strip(),
                    license_file[0] if license_file else None,
                    license_file[1] if license_file else None,
                    request.form.get("additional_qualifications", "").strip(),
                    request.form.get("additional_info", "").strip(),
                    datetime.now().isoformat(timespec="seconds")
                ))
                coach_id = cur.lastrowid

                for group in selected:
                    db.execute(
                        "INSERT INTO coach_groups (coach_id, group_name) VALUES (?,?)",
                        (coach_id, group)
                    )

            flash("Trener został dodany.", "success")
            return redirect(url_for("coach_detail", coach_id=coach_id))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")

    return render_template("coach_form.html", **coach_form_data())


@app.route("/coaches/<int:coach_id>/edit", methods=["GET", "POST"])
def coach_edit(coach_id):
    coach = get_coach(coach_id)

    if request.method == "POST":
        new_photo = None
        new_license = None
        try:
            first = request.form.get("first_name", "").strip()
            last = request.form.get("last_name", "").strip()
            if not first or not last:
                raise ValueError("Imię i nazwisko są wymagane.")

            rate_value = Decimal(request.form.get("hourly_rate", "0").replace(",", "."))
            if not rate_value.is_finite():
                raise ValueError("Podaj prawidłową stawkę godzinową.")
            if rate_value < 0:
                raise ValueError("Stawka godzinowa nie może być ujemna.")
            if rate_value != rate_value.quantize(Decimal("0.01")):
                raise ValueError("Stawka może mieć maksymalnie dwa miejsca po przecinku.")
            rate = int(rate_value * 100)

            license_type = request.form.get("license_type", "Brak licencji")
            if license_type not in COACH_LICENSE_TYPES:
                raise ValueError("Nieprawidłowy rodzaj licencji.")

            with connect() as db:
                available = {
                    row["group_name"] for row in db.execute("""
                        SELECT DISTINCT group_name FROM players
                        WHERE active=1 AND group_name IS NOT NULL
                          AND TRIM(group_name) != ''
                    """).fetchall()
                }

                selected = list(dict.fromkeys(request.form.getlist("groups")))
                if not set(selected).issubset(available):
                    raise ValueError("Wybrano nieprawidłową grupę treningową.")

            new_photo = save_coach_photo(request.files.get("photo"))
            new_license = save_coach_license(request.files.get("license_file"))

            photo = new_photo or coach["photo"]
            license_name = new_license[0] if new_license else coach["license_file"]
            license_original = new_license[1] if new_license else coach["license_filename"]

            with connect() as db:
                db.execute("""
                    UPDATE coaches SET
                        first_name=?, last_name=?, phone=?, email=?, photo=?,
                        hourly_rate=?, license_type=?, license_number=?,
                        license_obtained_date=?, license_expiry_date=?,
                        license_file=?, license_filename=?,
                        additional_qualifications=?, additional_info=?,
                        updated_at=?
                    WHERE id=?
                """, (
                    first, last,
                    request.form.get("phone", "").strip(),
                    request.form.get("email", "").strip(),
                    photo, rate, license_type,
                    request.form.get("license_number", "").strip(),
                    request.form.get("license_obtained_date", "").strip(),
                    request.form.get("license_expiry_date", "").strip(),
                    license_name, license_original,
                    request.form.get("additional_qualifications", "").strip(),
                    request.form.get("additional_info", "").strip(),
                    datetime.now().isoformat(timespec="seconds"),
                    coach_id
                ))

                db.execute("DELETE FROM coach_groups WHERE coach_id=?", (coach_id,))
                for group in selected:
                    db.execute(
                        "INSERT INTO coach_groups (coach_id, group_name) VALUES (?,?)",
                        (coach_id, group)
                    )

            flash("Dane trenera zostały zapisane.", "success")
            return redirect(url_for("coach_detail", coach_id=coach_id))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")

    return render_template("coach_form.html", **coach_form_data(coach))


@app.route("/coaches/<int:coach_id>")
def coach_detail(coach_id):
    coach = get_coach(coach_id)
    with connect() as db:
        groups = db.execute("""
            SELECT group_name FROM coach_groups
            WHERE coach_id=? ORDER BY group_name
        """, (coach_id,)).fetchall()

    return render_template(
        "coach_detail.html", coach=coach,
        groups=[row["group_name"] for row in groups]
    )


@app.route("/coaches/photos/<path:filename>")
def coach_photo(filename):
    return send_from_directory(COACH_PHOTOS, filename)


@app.route("/coaches/<int:coach_id>/license/download")
def coach_license_download(coach_id):
    coach = get_coach(coach_id)
    if not coach["license_file"]:
        abort(404)

    return send_from_directory(
        COACH_LICENSES,
        coach["license_file"],
        as_attachment=True,
        download_name=coach["license_filename"] or "licencja"
    )


@app.route("/coaches/<int:coach_id>/deactivate", methods=["POST"])
def coach_deactivate(coach_id):
    coach = get_coach(coach_id)
    with connect() as db:
        db.execute("UPDATE coaches SET active=0 WHERE id=?", (coach_id,))
    flash("Trener został oznaczony jako nieaktywny. Dane i przypisania zachowano.", "success")
    return redirect(url_for("coaches"))


@app.route("/coaches/<int:coach_id>/activate", methods=["POST"])
def coach_activate(coach_id):
    get_coach(coach_id)
    with connect() as db:
        db.execute("UPDATE coaches SET active=1 WHERE id=?", (coach_id,))
    flash("Trener został ponownie aktywowany.", "success")
    return redirect(url_for("coach_detail", coach_id=coach_id))


@app.route("/players/import", methods=["GET", "POST"])
def player_import():
    with connect() as db:
        groups = [row["group_name"] for row in db.execute("""
            SELECT group_name FROM coach_groups
            UNION
            SELECT group_name FROM player_groups
            UNION
            SELECT TRIM(group_name) AS group_name FROM players
                WHERE active=1 AND group_name IS NOT NULL AND TRIM(group_name) != ''
            UNION
            SELECT group_name FROM training_schedule
            UNION
            SELECT group_name FROM training_sessions
            ORDER BY group_name
        """).fetchall()]

    raw_text = ""
    selected_group = ""
    preview_rows = []
    errors = []
    added_count = None
    assigned_existing_count = 0
    duplicate_count = 0

    if request.method == "POST":
        raw_text = request.form.get("raw_text", "")
        selected_group = request.form.get("group_name", "").strip()
        action = request.form.get("action", "preview")

        if selected_group not in groups:
            errors.append("Wybierz prawidłową grupę treningową.")
        else:
            parsed, errors = parse_pzpn_import(raw_text)
            if not parsed and not errors:
                errors.append("Nie znaleziono żadnych poprawnych zawodników na liście.")

            numbers = list(dict.fromkeys(row["pzpn_number"] for row in parsed))

            with connect() as db:
                all_players = db.execute(
                    "SELECT id, first_name, last_name, birth_date, pzpn_number "
                    "FROM players"
                ).fetchall()

            def match_name(value):
                return re.sub(r"\s+", " ", (value or "").strip()).casefold()

            players_by_number = {}
            for player in all_players:
                number = (player["pzpn_number"] or "").strip()
                if number:
                    players_by_number.setdefault(number, []).append(player)

            resolutions = {}
            player_number_claims = {}

            for row in parsed:
                number = row["pzpn_number"]
                if number in resolutions:
                    continue

                exact_players = players_by_number.get(number, [])

                if len(exact_players) > 1:
                    resolutions[number] = {
                        "player": None,
                        "matched_by": None,
                        "ambiguous": False,
                        "conflict": True,
                        "candidates": exact_players,
                    }
                    continue

                exact_player = exact_players[0] if exact_players else None

                if exact_player:
                    resolutions[number] = {
                        "player": exact_player,
                        "matched_by": "number",
                        "ambiguous": False,
                        "conflict": False,
                        "candidates": [],
                    }
                    continue

                imported_first = match_name(row["first_name"])
                imported_last = match_name(row["last_name"])

                name_candidates = [
                    player for player in all_players
                    if match_name(player["first_name"]) == imported_first
                    and match_name(player["last_name"]) == imported_last
                ]

                candidates = [
                    player for player in name_candidates
                    if not (player["birth_date"] or "").strip()
                    or player["birth_date"] == row["birth_date"]
                ]

                if len(candidates) > 1 or (
                    len(candidates) == 1
                    and not (candidates[0]["birth_date"] or "").strip()
                    and len(name_candidates) > 1
                ):
                    resolutions[number] = {
                        "player": None,
                        "matched_by": None,
                        "ambiguous": True,
                        "conflict": False,
                        "candidates": name_candidates,
                    }
                elif len(candidates) == 1:
                    candidate = candidates[0]
                    other_number = candidate["pzpn_number"]

                    if other_number and other_number != number:
                        resolutions[number] = {
                            "player": candidate,
                            "matched_by": None,
                            "ambiguous": False,
                            "conflict": True,
                            "candidates": [candidate],
                        }
                    else:
                        resolutions[number] = {
                            "player": candidate,
                            "matched_by": "personal_data",
                            "ambiguous": False,
                            "conflict": False,
                            "candidates": [candidate],
                        }
                elif name_candidates:
                    resolutions[number] = {
                        "player": name_candidates[0] if len(name_candidates) == 1 else None,
                        "matched_by": None,
                        "ambiguous": False,
                        "conflict": True,
                        "candidates": name_candidates,
                    }
                else:
                    resolutions[number] = {
                        "player": None,
                        "matched_by": None,
                        "ambiguous": False,
                        "conflict": False,
                        "candidates": [],
                    }

            # Jeden rekord w bazie nie może zostać przypisany do dwóch
            # różnych numerów PZPN w ramach tego samego importu.
            for number, resolution in resolutions.items():
                player = resolution["player"]
                if player and resolution["matched_by"] == "personal_data":
                    player_number_claims.setdefault(player["id"], []).append(number)

            for player_id, claimed_numbers in player_number_claims.items():
                if len(claimed_numbers) > 1:
                    for number in claimed_numbers:
                        resolutions[number]["conflict"] = True

            seen_numbers = set()
            for row in parsed:
                number = row["pzpn_number"]
                resolution = resolutions[number]
                repeated = number in seen_numbers
                seen_numbers.add(number)

                player = resolution["player"]
                preview_rows.append({
                    **row,
                    "existing": player is not None and not resolution["conflict"]
                                and not resolution["ambiguous"],
                    "repeated": repeated,
                    "matched_by": resolution["matched_by"],
                    "ambiguous": resolution["ambiguous"],
                    "conflict": resolution["conflict"],
                    "candidate_names": [
                        f'{p["first_name"]} {p["last_name"]} (ID: {p["id"]})'
                        for p in resolution["candidates"]
                    ],
                    "will_update_birth_date": bool(
                        player
                        and resolution["matched_by"] == "personal_data"
                        and not (player["birth_date"] or "").strip()
                    ),
                })

            duplicate_count = sum(1 for row in preview_rows if row["repeated"])

            blocking_import = any(
                item["ambiguous"] or item["conflict"]
                for item in resolutions.values()
            )

            for number, resolution in resolutions.items():
                if resolution["ambiguous"]:
                    names = ", ".join(
                        f'{p["first_name"]} {p["last_name"]} (ID: {p["id"]})'
                        for p in resolution["candidates"]
                    )
                    errors.append(
                        f"Numer PZPN {number}: znaleziono kilka pasujących osób "
                        f"({names}). Wymagana ręczna weryfikacja."
                    )
                elif resolution["conflict"]:
                    candidates = resolution["candidates"]
                    if len(candidates) > 1 and all(
                        (p["pzpn_number"] or "").strip() == number
                        for p in candidates
                    ):
                        names = ", ".join(
                            f'{p["first_name"]} {p["last_name"]} (ID: {p["id"]})'
                            for p in candidates
                        )
                        errors.append(
                            f"Numer PZPN {number}: w bazie istnieje kilka "
                            f"rekordów z tym numerem ({names}). Import zablokowany."
                        )
                        continue

                    player = resolution["player"]
                    if player and player["pzpn_number"]:
                        errors.append(
                            f"Numer PZPN {number}: zawodnik "
                            f'{player["first_name"]} {player["last_name"]} '
                            f'(ID: {player["id"]}) ma już przypisany inny numer '
                            f'PZPN: {player["pzpn_number"]}. Import zablokowany.'
                        )
                    else:
                        errors.append(
                            f"Numer PZPN {number}: ten sam zawodnik został "
                            "dopasowany do kilku numerów PZPN. Import zablokowany."
                        )

            if action == "import" and not errors and not blocking_import:
                added_count = 0
                assigned_existing_count = 0
                imported_numbers = set()
                now = datetime.now().isoformat(timespec="seconds")

                with connect() as db:
                    for row in parsed:
                        number = row["pzpn_number"]
                        if number in imported_numbers:
                            continue
                        imported_numbers.add(number)

                        resolution = resolutions[number]
                        player = resolution["player"]

                        if player:
                            player_id = player["id"]
                            old_group_row = db.execute(
                                "SELECT group_name FROM player_groups "
                                "WHERE player_id = ?",
                                (player_id,)
                            ).fetchone()
                            old_group = (
                                old_group_row["group_name"]
                                if old_group_row else player.get("group_name")
                            )
                            personal_data_updated = (
                                resolution["matched_by"] == "personal_data"
                            )

                            if personal_data_updated:
                                db.execute(
                                    "UPDATE players SET "
                                    "pzpn_number = ?, "
                                    "pzpn_registration_date = CASE "
                                    "WHEN pzpn_registration_date IS NULL "
                                    "OR TRIM(pzpn_registration_date) = '' "
                                    "THEN ? ELSE pzpn_registration_date END, "
                                    "birth_date = CASE "
                                    "WHEN birth_date IS NULL OR TRIM(birth_date) = '' "
                                    "THEN ? ELSE birth_date END "
                                    "WHERE id = ?",
                                    (
                                        number,
                                        row["registration_date"],
                                        row["birth_date"],
                                        player_id,
                                    )
                                )

                            db.execute(
                                "UPDATE players SET group_name = ? WHERE id = ?",
                                (selected_group, player_id)
                            )
                            db.execute(
                                "DELETE FROM player_groups WHERE player_id = ?",
                                (player_id,)
                            )
                            db.execute(
                                "INSERT INTO player_groups (player_id, group_name) "
                                "VALUES (?, ?)",
                                (player_id, selected_group)
                            )

                            audit_log(
                                db,
                                "pzpn_import_update",
                                "player",
                                player_id,
                                {
                                    "player": (
                                        f'{player["first_name"]} '
                                        f'{player["last_name"]}'
                                    ),
                                    "matched_by": resolution["matched_by"],
                                    "personal_data_updated": personal_data_updated,
                                    "group_before": old_group,
                                    "group_after": selected_group,
                                }
                            )

                            assigned_existing_count += 1
                            continue

                        cursor = db.execute(
                            "INSERT INTO players "
                            "(first_name, last_name, birth_date, pzpn_number, "
                            "pzpn_registration_date, group_name, monthly_fee, "
                            "fee_exempt, active, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, 8000, 0, 1, ?)",
                            (
                                row["first_name"],
                                row["last_name"],
                                row["birth_date"],
                                number,
                                row["registration_date"],
                                selected_group,
                                now,
                            )
                        )
                        db.execute(
                            "INSERT INTO player_groups "
                            "(player_id, group_name) VALUES (?, ?)",
                            (cursor.lastrowid, selected_group)
                        )
                        audit_log(
                            db,
                            "pzpn_import_add",
                            "player",
                            cursor.lastrowid,
                            {
                                "player": (
                                    f'{row["first_name"]} {row["last_name"]}'
                                ),
                                "group_after": selected_group,
                            }
                        )
                        added_count += 1

    return render_template(
        "player_import.html",
        groups=groups,
        selected_group=selected_group,
        raw_text=raw_text,
        preview_rows=preview_rows,
        errors=errors,
        added_count=added_count,
        assigned_existing_count=assigned_existing_count,
        duplicate_count=duplicate_count,
    )


def get_age_group_ranges():
    with connect() as db:
        rows = db.execute("""
            SELECT group_name, sport, year_from, year_to
            FROM age_group_ranges
            ORDER BY sort_order, id
        """).fetchall()
        return [dict(row) for row in rows]


@app.route("/players/new", methods=["GET", "POST"])
def player_new():
    if request.method == "POST":
        try:
            first = request.form.get("first_name", "").strip()
            last = request.form.get("last_name", "").strip()
            if not first or not last:
                raise ValueError("Imię i nazwisko są wymagane.")

            fee = int(Decimal(request.form.get("monthly_fee", "80").replace(",", ".")) * 100)
            if fee < 0:
                raise ValueError("Składka nie może być ujemna.")

            photo = save_photo(request.files.get("photo"))
            fee_exempt = 1 if request.form.get("fee_exempt") == "1" else 0
            fee_exempt_type = request.form.get("fee_exempt_type", "permanent")
            if fee_exempt_type not in ("permanent", "funding", "other"):
                raise ValueError("Nieprawidłowy rodzaj zwolnienia.")
            fee_exempt_until = request.form.get("fee_exempt_until", "").strip() or None
            if fee_exempt_until:
                try:
                    datetime.strptime(fee_exempt_until, "%Y-%m")
                except ValueError:
                    raise ValueError("Data końca zwolnienia musi mieć format RRRR-MM.")
            fee_exempt_reason = request.form.get("fee_exempt_reason", "").strip()

            with connect() as db:
                cursor = db.execute("""
                    INSERT INTO players
                    (first_name,last_name,birth_date,pzpn_number,pzpn_registration_date,
                     group_name,parent_name,phone,email,monthly_fee,fee_exempt,
                     fee_exempt_type,fee_exempt_until,fee_exempt_reason,
                     photo,sms_notifications,active,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)
                """, (
                    first, last,
                    request.form.get("birth_date", ""),
                    request.form.get("pzpn_number", "").strip(),
                    request.form.get("pzpn_registration_date", ""),
                    request.form.get("group_name", "").strip(),
                    request.form.get("parent_name", "").strip(),
                    request.form.get("phone", "").strip(),
                    request.form.get("email", "").strip(),
                    fee, fee_exempt, fee_exempt_type, fee_exempt_until,
                    fee_exempt_reason, photo,
                    1 if request.form.get("sms_notifications") == "1" else 0,
                    datetime.now().isoformat(timespec="seconds")
                ))

                group_name = request.form.get("group_name", "").strip()
                if group_name:
                    db.execute(
                        "INSERT INTO player_groups (player_id, group_name) VALUES (?, ?)",
                        (cursor.lastrowid, group_name)
                    )

                audit_log(
                    db,
                    "player_create",
                    "player",
                    cursor.lastrowid,
                    {
                        "player": f"{first} {last}",
                        "group_after": group_name or None,
                        "monthly_fee": fee,
                        "fee_exempt": bool(fee_exempt),
                    }
                )

            flash("Zawodnik został dodany.", "success")
            return redirect(url_for("players"))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")

    return render_template(
        "player_form.html",
        player=None,
        age_group_ranges=get_age_group_ranges()
    )

@app.route("/players/<int:player_id>")
def player_detail(player_id):
    player = get_player(player_id)
    current_month = datetime.now().strftime("%Y-%m")

    with connect() as db:
        if player["active"] and current_month >= "2027-01":
            month = max(
                "2027-01",
                (player["created_at"] or datetime.now().isoformat())[:7]
            )

            while month <= current_month:
                ensure_monthly_charge(db, player_id, month)

                year, number = map(int, month.split("-"))
                if number == 12:
                    month = f"{year + 1:04d}-01"
                else:
                    month = f"{year:04d}-{number + 1:02d}"

        payments = db.execute("""
            SELECT p.*,
                   EXISTS(
                       SELECT 1
                       FROM family_payment_parts fpp
                       WHERE fpp.payment_id=p.id
                   ) AS is_family_payment
            FROM payments p
            WHERE p.player_id=?
            ORDER BY p.payment_date DESC, p.id DESC
        """, (player_id,)).fetchall()

        charges = db.execute("""
            SELECT mc.month, mc.amount,
                   COALESCE(SUM(pa.amount), 0) AS paid,
                   mc.amount - COALESCE(SUM(pa.amount), 0) AS remaining
            FROM monthly_charges mc
            LEFT JOIN payment_allocations pa ON pa.charge_id=mc.id
            WHERE mc.player_id=?
            GROUP BY mc.id
            ORDER BY mc.month
        """, (player_id,)).fetchall()

        total_paid = db.execute("""
            SELECT COALESCE(SUM(amount), 0)
            FROM payments WHERE player_id=?
        """, (player_id,)).fetchone()[0]

        total_allocated = db.execute("""
            SELECT COALESCE(SUM(pa.amount), 0)
            FROM payment_allocations pa
            JOIN payments p ON p.id=pa.payment_id
            WHERE p.player_id=?
        """, (player_id,)).fetchone()[0]

        attendance_history = db.execute("""
            SELECT ts.training_date, ts.group_name,
                   ts.start_time, ts.end_time,
                   ta.status, ta.is_guest
            FROM training_attendance ta
            JOIN training_sessions ts ON ts.id=ta.session_id
            WHERE ta.player_id=? AND ts.status='scheduled'
            ORDER BY ts.training_date DESC, ts.start_time DESC
        """, (player_id,)).fetchall()

        attendance_monthly = db.execute("""
            SELECT substr(ts.training_date, 1, 7) AS month,
                   SUM(CASE WHEN ta.status='present' THEN 1 ELSE 0 END) AS present,
                   SUM(CASE WHEN ta.status='absent' THEN 1 ELSE 0 END) AS absent,
                   SUM(CASE WHEN ta.status='excused' THEN 1 ELSE 0 END) AS excused
            FROM training_attendance ta
            JOIN training_sessions ts ON ts.id=ta.session_id
            WHERE ta.player_id=? AND ts.status='scheduled'
            GROUP BY substr(ts.training_date, 1, 7)
            ORDER BY month DESC
        """, (player_id,)).fetchall()

        attendance_total = db.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN ta.status='present' THEN 1 ELSE 0 END), 0) AS present,
                COALESCE(SUM(CASE WHEN ta.status='absent' THEN 1 ELSE 0 END), 0) AS absent,
                COALESCE(SUM(CASE WHEN ta.status='excused' THEN 1 ELSE 0 END), 0) AS excused
            FROM training_attendance ta
            JOIN training_sessions ts ON ts.id=ta.session_id
            WHERE ta.player_id=? AND ts.status='scheduled'
        """, (player_id,)).fetchone()

    attendance_total = {
        "present": attendance_total["present"],
        "absent": attendance_total["absent"],
        "excused": attendance_total["excused"],
    }
    attendance_total["percentage"] = (
        round(
            attendance_total["present"] * 100 /
            (attendance_total["present"] + attendance_total["absent"]), 1
        )
        if attendance_total["present"] + attendance_total["absent"]
        else None
    )

    attendance_monthly = [
        {
            "month": row["month"],
            "present": row["present"],
            "absent": row["absent"],
            "excused": row["excused"],
            "percentage": round(
                row["present"] * 100 /
                (row["present"] + row["absent"]), 1
            ) if row["present"] + row["absent"] else None
        }
        for row in attendance_monthly
    ]

    weekly_data = {}

    for row in attendance_history:
        training_date = datetime.fromisoformat(row["training_date"]).date()
        iso_year, iso_week, _ = training_date.isocalendar()
        week_key = (iso_year, iso_week)

        if week_key not in weekly_data:
            monday = datetime.fromisocalendar(iso_year, iso_week, 1).date()
            sunday = monday + timedelta(days=6)
            weekly_data[week_key] = {
                "week": f"{iso_year}-W{iso_week:02d}",
                "start": monday.isoformat(),
                "end": sunday.isoformat(),
                "present": 0,
                "absent": 0,
                "excused": 0,
            }

        if row["status"] == "present":
            weekly_data[week_key]["present"] += 1
        elif row["status"] == "absent":
            weekly_data[week_key]["absent"] += 1
        elif row["status"] == "excused":
            weekly_data[week_key]["excused"] += 1

    attendance_weekly = []

    for week in sorted(weekly_data.values(),
                       key=lambda item: item["week"], reverse=True):
        week["percentage"] = min(week["present"], 2) * 50
        attendance_weekly.append(week)

    arrears = sum(max(0, row["remaining"]) for row in charges)
    overpayment = max(0, total_paid - total_allocated)

    return render_template(
        "player_detail.html",
        player=player,
        payments=payments,
        charges=charges,
        arrears=arrears,
        overpayment=overpayment,
        attendance_history=attendance_history,
        attendance_monthly=attendance_monthly,
        attendance_total=attendance_total,
        attendance_weekly=attendance_weekly
    )


def post_individual_payment(db, player_id, amount, payment_date, description=""):
    """Zapisuje wpłatę indywidualną i przypisuje ją do najstarszych należności."""
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise ValueError("Kwota wpłaty musi być dodatnią liczbą całkowitą groszy.")

    try:
        parsed_date = datetime.strptime(payment_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError("Nieprawidłowa data wpłaty. Wymagany format RRRR-MM-DD.")

    if parsed_date > datetime.now().date():
        raise ValueError("Data wpłaty nie może być datą przyszłą.")

    player = db.execute("""
        SELECT id, first_name, last_name, monthly_fee, created_at
        FROM players
        WHERE id=?
    """, (player_id,)).fetchone()

    if not player:
        raise ValueError("Nie znaleziono zawodnika.")

    fee = int(player["monthly_fee"] or 0)
    if fee <= 0:
        raise ValueError(
            "Składka zawodnika wynosi 0 zł. Nie można automatycznie rozliczyć wpłaty."
        )

    created = player["created_at"] or "2026-12-01"
    first_month = max("2027-01", created[:7])
    payment_month = parsed_date.strftime("%Y-%m")

    if payment_month < first_month:
        raise ValueError(
            "Data wpłaty nie może poprzedzać miesiąca dodania zawodnika."
        )

    def next_month(month):
        year, number = map(int, month.split("-"))
        if number == 12:
            return f"{year + 1:04d}-01"
        return f"{year:04d}-{number + 1:02d}"

    month = first_month
    while month <= payment_month:
        ensure_monthly_charge(db, player_id, month)
        month = next_month(month)

    attempts = 0
    while attempts < 120:
        outstanding = db.execute("""
            SELECT COALESCE(SUM(
                mc.amount - COALESCE((
                    SELECT SUM(pa.amount)
                    FROM payment_allocations pa
                    WHERE pa.charge_id = mc.id
                ), 0)
            ), 0)
            FROM monthly_charges mc
            WHERE mc.player_id = ?
              AND substr(mc.month, 6, 2) NOT IN ('07', '08')
        """, (player_id,)).fetchone()[0]

        if outstanding >= amount:
            break

        last = db.execute("""
            SELECT MAX(month) FROM monthly_charges
            WHERE player_id=?
        """, (player_id,)).fetchone()[0]

        month = next_month(last or payment_month)
        if monthly_fee_for(db, player_id, month) <= 0:
            break

        ensure_monthly_charge(db, player_id, month)

        new_last = db.execute("""
            SELECT MAX(month) FROM monthly_charges
            WHERE player_id=?
        """, (player_id,)).fetchone()[0]

        if not new_last or new_last < month:
            break

        attempts += 1

    cursor = db.execute("""
        INSERT INTO payments (player_id, amount, payment_date, description)
        VALUES (?, ?, ?, ?)
    """, (player_id, amount, payment_date, description))

    payment_id = cursor.lastrowid
    remaining = amount

    charges = db.execute("""
        SELECT mc.id, mc.amount - COALESCE((
            SELECT SUM(pa.amount)
            FROM payment_allocations pa
            WHERE pa.charge_id = mc.id
        ), 0) AS balance
        FROM monthly_charges mc
        WHERE mc.player_id = ?
          AND substr(mc.month, 6, 2) NOT IN ('07', '08')
        ORDER BY mc.month ASC
    """, (player_id,)).fetchall()

    for charge in charges:
        if remaining <= 0:
            break

        due = max(0, charge["balance"])
        allocated = min(remaining, due)

        if allocated:
            db.execute("""
                INSERT INTO payment_allocations
                (payment_id, charge_id, amount)
                VALUES (?, ?, ?)
            """, (payment_id, charge["id"], allocated))
            remaining -= allocated

    audit_log(
        db,
        "payment_create",
        "payment",
        payment_id,
        {
            "player_id": player_id,
            "player": f'{player["first_name"]} {player["last_name"]}',
            "amount": amount,
            "payment_date": payment_date,
        }
    )

    return payment_id


@app.route("/players/<int:player_id>/payments/new", methods=["GET", "POST"])
def payment_new(player_id):
    player = get_player(player_id)

    if request.method == "POST":
        try:
            raw_amount = request.form.get("amount", "").strip().replace(",", ".")
            amount_decimal = Decimal(raw_amount) * 100
            if amount_decimal != amount_decimal.to_integral_value():
                raise ValueError("Kwota może mieć maksymalnie dwa miejsca po przecinku.")

            amount = int(amount_decimal)
            if amount <= 0:
                raise ValueError("Kwota wpłaty musi być większa od zera.")

            payment_date = request.form.get("payment_date", "").strip()
            parsed_date = datetime.strptime(payment_date, "%Y-%m-%d").date()
            if parsed_date > datetime.now().date():
                raise ValueError("Data wpłaty nie może być datą przyszłą.")

            description = request.form.get("description", "").strip()

            with connect() as db:
                post_individual_payment(
                    db,
                    player_id,
                    amount,
                    payment_date,
                    description
                )

            flash("Wpłata została zapisana i przypisana do najstarszych nierozliczonych miesięcy.", "success")
            return redirect(url_for("player_detail", player_id=player_id))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")

    return render_template(
        "payment_form.html",
        player=player,
        today=datetime.now().date().isoformat()
    )


@app.route("/players/<int:player_id>/payments/<int:payment_id>/edit", methods=["GET", "POST"])
def payment_edit(player_id, payment_id):
    player = get_player(player_id)

    with connect() as db:
        payment = db.execute("""
            SELECT * FROM payments
            WHERE id=? AND player_id=?
        """, (payment_id, player_id)).fetchone()

    if payment is None:
        abort(404)

    with connect() as db:
        family_part = db.execute("""
            SELECT 1
            FROM family_payment_parts
            WHERE payment_id=?
        """, (payment_id,)).fetchone()

    if family_part:
        flash(
            "Ta wpłata jest częścią wpłaty rodzinnej. "
            "Zarządzaj nią wyłącznie w zakładce Rodziny.",
            "error"
        )
        return redirect(url_for("player_detail", player_id=player_id))

    with connect() as db:
        bank_table_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bank_transactions'"
        ).fetchone()

        if bank_table_exists:
            bank_payment = db.execute(
                "SELECT id FROM bank_transactions "
                "WHERE posted_payment_id=? AND posting_status='posted' LIMIT 1",
                (payment_id,)
            ).fetchone()

            if bank_payment:
                flash(
                    "Nie można zmienić wpłaty zaksięgowanej z importu bankowego.",
                    "error"
                )
                return redirect(url_for("player_detail", player_id=player_id))

    if request.method == "POST":
        try:
            raw_amount = request.form.get("amount", "").strip().replace(",", ".")
            amount_decimal = Decimal(raw_amount) * 100

            if not amount_decimal.is_finite():
                raise ValueError("Nieprawidłowa kwota.")

            if amount_decimal != amount_decimal.to_integral_value():
                raise ValueError("Kwota może mieć maksymalnie dwa miejsca po przecinku.")

            amount = int(amount_decimal)
            if amount <= 0:
                raise ValueError("Kwota wpłaty musi być większa od zera.")

            payment_date = request.form.get("payment_date", "").strip()
            parsed_date = datetime.strptime(payment_date, "%Y-%m-%d").date()

            if parsed_date > datetime.now().date():
                raise ValueError("Data wpłaty nie może być datą przyszłą.")

            fee = int(player["monthly_fee"] or 0)
            if fee <= 0:
                raise ValueError("Składka zawodnika wynosi 0 zł.")

            first_month = (player["created_at"] or "2026-12-01")[:7]
            payment_month = parsed_date.strftime("%Y-%m")

            if payment_month < first_month:
                raise ValueError("Data wpłaty nie może poprzedzać miesiąca dodania zawodnika.")

            def next_month(month):
                year, number = map(int, month.split("-"))
                if number == 12:
                    return f"{year + 1:04d}-01"
                return f"{year:04d}-{number + 1:02d}"

            with connect() as db:
                # Usuń wyłącznie przypisania edytowanej wpłaty.
                db.execute("""
                    DELETE FROM payment_allocations
                    WHERE payment_id=?
                """, (payment_id,))

                # Uzupełnij naliczenia według stawek indywidualnych i rodzinnych.
                month = first_month
                while month <= payment_month:
                    ensure_monthly_charge(db, player_id, month)
                    month = next_month(month)

                # Nie twórz przyszłych miesięcy ze stawką 0 zł.
                while True:
                    outstanding = db.execute("""
                        SELECT COALESCE(SUM(
                            mc.amount - COALESCE((
                                SELECT SUM(pa.amount)
                                FROM payment_allocations pa
                                WHERE pa.charge_id=mc.id
                            ), 0)
                        ), 0)
                        FROM monthly_charges mc
                        WHERE mc.player_id=?
                          AND substr(mc.month, 6, 2) NOT IN ('07', '08')
                    """, (player_id,)).fetchone()[0]

                    if outstanding >= amount:
                        break

                    last = db.execute("""
                        SELECT MAX(month) FROM monthly_charges
                        WHERE player_id=?
                    """, (player_id,)).fetchone()[0]

                    month = next_month(last or payment_month)
                    if monthly_fee_for(db, player_id, month) <= 0:
                        break

                    ensure_monthly_charge(db, player_id, month)

                db.execute("""
                    UPDATE payments
                    SET amount=?, payment_date=?, description=?
                    WHERE id=? AND player_id=?
                """, (
                    amount,
                    payment_date,
                    request.form.get("description", "").strip(),
                    payment_id,
                    player_id
                ))

                # Przypisz ponownie tylko tę wpłatę, od najstarszego miesiąca.
                remaining = amount
                charges = db.execute("""
                    SELECT mc.id,
                           mc.amount - COALESCE((
                               SELECT SUM(pa.amount)
                               FROM payment_allocations pa
                               WHERE pa.charge_id=mc.id
                           ), 0) AS balance
                    FROM monthly_charges mc
                    WHERE mc.player_id=?
                      AND substr(mc.month, 6, 2) NOT IN ('07', '08')
                    ORDER BY mc.month ASC
                """, (player_id,)).fetchall()

                for charge in charges:
                    if remaining <= 0:
                        break

                    allocated = min(remaining, max(0, charge["balance"]))

                    if allocated:
                        db.execute("""
                            INSERT INTO payment_allocations
                            (payment_id, charge_id, amount)
                            VALUES (?, ?, ?)
                        """, (payment_id, charge["id"], allocated))
                        remaining -= allocated

                if remaining:
                    raise ValueError("Kwota jest większa niż dostępne składki. Zmniejsz wpłatę.")

                audit_log(
                    db,
                    "payment_update",
                    "payment",
                    payment_id,
                    {
                        "player_id": player_id,
                        "player": f'{player["first_name"]} {player["last_name"]}',
                        "before": {
                            "amount": payment["amount"],
                            "payment_date": payment["payment_date"],
                        },
                        "after": {
                            "amount": amount,
                            "payment_date": payment_date,
                        },
                    }
                )

            flash("Wpłata została poprawiona i ponownie rozliczona.", "success")
            return redirect(url_for("player_detail", player_id=player_id))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")

    return render_template(
        "payment_edit.html",
        player=player,
        payment=payment,
        today=datetime.now().date().isoformat()
    )


@app.route("/players/<int:player_id>/payments/<int:payment_id>/delete", methods=["POST"])
def payment_delete(player_id, payment_id):
    player = get_player(player_id)

    with connect() as db:
        payment = db.execute("""
            SELECT id, amount, payment_date FROM payments
            WHERE id=? AND player_id=?
        """, (payment_id, player_id)).fetchone()

        if payment is None:
            abort(404)

        family_part = db.execute("""
            SELECT 1 FROM family_payment_parts
            WHERE payment_id=?
        """, (payment_id,)).fetchone()

        if family_part:
            flash("Wpłatę rodzinną można usunąć wyłącznie w zakładce Rodziny.", "error")
            return redirect(url_for("player_detail", player_id=player_id))

        bank_table_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bank_transactions'"
        ).fetchone()

        if bank_table_exists:
            bank_payment = db.execute(
                "SELECT id FROM bank_transactions "
                "WHERE posted_payment_id=? AND posting_status='posted' LIMIT 1",
                (payment_id,)
            ).fetchone()

            if bank_payment:
                flash(
                    "Nie można usunąć wpłaty zaksięgowanej z importu bankowego.",
                    "error"
                )
                return redirect(url_for("player_detail", player_id=player_id))

        audit_log(
            db,
            "payment_delete",
            "payment",
            payment_id,
            {
                "player_id": player_id,
                "player": f'{player["first_name"]} {player["last_name"]}',
                "amount": payment["amount"],
                "payment_date": payment["payment_date"],
            }
        )

        db.execute("""
            DELETE FROM payment_allocations WHERE payment_id=?
        """, (payment_id,))

        db.execute("""
            DELETE FROM payments WHERE id=? AND player_id=?
        """, (payment_id, player_id))

    flash("Wpłata została usunięta. Składka ponownie jest nierozliczona.", "success")
    return redirect(url_for("player_detail", player_id=player_id))


@app.route("/players/<int:player_id>/edit", methods=["GET", "POST"])
def player_edit(player_id):
    player = get_player(player_id)

    if request.method == "POST":
        try:
            first = request.form.get("first_name", "").strip()
            last = request.form.get("last_name", "").strip()
            if not first or not last:
                raise ValueError("Imię i nazwisko są wymagane.")

            fee = int(Decimal(request.form.get("monthly_fee", "80").replace(",", ".")) * 100)
            if fee < 0:
                raise ValueError("Składka nie może być ujemna.")

            fee_exempt = 1 if request.form.get("fee_exempt") == "1" else 0
            fee_exempt_type = request.form.get("fee_exempt_type", "permanent")
            if fee_exempt_type not in ("permanent", "funding", "other"):
                raise ValueError("Nieprawidłowy rodzaj zwolnienia.")
            fee_exempt_until = request.form.get("fee_exempt_until", "").strip() or None
            if fee_exempt_until:
                try:
                    datetime.strptime(fee_exempt_until, "%Y-%m")
                except ValueError:
                    raise ValueError("Data końca zwolnienia musi mieć format RRRR-MM.")
            fee_exempt_reason = request.form.get("fee_exempt_reason", "").strip()
            photo = player["photo"]
            new_photo = save_photo(request.files.get("photo"))
            if new_photo:
                photo = new_photo

            with connect() as db:
                group_name = request.form.get("group_name", "").strip()

                old_group_row = db.execute(
                    "SELECT group_name FROM player_groups WHERE player_id = ?",
                    (player_id,)
                ).fetchone()
                old_group = (
                    old_group_row["group_name"]
                    if old_group_row else player["group_name"]
                )

                before = {
                    "first_name": player["first_name"],
                    "last_name": player["last_name"],
                    "group": old_group,
                    "monthly_fee": player["monthly_fee"],
                    "fee_exempt": player["fee_exempt"],
                    "fee_exempt_type": player["fee_exempt_type"],
                    "fee_exempt_until": player["fee_exempt_until"],
                }
                after = {
                    "first_name": first,
                    "last_name": last,
                    "group": group_name or None,
                    "monthly_fee": fee,
                    "fee_exempt": fee_exempt,
                    "fee_exempt_type": fee_exempt_type,
                    "fee_exempt_until": fee_exempt_until,
                }

                db.execute("""
                    UPDATE players SET
                    first_name=?,last_name=?,birth_date=?,pzpn_number=?,
                    pzpn_registration_date=?,group_name=?,parent_name=?,phone=?,
                    email=?,monthly_fee=?,fee_exempt=?,fee_exempt_type=?,
                    fee_exempt_until=?,fee_exempt_reason=?,photo=?,
                    sms_notifications=?
                    WHERE id=?
                """, (
                    first, last,
                    request.form.get("birth_date", ""),
                    request.form.get("pzpn_number", "").strip(),
                    request.form.get("pzpn_registration_date", ""),
                    group_name,
                    request.form.get("parent_name", "").strip(),
                    request.form.get("phone", "").strip(),
                    request.form.get("email", "").strip(),
                    fee, fee_exempt, fee_exempt_type, fee_exempt_until,
                    fee_exempt_reason, photo,
                    1 if request.form.get("sms_notifications") == "1" else 0,
                    player_id
                ))

                db.execute(
                    "DELETE FROM player_groups WHERE player_id = ?",
                    (player_id,)
                )
                if group_name:
                    db.execute(
                        "INSERT INTO player_groups (player_id, group_name) VALUES (?, ?)",
                        (player_id, group_name)
                    )

                if before != after:
                    audit_log(
                        db,
                        "player_update",
                        "player",
                        player_id,
                        {"before": before, "after": after}
                    )

            flash("Dane zawodnika zostały zapisane.", "success")
            return redirect(url_for("player_detail", player_id=player_id))

        except (ValueError, InvalidOperation) as e:
            flash(str(e), "error")

    return render_template(
        "player_form.html",
        player=player,
        age_group_ranges=get_age_group_ranges()
    )

@app.route("/players/<int:player_id>/contract", methods=["POST"])
def contract_upload(player_id):
    player = get_player(player_id)
    uploaded = request.files.get("contract")
    signed = request.form.get("contract_signed") == "1"
    new_file = None

    try:
        if uploaded and uploaded.filename:
            new_file = save_contract(uploaded)
            signed = True

        if signed and not (new_file or player["contract_file"]):
            raise ValueError("Aby oznaczyć umowę jako podpisaną, dodaj najpierw dokument.")

        with connect() as db:
            if new_file:
                db.execute("""
                    UPDATE players
                    SET contract_file=?, contract_filename=?, contract_signed=1
                    WHERE id=?
                """, (new_file[0], new_file[1], player_id))
            else:
                db.execute("""
                    UPDATE players SET contract_signed=? WHERE id=?
                """, (1 if signed else 0, player_id))

            audit_log(
                db,
                "contract_change",
                "player_contract",
                player_id,
                {
                    "player": f'{player["first_name"]} {player["last_name"]}',
                    "file_added_or_replaced": bool(new_file),
                    "signed_before": bool(player["contract_signed"]),
                    "signed_after": bool(signed),
                    "document_before": bool(player["contract_file"]),
                    "document_after": bool(new_file or player["contract_file"]),
                }
            )

        if new_file and player["contract_file"]:
            old_path = os.path.join(CONTRACTS, os.path.basename(player["contract_file"]))
            if os.path.isfile(old_path):
                os.remove(old_path)

        flash("Dane umowy zostały zapisane.", "success")

    except (ValueError, OSError) as e:
        if new_file:
            path = os.path.join(CONTRACTS, new_file[0])
            if os.path.isfile(path):
                os.remove(path)
        flash(str(e), "error")

    return redirect(url_for("player_detail", player_id=player_id))


@app.route("/players/<int:player_id>/contract/download")
def contract_download(player_id):
    player = get_player(player_id)

    if not player["contract_file"]:
        abort(404, "Brak dokumentu umowy.")

    filename = os.path.basename(player["contract_file"])
    path = os.path.join(CONTRACTS, filename)

    if not os.path.isfile(path):
        abort(404, "Plik umowy nie istnieje.")

    from flask import send_file
    return send_file(
        path,
        as_attachment=True,
        download_name=player["contract_filename"] or "umowa"
    )


@app.route("/players/<int:player_id>/deactivate", methods=["POST"])
def player_deactivate(player_id):
    player = get_player(player_id)
    with connect() as db:
        db.execute("UPDATE players SET active=0 WHERE id=?", (player_id,))
        if player["active"]:
            audit_log(
                db,
                "player_deactivate",
                "player",
                player_id,
                {
                    "player": f'{player["first_name"]} {player["last_name"]}',
                    "active_before": player["active"],
                    "active_after": 0,
                }
            )
    flash("Zawodnik został przeniesiony do nieaktywnych.", "success")
    return redirect(url_for("players"))

@app.route("/photos/<path:filename>")
def photo(filename):
    return send_from_directory(PHOTOS, filename)

@app.errorhandler(413)
def too_large(error):
    return "Przesłany plik jest za duży. Maksymalny rozmiar to 10 MB.", 413

class IngressMiddleware:
    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        prefix = (
            environ.get("HTTP_X_INGRESS_PATH")
            or environ.get("HTTP_X_FORWARDED_PREFIX")
            or ""
        ).rstrip("/")

        if prefix:
            environ["SCRIPT_NAME"] = prefix

        return self.app(environ, start_response)


@app.route("/backup-database")
def backup_database():
    from flask import send_file

    if not os.path.exists(DB):
        abort(404, "Baza danych nie istnieje.")

    backup_path = os.path.join(DATA, "klub_manager_przed_importem.db")

    with sqlite3.connect(DB) as source:
        with sqlite3.connect(backup_path) as backup:
            source.backup(backup)

    return send_file(
        backup_path,
        as_attachment=True,
        download_name="klub_manager_przed_importem.db"
    )


@app.route("/database-info")
def database_info():
    if not os.path.exists(DB):
        return {"error": "Baza nie istnieje"}, 404

    with connect() as db:
        players = db.execute("SELECT COUNT(*) FROM players").fetchone()[0]
        payments = db.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
        player_columns = [r["name"] for r in db.execute("PRAGMA table_info(players)")]
        payment_columns = [r["name"] for r in db.execute("PRAGMA table_info(payments)")]

    return {
        "database_size": os.path.getsize(DB),
        "players_count": players,
        "payments_count": payments,
        "players_columns": player_columns,
        "payments_columns": payment_columns
    }

@app.route("/debug")
def debug():
    from flask import request
    return {
        "script_name": request.environ.get("SCRIPT_NAME"),
        "path": request.path,
        "url": request.url
    }

app.wsgi_app = IngressMiddleware(app.wsgi_app)




def automatic_backup_worker():
    import zipfile

    backup_dir = "/share/klub_manager_backups"
    os.makedirs(backup_dir, exist_ok=True)
    warsaw = ZoneInfo("Europe/Warsaw")

    # None oznacza, że po uruchomieniu aplikacji backup
    # wykona się od razu, jeśli jest już po godzinie 03:00.
    last_run_date = None

    print("AUTOMATYCZNY BACKUP: baza + umowy, godzina 03:00 Europe/Warsaw")

    while True:
        try:
            now = datetime.now(warsaw)

            if now.hour >= 3 and last_run_date != now.date():
                stamp = now.strftime("%Y%m%d_%H%M%S")
                db_path = os.path.join(
                    backup_dir, "klub_manager_backup_" + stamp + ".db"
                )
                zip_path = os.path.join(
                    backup_dir, "klub_manager_umowy_" + stamp + ".zip"
                )
                zip_tmp = zip_path + ".tmp"

                try:
                    # Kopia bazy danych
                    with sqlite3.connect(DB) as source:
                        with sqlite3.connect(db_path) as backup:
                            source.backup(backup)

                    with sqlite3.connect(db_path) as check_db:
                        result = check_db.execute(
                            "PRAGMA integrity_check"
                        ).fetchone()[0]

                    if result != "ok":
                        raise RuntimeError(
                            "Kontrola SQLite nie powiodła się: " + str(result)
                        )

                    # Archiwum dokumentów umów
                    with zipfile.ZipFile(
                        zip_tmp, "w", compression=zipfile.ZIP_DEFLATED
                    ) as archive:
                        if os.path.isdir(CONTRACTS):
                            for root, dirs, files in os.walk(CONTRACTS):
                                dirs.sort()
                                for filename in sorted(files):
                                    full_path = os.path.join(root, filename)
                                    if os.path.isfile(full_path):
                                        relative = os.path.relpath(
                                            full_path, CONTRACTS
                                        )
                                        archive.write(
                                            full_path,
                                            os.path.join("contracts", relative)
                                        )

                    # Kontrola archiwum
                    with zipfile.ZipFile(zip_tmp, "r") as archive:
                        bad_file = archive.testzip()
                        if bad_file is not None:
                            raise RuntimeError(
                                "Uszkodzony plik w archiwum: " + bad_file
                            )
                        contract_count = len(archive.namelist())

                    os.replace(zip_tmp, zip_path)

                    # Retencja: 30 ostatnich kopii bazy
                    db_copies = sorted(
                        [
                            os.path.join(backup_dir, name)
                            for name in os.listdir(backup_dir)
                            if name.startswith("klub_manager_backup_")
                            and name.endswith(".db")
                        ],
                        key=os.path.getmtime,
                        reverse=True
                    )

                    for old_copy in db_copies[30:]:
                        os.remove(old_copy)

                    # Retencja: 30 ostatnich archiwów umów
                    zip_copies = sorted(
                        [
                            os.path.join(backup_dir, name)
                            for name in os.listdir(backup_dir)
                            if name.startswith("klub_manager_umowy_")
                            and name.endswith(".zip")
                        ],
                        key=os.path.getmtime,
                        reverse=True
                    )

                    for old_copy in zip_copies[30:]:
                        os.remove(old_copy)

                    last_run_date = now.date()
                    print("AUTOMATYCZNY BACKUP OK:", db_path)
                    print("ARCHIWUM UMÓW OK:", zip_path)
                    print("Kontrola SQLite: ok")
                    print("Kontrola ZIP: ok; liczba plików:", contract_count)
                    print("Zachowane kopie bazy:", min(len(db_copies), 30))
                    print("Zachowane archiwa umów:", min(len(zip_copies), 30))

                except Exception:
                    for failed_path in (db_path, zip_path, zip_tmp):
                        if os.path.exists(failed_path):
                            os.remove(failed_path)
                    raise

        except Exception as e:
            print("BŁĄD AUTOMATYCZNEGO BACKUPU:", repr(e))

        time.sleep(20)


def incoming_sms_worker():
    """Cyklicznie synchronizuje odebrane SMS-y z bramki."""
    while True:
        try:
            imported = sync_incoming_sms()
            if imported:
                print("SMS: zaimportowano nowe wiadomości:", imported)
        except Exception as exc:
            print("BŁĄD SYNCHRONIZACJI SMS:", repr(exc))

        time.sleep(60)


def monthly_sms_reminder_worker():
    """Codziennie sprawdza termin automatycznych przypomnień SMS."""
    while True:
        try:
            sent = process_monthly_sms_reminders()
            if sent:
                print("SMS: wysłano automatyczne przypomnienia:", sent)
        except Exception as exc:
            print("BŁĄD AUTOMATYCZNYCH PRZYPOMNIEŃ SMS:", repr(exc))

        time.sleep(60)


if __name__ == "__main__":
    init_db()
    threading.Thread(target=automatic_backup_worker, daemon=True).start()

    if SMS_ENABLED:
        threading.Thread(target=incoming_sms_worker, daemon=True).start()
        threading.Thread(target=monthly_sms_reminder_worker, daemon=True).start()
        print("SMS: automatyczna synchronizacja odebranych wiadomości uruchomiona.")
        print("SMS: automatyczne przypomnienia miesięczne uruchomione.")


    app.run(host="0.0.0.0", port=8099)


