"""Expense Tracker API: a Flask app that keeps track of your expenses in PostgreSQL."""
import os
from datetime import date
from decimal import Decimal

import psycopg2
from flask import Blueprint, Flask, current_app, g, jsonify, request
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException, NotFound

import validate
from database import Database
from validate import Invalid

COLUMNS = "id, title, amount, category, date"  # the order to_expense expects
ID = "int(max=2147483647)"  # the largest id a SERIAL column holds; bigger ones get a 404, not a database error

api = Blueprint("api", __name__)


class JSONProvider(DefaultJSONProvider):
    sort_keys = False  # keep fields in the order they're written, with the id first

    def loads(self, s, **kwargs):
        # Read decimals as exact Decimals, not floats, so 0.1 arrives as 0.1 and not 0.1000000000000000055
        kwargs.setdefault("parse_float", Decimal)
        return super().loads(s, **kwargs)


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
    app.register_blueprint(api)
    add_error_handlers(app)
    return app


def connection():
    """This request's database connection, opened the first time the request needs it."""
    if "db" not in g:
        g.db = current_app.extensions["expense_db"].connect()
    return g.db


def close_connection(error=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def run(sql, params=None):
    """Runs one statement in its own transaction and returns the rows it gives back. If anything goes wrong,
    the transaction is rolled back, so a failed request never leaves half its changes behind."""
    conn = connection()
    with conn, conn.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def today():
    return current_app.config["TODAY"]()


def json_body():
    """The request's JSON body. Any content type is accepted, so curl -d works without a header."""
    data = request.get_json(force=True, silent=True)
    if data is None:
        raise Invalid('Send a JSON object in the body, like {"title": "Lunch", "amount": 12.50}')
    return data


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
    rows = run(f"SELECT {COLUMNS} FROM expenses ORDER BY date DESC, id DESC")  # newest first
    return jsonify([to_expense(row) for row in rows])


@api.delete(f"/expenses/<{ID}:expense_id>")
def delete_expense(expense_id):
    if not run("DELETE FROM expenses WHERE id = %s RETURNING id", (expense_id,)):
        raise NotFound(f"No expense with id {expense_id}")
    return "", 204


@api.get("/expenses/summary")
def summary():
    """Total spending per category, biggest first."""
    rows = run("SELECT lower(category), SUM(amount), COUNT(*) FROM expenses GROUP BY 1 ORDER BY 2 DESC, 1")
    return jsonify([{"category": name, "total": float(total), "count": count} for name, total, count in rows])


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
