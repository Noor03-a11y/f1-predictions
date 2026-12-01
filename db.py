import os, time
from dotenv import load_dotenv
from databricks.sdk import WorkspaceClient
import psycopg

load_dotenv()
_w = WorkspaceClient()
_cred = None
_cred_time = 0

def _token():
    global _cred, _cred_time
    if _cred is None or (time.time() - _cred_time) > 3000:
        _cred = _w.postgres.generate_database_credential(
            endpoint=os.environ["ENDPOINT_NAME"]).token
        _cred_time = time.time()
    return _cred

def get_conn():
    return psycopg.connect(
        host=os.environ["PGHOST"], dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"], password=_token(),
        port=5432, sslmode="require",
    )
