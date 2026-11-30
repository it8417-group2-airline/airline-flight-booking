"""
dashboard/db.py  (Eman - Member 3)
One import for every database the dashboard talks to (Flow 7). Each page can write

    from db import pg_query, dbx_query, mongo_db

instead of knowing which helper module owns which connection. Every setting comes from
st.secrets (.streamlit/secrets.toml locally, Streamlit Cloud -> Settings -> Secrets).

    PostgreSQL + pgvector  [postgres] url           pg_utils.py   (Member 1)
    Databricks             [databricks] ...         dbx_utils.py  (Member 2)
    MongoDB Atlas          [mongo] uri / db         this file     (Member 3)
    Flow 2 / Flow 4 login  [flow4] url              this file     (restricted flow4_writer)
"""
from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

from dbx_utils import DatabricksError, start_sync, wait_for_run  # noqa: F401  (re-exported)
from dbx_utils import query_df as dbx_query  # noqa: F401
from pg_utils import get_pg_conn, new_pg_conn  # noqa: F401
from pg_utils import query_df as pg_query  # noqa: F401
from pg_utils import scalar as pg_scalar  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mongodb"))
import feedback as fb  # noqa: E402

__all__ = ["get_pg_conn", "new_pg_conn", "pg_query", "pg_scalar",            # PostgreSQL + pgvector
           "dbx_query", "start_sync", "wait_for_run", "DatabricksError",      # Databricks
           "mongo_client", "mongo_db", "flow4_conn"]                          # MongoDB + Flow 2/4 login


@st.cache_resource(show_spinner=False)
def mongo_client():
    """One cached MongoClient for all visitors, or None when [mongo] uri is not configured."""
    from pymongo import MongoClient
    uri = fb.setting("MONGO_URI", "mongo", "uri")
    if not uri:
        return None
    return MongoClient(uri, serverSelectionTimeoutMS=8000, tz_aware=True)


def mongo_db():
    """The airline database on MongoDB Atlas (raises if MongoDB is not configured)."""
    client = mongo_client()
    if client is None:
        raise RuntimeError("MongoDB is not configured: add [mongo] uri and db to .streamlit/secrets.toml.")
    return fb.mongo_db(client)


def flow4_conn(write: bool = False):
    """A short-lived PostgreSQL connection with the restricted flow4_writer login ([flow4] url).
    write=False may fall back to [postgres] url for reading (Flow 2 import)."""
    return fb.pg_connect(write)
