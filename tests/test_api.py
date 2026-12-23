"""Tests for the Expense Tracker API. They run against a real PostgreSQL database, the same kind the app uses.

Point TEST_DATABASE_URL at a database whose name has "test" in it (the tests delete its tables), for example:
    createdb expense_tracker_test
    TEST_DATABASE_URL=postgresql://localhost/expense_tracker_test python3 -m unittest discover -s tests
"""
import json
import os
import sys
import unittest
from datetime import date

import psycopg2
from psycopg2.extensions import parse_dsn

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

URL = os.getenv("TEST_DATABASE_URL", "")
TABLES = "expenses"


def setUpModule():
    if not URL:
        raise RuntimeError("Set TEST_DATABASE_URL to a PostgreSQL database for the tests (see the top of this file)")
    if "test" not in parse_dsn(URL).get("dbname", ""):
        raise RuntimeError('TEST_DATABASE_URL must name a database with "test" in it, because the tests delete '
                           "its tables")


def sql(statement, params=None):
    """Runs SQL straight on the test database, without the app."""
    conn = psycopg2.connect(URL)
    try:
        with conn, conn.cursor() as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall() if cursor.description else []
    finally:
        conn.close()


class ApiTest(unittest.TestCase):
    """Each test starts with no tables at all, so the app makes them fresh."""

    today = date(2026, 12, 23)

    def setUp(self):
        sql(f"DROP TABLE IF EXISTS {TABLES}")
        self.app = create_app({"DATABASE_URL": URL, "TODAY": lambda: self.today, "TESTING": True})
        self.client = self.app.test_client()

    @staticmethod
    def json(response):
        """The body as a client reads it: plain JSON numbers, not the exact Decimals the app reads requests into."""
        return json.loads(response.get_data(as_text=True))

    def add(self, **fields):
        response = self.client.post("/expenses", json=fields)
        self.assertEqual(response.status_code, 201, self.json(response))
        return self.json(response)

    def assertError(self, response, status, words):
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        self.assertEqual(response.content_type, "application/json")
        self.assertIn(words, self.json(response)["error"])


class AddTest(ApiTest):
    def test_returns_the_saved_expense(self):
        response = self.client.post("/expenses", json={"title": "Lunch", "amount": 12.5, "category": "Food"})
        self.assertEqual(response.status_code, 201)
        body = self.json(response)
        self.assertEqual(body, {"id": body["id"], "title": "Lunch", "amount": 12.5, "category": "food",
                                "date": "2026-12-23"})
        self.assertEqual(response.headers["Location"], f"/expenses/{body['id']}")

    def test_cleans_up_the_title_and_category(self):
        body = self.add(title="  Lunch   with\tSam ", amount=8, category="  Eating   Out ")
        self.assertEqual((body["title"], body["category"]), ("Lunch with Sam", "eating out"))
        self.assertIsNone(self.add(title="Gum", amount=1, category="   ")["category"])

    def test_saves_the_date_sent_and_defaults_to_today(self):
        self.assertEqual(self.add(title="Old", amount=9, date="2026-11-02")["date"], "2026-11-02")
        self.assertEqual(self.add(title="New", amount=9)["date"], "2026-12-23")
        self.assertEqual(self.add(title="Null", amount=9, date=None)["date"], "2026-12-23")

    def test_takes_amounts_written_as_text(self):
        self.assertEqual(self.add(title="Bus", amount=" 2.90 ")["amount"], 2.9)

    def test_keeps_cents_exact(self):
        for _ in range(3):
            self.add(title="Gum", amount=0.1)
        # Added up as floats, three 0.1s make 0.30000000000000004
        self.assertEqual(self.json(self.client.get("/expenses/summary")),
                         [{"category": None, "total": 0.3, "count": 3}])

    def test_turns_away_bad_input_and_saves_nothing(self):
        cases = [
            ({}, "title is required"),
            ({"title": "   ", "amount": 5}, "title is required"),
            ({"title": 5, "amount": 5}, "title must be text"),
            ({"title": "x" * 101, "amount": 5}, "title can be at most 100 characters"),
            ({"title": "a\u0000b", "amount": 5}, "control characters"),
            ({"title": "Lunch"}, "amount is required"),
            ({"title": "Lunch", "amount": "abc"}, "amount must be a number"),
            ({"title": "Lunch", "amount": True}, "amount must be a number"),
            ({"title": "Lunch", "amount": [5]}, "amount must be a number"),
            ({"title": "Lunch", "amount": "NaN"}, "amount must be a number"),
            ({"title": "Lunch", "amount": "Infinity"}, "amount must be a number"),
            ({"title": "Lunch", "amount": -5}, "amount must be more than 0"),
            ({"title": "Lunch", "amount": 0}, "amount must be more than 0"),
            ({"title": "Lunch", "amount": "-0"}, "amount must be more than 0"),
            ({"title": "Lunch", "amount": 100000000}, "amount can be at most 99999999.99"),
            ({"title": "Lunch", "amount": "12.345"}, "at most 2 decimal places"),
            ({"title": "Lunch", "amount": 5, "category": 5}, "category must be text"),
            ({"title": "Lunch", "amount": 5, "category": "x" * 51}, "category can be at most 50 characters"),
            ({"title": "Lunch", "amount": 5, "date": "12/23/2026"}, "date must be a date like 2026-12-23"),
            ({"title": "Lunch", "amount": 5, "date": "2026-1-5"}, "date must be a date like 2026-12-23"),
            ({"title": "Lunch", "amount": 5, "date": 20261223}, "date must be a date like 2026-12-23"),
            ({"title": "Lunch", "amount": 5, "date": "2026-02-30"}, "isn't a real date"),
            ({"title": "Lunch", "amount": 5, "ammount": 6}, "Unknown field: ammount"),
            ([1, 2], "JSON object"),
        ]
        for body, words in cases:
            with self.subTest(body=body):
                self.assertError(self.client.post("/expenses", json=body), 400, words)
        self.assertEqual(self.json(self.client.get("/expenses")), [])

    def test_reads_raw_json_exactly(self):
        cases = [
            ('{"title": "x", "amount": 0.30000000000000004}', "at most 2 decimal places"),
            ('{"title": "x", "amount": 1e400}', "at most 99999999.99"),  # a float would be infinity
            ('{"title": "\\ud800", "amount": 1}', "aren't valid text"),  # half an emoji
            ("{oops", "Send a JSON object"),
            ("null", "Send a JSON object"),
        ]
        for data, words in cases:
            with self.subTest(data=data):
                self.assertError(self.client.post("/expenses", data=data), 400, words)

    def test_ignores_an_id_sent_back(self):
        self.assertNotEqual(self.add(title="Lunch", amount=5, id=999)["id"], 999)


class ListAndDeleteTest(ApiTest):
    def test_lists_newest_first(self):
        older = self.add(title="Older", amount=1, date="2026-12-01")
        first = self.add(title="First today", amount=2)
        second = self.add(title="Second today", amount=3)
        titles = [e["title"] for e in self.json(self.client.get("/expenses"))]
        self.assertEqual(titles, [second["title"], first["title"], older["title"]])

    def test_deletes(self):
        expense = self.add(title="Lunch", amount=5)
        response = self.client.delete(f"/expenses/{expense['id']}")
        self.assertEqual((response.status_code, response.data), (204, b""))
        self.assertEqual(self.json(self.client.get("/expenses")), [])
        self.assertError(self.client.delete(f"/expenses/{expense['id']}"), 404, f"No expense with id {expense['id']}")

    def test_an_id_too_big_for_the_database_is_not_found(self):
        self.assertError(self.client.delete("/expenses/99999999999"), 404, "Not Found")


class SummaryTest(ApiTest):
    def test_totals_each_category_biggest_first(self):
        self.add(title="Rent", amount=900, category="Rent")
        self.add(title="Lunch", amount=12.5, category="Food")
        self.add(title="Dinner", amount=30, category="food")
        self.add(title="Gift", amount=20)
        self.assertEqual(self.json(self.client.get("/expenses/summary")), [
            {"category": "rent", "total": 900.0, "count": 1},
            {"category": "food", "total": 42.5, "count": 2},
            {"category": None, "total": 20.0, "count": 1},
        ])


class ErrorTest(ApiTest):
    def test_unknown_path(self):
        self.assertError(self.client.get("/nope"), 404, "Not Found")

    def test_wrong_method_says_which_ones_work(self):
        response = self.client.put("/expenses")
        self.assertError(response, 405, "Method Not Allowed")
        self.assertIn("POST", response.headers["Allow"])

    def test_body_over_1_mb(self):
        self.assertError(self.client.post("/expenses", data="x" * (1024 * 1024 + 1)), 413, "Too Large")

    def test_database_down(self):
        # Nothing listens on port 1. Making the app doesn't connect, so it starts; requests get a 503.
        app = create_app({"DATABASE_URL": "postgresql://postgres@127.0.0.1:1/expense_tracker_test"})
        with self.assertLogs(app.logger, "ERROR") as logs:
            self.assertError(app.test_client().get("/expenses"), 503, "Can't reach the database")
        self.assertIn("Connection refused", logs.output[0])

    def test_unexpected_error(self):
        self.app.add_url_rule("/boom", view_func=lambda: 1 / 0)
        with self.assertLogs(self.app.logger, "ERROR") as logs:
            self.assertError(self.client.get("/boom"), 500, "Something went wrong on the server")
        self.assertIn("ZeroDivisionError", logs.output[0])  # the details go to the log, not to the client

    def test_needs_a_database_url(self):
        with self.assertRaisesRegex(RuntimeError, "DATABASE_URL isn't set"):
            create_app({"DATABASE_URL": ""})


class SchemaTest(ApiTest):
    def test_upgrades_a_table_made_by_the_first_version(self):
        # The first version's table, holding a row it allowed and this version doesn't
        sql("""CREATE TABLE expenses (id SERIAL PRIMARY KEY, title VARCHAR(100) NOT NULL,
               amount DECIMAL(10, 2) NOT NULL, category VARCHAR(50), date DATE DEFAULT CURRENT_DATE)""")
        sql("INSERT INTO expenses (title, amount, date) VALUES ('Refund', -5, '2026-03-07')")
        self.assertEqual(self.json(self.client.get("/expenses"))[0]["amount"], -5.0)  # the old row still reads
        with self.assertRaises(psycopg2.errors.CheckViolation):  # but the database now refuses new ones
            sql("INSERT INTO expenses (title, amount) VALUES ('Refund', -5)")

    def test_starting_twice_is_safe(self):
        self.add(title="Lunch", amount=5)
        again = create_app({"DATABASE_URL": URL, "TODAY": lambda: self.today}).test_client()
        self.assertEqual(len(self.json(again.get("/expenses"))), 1)


if __name__ == "__main__":
    unittest.main()
