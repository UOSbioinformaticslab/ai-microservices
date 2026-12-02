import os
import sqlite3

# Fetch the database URL from the environment, defaulting to the local SQLite path
_DEFAULT_DB_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "basic", "basic_backend", "cruk_datahub.db")
)
DATABASE_PUBLIC_URL = os.getenv("DATABASE_PUBLIC_URL", f"sqlite:///{_DEFAULT_DB_PATH}")


def get_db_dialect() -> str:
    """Returns 'postgres' or 'sqlite' based on DATABASE_PUBLIC_URL."""
    db_url = os.getenv("DATABASE_PUBLIC_URL") or f"sqlite:///{_DEFAULT_DB_PATH}"
    return "postgres" if db_url.startswith("postgres") else "sqlite"

def get_readonly_connection():
    """
    Returns a strictly read-only connection depending on the DATABASE_PUBLIC_URL.
    """
    db_url = os.getenv("DATABASE_PUBLIC_URL") or f"sqlite:///{_DEFAULT_DB_PATH}"
    if db_url.startswith("postgres"):
        import psycopg2
        # Connect to postgres
        conn = psycopg2.connect(db_url)
        conn.set_session(readonly=True)
        return conn, "postgres"
    elif db_url.startswith("sqlite"):
        path = db_url.replace("sqlite:///", "")
        if not os.path.exists(path) and os.path.exists(_DEFAULT_DB_PATH):
            path = _DEFAULT_DB_PATH
        if not os.path.exists(path):
            raise FileNotFoundError(f"Database not found at {path}")
        uri = f"file:{path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        return conn, "sqlite"
    else:
        raise ValueError("Unsupported database URL scheme. Use postgresql:// or sqlite:///")

def check_is_sandbox(team_id=None, header_flag=None) -> bool:
    """
    Checks if a given team or request is marked as Sandbox.
    """
    if header_flag and str(header_flag).lower() in ("true", "1"):
        return True
    if not team_id:
        return False
    try:
        t_id = int(team_id)
        conn, db_type = get_readonly_connection()
        try:
            cur = conn.cursor()
            if db_type == "postgres":
                cur.execute("SELECT is_sandbox FROM teams WHERE id = %s", (t_id,))
            else:
                cur.execute("SELECT is_sandbox FROM teams WHERE id = ?", (t_id,))
            row = cur.fetchone()
            if row:
                val = row["is_sandbox"] if (isinstance(row, dict) or hasattr(row, "keys")) else row[0]
                return bool(val)
        finally:
            conn.close()
    except Exception:
        pass
    return False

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
