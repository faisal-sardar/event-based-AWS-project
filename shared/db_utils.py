import os
import time
import logging
import psycopg2
from psycopg2 import pool
from psycopg2.extras import RealDictCursor
from contextlib import contextmanager
from typing import Dict, Any, List, Optional, Callable
import json
from typing import Optional
from shared.config import get_secret, DB_SECRET_NAME

# -------------------------------
# Pool sizing (override via env)
# -------------------------------
DB_POOL_MIN = int(os.getenv("DB_POOL_MIN", "1"))
DB_POOL_MAX = int(os.getenv("DB_POOL_MAX", "4"))

# -------------------------------
# Database Connection Pool Setup
# -------------------------------
_db_pool: Optional[pool.SimpleConnectionPool] = None

def insert_property_api_response(deal_id: str, batchdata: dict, rentcast: dict, db_creds: dict) -> None:
    """
    Stores raw API payloads for a deal. Adjust table/columns to match your schema.
    """
    q = """
    INSERT INTO pipeline.property_api_responses (deal_id, batchdata_json, rentcast_json, created_by)
    VALUES (%s, %s::jsonb, %s::jsonb, %s)
    ON CONFLICT (deal_id) DO UPDATE
      SET batchdata_json = EXCLUDED.batchdata_json,
          rentcast_json  = EXCLUDED.rentcast_json;
    """
    execute_query(q, (deal_id, json.dumps(batchdata), json.dumps(rentcast), "lambda"))



def upsert_pipeline_status(
    deal_id: str,
    status: str,
    current_step: Optional[str] = None,
    last_error: Optional[str] = None,
    notes: Optional[str] = None,
) -> None:
    q = """
    INSERT INTO pipeline.pipeline_live (deal_id, status, current_step, last_error, notes)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (deal_id) DO UPDATE
      SET status = EXCLUDED.status,
          current_step = COALESCE(EXCLUDED.current_step, pipeline.pipeline_live.current_step),
          last_error = EXCLUDED.last_error,
          notes = COALESCE(EXCLUDED.notes, pipeline.pipeline_live.notes),
          updated_at = NOW();
    """
    execute_query(q, (deal_id, status, current_step, last_error, notes))

def mark_pipeline_error(deal_id: str, err: Exception, current_step: Optional[str] = None) -> None:
    q = """
    UPDATE pipeline.pipeline_live
       SET status = 'error',
           current_step = COALESCE(%s, current_step),
           last_error = left(%s, 8000),
           updated_at = NOW()
     WHERE deal_id = %s;
    """
    execute_query(q, (current_step, str(err), deal_id))

def insert_llm_response(deal_id: str, step: str, markdown: str, html: str, db_creds: dict) -> None:
    """
    Stores LLM outputs for a given step. Adjust table/columns to match your schema.
    """
    q = """
    INSERT INTO pipeline.llm_outputs (deal_id, step, md, html, created_by)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (deal_id, step) DO UPDATE
      SET md = EXCLUDED.md,
          html = EXCLUDED.html;
    """
    execute_query(q, (deal_id, step, markdown, html, "lambda"))

def _resolve_db_creds() -> Dict[str, Any]:
    """
    Resolve DB credentials with this precedence:
    1) Secrets Manager (DB_SECRET_NAME JSON)
       supports keys: host, port, dbname OR database, username, password
    2) Env overrides (either DB_* or EMAIL_ARCHIVE_DB_* for backward compat)
    """
    creds = {}
    if DB_SECRET_NAME:
        sm = get_secret(DB_SECRET_NAME) or {}
        # Support either "dbname" or "database"
        dbname = sm.get("dbname") or sm.get("database")
        creds = {
            "host": sm.get("host"),
            "port": sm.get("port", 5432),
            "dbname": dbname,
            "user": sm.get("username"),
            "password": sm.get("password"),
        }

    # Fallback/override from env if present
    env_host = os.getenv("DB_HOST") or os.getenv("EMAIL_ARCHIVE_DB_HOST")
    env_port = os.getenv("DB_PORT") or os.getenv("EMAIL_ARCHIVE_DB_PORT")
    env_name = os.getenv("DB_NAME") or os.getenv("EMAIL_ARCHIVE_DB_NAME")
    env_user = os.getenv("DB_USER") or os.getenv("EMAIL_ARCHIVE_DB_USER")
    env_pass = os.getenv("DB_PASSWORD") or os.getenv("EMAIL_ARCHIVE_DB_PASSWORD")

    if env_host:      creds["host"] = env_host
    if env_port:      creds["port"] = int(env_port)
    if env_name:      creds["dbname"] = env_name
    if env_user:      creds["user"] = env_user
    if env_pass:      creds["password"] = env_pass

    missing = [k for k in ("host", "port", "dbname", "user", "password") if not creds.get(k)]
    if missing:
        raise RuntimeError(f"[db_utils] Missing DB credential fields: {missing}. "
                           f"Check secret '{DB_SECRET_NAME}' or env overrides.")
    return creds

def init_db_pool() -> None:
    """
    Initializes a singleton connection pool for reuse across lambda invocations.
    Safe to call multiple times.
    """
    global _db_pool
    if _db_pool is not None:
        return

    creds = _resolve_db_creds()
    try:
        _db_pool = psycopg2.pool.SimpleConnectionPool(
            DB_POOL_MIN, DB_POOL_MAX,
            dbname=creds["dbname"],
            user=creds["user"],
            password=creds["password"],
            host=creds["host"],
            port=creds["port"],
            sslmode="require",
        )
    except Exception:
        logging.exception("[db_utils] Failed to initialize DB connection pool")
        raise

@contextmanager
def get_db_conn():
    """
    Yields a DB connection from the pool and ensures it is returned.
    """
    if _db_pool is None:
        init_db_pool()

    conn = None
    try:
        conn = _db_pool.getconn()
        yield conn
    except psycopg2.OperationalError:
        logging.exception("[db_utils] Error obtaining DB connection")
        raise
    finally:
        if conn is not None:
            _db_pool.putconn(conn)

# -------------------------------
# Query Utilities
# -------------------------------
def fetch_one(query: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    """
    Fetch a single row; returns None if not found.
    """
    with get_db_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(query, params)
                row = cur.fetchone()
                return dict(row) if row else None
        except Exception:
            logging.exception(f"[db_utils] fetch_one failed; qhash={hash(query)} params={params}")
            raise

def fetch_all(query: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """
    Fetch all rows.
    """
    with get_db_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(query, params)
                rows = cur.fetchall()
                return [dict(r) for r in rows]
        except Exception:
            logging.exception(f"[db_utils] fetch_all failed; qhash={hash(query)} params={params}")
            raise

def execute_query(query: str, params: tuple = ()) -> None:
    """
    Execute an insert/update/delete and commit.
    """
    with get_db_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(query, params)
            conn.commit()
        except Exception:
            conn.rollback()
            logging.exception(f"[db_utils] execute_query failed; qhash={hash(query)} params={params}")
            raise

# -------------------------------
# App-specific helpers (sample)
# -------------------------------
def insert_into_contact_intake(email: str, deal_id: str, source: str = "pipeline") -> None:
    """
    Inserts a new record into contact_directory.contact_intake.
    NOTE: Ensure a unique constraint exists (e.g., on (email,pipeline_id)) for ON CONFLICT to work.
    """
    query = """
    INSERT INTO contact_directory.contact_intake (email, source, created_by, pipeline_id)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT DO NOTHING;
    """
    try:
        execute_query(query, (email, source, "lambda", deal_id))
    except Exception:
        logging.error(f"[db_utils] insert_into_contact_intake failed for email={email} deal_id={deal_id}")
        raise

def contact_exists(email: str) -> bool:
    """
    True if a contact exists in contact_directory.master_contacts.
    """
    row = fetch_one(
        "SELECT 1 FROM contact_directory.master_contacts WHERE primary_email = %s LIMIT 1",
        (email,),
    )
    return row is not None

def update_contact_statistics(contact_id: str, activity_type: str = "pipeline_trigger") -> None:
    """
    Example: record an activity/merge history.
    """
    query = """
    INSERT INTO contact_directory.contact_merge_history (surviving_contact_id, merged_contact_id, created_by)
    VALUES (%s, %s, %s)
    ON CONFLICT DO NOTHING;
    """
    execute_query(query, (contact_id, contact_id, "lambda"))

# -------------------------------
# Generic retry wrapper
# -------------------------------
def retry_on_error(func: Callable, max_retries: int = 3, delay: int = 2, *args, **kwargs):
    """
    Retry function for transient errors (e.g., network blips).
    """
    for attempt in range(1, max_retries + 1):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            logging.warning(f"[db_utils] Retry {attempt}/{max_retries} for {func.__name__}: {e}")
            if attempt == max_retries:
                raise
            time.sleep(delay)

# Optional helper for tests/local shutdown
def close_pool():
    global _db_pool
    if _db_pool is not None:
        _db_pool.closeall()
        _db_pool = None
