import sqlite3
import unittest


class UsersMigrationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")

        self.db.executescript("""
            CREATE TABLE coaches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                first_name TEXT NOT NULL,
                last_name TEXT NOT NULL
            );

            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'viewer')),
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            INSERT INTO users
                (id, username, password_hash, role, active, created_at)
            VALUES
                (1, 'admin', 'hash-admin', 'admin', 1, '2026-01-01'),
                (2, 'viewer1', 'hash-viewer', 'viewer', 0, '2026-02-01');
        """)

    def tearDown(self):
        self.db.close()

    def migrate_users(self):
        user_columns = {
            row["name"]
            for row in self.db.execute("PRAGMA table_info(users)")
        }
        user_sql = self.db.execute("""
            SELECT sql FROM sqlite_master
            WHERE type='table' AND name='users'
        """).fetchone()["sql"]

        if "trainer" not in user_sql or "coach_id" not in user_columns:
            self.db.execute("""
                CREATE TABLE users_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                        CHECK(role IN ('admin', 'viewer', 'trainer')),
                    coach_id INTEGER UNIQUE,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(coach_id) REFERENCES coaches(id)
                )
            """)

            coach_expr = (
                "coach_id" if "coach_id" in user_columns else "NULL"
            )

            self.db.execute(f"""
                INSERT INTO users_new
                    (id, username, password_hash, role,
                     coach_id, active, created_at)
                SELECT id, username, password_hash, role,
                       {coach_expr}, active, created_at
                FROM users
            """)

            self.db.execute("DROP TABLE users")
            self.db.execute("ALTER TABLE users_new RENAME TO users")

    def test_old_users_are_preserved(self):
        self.migrate_users()

        rows = self.db.execute("""
            SELECT id, username, password_hash, role,
                   coach_id, active, created_at
            FROM users ORDER BY id
        """).fetchall()

        self.assertEqual(len(rows), 2)
        self.assertEqual(
            tuple(rows[0]),
            (1, "admin", "hash-admin", "admin", None, 1, "2026-01-01")
        )
        self.assertEqual(
            tuple(rows[1]),
            (2, "viewer1", "hash-viewer", "viewer", None, 0, "2026-02-01")
        )

    def test_trainer_role_is_allowed_after_migration(self):
        self.migrate_users()

        self.db.execute("""
            INSERT INTO users(username, password_hash, role)
            VALUES ('trainer1', 'hash-trainer', 'trainer')
        """)

        row = self.db.execute("""
            SELECT role FROM users WHERE username='trainer1'
        """).fetchone()

        self.assertEqual(row["role"], "trainer")

    def test_second_migration_is_safe(self):
        self.migrate_users()
        self.migrate_users()

        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            2
        )

    def test_invalid_role_is_rejected(self):
        self.migrate_users()

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""
                INSERT INTO users(username, password_hash, role)
                VALUES ('bad-user', 'hash', 'invalid')
            """)


if __name__ == "__main__":
    unittest.main(verbosity=2)
