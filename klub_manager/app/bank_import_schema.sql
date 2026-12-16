PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS bank_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL UNIQUE,
    source_format TEXT NOT NULL DEFAULT 'csv',
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    imported_by INTEGER,
    status TEXT NOT NULL DEFAULT 'imported'
        CHECK(status IN ('imported', 'reviewed', 'partially_reviewed', 'error')),
    transaction_count INTEGER NOT NULL DEFAULT 0
        CHECK(transaction_count >= 0),
    FOREIGN KEY(imported_by) REFERENCES users(id)
);

CREATE INDEX IF NOT EXISTS idx_bank_imports_imported_at
ON bank_imports(imported_at DESC);

CREATE TABLE IF NOT EXISTS bank_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL,
    row_number INTEGER NOT NULL,
    bank_transaction_id TEXT,
    fingerprint TEXT NOT NULL,
    payment_date TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK(amount > 0),
    sender_name TEXT,
    sender_account TEXT,
    title TEXT,

    suggested_player_id INTEGER,
    suggested_family_id INTEGER,
    selected_player_id INTEGER,
    selected_family_id INTEGER,

    review_status TEXT NOT NULL DEFAULT 'pending'
        CHECK(review_status IN ('pending', 'approved', 'rejected', 'duplicate')),

    posting_status TEXT NOT NULL DEFAULT 'not_posted'
        CHECK(posting_status IN ('not_posted', 'posted', 'error')),

    posted_payment_id INTEGER,
    posted_family_payment_id INTEGER,
    posted_at TEXT,

    duplicate_of_transaction_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(import_id) REFERENCES bank_imports(id),
    FOREIGN KEY(suggested_player_id) REFERENCES players(id),
    FOREIGN KEY(suggested_family_id) REFERENCES families(id),
    FOREIGN KEY(selected_player_id) REFERENCES players(id),
    FOREIGN KEY(selected_family_id) REFERENCES families(id),
    FOREIGN KEY(posted_payment_id) REFERENCES payments(id),
    FOREIGN KEY(posted_family_payment_id) REFERENCES family_payments(id),
    FOREIGN KEY(duplicate_of_transaction_id) REFERENCES bank_transactions(id),

    UNIQUE(import_id, row_number),

    CHECK(
        selected_player_id IS NULL OR selected_family_id IS NULL
    ),

    CHECK(
        posted_payment_id IS NULL OR posted_family_payment_id IS NULL
    ),

    CHECK(
        posting_status != 'posted'
        OR (
            review_status = 'approved'
            AND posted_at IS NOT NULL
            AND (
                (
                    posted_payment_id IS NOT NULL
                    AND selected_player_id IS NOT NULL
                    AND posted_family_payment_id IS NULL
                )
                OR
                (
                    posted_family_payment_id IS NOT NULL
                    AND selected_family_id IS NOT NULL
                    AND posted_payment_id IS NULL
                )
            )
        )
    )
);

CREATE INDEX IF NOT EXISTS idx_bank_transactions_import
ON bank_transactions(import_id, row_number);

CREATE INDEX IF NOT EXISTS idx_bank_transactions_fingerprint
ON bank_transactions(fingerprint);

CREATE INDEX IF NOT EXISTS idx_bank_transactions_bank_id
ON bank_transactions(bank_transaction_id);

CREATE INDEX IF NOT EXISTS idx_bank_transactions_review
ON bank_transactions(review_status, posting_status);

CREATE TABLE IF NOT EXISTS bank_transaction_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id INTEGER NOT NULL,
    user_id INTEGER,
    decision TEXT NOT NULL
        CHECK(decision IN (
            'approved',
            'rejected',
            'marked_duplicate',
            'changed_match',
            'unmatched'
        )),
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY(transaction_id) REFERENCES bank_transactions(id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);

CREATE INDEX IF NOT EXISTS idx_bank_reviews_transaction
ON bank_transaction_reviews(transaction_id, created_at);

CREATE INDEX IF NOT EXISTS idx_bank_reviews_user
ON bank_transaction_reviews(user_id, created_at);


-- Błędne wiersze wyciągu zachowujemy do ręcznej analizy.
CREATE TABLE IF NOT EXISTS bank_import_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL,
    row_number INTEGER NOT NULL,
    error_message TEXT NOT NULL,
    raw_data TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(import_id) REFERENCES bank_imports(id),
    UNIQUE(import_id, row_number)
);

CREATE INDEX IF NOT EXISTS idx_bank_import_errors_import
ON bank_import_errors(import_id, row_number);

-- Zaksięgowana transakcja jest całkowicie niezmienna.
DROP TRIGGER IF EXISTS trg_bank_transaction_prevent_reposting;

CREATE TRIGGER trg_bank_transaction_prevent_reposting
BEFORE UPDATE ON bank_transactions
WHEN OLD.posting_status = 'posted'
BEGIN
    SELECT RAISE(ABORT, 'Zaksięgowanej transakcji nie można zmieniać.');
END;

-- Ochrona historii: zaksięgowanej transakcji nie można usunąć.
CREATE TRIGGER IF NOT EXISTS trg_bank_transaction_prevent_delete
BEFORE DELETE ON bank_transactions
WHEN OLD.posting_status = 'posted'
BEGIN
    SELECT RAISE(ABORT, 'Nie można usunąć zaksięgowanej transakcji bankowej.');
END;

-- Duplikat musi wskazywać rekord pierwotny i pozostać nieksięgowalny.
DROP TRIGGER IF EXISTS trg_bank_duplicate_insert_guard;
CREATE TRIGGER trg_bank_duplicate_insert_guard
BEFORE INSERT ON bank_transactions
WHEN
    (
        NEW.review_status = 'duplicate'
        AND (
            NEW.duplicate_of_transaction_id IS NULL
            OR NEW.posting_status != 'not_posted'
            OR NEW.posted_payment_id IS NOT NULL
            OR NEW.posted_family_payment_id IS NOT NULL
            OR NEW.posted_at IS NOT NULL
        )
    )
    OR (
        NEW.duplicate_of_transaction_id IS NOT NULL
        AND NEW.review_status != 'duplicate'
    )
BEGIN
    SELECT RAISE(ABORT, 'Duplikat musi wskazywać rekord pierwotny i nie może być księgowany.');
END;

DROP TRIGGER IF EXISTS trg_bank_duplicate_update_guard;
CREATE TRIGGER trg_bank_duplicate_update_guard
BEFORE UPDATE ON bank_transactions
WHEN
    (
        OLD.duplicate_of_transaction_id IS NOT NULL
        OR OLD.review_status = 'duplicate'
        OR NEW.duplicate_of_transaction_id IS NOT NULL
        OR NEW.review_status = 'duplicate'
    )
    AND (
        NEW.review_status != 'duplicate'
        OR NEW.duplicate_of_transaction_id IS NULL
        OR NEW.posting_status != 'not_posted'
        OR NEW.posted_payment_id IS NOT NULL
        OR NEW.posted_family_payment_id IS NOT NULL
        OR NEW.posted_at IS NOT NULL
        OR (
            OLD.duplicate_of_transaction_id IS NOT NULL
            AND NEW.duplicate_of_transaction_id
                IS NOT OLD.duplicate_of_transaction_id
        )
    )
BEGIN
    SELECT RAISE(ABORT, 'Duplikatu nie można odłączyć, przepiąć, zatwierdzić ani zaksięgować.');
END;

-- Duplikatu nie można usunąć, aby zachować ślad każdego wiersza wyciągu.
DROP TRIGGER IF EXISTS trg_bank_duplicate_prevent_delete;
CREATE TRIGGER trg_bank_duplicate_prevent_delete
BEFORE DELETE ON bank_transactions
WHEN OLD.review_status = 'duplicate'
  OR OLD.duplicate_of_transaction_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Nie można usunąć duplikatu transakcji bankowej.');
END;

-- Każdy wiersz oryginalnego wyciągu musi pozostać w historii.
CREATE TRIGGER IF NOT EXISTS trg_bank_transaction_prevent_all_delete
BEFORE DELETE ON bank_transactions
BEGIN
    SELECT RAISE(ABORT, 'Nie można usunąć wiersza zaimportowanego wyciągu.');
END;

-- Import i jego źródło stanowią niezmienną historię.
CREATE TRIGGER IF NOT EXISTS trg_bank_import_prevent_delete
BEFORE DELETE ON bank_imports
BEGIN
    SELECT RAISE(ABORT, 'Nie można usunąć historii importu bankowego.');
END;

CREATE TRIGGER IF NOT EXISTS trg_bank_import_prevent_source_update
BEFORE UPDATE OF
    filename,
    file_path,
    file_sha256,
    source_format,
    imported_at,
    imported_by
ON bank_imports
WHEN
    NEW.filename IS NOT OLD.filename
    OR NEW.file_path IS NOT OLD.file_path
    OR NEW.file_sha256 IS NOT OLD.file_sha256
    OR NEW.source_format IS NOT OLD.source_format
    OR NEW.imported_at IS NOT OLD.imported_at
    OR NEW.imported_by IS NOT OLD.imported_by
BEGIN
    SELECT RAISE(ABORT, 'Nie można zmieniać danych źródłowych importu bankowego.');
END;
