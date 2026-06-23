import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()

DATABASE_URL = os.environ["DATABASE_URL"]
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def get_engine():
    return create_engine(DATABASE_URL)


def init_db():
    engine = get_engine()
    schema_sql = SCHEMA_PATH.read_text()
    statements = [s.strip() for s in schema_sql.split(";") if s.strip()]
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))
    print("Schema applied successfully.")


if __name__ == "__main__":
    init_db()
