import psycopg2
import os
from dotenv import load_dotenv

load_dotenv()

def get_connection():
    conn = psycopg2.connect(os.getenv("DATABASE_URL"))
    return conn

def init_db():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS expenses (
            id SERIAL PRIMARY KEY,
            title VARCHAR(100) NOT NULL,
            amount DECIMAL(10, 2) NOT NULL,
            category VARCHAR(50),
            date DATE DEFAULT CURRENT_DATE
        )
    """)
    conn.commit()
    cursor.close()
    conn.close()
    print("Database initialized!")