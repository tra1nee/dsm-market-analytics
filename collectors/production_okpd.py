"""
Сборщик производства и отгрузки строительных смесей/растворов (Росстат/ЕМИСС, ОКПД2 23.64.10).

Источники (выгружены вручную, полные датасеты):
  data_step_1.xls — индикатор 57783 «Производство ... в натуральном выражении с 2017 г.»
  data_step_2.xls — индикатор 57786 «Отгружено (передано) продукции ... с 2017 г.»

ВАЖНО про данные:
- Росстат даёт производство только агрегатами ОКПД2: «Смеси строительные» (тыс. тонн,
  сухие смеси) и «Растворы строительные» (тыс. куб. м, мокрые). Разбивки на маркетинговые
  категории (плиточные клеи, штукатурки, шпаклёвки) НЕТ.
- Региональная детализация — только до федеральных округов (отдельных субъектов нет).
- Структура колонок РАЗНАЯ: в производстве col1=продукт, col2=единица;
  в отгрузке col1=единица, col2=продукт.
- Отгрузочный датасет (57786) в этой выгрузке содержит только январь/февраль каждого года.

Парсятся ТОЛЬКО целевые продукты (TARGET_PRODUCTS). Годовой итог берётся из периода
«январь-декабрь» (period_label='год'), плюс сохраняются отдельные месяцы.
"""

import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from db.init_db import get_engine

load_dotenv()

RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
TARGET_PRODUCTS = {"Смеси строительные", "Растворы строительные"}

MONTHS = {
    "январь": 1, "февраль": 2, "март": 3, "апрель": 4, "май": 5, "июнь": 6,
    "июль": 7, "август": 8, "сентябрь": 9, "октябрь": 10, "ноябрь": 11, "декабрь": 12,
}
ANNUAL_PERIOD = "январь-декабрь"


def _is_year(v) -> bool:
    try:
        return 2000 <= int(float(v)) <= 2100
    except (TypeError, ValueError):
        return False


def parse_file(path: Path, metric: str, product_col: int, unit_col: int, source: str) -> pd.DataFrame:
    df = pd.read_excel(path, header=None)
    years = df.iloc[2].ffill()
    periods = df.iloc[3]
    # колонки данных: (col, year, period_label)
    cols = []
    for c in range(3, df.shape[1]):
        y, p = years.get(c), periods.get(c)
        if _is_year(y) and pd.notna(p):
            cols.append((c, int(float(y)), str(p).strip()))

    data = df.iloc[4:]
    mask = data[product_col].apply(lambda x: str(x).strip() in TARGET_PRODUCTS)
    records = []
    for _, row in data[mask].iterrows():
        product = str(row[product_col]).strip()
        region = str(row[0]).strip()
        unit = _norm_unit(row[unit_col])
        for c, year, period in cols:
            if pd.isna(row[c]):
                continue
            if period == ANNUAL_PERIOD:
                month, label = None, "год"
            elif period.lower() in MONTHS:
                month, label = MONTHS[period.lower()], period.lower()
            else:
                continue  # пропускаем прочие накопительные/кварталы
            records.append({
                "metric": metric, "product": product, "region": region, "year": year,
                "month": month, "period_label": label, "unit": unit,
                "value": float(row[c]), "source": source,
            })
    return pd.DataFrame.from_records(records)


def _norm_unit(raw) -> str:
    u = str(raw).strip().lower()
    if "тонн" in u:
        return "тыс. тонн"
    if "куб" in u:
        return "тыс. куб. м"
    return str(raw).strip()


def load_to_db(df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    engine = get_engine()
    sql = text("""
        INSERT INTO production_okpd
            (metric, product, region, year, month, period_label, unit, value, source)
        VALUES (:metric, :product, :region, :year, :month, :period_label, :unit, :value, :source)
        ON CONFLICT (metric, product, region, year, period_label, source)
        DO UPDATE SET value=EXCLUDED.value, month=EXCLUDED.month,
                      unit=EXCLUDED.unit, fetched_at=now()
    """)
    with engine.begin() as conn:
        for row in df.to_dict(orient="records"):
            row = {k: (None if (isinstance(v, float) and pd.isna(v)) else v) for k, v in row.items()}
            if row["month"] is not None:
                row["month"] = int(row["month"])
            conn.execute(sql, row)
    return len(df)


def main():
    total = 0
    # Отгрузка (57786) исключена: в выгрузке только янв/фев каждого года — неинформативна.
    jobs = [
        ("data_step_1.xls", "production", 1, 2, "fedstat_57783"),  # производство: col1=продукт, col2=ед
    ]
    for fname, metric, pcol, ucol, source in jobs:
        path = RAW_DIR / fname
        if not path.exists():
            print(f"  ПРОПУСК {fname}: не найден")
            continue
        df = parse_file(path, metric, pcol, ucol, source)
        n = load_to_db(df)
        total += n
        prods = df["product"].unique().tolist() if not df.empty else []
        print(f"  {fname} [{metric}]: {n} строк, продукты={prods}")
    print(f"Итого загружено/обновлено {total} строк в production_okpd.")


if __name__ == "__main__":
    main()
