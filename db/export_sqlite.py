"""
Экспорт всех таблиц из PostgreSQL в один файл SQLite (data/dsm_market.sqlite).

Этот файл — «опубликованный снимок» данных: он коммитится в репозиторий, и дашборд
(в т.ч. на Streamlit Community Cloud) читает данные из него, без отдельной БД.

Рабочий цикл: collectors/* (наполняют PostgreSQL) → db/export_sqlite.py → коммит снимка.

Запуск:  python db/export_sqlite.py
"""

import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from db.init_db import get_engine

load_dotenv()

# Таблицы целиком (небольшие справочники/производство).
TABLES = [
    "producers",
    "product_categories",
    "products",
    "production_okpd",
    "sales_platforms",
    "product_offers",
]

# Дашборд из огромной construction_input (155k строк, в осн. соцобъекты) использует только
# срез housing_all/annual — его и выгружаем, чтобы снимок был лёгким.
QUERIES = {
    "construction_input": """
        SELECT region, year, value, category, variant, unit, period_label
        FROM construction_input
        WHERE category = 'housing_all' AND variant = 'annual' AND unit = 'тыс. кв.м'
    """,
}

OUT = Path(__file__).resolve().parent.parent / "data" / "dsm_market.sqlite"


def export():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()
    pg = get_engine()
    lite = create_engine(f"sqlite:///{OUT}")
    total = 0
    for t, sql in QUERIES.items():
        df = pd.read_sql_query(sql, pg)
        df.to_sql(t, lite, if_exists="replace", index=False)
        total += len(df)
        print(f"  {t}: {len(df)} строк (отфильтровано)")
    for t in TABLES:
        df = pd.read_sql_table(t, pg)
        df.to_sql(t, lite, if_exists="replace", index=False)
        total += len(df)
        print(f"  {t}: {len(df)} строк")
    size_mb = OUT.stat().st_size / 1e6
    print(f"Готово: {len(TABLES)} таблиц, {total} строк → {OUT} ({size_mb:.1f} МБ)")


if __name__ == "__main__":
    export()
