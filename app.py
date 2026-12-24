"""Expense Tracker API: a Flask app that keeps track of your expenses in PostgreSQL."""
import calendar
import csv
import io
import os
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation

import psycopg2
import psycopg2.extras
from flask import Blueprint, Flask, Response, current_app, g, jsonify, request
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException, NotFound
from werkzeug.routing import IntegerConverter

import validate
from database import Database
from validate import Invalid

COLUMNS = "id, title, amount, category, date"  # the order to_expense expects
ID_MOST = 2147483647  # the largest id a SERIAL column holds
FILTERS = ("from", "to", "month", "category", "q")
PAGE = 50  # expenses per page unless the client asks for a different number, up to PAGE_MOST
PAGE_MOST = 500
CSV_COLUMNS = ("date", "title", "amount", "category")
FORMULA_STARTS = ("=", "+", "-", "@")
PROBLEMS_SHOWN = 20

api = Blueprint("api", __name__)


class JSONProvider(DefaultJSONProvider):
    sort_keys = False  # keep fields in the order they're written, with the id first

    def loads(self, s, **kwargs):
        # Read decimals as exact Decimals, not floats, so 0.1 arrives as 0.1 and not 0.1000000000000000055
        kwargs.setdefault("parse_float", Decimal)
        return super().loads(s, **kwargs)


class WholeNumber(IntegerConverter):
    """The <int:...> in the paths: the digits 0 to 9, at most 20 of them. Werkzeug's own takes any number of any
    digits Python knows, so /expenses/\u0661 (an Arabic one) was another way to reach expense 1, and
    /expenses/999... (5,000 nines) was a 500, because Python won't read a number of more than 4,300 digits.
    An id has at most 10, so a longer number doesn't match the path at all, whatever the method: 404."""

    regex = r"[0-9]{1,20}"


def create_app(config=None):
    """Builds the app. It connects to the database only when a request needs it, so it starts even while the
    database is down, and answers 503 until it's back."""
    app = Flask(__name__)
    app.json = JSONProvider(app)
    app.config.update(DATABASE_URL=os.getenv("DATABASE_URL"), TODAY=date.today, MAX_CONTENT_LENGTH=1024 * 1024)
    app.config.update(config or {})
    if not app.config["DATABASE_URL"]:
        raise RuntimeError("DATABASE_URL isn't set. Put it in a .env file next to app.py, like "
                           "DATABASE_URL=postgresql://youruser@localhost/expense_tracker")
    app.extensions["expense_db"] = Database(app.config["DATABASE_URL"])
    app.teardown_appcontext(close_connection)
    app.url_map.converters["int"] = WholeNumber  # before the routes are added, so they use it
    app.register_blueprint(api)
    add_error_handlers(app)
    return app


@api.url_value_preprocessor
def check_expense_id(endpoint, values):
    # An id too big for the database can't exist: answer 404 here, before the database turns it down with an error
    if values and values.get("expense_id", 0) > ID_MOST:
        raise NotFound(f"No expense with id {values['expense_id']}")


def connection():
    """This request's database connection, opened the first time the request needs it."""
    if "db" not in g:
        g.db = current_app.extensions["expense_db"].connect()
    return g.db


def close_connection(error=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@contextmanager
def transaction(snapshot=False):
    """A cursor in one transaction: committed if the block finishes, rolled back if anything goes wrong, so a
    failed request never leaves half its changes behind. With snapshot=True, every query in it sees the
    database as it was at the first one, so counts and pages read together always agree."""
    conn = connection()
    with conn, conn.cursor() as cursor:
        if snapshot:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield cursor


def run(sql, params=None):
    """Runs one statement in its own transaction and returns the rows it gives back."""
    with transaction() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def today():
    return current_app.config["TODAY"]()


def json_body():
    """The request's JSON body. Any content type is accepted, so curl -d works without a header."""
    try:
        data = request.get_json(force=True, silent=True)  # silent=True covers JSON that's malformed, not these two:
    except RecursionError:  # nested deeper than Python's JSON reader goes, which depends on the version and stack
        raise Invalid("The JSON is nested too deeply") from None
    except InvalidOperation:  # a number like 1e999999999999999999999, with an exponent too big for a Decimal
        raise Invalid("The JSON has a number too big or too small to read") from None
    if data is None:
        raise Invalid('Send a JSON object in the body, like {"title": "Lunch", "amount": 12.50}')
    return data


def month_end(first):
    return first.replace(day=calendar.monthrange(first.year, first.month)[1])


def like_pattern(words):
    """A pattern that finds the words anywhere, with % and _ taken literally instead of as wildcards."""
    return "%" + words.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def check_parameters(args, allowed):
    for name in args:
        if name not in allowed:
            raise Invalid(f"Unknown parameter: {name[:50]}. This endpoint takes {', '.join(allowed)}.")


def filters(args, allowed=FILTERS):
    """The WHERE clause and its parameters for the filters in the query string:
    from and to (dates, both included), or month; category; and q, words to look for in titles."""
    check_parameters(args, allowed)
    clauses, params = [], {}
    if "month" in args:
        if "from" in args or "to" in args:
            raise Invalid("Use month, or from and to, not both")
        params["from"] = validate.month(args["month"])
        params["to"] = month_end(params["from"])
    else:
        if "from" in args:
            params["from"] = validate.day(args["from"], "from")
        if "to" in args:
            params["to"] = validate.day(args["to"], "to")
        if "from" in params and "to" in params and params["from"] > params["to"]:
            raise Invalid("from must be on or before to")
    if "from" in params:
        clauses.append("date >= %(from)s")
    if "to" in params:
        clauses.append("date <= %(to)s")
    if "category" in args:
        params["category"] = validate.category(args["category"])
        if params["category"] is None:
            raise Invalid("category can't be empty")
        clauses.append("lower(category) = %(category)s")  # lower() so rows saved before lowercasing match too
    if "q" in args:
        params["q"] = like_pattern(validate.search(args["q"]))
        clauses.append("title ILIKE %(q)s")
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def money(amount):
    return None if amount is None else float(amount)


def to_expense(row):
    expense_id, title, amount, category, day = row
    # The database keeps amounts exact; a JSON number with 2 decimals shows them exactly too
    return {"id": expense_id, "title": title, "amount": float(amount), "category": category,
            "date": day.isoformat()}


@api.post("/expenses")
def add_expense():
    fields = validate.expense(json_body())
    row = run(f"INSERT INTO expenses (title, amount, category, date) VALUES (%s, %s, %s, %s) RETURNING {COLUMNS}",
              (fields["title"], fields["amount"], fields.get("category"), fields.get("date") or today()))[0]
    return jsonify(to_expense(row)), 201, {"Location": f"/expenses/{row[0]}"}


@api.get("/expenses")
def list_expenses():
    """Expenses newest first, a page at a time, with how many match the filters and their total."""
    where, params = filters(request.args, FILTERS + ("limit", "offset"))
    limit = validate.whole(request.args.get("limit", str(PAGE)), "limit", 1, PAGE_MOST)
    offset = validate.whole(request.args.get("offset", "0"), "offset", 0, 10 ** 9)
    with transaction(snapshot=True) as cursor:
        cursor.execute(f"SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM expenses{where}", params)
        count, total = cursor.fetchone()
        cursor.execute(f"SELECT {COLUMNS} FROM expenses{where} ORDER BY date DESC, id DESC "
                       "LIMIT %(limit)s OFFSET %(offset)s", {**params, "limit": limit, "offset": offset})
        rows = cursor.fetchall()
    return jsonify({"count": count, "total": float(total), "limit": limit, "offset": offset,
                    "expenses": [to_expense(row) for row in rows]})


@api.get("/expenses/<int:expense_id>")
def get_expense(expense_id):
    rows = run(f"SELECT {COLUMNS} FROM expenses WHERE id = %s", (expense_id,))
    if not rows:
        raise NotFound(f"No expense with id {expense_id}")
    return jsonify(to_expense(rows[0]))


@api.patch("/expenses/<int:expense_id>")
def edit_expense(expense_id):
    """Changes only the fields sent."""
    changes = validate.expense(json_body(), partial=True)
    if not changes:
        raise Invalid("Nothing to change. Send any of title, amount, category and date.")
    # The column names come from validate.FIELDS, never from the client, so they're safe to put in the SQL
    columns = ", ".join(f"{name} = %({name})s" for name in changes)
    rows = run(f"UPDATE expenses SET {columns} WHERE id = %(id)s RETURNING {COLUMNS}", {**changes, "id": expense_id})
    if not rows:
        raise NotFound(f"No expense with id {expense_id}")
    return jsonify(to_expense(rows[0]))


@api.delete("/expenses/<int:expense_id>")
def delete_expense(expense_id):
    if not run("DELETE FROM expenses WHERE id = %s RETURNING id", (expense_id,)):
        raise NotFound(f"No expense with id {expense_id}")
    return "", 204


@api.get("/expenses/summary")
def summary():
    """Total spending per category, biggest first. Takes the same filters as the list."""
    where, params = filters(request.args)
    rows = run(f"SELECT lower(category), SUM(amount), COUNT(*) FROM expenses{where} GROUP BY 1 ORDER BY 2 DESC, 1",
               params)
    return jsonify([{"category": name, "total": float(total), "count": count} for name, total, count in rows])


def spreadsheet_safe(value):
    """Spreadsheets run a cell that starts with = + - or @ as a formula, so a title like =HYPERLINK(...) could do
    something when the file is opened. A ' in front makes them show it as plain text instead."""
    return "'" + value if value.startswith(FORMULA_STARTS) else value


def unescape(value):
    """Undoes spreadsheet_safe, so a file exported here imports back exactly."""
    return value[1:] if value.startswith("'") and value[1:].startswith(FORMULA_STARTS) else value


@api.get("/expenses/export")
def export_expenses():
    """The expenses that match the filters as a CSV file, oldest first, ready for a spreadsheet."""
    where, params = filters(request.args)
    rows = run(f"SELECT date, title, amount, category FROM expenses{where} ORDER BY date, id", params)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for day, title, amount, category in rows:
        writer.writerow([day.isoformat(), spreadsheet_safe(title), amount, spreadsheet_safe(category or "")])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="expenses.csv"'})


def uploaded_text():
    """The CSV file sent: as the whole body, or as a form field (curl -F file=@expenses.csv)."""
    if request.mimetype == "multipart/form-data":
        upload = next(iter(request.files.values()), None)
        if upload is None:
            raise Invalid("Send the CSV file as the body, or as a form field with curl -F file=@expenses.csv")
        data = upload.read()
    else:
        data = request.get_data()
    try:
        return data.decode("utf-8-sig")  # -sig drops the invisible mark Excel puts at the start of the file
    except UnicodeDecodeError:
        raise Invalid("The file must be UTF-8 text") from None


@api.post("/expenses/import")
def import_expenses():
    """Adds every row of a CSV file, or none of them. The first row names the columns: title and amount, and if
    you like category and date (a row without a date gets today's); other columns are ignored. If any row has
    a problem, nothing is saved and the answer lists the problems by line."""
    check_parameters(request.args, ())
    reader = csv.DictReader(io.StringIO(uploaded_text(), newline=""))
    try:
        if not reader.fieldnames:
            raise Invalid("The file is empty")
        columns = [name.strip().lower() for name in reader.fieldnames]
        for name in CSV_COLUMNS:
            if columns.count(name) > 1:
                raise Invalid(f"The file has more than one {name} column")
        missing = [name for name in ("title", "amount") if name not in columns]
        if missing:
            raise Invalid(f"The first row must name the columns, with at least title and amount. Missing: "
                          f"{', '.join(missing)}")
        reader.fieldnames = columns
        values, problems = [], []
        for record in reader:
            sent = {}
            for name in validate.FIELDS:
                value = (record.get(name) or "").strip()
                if value:  # an empty cell counts as not given
                    sent[name] = unescape(value)
            try:
                fields = validate.expense(sent)
            except Invalid as problem:
                problems.append({"line": reader.line_num, "error": str(problem)})
                continue
            values.append((fields["title"], fields["amount"], fields.get("category"), fields.get("date") or today()))
    except csv.Error as error:
        raise Invalid(f"Line {reader.line_num} isn't valid CSV: {error}") from None
    if problems:
        return jsonify({"error": f"Nothing was imported, because {len(problems)} of the rows have problems. "
                                 "Fix them and send the whole file again.",
                        "problems": problems[:PROBLEMS_SHOWN]}), 400
    if not values:
        raise Invalid("The file has no expenses in it, only the first row")
    with transaction() as cursor:  # one transaction: every row is saved, or none
        psycopg2.extras.execute_values(
            cursor, "INSERT INTO expenses (title, amount, category, date) VALUES %s", values, page_size=1000)
    return jsonify({"imported": len(values), "total": money(sum(row[1] for row in values))}), 201


def budget_category(name):
    category = validate.category(name)
    if category is None:
        raise Invalid("category can't be empty")
    return category


@api.get("/budgets")
def list_budgets():
    rows = run("SELECT category, monthly_limit FROM budgets ORDER BY category")
    return jsonify([{"category": category, "monthly_limit": money(limit)} for category, limit in rows])


@api.put("/budgets/<category>")
def set_budget(category):
    """Sets the most to spend on a category each month, or changes it."""
    category, limit = budget_category(category), validate.budget(json_body())
    run("INSERT INTO budgets (category, monthly_limit) VALUES (%s, %s) "
        "ON CONFLICT (category) DO UPDATE SET monthly_limit = EXCLUDED.monthly_limit", (category, limit))
    return jsonify({"category": category, "monthly_limit": money(limit)})


@api.delete("/budgets/<category>")
def delete_budget(category):
    category = budget_category(category)
    if not run("DELETE FROM budgets WHERE category = %s RETURNING category", (category,)):
        raise NotFound(f"No budget for {category}")
    return "", 204


@api.get("/reports/monthly")
def monthly_report():
    """A month's spending per category against its budget: what's left, and what that leaves for each day still
    to come. The month is this one unless ?month=2026-11 asks for another."""
    check_parameters(request.args, ("month",))
    first = validate.month(request.args["month"]) if "month" in request.args else today().replace(day=1)
    last = month_end(first)
    with transaction(snapshot=True) as cursor:
        cursor.execute("SELECT lower(category), SUM(amount), COUNT(*) FROM expenses "
                       "WHERE date BETWEEN %s AND %s GROUP BY 1", (first, last))
        spent = {name: (total, count) for name, total, count in cursor.fetchall()}
        cursor.execute("SELECT category, monthly_limit FROM budgets")
        budgets = dict(cursor.fetchall())
        if first > date.min:
            before = (first - timedelta(days=1)).replace(day=1)  # the month before
            cursor.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE date BETWEEN %s AND %s",
                           (before, first - timedelta(days=1)))
            spent_before = cursor.fetchone()[0]
        else:  # January of year 1 has no month before it
            spent_before = Decimal(0)

    now = today()
    if now > last:
        days_left = 0  # a month that's over
    else:  # today counts as a day left, since there's still time to spend in it
        days_left = (last - max(now, first)).days + 1
    categories = []
    for name in set(spent) | set(budgets):  # every category spent on, and every budget, even one not spent from yet
        total, count = spent.get(name, (Decimal(0), 0))
        limit = budgets.get(name)
        left = None if limit is None else limit - total
        per_day = None
        if left is not None and left > 0 and days_left:
            per_day = (left / days_left).quantize(validate.CENT, ROUND_DOWN)  # down, so keeping to it never overspends
        categories.append({"category": name, "spent": money(total), "count": count, "budget": money(limit),
                           "left": money(left), "left_per_day": money(per_day)})
    categories.sort(key=lambda c: (-c["spent"], c["category"] is None, c["category"] or ""))  # biggest first
    # Not strftime("%Y-%m"), which on some systems writes year 1 as "1" instead of "0001"
    return jsonify({"month": f"{first.year:04d}-{first.month:02d}", "spent": money(sum(t for t, _ in spent.values())),
                    "previous_month_spent": money(spent_before), "days_left": days_left,
                    "categories": categories})


def add_error_handlers(app):
    """Every error comes back as JSON, {"error": "..."}, never as an HTML page."""

    @app.errorhandler(Invalid)
    def bad_request(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(HTTPException)
    def http_error(error):
        # Werkzeug's own messages are long sentences written for web pages; its short name ("Not Found") reads
        # better in JSON. A message the app chose itself, like "No expense with id 7", is kept.
        message = error.description if "description" in vars(error) else error.name
        headers = [(k, v) for k, v in error.get_headers() if k.lower() != "content-type"]  # keeps Allow on a 405
        return jsonify(error=message), error.code, headers

    @app.errorhandler(psycopg2.OperationalError)
    def database_down(error):
        app.logger.error("Can't reach the database: %s", " ".join(str(error).split()))  # on one line
        return jsonify(error="Can't reach the database right now. Try again in a moment."), 503

    @app.errorhandler(Exception)
    def server_error(error):
        app.logger.exception("Unexpected error on %s %s", request.method, request.path)
        return jsonify(error="Something went wrong on the server."), 500


# Debug mode (auto-reload and the in-browser debugger) only when asked for with FLASK_DEBUG=1, because the
# debugger lets anyone who can reach the page run code on this machine.
if __name__ == "__main__":
    from dotenv import load_dotenv  # only here, so importing the app (as the tests do) never reads your .env

    load_dotenv()
    create_app().run(debug=os.getenv("FLASK_DEBUG") == "1")
