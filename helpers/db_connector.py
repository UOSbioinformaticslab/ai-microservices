import sqlite3
import os

DB_PATH = "/Users/skw24/CRUK/website/basic/basic_backend/cruk_datahub.db"

def get_readonly_connection():
    """
    Returns a strictly read-only SQLite connection.
    This prevents any AI-generated SQL from modifying or dropping tables.
    """
    if not os.path.exists(DB_PATH):
        raise FileNotFoundError(f"Database not found at {DB_PATH}")
    
    # Open connection in read-only mode using URI
    uri = f"file:{DB_PATH}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn

def execute_readonly_query(sql_query: str):
    """
    Executes a read-only SQL query and returns the results as a list of dictionaries.
    Includes explicit guards against destructive commands.
    """
    # Double check it doesn't contain destructive keywords as an extra safety measure
    forbidden = ["insert", "update", "delete", "drop", "alter", "create", "replace"]
    lower_query = sql_query.lower()
    for word in forbidden:
        if f"{word} " in lower_query:
            raise ValueError(f"Forbidden SQL keyword detected: {word}")

    conn = get_readonly_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(sql_query)
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    except Exception as e:
        raise ValueError(f"SQL Execution Error: {str(e)}")
    finally:
        conn.close()
