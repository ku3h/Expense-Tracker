# Expense Tracker API 💰

[![CI](https://github.com/ku3h/Expense-Tracker/actions/workflows/ci.yml/badge.svg)](https://github.com/ku3h/Expense-Tracker/actions/workflows/ci.yml)

A REST API backend built with Python and Flask that tracks your expenses and monthly budgets in a PostgreSQL database.

## Tech Stack
- Python
- Flask
- PostgreSQL
- psycopg2

## How to Run
1. Clone the repo
2. Create a virtual environment: `python3 -m venv venv`
3. Activate it: `source venv/bin/activate`
4. Install dependencies (Python 3.10 or newer): `pip install -r requirements.txt`
5. Create a PostgreSQL database called `expense_tracker`
6. Add your database URL to a `.env` file: `DATABASE_URL=postgresql://youruser@localhost/expense_tracker`
7. Run: `python3 app.py` (add `FLASK_DEBUG=1` in front for auto-reload while developing)

The app makes its tables the first time it connects. A database made by an older version keeps its expenses and gets
the new parts added.

## Endpoints
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/expenses` | Add a new expense |
| GET | `/expenses` | Get expenses, newest first, a page at a time |
| GET | `/expenses/<id>` | Get one expense |
| PATCH | `/expenses/<id>` | Change some of an expense's fields |
| DELETE | `/expenses/<id>` | Delete an expense by ID |
| GET | `/expenses/summary` | Get total spending by category |
| GET | `/expenses/export` | Download expenses as a CSV file |
| POST | `/expenses/import` | Add every row of a CSV file, or none of them |
| GET | `/budgets` | Get the monthly budgets |
| PUT | `/budgets/<category>` | Set or change a category's monthly budget, like `{"monthly_limit": 250}` |
| DELETE | `/budgets/<category>` | Remove a budget |
| GET | `/reports/monthly` | This month's spending against each budget (`?month=2026-11` for another month) |

An expense has a `title` (up to 100 characters) and an `amount` (more than 0, with at most 2 decimal places), and if
you like a `category` and a `date` like `2026-12-23` (today if you leave it out). Categories are saved in lowercase,
so "Food" and "food" add up together.

The list, the summary and the export take the same filters: `from` and `to` (dates, both days included) or
`month=2026-12`, `category`, and `q` to find words in titles. The list also takes `limit` (50 by default, up to 500)
and `offset`.

## Example Responses
These came from the app running on 23 December 2026.

`POST /expenses` with `{"title": "Lunch with Sam", "amount": 12.50, "category": "Food", "date": "2026-12-12"}`:
```json
{"id": 7, "title": "Lunch with Sam", "amount": 12.5, "category": "food", "date": "2026-12-12"}
```

`GET /expenses?month=2026-12&category=food&limit=2`. `count` and `total` cover every page, not just this one:
```json
{
  "count": 4,
  "total": 139.95,
  "limit": 2,
  "offset": 0,
  "expenses": [
    {"id": 11, "title": "Coffee", "amount": 4.5, "category": "food", "date": "2026-12-23"},
    {"id": 8, "title": "Groceries", "amount": 58.75, "category": "food", "date": "2026-12-19"}
  ]
}
```

`GET /reports/monthly` the same day, with monthly budgets of 250 for food, 900 for rent, 40 for transport and 50
for fun:
```json
{
  "month": "2026-12",
  "spent": 1119.95,
  "previous_month_spent": 1140.4,
  "days_left": 9,
  "categories": [
    {"category": "rent", "spent": 900.0, "count": 1, "budget": 900.0, "left": 0.0, "left_per_day": null},
    {"category": "food", "spent": 139.95, "count": 4, "budget": 250.0, "left": 110.05, "left_per_day": 12.22},
    {"category": null, "spent": 35.0, "count": 1, "budget": null, "left": null, "left_per_day": null},
    {"category": "transport", "spent": 30.0, "count": 1, "budget": 40.0, "left": 10.0, "left_per_day": 1.11},
    {"category": "fun", "spent": 15.0, "count": 1, "budget": 50.0, "left": 35.0, "left_per_day": 3.88}
  ]
}
```

`days_left` counts today, since there's still time to spend in it. `left_per_day` is what's left split over those
days, rounded down so keeping to it never overspends: 35 over 9 days is 3.888…, so fun gets 3.88. A category over its
budget shows a negative `left`, and a budget with nothing spent from it yet still shows up.

## CSV Import and Export
`GET /expenses/export?month=2026-12` downloads a file like this, oldest first:
```
date,title,amount,category
2026-12-01,Rent,900.00,rent
2026-12-02,Bus pass,30.00,transport
2026-12-05,Groceries,64.20,food
2026-12-12,Lunch with Sam,12.50,food
```

`POST /expenses/import` takes a CSV file as the body (`curl --data-binary @expenses.csv`) or as a form upload
(`curl -F file=@expenses.csv`). The first row names the columns: `title` and `amount`, and if you like `category` and
`date`, in any order. Other columns are ignored, and the invisible mark Excel adds at the start of a file and Windows
line endings are fine.

It adds every row or none of them. If any row has a problem, nothing is saved, and you get each problem with its line
number:
```json
{
  "error": "Nothing was imported, because 2 of the rows have problems. Fix them and send the whole file again.",
  "problems": [
    {"line": 3, "error": "amount must be more than 0"},
    {"line": 5, "error": "amount must be a number, like 12.50"}
  ]
}
```
So a fixed file can be sent again without making duplicates. Text a spreadsheet would run as a formula (anything
starting with =, +, - or @) gets a `'` in front on export, so opening the file can't run anything, and the `'` comes
off again on import.

## Errors
Every error comes back as JSON, `{"error": "..."}`, with a status that says what went wrong:

| Status | When |
|--------|------|
| 400 | Something in the request can't be used. The message says what and why, like `amount must be more than 0` |
| 404 | No such expense, budget or endpoint |
| 405 | The wrong method for that endpoint. The `Allow` header lists the right ones |
| 413 | A body over 1 MB |
| 500 | A bug. The details go to the server's log, not to the client |
| 503 | The database can't be reached. The app keeps running and works again once it's back |

## Keeping the Numbers Right
- Amounts are exact. They're read as decimals instead of floats and stored as `DECIMAL(10, 2)`, so three 0.10
  expenses add up to 0.30, not 0.30000000000000004.
- The database refuses amounts of 0 or less too, not just the app.
- Every value from a request goes into the SQL as a parameter, never pasted into the query, so it can't change what
  the query does.
- Reads that take more than one query (the list's count and page, the monthly report) see one snapshot of the
  database, so their numbers always agree.

## Trying to Break It
These are things someone might send on purpose, to break the app or slip something past it. Each one used to end
in a 500, or went through when it shouldn't have, and each has a test now:
- JSON nested thousands of levels deep. Python's JSON reader gives up on it at a depth that depends on the Python
  version and the stack, with an error the app didn't catch. That's a 400 now.
- A JSON number like `1e999999999999999999999`, too big even for an exact decimal. That's a 400 now that says so.
- An id that isn't a plain number. `/expenses/` and 5,000 nines was a 500, because Python won't read a number that
  long, and `/expenses/١` (an Arabic one, which Python reads as 1) was another way to reach expense 1. An id is now
  the digits 0 to 9, at most 20 of them, and anything else is a 404.
- The monthly report for January of year 1, which has no month before it to compare with.
- Titles and categories with characters that act instead of showing: C1 control codes like U+009B, which starts an
  escape sequence on a terminal, and the marks that reverse the direction of text, which can make
  `Lunch<U+202E>gnp.exe` show as `Lunchexe.png`. Letters from any language, and emoji, still work.
- Two copies of the app (two server processes, say) getting their first request at the same moment on a new
  database. Both tried to make the tables, and one failed. A database lock now makes the second wait for the first.

## Tests
The 57 tests run against a real PostgreSQL database, so they check the SQL too. They delete the tables in the database
they use, so they only run on one with "test" in its name:
```
createdb expense_tracker_test
TEST_DATABASE_URL=postgresql://localhost/expense_tracker_test python3 -m unittest discover -s tests
```
The cases under Trying to Break It are in `HostileInputTest` and `SchemaTest`. GitHub Actions runs the tests on
Python 3.10 and 3.14 against PostgreSQL 18.

## License

[MIT](LICENSE)
