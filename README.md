# Expense Tracker API 💰

A REST API backend built with Python and Flask that lets you track personal expenses stored in a PostgreSQL database.

## Tech Stack
- Python
- Flask
- PostgreSQL
- psycopg2

## How to Run
1. Clone the repo
2. Create a virtual environment: `python3 -m venv venv`
3. Activate it: `source venv/bin/activate`
4. Install dependencies: `pip install flask psycopg2-binary python-dotenv`
5. Create a PostgreSQL database called `expense_tracker`
6. Add your database URL to a `.env` file: `DATABASE_URL=postgresql://youruser@localhost/expense_tracker`
7. Run: `python3 app.py`

## Endpoints
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/expenses` | Add a new expense |
| GET | `/expenses` | Get all expenses |
| DELETE | `/expenses/<id>` | Delete an expense by ID |
| GET | `/expenses/summary` | Get total spending by category |