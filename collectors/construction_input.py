"""
Сборщик данных по вводу в эксплуатацию (Росстат / ЕМИСС) — жильё и соцобъекты.

Источники (скачиваются вручную с fedstat.ru, т.к. сайт блокирует автозапросы):

  Тема                  Годовые (annual)        Оперативные (operational)   Единица
  Все жилые дома        data_1 (30954)          data_2 (34118)              тыс. кв.м
  Жильё населением      data_3 (40741)          data_4 (33575)              тыс. кв.м
  Соцобъекты            data_5 (30955)          data_6 (33576)              смешанные

Каждый файл маппится ровно в одну пару (category, variant), без дублей:
  housing_all + annual       <- data_1
  housing_all + operational  <- data_2 (отдельные месяцы)
  housing_population + annual <- data_3
  housing_population + operational <- data_4 (отдельные месяцы)
  social + annual            <- data_5 (тип работ = 'Всего')
  social + operational       <- data_6 (тип работ = 'Всего', накопительные кварталы)

«Компании + государство» в дашборде считается как housing_all − housing_population.
"""

import argparse
import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from db.init_db import get_engine

load_dotenv()

RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"

HOUSING_HEADLINE = (
    "Жилые здания, жилые помещения в нежилых зданиях и жилые дома, построенные населением"
)
HOUSING_UNIT = "тыс. кв.м"

MONTHS = {
    "январь": 1, "февраль": 2, "март": 3, "апрель": 4,
    "май": 5, "июнь": 6, "июль": 7, "август": 8,
    "сентябрь": 9, "октябрь": 10, "ноябрь": 11, "декабрь": 12,
}


# --------------------------------------------------------------------------- #
# Низкоуровневые помощники                                                     #
# --------------------------------------------------------------------------- #
def _is_year(value) -> bool:
    try:
        return 1990 <= int(float(value)) <= 2100
    except (TypeError, ValueError):
        return False


def _find_year_row(df: pd.DataFrame) -> int:
    """Строка, где встречается максимум год-подобных ячеек."""
    best_row, best_count = None, 0
    for i in range(min(10, len(df))):
        count = sum(_is_year(v) for v in df.iloc[i])
        if count > best_count:
            best_row, best_count = i, count
    if best_row is None:
        raise ValueError("Не найдена строка с годами")
    return best_row


def _clean(value) -> str:
    return str(value).strip()


# --------------------------------------------------------------------------- #
# Парсеры годовых файлов                                                       #
# --------------------------------------------------------------------------- #
# Росстат за годы менял ярлык «итога по формам собственности»: для глубины ряда
# нужно объединять оба (они покрывают непересекающиеся годы: ~1990-2020 и 2021-2022).
HOUSING_TOTAL_FORMS = [
    "Всего по формам собственности",
    "ВСЕГО (по всем формам собственности)",
]


def parse_annual_housing_all(path: Path) -> pd.DataFrame:
    """data_1 (30954): col0=форма, col1=регион, col2=оргправ, col3=тип. Годы в одну колонку каждый."""
    df = pd.read_excel(path, header=None)
    year_row = _find_year_row(df)
    year_cols = {c: int(float(df.iat[year_row, c])) for c in df.columns if _is_year(df.iat[year_row, c])}
    data = df.iloc[year_row + 1:]
    mask = (
        (data[0].isin(HOUSING_TOTAL_FORMS))
        & (data[2] == "Всего по организационно-правовым формам")
        & (data[3] == HOUSING_HEADLINE)
    )
    # коалесцируем оба ярлыка формы в одно значение на (регион, год)
    coalesced: dict[tuple[str, int], float] = {}
    for _, row in data[mask].iterrows():
        region = _clean(row[1])
        for c, year in year_cols.items():
            if pd.notna(row[c]):
                coalesced[(region, year)] = float(row[c])
    records = [
        _rec("housing_all", "annual", region, year, None, "год", None, HOUSING_UNIT, value, "fedstat_30954")
        for (region, year), value in coalesced.items()
    ]
    return pd.DataFrame.from_records(records)


def parse_annual_population(path: Path) -> pd.DataFrame:
    """data_3 (40741): col0=регион, col1=объект, col2=единица. Период-строка 'значение показателя за год'."""
    df = pd.read_excel(path, header=None)
    year_row = _find_year_row(df)
    year_cols = {c: int(float(df.iat[year_row, c])) for c in df.columns if _is_year(df.iat[year_row, c])}
    data = df.iloc[year_row + 2:]  # +1 период-строка, +2 данные
    records = []
    for _, row in data.iterrows():
        if pd.isna(row[0]):
            continue
        region = _clean(row[0])
        for c, year in year_cols.items():
            if pd.notna(row[c]):
                records.append(_rec("housing_population", "annual", region, year, None, "год",
                                     None, HOUSING_UNIT, row[c], "fedstat_40741"))
    return pd.DataFrame.from_records(records)


def parse_annual_social(path: Path) -> pd.DataFrame:
    """data_5 (30955): col0=регион, col1=объект, col2=единица, col3=тип работ. Берём 'Всего'."""
    df = pd.read_excel(path, header=None)
    year_row = _find_year_row(df)
    year_cols = {c: int(float(df.iat[year_row, c])) for c in df.columns if _is_year(df.iat[year_row, c])}
    data = df.iloc[year_row + 2:]
    mask = data[3] == "Всего"
    records = []
    for _, row in data[mask].iterrows():
        if pd.isna(row[0]):
            continue
        region, obj, unit = _clean(row[0]), _clean(row[1]), _clean(row[2])
        for c, year in year_cols.items():
            if pd.notna(row[c]):
                records.append(_rec("social", "annual", region, year, None, "год",
                                     obj, unit, row[c], "fedstat_30955"))
    return pd.DataFrame.from_records(records)


# --------------------------------------------------------------------------- #
# Парсеры оперативных файлов                                                   #
# --------------------------------------------------------------------------- #
def _operational_columns(df: pd.DataFrame, year_row: int, period_row: int, first_col: int):
    """Возвращает список (col, year, period_label) для оперативных файлов (год через ffill)."""
    years = df.iloc[year_row, first_col:].ffill()
    periods = df.iloc[period_row, first_col:]
    cols = []
    for c in range(first_col, df.shape[1]):
        y, p = years.get(c), periods.get(c)
        if _is_year(y) and pd.notna(p):
            cols.append((c, int(float(y)), _clean(p)))
    return cols


def parse_operational_housing_all(path: Path) -> pd.DataFrame:
    """data_2 (34118): col0=регион, col1=тип. Берём headline-тип, только отдельные месяцы."""
    df = pd.read_excel(path, header=None)
    year_row = _find_year_row(df)
    cols = _operational_columns(df, year_row, year_row + 1, first_col=2)
    data = df.iloc[year_row + 2:]
    mask = data[1] == HOUSING_HEADLINE
    return _emit_operational(data[mask], cols, region_col=0,
                              category="housing_all", source="fedstat_34118")


def parse_operational_population(path: Path) -> pd.DataFrame:
    """data_4 (33575): col0=регион (единственный показатель). Только отдельные месяцы."""
    df = pd.read_excel(path, header=None)
    year_row = _find_year_row(df)
    cols = _operational_columns(df, year_row, year_row + 1, first_col=1)
    data = df.iloc[year_row + 2:]
    return _emit_operational(data, cols, region_col=0,
                              category="housing_population", source="fedstat_33575")


def parse_operational_social(path: Path) -> pd.DataFrame:
    """data_6 (33576): col0=регион, col1=объект, col2=единица, col3=тип работ. 'Всего', накопит. кварталы."""
    df = pd.read_excel(path, header=None)
    year_row = _find_year_row(df)
    cols = _operational_columns(df, year_row, year_row + 1, first_col=4)
    data = df.iloc[year_row + 2:]
    mask = data[3] == "Всего"
    records = []
    for _, row in data[mask].iterrows():
        if pd.isna(row[0]):
            continue
        region, obj, unit = _clean(row[0]), _clean(row[1]), _clean(row[2])
        for c, year, period in cols:
            if pd.notna(row[c]):
                records.append(_rec("social", "operational", region, year,
                                     None, period, obj, unit, row[c], "fedstat_33576"))
    return pd.DataFrame.from_records(records)


def _emit_operational(data, cols, region_col, category, source) -> pd.DataFrame:
    """Для жилья: только отдельные календарные месяцы (month 1..12), накопительные пропускаем."""
    records = []
    for _, row in data.iterrows():
        if pd.isna(row[region_col]):
            continue
        region = _clean(row[region_col])
        for c, year, period in cols:
            month = MONTHS.get(period.lower())
            if month is None:           # пропускаем накопительные/кварталы
                continue
            if pd.notna(row[c]):
                records.append(_rec(category, "operational", region, year,
                                     month, period, None, HOUSING_UNIT, row[c], source))
    return pd.DataFrame.from_records(records)


def _rec(category, variant, region, year, month, period_label, object_type, unit, value, source):
    return {
        "category": category, "variant": variant, "region": region, "year": year,
        "month": month, "period_label": period_label, "object_type": object_type,
        "unit": unit, "value": float(value), "source": source,
    }


# --------------------------------------------------------------------------- #
# Загрузка в БД                                                               #
# --------------------------------------------------------------------------- #
PARSERS = {
    "data_1.xls": parse_annual_housing_all,
    "data_2.xls": parse_operational_housing_all,
    "data_3.xls": parse_annual_population,
    "data_4.xls": parse_operational_population,
    "data_5.xls": parse_annual_social,
    "data_6.xls": parse_operational_social,
}


def load_to_db(df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    engine = get_engine()
    insert_sql = text(
        """
        INSERT INTO construction_input
            (category, variant, region, year, month, period_label, object_type, unit, value, source)
        VALUES
            (:category, :variant, :region, :year, :month, :period_label, :object_type, :unit, :value, :source)
        ON CONFLICT (category, variant, region, year, period_label, object_type, unit, source)
        DO UPDATE SET value = EXCLUDED.value, month = EXCLUDED.month, fetched_at = now()
        """
    )
    df = df.where(pd.notna(df), None)
    with engine.begin() as conn:
        for row in df.to_dict(orient="records"):
            conn.execute(insert_sql, row)
    return len(df)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                      formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR,
                         help="Каталог с файлами data_1.xls ... data_6.xls")
    parser.add_argument("--only", nargs="*", help="Обработать только указанные файлы (например data_5.xls)")
    args = parser.parse_args()

    files = args.only or list(PARSERS.keys())
    total = 0
    for fname in files:
        path = args.raw_dir / fname
        if not path.exists():
            print(f"  ПРОПУСК {fname}: файл не найден ({path})")
            continue
        df = PARSERS[fname](path)
        n = load_to_db(df)
        total += n
        cats = df["category"].unique().tolist() if not df.empty else []
        print(f"  {fname}: загружено {n} строк {cats}")
    print(f"Итого загружено/обновлено {total} строк в construction_input.")


if __name__ == "__main__":
    main()
