from flask import Flask, jsonify, request
from database import get_connection, init_db
from dotenv import load_dotenv

# Load environment variables from .env file (like our database URL)
load_dotenv()

# Create the Flask app
app = Flask(__name__)

# Create the database tables when the server starts (if they don't exist yet)
init_db()

# This route handles both GET and POST requests to /expenses
# GET = fetch all expenses, POST = add a new expense
@app.route("/expenses", methods=["GET", "POST"])
def expenses():

    if request.method == "POST":
        # Read the JSON data sent in the request body
        data = request.get_json(force=True)

        # Extract the fields from the JSON
        title = data.get("title")
        amount = data.get("amount")
        category = data.get("category")

        # Make sure the required fields are present
        if not title or not amount:
            return jsonify({"error": "Title and amount are required"}), 400

        # Connect to the database
        conn = get_connection()
        cursor = conn.cursor()

        # Insert the new expense into the expenses table
        # %s are placeholders to prevent SQL injection attacks
        cursor.execute(
            "INSERT INTO expenses (title, amount, category) VALUES (%s, %s, %s) RETURNING id",
            (title, amount, category)
        )

        # Grab the auto-generated ID of the new expense
        new_id = cursor.fetchone()[0]

        # Save the changes to the database
        conn.commit()

        # Always close connections when done to free up resources
        cursor.close()
        conn.close()

        # Return success message with the new expense ID
        return jsonify({"message": "Expense added!", "id": new_id}), 201

    else:
        # GET request — fetch all expenses from the database
        conn = get_connection()
        cursor = conn.cursor()

        # Fetch all expenses, newest first
        cursor.execute("SELECT id, title, amount, category, date FROM expenses ORDER BY date DESC")
        rows = cursor.fetchall()

        cursor.close()
        conn.close()

        # Convert each row into a dictionary so it can be returned as JSON
        expenses_list = []
        for row in rows:
            expenses_list.append({
                "id": row[0],
                "title": row[1],
                "amount": float(row[2]),  # Convert decimal to float for JSON
                "category": row[3],
                "date": str(row[4])       # Convert date object to string for JSON
            })

        return jsonify(expenses_list)


# DELETE an expense by its ID
# Example: DELETE /expenses/3 will delete the expense with id=3
@app.route("/expenses/<int:expense_id>", methods=["DELETE"])
def delete_expense(expense_id):
    conn = get_connection()
    cursor = conn.cursor()

    # Delete the expense and return its ID to confirm it existed
    cursor.execute("DELETE FROM expenses WHERE id = %s RETURNING id", (expense_id,))
    deleted = cursor.fetchone()

    conn.commit()
    cursor.close()
    conn.close()

    # If nothing was returned, the expense didn't exist
    if not deleted:
        return jsonify({"error": "Expense not found"}), 404

    return jsonify({"message": "Expense deleted!"})


# GET a summary of total spending grouped by category
# Example response: [{"category": "Food", "total": 150.00}]
@app.route("/expenses/summary", methods=["GET"])
def get_summary():
    conn = get_connection()
    cursor = conn.cursor()

    # SUM and GROUP BY are SQL operations that add up amounts per category
    cursor.execute("""
        SELECT category, SUM(amount) as total
        FROM expenses
        GROUP BY category
        ORDER BY total DESC
    """)
    rows = cursor.fetchall()

    cursor.close()
    conn.close()

    # Build the response list
    summary = []
    for row in rows:
        summary.append({
            "category": row[0],
            "total": float(row[1])
        })

    return jsonify(summary)


# Start the server in debug mode so it auto-restarts when we save changes
if __name__ == "__main__":
    app.run(debug=True)