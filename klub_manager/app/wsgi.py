import threading

from main import (
    app,
    init_db,
    automatic_backup_worker,
    incoming_sms_worker,
    monthly_sms_reminder_worker,
    SMS_ENABLED,
)

init_db()

threading.Thread(
    target=automatic_backup_worker,
    daemon=True,
    name="automatic-backup",
).start()

if SMS_ENABLED:
    threading.Thread(
        target=incoming_sms_worker,
        daemon=True,
        name="incoming-sms",
    ).start()

    threading.Thread(
        target=monthly_sms_reminder_worker,
        daemon=True,
        name="monthly-sms-reminders",
    ).start()

    print("SMS: automatyczna synchronizacja odebranych wiadomości uruchomiona.")
    print("SMS: automatyczne przypomnienia miesięczne uruchomione.")
