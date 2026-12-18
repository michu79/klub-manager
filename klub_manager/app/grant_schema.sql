-- Klub Manager: Dotacje i konkursy
-- Kwoty przechowywane w groszach (INTEGER).
-- Powiązanie z bank_transactions jest wyłącznie referencyjne.

CREATE TABLE IF NOT EXISTS grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    organizer TEXT,
    competition_name TEXT,
    description TEXT,
    application_open_at TEXT,
    application_deadline TEXT,
    offer_submitted_at TEXT,
    requested_amount INTEGER NOT NULL DEFAULT 0 CHECK(requested_amount >= 0),
    project_value INTEGER NOT NULL DEFAULT 0 CHECK(project_value >= 0),
    awarded_amount INTEGER NOT NULL DEFAULT 0 CHECK(awarded_amount >= 0),
    implementation_start TEXT,
    implementation_end TEXT,
    report_deadline TEXT,
    report_days INTEGER,
    report_days_as_of TEXT,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK(status IN ('draft', 'submitted', 'awarded', 'rejected', 'in_progress', 'settlement', 'closed')),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT,
    updated_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_grants_status_deadline
    ON grants(status, application_deadline);

CREATE TABLE IF NOT EXISTS grant_income (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id INTEGER NOT NULL,
    received_at TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK(amount > 0),
    source TEXT NOT NULL DEFAULT 'manual'
        CHECK(source IN ('manual', 'bank')),
    bank_transaction_id INTEGER UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT,
    FOREIGN KEY(grant_id) REFERENCES grants(id) ON DELETE CASCADE,
    FOREIGN KEY(bank_transaction_id) REFERENCES bank_transactions(id)
);

CREATE INDEX IF NOT EXISTS idx_grant_income_grant
    ON grant_income(grant_id, received_at);

CREATE TABLE IF NOT EXISTS grant_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id INTEGER NOT NULL,
    invoice_number TEXT NOT NULL DEFAULT '',
    supplier TEXT NOT NULL DEFAULT '',
    issue_date TEXT,
    due_date TEXT,
    gross_amount INTEGER NOT NULL CHECK(gross_amount >= 0),
    net_amount INTEGER CHECK(net_amount IS NULL OR net_amount >= 0),
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unpaid'
        CHECK(status IN ('unpaid', 'paid', 'cancelled')),
    paid_at TEXT,
    stored_filename TEXT,
    original_filename TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT,
    FOREIGN KEY(grant_id) REFERENCES grants(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_grant_invoices_grant
    ON grant_invoices(grant_id, issue_date);

CREATE INDEX IF NOT EXISTS idx_grant_invoices_status_due
    ON grant_invoices(status, due_date);

CREATE TABLE IF NOT EXISTS grant_expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id INTEGER NOT NULL,
    invoice_id INTEGER,
    expense_date TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    amount INTEGER NOT NULL CHECK(amount > 0),
    created_at TEXT NOT NULL,
    created_by TEXT,
    FOREIGN KEY(grant_id) REFERENCES grants(id) ON DELETE CASCADE,
    FOREIGN KEY(invoice_id) REFERENCES grant_invoices(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_grant_expenses_grant
    ON grant_expenses(grant_id, expense_date);

CREATE TABLE IF NOT EXISTS grant_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id INTEGER NOT NULL,
    report_type TEXT NOT NULL DEFAULT 'final'
        CHECK(report_type IN ('partial', 'final', 'correction', 'supplement')),
    title TEXT NOT NULL DEFAULT '',
    due_date TEXT,
    submitted_at TEXT,
    status TEXT NOT NULL DEFAULT 'to_prepare'
        CHECK(status IN ('to_prepare', 'in_progress', 'submitted', 'accepted', 'correction_required')),
    information TEXT NOT NULL DEFAULT '',
    stored_filename TEXT,
    original_filename TEXT,
    confirmation_filename TEXT,
    confirmation_original_filename TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT,
    updated_by TEXT,
    FOREIGN KEY(grant_id) REFERENCES grants(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_grant_reports_grant_due
    ON grant_reports(grant_id, due_date);

CREATE INDEX IF NOT EXISTS idx_grant_reports_status_due
    ON grant_reports(status, due_date);

CREATE TABLE IF NOT EXISTS grant_attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    document_type TEXT NOT NULL DEFAULT 'other'
        CHECK(document_type IN ('announcement', 'application', 'agreement', 'invoice_other', 'correspondence', 'other')),
    stored_filename TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    uploaded_by TEXT,
    FOREIGN KEY(grant_id) REFERENCES grants(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_grant_attachments_grant
    ON grant_attachments(grant_id, uploaded_at);

CREATE TABLE IF NOT EXISTS grant_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id INTEGER NOT NULL,
    reminder_type TEXT NOT NULL
        CHECK(reminder_type IN ('application_annual', 'application_deadline', 'report_deadline', 'invoice_due', 'custom')),
    remind_on TEXT NOT NULL,
    message TEXT NOT NULL,
    repeat_annually INTEGER NOT NULL DEFAULT 0 CHECK(repeat_annually IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending', 'done', 'cancelled')),
    completed_at TEXT,
    next_remind_on TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT,
    FOREIGN KEY(grant_id) REFERENCES grants(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_grant_reminders_due
    ON grant_reminders(status, remind_on);

CREATE INDEX IF NOT EXISTS idx_grant_reminders_grant
    ON grant_reminders(grant_id, reminder_type);
