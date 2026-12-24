"""Tests for the Expense Tracker API. They run against a real PostgreSQL database, the same kind the app uses.

Point TEST_DATABASE_URL at a database whose name has "test" in it (the tests delete its tables), for example:
    createdb expense_tracker_test
    TEST_DATABASE_URL=postgresql://localhost/expense_tracker_test python3 -m unittest discover -s tests
"""
import io
import json
import os
import sys
import threading
import unittest
from datetime import date

import psycopg2
from psycopg2.extensions import parse_dsn

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from database import Database  # noqa: E402

URL = os.getenv("TEST_DATABASE_URL", "")
TABLES = "expenses, budgets"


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

    def expenses(self, query=""):
        response = self.client.get("/expenses" + query)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return self.json(response)["expenses"]

    def titles(self, query=""):
        return [expense["title"] for expense in self.expenses(query)]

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
        self.assertEqual(self.expenses(), [])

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
        titles = [e["title"] for e in self.expenses()]
        self.assertEqual(titles, [second["title"], first["title"], older["title"]])

    def test_deletes(self):
        expense = self.add(title="Lunch", amount=5)
        response = self.client.delete(f"/expenses/{expense['id']}")
        self.assertEqual((response.status_code, response.data), (204, b""))
        self.assertEqual(self.expenses(), [])
        self.assertError(self.client.delete(f"/expenses/{expense['id']}"), 404, f"No expense with id {expense['id']}")

    def test_an_id_too_big_for_the_database_is_not_found(self):
        for method in ("get", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)("/expenses/99999999999", json={"amount": 1})
                self.assertError(response, 404, "No expense with id 99999999999")


class ViewAndEditTest(ApiTest):
    def test_gets_one(self):
        expense = self.add(title="Lunch", amount=5)
        self.assertEqual(self.json(self.client.get(f"/expenses/{expense['id']}")), expense)
        self.assertError(self.client.get("/expenses/999"), 404, "No expense with id 999")

    def test_changes_only_the_fields_sent(self):
        expense = self.add(title="Lunch", amount=5, category="food", date="2026-12-20")
        response = self.client.patch(f"/expenses/{expense['id']}", json={"amount": "6.25"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.json(response), {**expense, "amount": 6.25})
        edited = self.json(self.client.patch(f"/expenses/{expense['id']}",
                                             json={"title": "Brunch", "category": None, "date": "2026-12-21"}))
        self.assertEqual(edited, {**expense, "title": "Brunch", "amount": 6.25, "category": None,
                                  "date": "2026-12-21"})
        self.assertEqual(self.json(self.client.get(f"/expenses/{expense['id']}")), edited)  # and it's saved

    def test_takes_back_a_whole_expense_with_its_id(self):
        expense = self.add(title="Lunch", amount=5)
        changed = {**expense, "title": "Late lunch"}
        self.assertEqual(self.json(self.client.patch(f"/expenses/{expense['id']}", json=changed)), changed)

    def test_turns_away_bad_edits_and_changes_nothing(self):
        expense = self.add(title="Lunch", amount=5)
        cases = [
            ({}, "Nothing to change"),
            ({"id": 5}, "Nothing to change"),
            ({"amount": -1}, "amount must be more than 0"),
            ({"title": None}, "title is required"),
            ({"date": None}, "date can't be empty"),
            ({"date": "soon"}, "date must be a date like 2026-12-23"),
            ({"amount": 6, "colour": "red"}, "Unknown field: colour"),
            ("not an object", "JSON object"),
        ]
        for body, words in cases:
            with self.subTest(body=body):
                self.assertError(self.client.patch(f"/expenses/{expense['id']}", json=body), 400, words)
        self.assertEqual(self.expenses(), [expense])

    def test_editing_a_missing_expense(self):
        self.assertError(self.client.patch("/expenses/999", json={"amount": 1}), 404, "No expense with id 999")


class FilterTest(ApiTest):
    def setUp(self):
        super().setUp()
        self.add(title="Groceries", amount=54.2, category="Food", date="2026-11-28")
        self.add(title="Bus pass", amount=30, category="transport", date="2026-11-30")
        self.add(title="Lunch with Sam", amount=12.5, category="food", date="2026-12-01")
        self.add(title="100% juice", amount=3.5, category="food", date="2026-12-15")
        self.add(title="50_50 raffle", amount=5, date="2026-12-23")

    def test_from_and_to_include_both_days(self):
        self.assertEqual(self.titles("?from=2026-11-30&to=2026-12-15"), ["100% juice", "Lunch with Sam", "Bus pass"])
        self.assertEqual(self.titles("?from=2026-12-15"), ["50_50 raffle", "100% juice"])
        self.assertEqual(self.titles("?to=2026-11-28"), ["Groceries"])

    def test_month(self):
        self.assertEqual(self.titles("?month=2026-11"), ["Bus pass", "Groceries"])
        self.assertEqual(self.titles("?month=2027-02"), [])

    def test_category_ignores_case(self):
        self.assertEqual(self.titles("?category=FOOD"), ["100% juice", "Lunch with Sam", "Groceries"])

    def test_q_finds_words_in_titles_ignoring_case(self):
        self.assertEqual(self.titles("?q=LUNCH"), ["Lunch with Sam"])
        self.assertEqual(self.titles("?q=%25"), ["100% juice"])  # %25 is %: taken literally, not as a wildcard
        self.assertEqual(self.titles("?q=_"), ["50_50 raffle"])  # _ too

    def test_filters_combine(self):
        self.assertEqual(self.titles("?month=2026-12&category=food&q=juice"), ["100% juice"])

    def test_count_and_total_cover_every_page(self):
        body = self.json(self.client.get("/expenses?category=food&limit=1"))
        self.assertEqual((body["count"], body["total"], len(body["expenses"])), (3, 70.2, 1))

    def test_pages(self):
        self.assertEqual(self.titles("?limit=2"), ["50_50 raffle", "100% juice"])
        self.assertEqual(self.titles("?limit=2&offset=2"), ["Lunch with Sam", "Bus pass"])
        self.assertEqual(self.titles("?limit=2&offset=4"), ["Groceries"])
        body = self.json(self.client.get("/expenses?offset=10"))
        self.assertEqual((body["count"], body["limit"], body["offset"], body["expenses"]), (5, 50, 10, []))

    def test_turns_away_bad_parameters(self):
        cases = [
            ("?from=yesterday", "from must be a date like 2026-12-23"),
            ("?to=2026-02-30", "to isn't a real date"),
            ("?from=2026-12-02&to=2026-12-01", "from must be on or before to"),
            ("?month=2026-13", "month must look like 2026-12"),
            ("?month=December", "month must look like 2026-12"),
            ("?month=2026-12&from=2026-12-01", "Use month, or from and to, not both"),
            ("?category=", "category can't be empty"),
            ("?q=", "q can't be empty"),
            ("?q=" + "x" * 101, "q can be at most 100 characters"),
            ("?limit=0", "limit must be a whole number from 1 to 500"),
            ("?limit=501", "limit must be a whole number from 1 to 500"),
            ("?limit=ten", "limit must be a whole number from 1 to 500"),
            ("?offset=-1", "offset must be a whole number from 0 to 1000000000"),
            ("?categry=food", "Unknown parameter: categry"),
        ]
        for query, words in cases:
            with self.subTest(query=query):
                self.assertError(self.client.get("/expenses" + query), 400, words)

    def test_summary_takes_the_same_filters(self):
        self.assertEqual(self.json(self.client.get("/expenses/summary?month=2026-11")), [
            {"category": "food", "total": 54.2, "count": 1},
            {"category": "transport", "total": 30.0, "count": 1},
        ])
        self.assertError(self.client.get("/expenses/summary?limit=5"), 400, "Unknown parameter: limit")


class BudgetTest(ApiTest):
    def test_sets_changes_lists_and_deletes(self):
        response = self.client.put("/budgets/Food", json={"monthly_limit": 250})
        self.assertEqual((response.status_code, self.json(response)),
                         (200, {"category": "food", "monthly_limit": 250.0}))
        self.client.put("/budgets/eating%20out", json={"monthly_limit": "80.50"})
        self.client.put("/budgets/food", json={"monthly_limit": 300})  # a second time changes it
        self.assertEqual(self.json(self.client.get("/budgets")), [
            {"category": "eating out", "monthly_limit": 80.5},
            {"category": "food", "monthly_limit": 300.0},
        ])
        self.assertEqual(self.client.delete("/budgets/FOOD").status_code, 204)
        self.assertError(self.client.delete("/budgets/food"), 404, "No budget for food")
        self.assertEqual(self.json(self.client.get("/budgets")), [{"category": "eating out", "monthly_limit": 80.5}])

    def test_turns_away_bad_budgets(self):
        cases = [
            ("/budgets/food", {}, "monthly_limit is required"),
            ("/budgets/food", {"monthly_limit": 0}, "monthly_limit must be more than 0"),
            ("/budgets/food", {"monthly_limit": "lots"}, "monthly_limit must be a number"),
            ("/budgets/food", {"monthly_limit": 1.234}, "at most 2 decimal places"),
            ("/budgets/food", {"monthly_limit": 5, "period": "week"}, "Unknown field: period"),
            ("/budgets/food", [300], "JSON object"),
            ("/budgets/%20", {"monthly_limit": 5}, "category can't be empty"),
            ("/budgets/" + "x" * 51, {"monthly_limit": 5}, "category can be at most 50 characters"),
        ]
        for path, body, words in cases:
            with self.subTest(path=path, body=body):
                self.assertError(self.client.put(path, json=body), 400, words)
        self.assertEqual(self.json(self.client.get("/budgets")), [])


class MonthlyReportTest(ApiTest):
    # Today is 23 December 2026, so 9 days of December are left, counting today
    def setUp(self):
        super().setUp()
        self.add(title="Rent", amount=900, category="rent", date="2026-12-01")
        self.add(title="Groceries", amount=120.4, category="food", date="2026-12-05")
        self.add(title="Lunch", amount=40, category="food", date="2026-12-12")
        self.add(title="Pizza", amount=22, category="food", date="2026-12-22")
        self.add(title="Gift", amount=35, date="2026-12-20")
        self.add(title="November rent", amount=900, category="rent", date="2026-11-01")
        self.add(title="November food", amount=210, category="food", date="2026-11-14")
        for category, limit in (("food", 250), ("rent", 900), ("fun", 50)):
            self.client.put(f"/budgets/{category}", json={"monthly_limit": limit})

    def test_this_month(self):
        self.assertEqual(self.json(self.client.get("/reports/monthly")), {
            "month": "2026-12",
            "spent": 1117.4,
            "previous_month_spent": 1110.0,
            "days_left": 9,
            "categories": [
                {"category": "rent", "spent": 900.0, "count": 1, "budget": 900.0, "left": 0.0, "left_per_day": None},
                # 67.60 over 9 days is 7.5111..., rounded down so keeping to it never overspends
                {"category": "food", "spent": 182.4, "count": 3, "budget": 250.0, "left": 67.6, "left_per_day": 7.51},
                {"category": None, "spent": 35.0, "count": 1, "budget": None, "left": None, "left_per_day": None},
                # A budget with nothing spent from it yet still shows up
                {"category": "fun", "spent": 0.0, "count": 0, "budget": 50.0, "left": 50.0, "left_per_day": 5.55},
            ],
        })

    def test_over_budget_shows_as_negative_left(self):
        self.add(title="Big shop", amount=100, category="food", date="2026-12-23")
        food = next(c for c in self.json(self.client.get("/reports/monthly"))["categories"] if c["category"] == "food")
        self.assertEqual((food["spent"], food["left"], food["left_per_day"]), (282.4, -32.4, None))

    def test_a_past_month_has_no_days_left(self):
        report = self.json(self.client.get("/reports/monthly?month=2026-11"))
        self.assertEqual((report["month"], report["spent"], report["previous_month_spent"], report["days_left"]),
                         ("2026-11", 1110.0, 0.0, 0))
        self.assertEqual([(c["category"], c["left"], c["left_per_day"]) for c in report["categories"]],
                         [("rent", 0.0, None), ("food", 40.0, None), ("fun", 50.0, None)])

    def test_a_month_to_come_has_all_its_days_left(self):
        report = self.json(self.client.get("/reports/monthly?month=2027-02"))
        self.assertEqual((report["spent"], report["days_left"]), (0.0, 28))
        self.assertEqual([(c["category"], c["left_per_day"]) for c in report["categories"]],
                         [("food", 8.92), ("fun", 1.78), ("rent", 32.14)])

    def test_turns_away_bad_parameters(self):
        self.assertError(self.client.get("/reports/monthly?month=2026-00"), 400, "month must look like 2026-12")
        self.assertError(self.client.get("/reports/monthly?from=2026-12-01"), 400, "Unknown parameter: from")


class ExportTest(ApiTest):
    def test_exports_oldest_first_with_the_filters(self):
        self.add(title="Lunch, with Sam", amount=12.5, category="Food", date="2026-12-12")
        self.add(title='The "good" coffee', amount=4, date="2026-12-02")
        self.add(title="November rent", amount=900, category="rent", date="2026-11-01")
        response = self.client.get("/expenses/export?month=2026-12")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertIn('filename="expenses.csv"', response.headers["Content-Disposition"])
        self.assertEqual(response.get_data(as_text=True).splitlines(), [
            "date,title,amount,category",
            '2026-12-02,"The ""good"" coffee",4.00,',
            '2026-12-12,"Lunch, with Sam",12.50,food',
        ])

    def test_titles_a_spreadsheet_would_run_are_made_plain_text(self):
        self.add(title="=HYPERLINK(\"http://example.com\")", amount=1, date="2026-12-01")
        self.add(title="@SUM(A1)", amount=1, category="+tip", date="2026-12-02")
        lines = self.client.get("/expenses/export").get_data(as_text=True).splitlines()
        self.assertEqual(lines[1:], ["2026-12-01,\"'=HYPERLINK(\"\"http://example.com\"\")\",1.00,",
                                     "2026-12-02,'@SUM(A1),1.00,'+tip"])


class ImportTest(ApiTest):
    def send(self, text, **kwargs):
        return self.client.post("/expenses/import", data=text.encode("utf-8"), content_type="text/csv", **kwargs)

    def test_imports_every_row(self):
        # Made in Excel: the invisible mark at the start, Windows line ends, columns in its own order, an extra one
        text = ("\ufeffDate,Title,Amount,Category,Card\r\n"
                "2026-12-01,Rent,900.00,Rent,Visa\r\n"
                '2026-12-03,"Lunch, with Sam",12.5,,Visa\r\n'
                ",Coffee,4,food,\r\n")
        response = self.send(text)
        self.assertEqual((response.status_code, self.json(response)), (201, {"imported": 3, "total": 916.5}))
        self.assertEqual([(e["title"], e["amount"], e["category"], e["date"]) for e in self.expenses()], [
            ("Coffee", 4.0, "food", "2026-12-23"),  # no date: today
            ("Lunch, with Sam", 12.5, None, "2026-12-03"),
            ("Rent", 900.0, "rent", "2026-12-01"),
        ])

    def test_imports_nothing_if_any_row_has_a_problem(self):
        text = ("title,amount,date\n"
                "Rent,900,2026-12-01\n"
                "Refund,-20,2026-12-02\n"
                "Lunch,12.5,2026-12-03\n"
                ",4,2026-12-04\n"
                "Taxi,15,yesterday\n")
        response = self.send(text)
        self.assertEqual(response.status_code, 400)
        body = self.json(response)
        self.assertIn("Nothing was imported, because 3 of the rows have problems", body["error"])
        self.assertEqual(body["problems"], [
            {"line": 3, "error": "amount must be more than 0"},
            {"line": 5, "error": "title is required"},
            {"line": 6, "error": "date must be a date like 2026-12-23"},
        ])
        self.assertEqual(self.expenses(), [])

    def test_lists_at_most_20_problems(self):
        body = self.json(self.send("title,amount\n" + "Lunch,free\n" * 25))
        self.assertIn("25 of the rows have problems", body["error"])
        self.assertEqual(len(body["problems"]), 20)

    def test_turns_away_files_it_cant_use(self):
        cases = [
            ("", "The file is empty"),
            ("title,amount\n", "no expenses in it"),
            ("name,cost\nLunch,5\n", "Missing: title, amount"),
            ("title,price\nLunch,5\n", "Missing: amount"),
            ("title,amount,Amount\nLunch,5,6\n", "more than one amount column"),
        ]
        for text, words in cases:
            with self.subTest(text=text):
                self.assertError(self.send(text), 400, words)
        self.assertError(self.client.post("/expenses/import", data=b"title,amount\n\xff\xfe,5\n"), 400,
                         "must be UTF-8")
        self.assertEqual(self.expenses(), [])

    def test_a_null_byte_is_turned_away(self):
        response = self.send("title,amount\nLun\u0000ch,5\n")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.expenses(), [])

    def test_takes_a_form_upload(self):
        upload = {"file": (io.BytesIO(b"title,amount\nLunch,5\n"), "expenses.csv")}
        response = self.client.post("/expenses/import", data=upload, content_type="multipart/form-data")
        self.assertEqual((response.status_code, self.json(response)["imported"]), (201, 1))
        self.assertError(self.client.post("/expenses/import", data={}, content_type="multipart/form-data"), 400,
                         "Send the CSV file")

    def test_an_exported_file_imports_back_exactly(self):
        for fields in ({"title": "=1+1", "amount": 2, "category": "-misc", "date": "2026-12-01"},
                       {"title": 'Lunch, "the good one"', "amount": 12.5, "date": "2026-12-02"},
                       {"title": "Café ☕", "amount": "0.99", "category": "Food", "date": "2026-12-03"}):
            self.add(**fields)
        before = [{k: v for k, v in e.items() if k != "id"} for e in self.expenses()]
        exported = self.client.get("/expenses/export").get_data(as_text=True)
        sql(f"TRUNCATE {TABLES}")
        self.assertEqual(self.send(exported).status_code, 201)
        self.assertEqual([{k: v for k, v in e.items() if k != "id"} for e in self.expenses()], before)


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
    @staticmethod
    def first_request(barrier, errors):
        database = Database(URL)  # each server process has its own, with its own lock
        barrier.wait(timeout=10)
        try:
            database.connect().close()
        except Exception as error:
            errors.append(f"{type(error).__name__}: {str(error).splitlines()[0]}")

    def test_two_copies_of_the_app_making_the_tables_at_once(self):
        # Eight server processes getting their first request at the same moment, on a database with no tables yet
        for _ in range(5):
            sql(f"DROP TABLE IF EXISTS {TABLES}")
            barrier, errors = threading.Barrier(8), []
            threads = [threading.Thread(target=self.first_request, args=(barrier, errors)) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
        self.assertEqual(self.client.get("/expenses").status_code, 200)

    def test_upgrades_a_table_made_by_the_first_version(self):
        # The first version's table, holding a row it allowed and this version doesn't
        sql("""CREATE TABLE expenses (id SERIAL PRIMARY KEY, title VARCHAR(100) NOT NULL,
               amount DECIMAL(10, 2) NOT NULL, category VARCHAR(50), date DATE DEFAULT CURRENT_DATE)""")
        sql("INSERT INTO expenses (title, amount, date) VALUES ('Refund', -5, '2026-03-07')")
        self.assertEqual(self.expenses()[0]["amount"], -5.0)  # the old row still reads
        with self.assertRaises(psycopg2.errors.CheckViolation):  # but the database now refuses new ones
            sql("INSERT INTO expenses (title, amount) VALUES ('Refund', -5)")

    def test_starting_twice_is_safe(self):
        self.add(title="Lunch", amount=5)
        again = create_app({"DATABASE_URL": URL, "TODAY": lambda: self.today}).test_client()
        self.assertEqual(self.json(again.get("/expenses"))["count"], 1)


class HostileInputTest(ApiTest):
    """What someone could send on purpose, to break the app or slip something past it."""

    def test_json_nested_thousands_deep(self):
        # How deep Python's JSON reader goes depends on the Python version and the thread's stack. Where it gives up,
        # it raises an error the app didn't expect, which was a 500. Where it reads it all, the body is a list, not
        # an expense or a budget. Either way, the answer is a 400.
        deep = "[" * 100000 + "]" * 100000
        for response in (self.client.post("/expenses", data=deep, content_type="application/json"),
                         self.client.put("/budgets/food", data=deep, content_type="application/json")):
            self.assertEqual(response.status_code, 400, response.get_data(as_text=True))
            self.assertEqual(response.content_type, "application/json")
            self.assertRegex(self.json(response)["error"], "nested too deeply|as a JSON object")
        self.assertEqual(self.expenses(), [])

    def test_a_number_too_big_even_for_a_decimal(self):
        # The app reads JSON numbers as exact Decimals, and an exponent past about 10 ** 18 is too big for one
        for number in ("1e999999999999999999999", "1e-999999999999999999999"):
            with self.subTest(number=number):
                for response in (
                        self.client.post("/expenses", data='{"title": "Lunch", "amount": %s}' % number),
                        self.client.put("/budgets/food", data='{"monthly_limit": %s}' % number)):
                    self.assertError(response, 400, "a number too big or too small to read")
        self.assertEqual(self.expenses(), [])

    def test_a_report_for_the_first_month_there_is(self):
        # The month before January of year 1 doesn't exist, and working it out was an error
        self.add(title="Ancient", amount=3, date="0001-01-15")
        response = self.client.get("/reports/monthly?month=0001-01")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        report = self.json(response)
        self.assertEqual(report["month"], "0001-01")
        self.assertEqual((report["spent"], report["previous_month_spent"]), (3, 0))

    def test_an_id_too_long_to_be_a_number_is_not_found(self):
        # Python won't read a number of more than 4,300 digits, and the id was read as one before any check ran
        for method in ("get", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.client, method)("/expenses/" + "9" * 5000, json={"amount": 1})
                self.assertError(response, 404, "Not Found")

    def test_an_id_in_other_digits_is_not_found(self):
        # Python reads \u0661 (an Arabic one) as 1, so it was another way to write the path to expense 1
        self.assertEqual(self.add(title="Lunch", amount=5)["id"], 1)
        self.assertError(self.client.get("/expenses/\u0661"), 404, "Not Found")
        self.assertError(self.client.delete("/expenses/\u0661"), 404, "Not Found")
        self.assertEqual(self.titles(), ["Lunch"])

    def test_text_that_would_act_on_a_terminal_or_run_backwards(self):
        # C1 control codes (U+009B starts an escape sequence like ESC [) and the marks that reverse the direction
        # of text, which can make "Lunch<U+202E>gnp.exe" show as "Lunchexe.png"
        for text in ("Lunch\u202egnp.exe", "Lunch\u202a", "Lunch\u2066x\u2069", "Lunch\u009b2J", "Lunch\u0080"):
            with self.subTest(text=repr(text)):
                self.assertError(self.client.post("/expenses", json={"title": text, "amount": 5}), 400,
                                 "title can't contain control characters")
                self.assertError(self.client.post("/expenses", json={"title": "Lunch", "amount": 5, "category": text}),
                                 400, "category can't contain control characters")
        self.assertEqual(self.expenses(), [])
        # Letters from any language, and emoji joined into one, are still welcome
        family = "Café 東京 👨\u200d👩\u200d👧"
        self.assertEqual(self.add(title=family, amount=5)["title"], family)


if __name__ == "__main__":
    unittest.main()
