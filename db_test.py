import os
from dotenv import load_dotenv
from databricks.sdk import WorkspaceClient
import psycopg

load_dotenv()
w = WorkspaceClient()
cred = w.postgres.generate_database_credential(endpoint=os.environ["ENDPOINT_NAME"])

conn = psycopg.connect(
    host=os.environ["PGHOST"], dbname=os.environ["PGDATABASE"],
    user=os.environ["PGUSER"], password=cred.token,
    port=5432, sslmode="require",
)
with conn.cursor() as cur:
    cur.execute("SELECT * FROM users;")
    print("Connected. users rows:", cur.fetchall())
conn.close()
