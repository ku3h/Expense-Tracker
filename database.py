"""Database connections, and the tables the app needs."""
import threading

import psycopg2

# Safe to run again and again: each statement only adds what's missing.
SCHEMA = """
-- Two copies of the app (two server processes, say) can get their first request at the same moment, and then
-- both try to make the same table, and one of them fails. This lock, held until the end of the transaction,
-- makes the second wait for the first to finish. The number is arbitrary; it only has to be the same everywhere.
SELECT pg_advisory_xact_lock(20261224);

CREATE TABLE IF NOT EXISTS expenses (
    id SERIAL PRIMARY KEY,
    title VARCHAR(100) NOT NULL,
    amount DECIMAL(10, 2) NOT NULL,
    category VARCHAR(50),
    date DATE DEFAULT CURRENT_DATE
);

-- The app already turns away amounts of 0 or less. This makes the database refuse them too, whoever writes to it.
-- NOT VALID checks new rows only, so a table made by the first version still works if it holds such a row.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'expenses_amount_positive' AND conrelid = 'expenses'::regclass) THEN
        ALTER TABLE expenses ADD CONSTRAINT expenses_amount_positive CHECK (amount > 0) NOT VALID;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS expenses_newest_first ON expenses (date DESC, id DESC);

CREATE TABLE IF NOT EXISTS budgets (
    category VARCHAR(50) PRIMARY KEY,  -- in lowercase, like expenses' categories
    monthly_limit DECIMAL(10, 2) NOT NULL CHECK (monthly_limit > 0)
);
"""


class Database:
    """Opens connections to one PostgreSQL database, and makes the tables the first time."""

    def __init__(self, url):
        self.url = url
        self.ready = False  # True once the tables are known to exist
        self.lock = threading.Lock()  # the server answers several requests at once, on separate threads

    def connect(self):
        # Give up after 5 seconds, instead of waiting forever for a database that's down
        conn = psycopg2.connect(self.url, connect_timeout=5)
        if not self.ready:
            with self.lock:
                if not self.ready:
                    try:
                        with conn, conn.cursor() as cursor:
                            cursor.execute(SCHEMA)
                    except Exception:
                        conn.close()
                        raise
                    self.ready = True
        return conn
