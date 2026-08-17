import os
import sqlite3

# Fetch the database URL from the environment, defaulting to the local SQLite path
DATABASE_PUBLIC_URL = os.getenv("DATABASE_PUBLIC_URL", "sqlite:////Users/sarahwooller/Sussex/CRUK/website/basic/basic_backend/cruk_datahub.db")

def get_readonly_connection():
    """
    Returns a strictly read-only connection depending on the DATABASE_PUBLIC_URL.
    """
    if DATABASE_PUBLIC_URL.startswith("postgres"):
        import psycopg2
        # Connect to postgres
        conn = psycopg2.connect(DATABASE_PUBLIC_URL)
        conn.set_session(readonly=True)
        return conn, "postgres"
    elif DATABASE_PUBLIC_URL.startswith("sqlite"):
        path = DATABASE_PUBLIC_URL.replace("sqlite:///", "")
        if not os.path.exists(path):
            raise FileNotFoundError(f"Database not found at {path}")
        uri = f"file:{path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        return conn, "sqlite"
    else:
        raise ValueError("Unsupported database URL scheme. Use postgresql:// or sqlite:///")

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

    conn, db_type = get_readonly_connection()
    try:
        if db_type == "postgres":
            import psycopg2.extras
            cursor = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        else:
            cursor = conn.cursor()
            
        cursor.execute(sql_query)
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    except Exception as e:
        raise ValueError(f"SQL Execution Error: {str(e)}")
    finally:
        conn.close()
