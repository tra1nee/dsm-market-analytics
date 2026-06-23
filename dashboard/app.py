import os
import re
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
from dotenv import load_dotenv
from scipy.stats import pearsonr
from sqlalchemy import create_engine

load_dotenv()

# Данные читаются из встроенного SQLite-снимка (data/dsm_market.sqlite), который коммитится
# в репозиторий — поэтому для деплоя (Streamlit Community Cloud) отдельная БД не нужна.
# Если файла нет (локальная разработка) — fallback на PostgreSQL по DATABASE_URL.
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SQLITE_PATH = DATA_DIR / "dsm_market.sqlite"

st.set_page_config(page_title="Рынок сухих смесей — аналитика", layout="wide",
                   initial_sidebar_state="auto")

# Адаптивность под мобильные/планшеты: на узких экранах колонки (метрики, фильтры,
# графики) перестраиваются в столбец, уменьшаются отступы. На больших экранах/ТВ —
# широкая раскладка по умолчанию.
st.markdown("""
<style>
@media (max-width: 768px) {
  div[data-testid="stHorizontalBlock"] { flex-direction: column !important; }
  div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
      width: 100% !important; flex: 1 1 100% !important; min-width: 100% !important;
  }
  .block-container { padding: 0.8rem 0.7rem !important; }
  div[data-testid="stMetricValue"] { font-size: 1.3rem; }
}
.block-container { max-width: 1500px; }
</style>
""", unsafe_allow_html=True)

RF = "Российская Федерация"
# С 01.01.2023 Росстат публикует национальный итог как «без учёта новых субъектов».
# Чтобы получить непрерывный ряд по РФ, поздние годы берём из этого варианта.
RF_NEW = "Российская Федерация без учета новых субъектов (с 01.01.2023)"

# Не-субъекты, которые надо исключать из рейтинга трендов: нацитог, федеральные округа,
# экономические районы, арктические/северные территориальные нарезки. Города федерального
# значения (Москва, СПб, Севастополь) — настоящие субъекты, их НЕ исключаем.
AGG_PATTERN = (r"^Российская Федерация|федеральн\w* округ|экономическ\w* район|"
               r"Арктическ|Сухопутн|Крайнего Севера|традиционн")


@st.cache_resource
def engine():
    if SQLITE_PATH.exists():
        return create_engine(f"sqlite:///{SQLITE_PATH}")
    return create_engine(os.environ["DATABASE_URL"])  # локальный fallback на Postgres


@st.cache_data(ttl=600)
def table(name: str) -> pd.DataFrame:
    """Полная таблица как DataFrame (фильтрация — в pandas, без диалект-специфики SQL)."""
    return pd.read_sql_table(name, engine())


def _regions_for(region: str) -> list[str]:
    """Для РФ добавляем вариант 'без учёта новых субъектов' (сшивка поздних годов)."""
    return [region, RF_NEW] if region == RF else [region]


@st.cache_data(ttl=600)
def get_regions() -> list[str]:
    return sorted(table("construction_input")["region"].dropna().unique().tolist())


@st.cache_data(ttl=600)
def housing_all_by_region() -> pd.DataFrame:
    """Все региональные ряды ввода всего жилья (annual, тыс. кв.м)."""
    df = table("construction_input")
    mask = (df["category"] == "housing_all") & (df["variant"] == "annual") & (df["unit"] == "тыс. кв.м")
    return df.loc[mask, ["region", "year", "value"]].copy()


def annual_total(region: str) -> pd.Series:
    """Годовой ввод всего жилья (тыс. кв.м). Для РФ сшивает обычный + 'без учёта новых субъектов'."""
    df = housing_all_by_region()
    df = df[df["region"].isin(_regions_for(region))]
    if df.empty:
        return pd.Series(dtype=float)
    result = df[df["region"] == region].set_index("year")["value"].copy()
    if region == RF:
        secondary = df[df["region"] == RF_NEW].set_index("year")["value"]
        for year, value in secondary.items():
            if year not in result.index or pd.isna(result.get(year)):
                result[year] = value
    return result.sort_index()


@st.cache_data(ttl=600)
def region_trends(window_years: int, min_points: int = 4) -> tuple[pd.DataFrame, int]:
    """
    Тренд ввода жилья по каждому субъекту за последние `window_years` лет.
    Тренд = наклон линейной регрессии (тыс.кв.м/год); относительный темп = наклон/среднее*100.
    Исключаются агрегаты и регионы с <`min_points` годами данных в окне.
    """
    df = housing_all_by_region()
    df = df[~df["region"].str.contains(AGG_PATTERN, case=False, regex=True, na=False)]
    max_year = int(df["year"].max())
    start_year = max_year - window_years + 1
    df = df[df["year"] >= start_year].dropna(subset=["value"])

    rows = []
    for region, g in df.groupby("region"):
        if len(g) < min_points:
            continue
        years = g["year"].to_numpy(dtype=float)
        vals = g["value"].to_numpy(dtype=float)
        mean = vals.mean()
        if mean <= 0:
            continue
        slope = float(np.polyfit(years, vals, 1)[0])
        rows.append({
            "Регион": region,
            "Темп, %/год": slope / mean * 100,
            "Тренд, тыс.кв.м/год": slope,
            "Период": f"{int(years.min())}–{int(years.max())}",
            "Посл. значение": vals[years.argmax()],
            "Лет": len(g),
        })
    return pd.DataFrame(rows), start_year


def render_housing():
    st.title("Ввод жилья в эксплуатацию — годовой тотал (Росстат)")
    regions = get_regions()
    if not regions:
        st.warning("Нет данных. Соберите снимок: collectors → db/export_sqlite.py.")
        return
    region = st.sidebar.selectbox("Регион", regions,
                                   index=regions.index(RF) if RF in regions else 0)
    st.sidebar.caption("Самый проверенный показатель — годовой тотал ввода всего жилья.")

    st.subheader(f"Ввод жилья по годам — {region}")
    total = annual_total(region)
    if total.empty:
        st.info("Нет годовых данных по этому региону.")
        return
    c1, c2 = st.columns(2)
    last_year = int(total.index.max())
    c1.metric(f"Последний год ({last_year})", f"{total.loc[last_year]:,.1f} тыс. кв.м")
    c2.metric("Период данных", f"{int(total.index.min())}–{last_year}")
    chart = total.rename("Всё жильё (тотал)").to_frame()
    st.bar_chart(chart, y_label="тыс. кв.м")
    st.dataframe(chart.style.format("{:,.1f}"), width="stretch")
    if region == RF:
        st.caption("С 2023 г. национальный итог приводится «без учёта новых субъектов» "
                   "(методология Росстата) — ряд сшит для непрерывности.")

    # --- Рейтинг регионов по тренду ввода жилья ---
    st.divider()
    st.subheader("Регионы по тренду ввода жилья")
    cc1, cc2, cc3 = st.columns(3)
    window = cc1.selectbox("Окно, последних лет", [5, 7, 10, 15], index=2)
    topk = cc2.selectbox("Регионов в топе", [5, 10], index=1)
    by_relative = cc3.radio("Ранжировать по", ["Темпу, %/год", "Абс. приросту, тыс.кв.м/год"],
                             horizontal=True) == "Темпу, %/год"

    trends, start_year = region_trends(window)
    if trends.empty:
        st.info("Недостаточно данных для рейтинга.")
        return
    sort_col = "Темп, %/год" if by_relative else "Тренд, тыс.кв.м/год"
    trends = trends.sort_values(sort_col, ascending=False)
    top = trends.head(topk)
    bottom = trends.tail(topk).sort_values(sort_col)

    fmt = {"Темп, %/год": "{:+.1f}", "Тренд, тыс.кв.м/год": "{:+,.1f}", "Посл. значение": "{:,.1f}"}
    g1, g2 = st.columns(2)
    g1.markdown(f"**📈 Топ-{topk} растущих**")
    g1.dataframe(top.style.format(fmt), width="stretch", hide_index=True)
    g2.markdown(f"**📉 Топ-{topk} падающих / стагнирующих**")
    g2.dataframe(bottom.style.format(fmt), width="stretch", hide_index=True)

    # имя серии без точек (иначе Vega-Lite рисует пустой график при абс. метрике 'тыс.кв.м/год')
    combo = pd.concat([top, bottom]).drop_duplicates("Регион").set_index("Регион")[sort_col].rename("Тренд")
    st.bar_chart(combo, horizontal=True, x_label=sort_col, y_label="")
    st.caption(f"Тренд — наклон линейной регрессии по годам в окне {start_year}–{last_year}. "
               f"Исключены агрегаты (РФ, федеральные округа, экономрайоны) и регионы с <4 годами "
               f"данных в окне. «Темп» = наклон относительно среднего уровня региона (нормирует размер).")


PROD_PRODUCT = "Смеси строительные"   # «тотал» производства = сухие строительные смеси
PROD_UNIT = "тыс. тонн"
# Округа Сибирский/Дальневосточный/Южный меняли состав — у них суффиксы дат в названиях.
_DISTRICT_SUFFIX = re.compile(r"\s*\((с|по)\s.*?\)\s*$")


def _canonical_district(name: str) -> str:
    return _DISTRICT_SUFFIX.sub("", name).strip()


@st.cache_data(ttl=600)
def production_all() -> pd.DataFrame:
    """Все годовые ряды производства 'Смеси строительные' (регион/год/значение)."""
    df = table("production_okpd")
    mask = (df["metric"] == "production") & (df["product"] == PROD_PRODUCT) & (df["period_label"] == "год")
    return df.loc[mask, ["region", "year", "value"]].copy()


def production_total(region: str) -> pd.Series:
    """Годовой ряд по выбору. РФ — сшивка с 'без учёта новых субъектов';
       округ — объединение его переименованных вариантов."""
    df = production_all()
    if region == RF:
        sub = df[df["region"].isin([RF, RF_NEW])]
        primary = sub[sub["region"] == RF].set_index("year")["value"].copy()
        for year, value in sub[sub["region"] == RF_NEW].set_index("year")["value"].items():
            if year not in primary.index:
                primary[year] = value
        return primary.sort_index()
    sub = df[df["region"].apply(_canonical_district) == region]
    return sub.groupby("year")["value"].max().sort_index()


def production_region_options() -> list[str]:
    df = production_all()
    districts = sorted({_canonical_district(r) for r in df["region"]
                        if "федеральный округ" in r.lower()})
    return [RF] + districts


@st.cache_data(ttl=600)
def production_district_trends(window_years: int, min_points: int = 4) -> tuple[pd.DataFrame, int]:
    """Тренд производства по федеральным округам за последние `window_years` лет."""
    df = production_all()
    df = df[df["region"].str.contains("федеральный округ", case=False, na=False)].copy()
    df["okrug"] = df["region"].apply(_canonical_district)
    df = df.groupby(["okrug", "year"], as_index=False)["value"].max()
    max_year = int(df["year"].max())
    start_year = max_year - window_years + 1
    df = df[df["year"] >= start_year]

    rows = []
    for okrug, g in df.groupby("okrug"):
        if len(g) < min_points:
            continue
        years = g["year"].to_numpy(dtype=float)
        vals = g["value"].to_numpy(dtype=float)
        if vals.mean() <= 0:
            continue
        slope = float(np.polyfit(years, vals, 1)[0])
        rows.append({
            "Округ": okrug,
            "Темп, %/год": slope / vals.mean() * 100,
            "Тренд, тыс.т/год": slope,
            "Период": f"{int(years.min())}–{int(years.max())}",
            "Посл. значение": vals[years.argmax()],
        })
    return pd.DataFrame(rows), start_year


def render_production():
    st.title("Производство сухих строительных смесей (Росстат, ОКПД2 23.64.10)")
    options = production_region_options()
    if not options:
        st.warning("Нет данных производства. Соберите снимок: collectors → db/export_sqlite.py.")
        return
    region = st.sidebar.selectbox("Регион / округ", options,
                                   index=options.index(RF) if RF in options else 0)
    st.sidebar.caption("«Смеси строительные» (тыс. тонн) — сухие смеси, ядро рынка ОКВЭД 23.64.")

    st.subheader(f"Производство «{PROD_PRODUCT}» по годам — {region}")
    total = production_total(region)
    if total.empty:
        st.info("Нет годовых данных производства по этому срезу.")
        return
    last = int(total.index.max())
    m1, m2, m3 = st.columns(3)
    m1.metric(f"Производство {last}", f"{total.loc[last]:,.0f} {PROD_UNIT}")
    if last - 1 in total.index and total.loc[last - 1]:
        yoy = (total.loc[last] / total.loc[last - 1] - 1) * 100
        m2.metric(f"Динамика к {last-1}", f"{yoy:+.1f}%")
    m3.metric("Период данных", f"{int(total.index.min())}–{last}")
    # имя колонки без точек: Vega-Lite трактует точку как вложенное поле и рисует пустой график
    st.bar_chart(total.rename("Производство").to_frame(), y_label=PROD_UNIT)
    st.dataframe(total.rename("Производство").to_frame().style.format("{:,.1f}"), width="stretch")
    if region == RF:
        st.caption("Ряд РФ сшит: с 2023 г. — «без учёта новых субъектов» (как в разделе жилья).")

    # --- Тренды по федеральным округам ---
    st.divider()
    st.subheader("Федеральные округа по тренду производства")
    cc1, cc2 = st.columns(2)
    window = cc1.selectbox("Окно, последних лет", [5, 7, 9], index=1)
    by_relative = cc2.radio("Ранжировать по", ["Темпу, %/год", "Абс. приросту, тыс.т/год"],
                             horizontal=True) == "Темпу, %/год"
    trends, start_year = production_district_trends(window)
    if trends.empty:
        st.info("Недостаточно данных по округам.")
    else:
        sort_col = "Темп, %/год" if by_relative else "Тренд, тыс.т/год"
        trends = trends.sort_values(sort_col, ascending=False)
        fmt = {"Темп, %/год": "{:+.1f}", "Тренд, тыс.т/год": "{:+,.1f}", "Посл. значение": "{:,.1f}"}
        # все округа растут — делим по рангу (лидеры/замыкающие), а не по знаку
        half = max(1, len(trends) // 2)
        g1, g2 = st.columns(2)
        g1.markdown("**📈 Лидеры роста**")
        g1.dataframe(trends.head(half).style.format(fmt), width="stretch", hide_index=True)
        g2.markdown("**📉 Замыкающие (медленнее всех / спад)**")
        g2.dataframe(trends.tail(len(trends) - half).sort_values(sort_col).style.format(fmt),
                     width="stretch", hide_index=True)
        # имя серии без точек, иначе Vega рисует пустой график (см. тотал выше)
        st.bar_chart(trends.set_index("Округ")[sort_col].rename("Тренд"),
                     horizontal=True, x_label=sort_col, y_label="")
        st.caption(f"Тренд — наклон линейной регрессии по годам в окне {start_year}–{last}. "
                   "«Темп» = наклон относительно среднего уровня округа. Округа Сибирский/"
                   "Дальневосточный/Южный меняли состав — ряды переименованных вариантов объединены.")

    st.caption("⚠️ Росстат публикует производство только агрегатом «Смеси строительные» — "
               "разбивки на категории (плиточные клеи, штукатурки, шпаклёвки) в статистике нет. "
               "Региональная детализация — только до федеральных округов.")


@st.cache_data(ttl=600)
def merged_products() -> pd.DataFrame:
    """Товары каталога с именами производителя и категории."""
    p = table("products")
    pr = table("producers")[["id", "name"]].rename(columns={"id": "producer_id", "name": "producer"})
    c = table("product_categories")[["id", "name"]].rename(columns={"id": "category_id", "name": "category"})
    return p.merge(pr, on="producer_id").merge(c, on="category_id")


def render_catalog():
    st.title("Производители сухих смесей и каталог продукции")
    producers = table("producers").rename(columns={
        "name": "Производитель", "origin_country": "Происхождение", "owner": "Владелец",
        "specialization": "Специализация", "website": "Сайт",
        "ownership_note": "Примечание о собственнике"}).sort_values("Производитель")
    prod_cols = ["Производитель", "Происхождение", "Владелец", "Специализация", "Сайт",
                 "Примечание о собственнике"]
    if producers.empty:
        st.warning("Справочник пуст.")
        return

    mp = merged_products()
    products = pd.DataFrame({
        "Производитель": mp["producer"], "Категория": mp["category"],
        "Продукт (флагман)": mp["name"], "Примечание": mp["note"].fillna("")}
    ).sort_values(["Производитель", "Категория"])

    c1, c2, c3 = st.columns(3)
    c1.metric("Производителей", producers["Производитель"].nunique())
    c2.metric("Категорий", products["Категория"].nunique())
    c3.metric("Флагманских продуктов", len(products))

    st.subheader("Каталог флагманской продукции")
    f1, f2 = st.columns(2)
    sel_cat = f1.selectbox("Категория", ["(все)"] + sorted(products["Категория"].unique()))
    sel_prod = f2.selectbox("Производитель", ["(все)"] + sorted(products["Производитель"].unique()))
    view = products
    if sel_cat != "(все)":
        view = view[view["Категория"] == sel_cat]
    if sel_prod != "(все)":
        view = view[view["Производитель"] == sel_prod]
    st.dataframe(view, width="stretch", hide_index=True, height=420)

    st.subheader("Матрица «производитель × категория» (число флагманов)")
    matrix = products.groupby(["Производитель", "Категория"]).size().unstack(fill_value=0)
    st.dataframe(matrix, width="stretch")

    st.subheader("Справочник производителей")
    st.dataframe(producers[prod_cols], width="stretch", hide_index=True,
                 column_config={"Сайт": st.column_config.LinkColumn("Сайт")})
    st.caption("Данные курируются вручную (collectors/producers_catalog.py); "
               "сведения о собственниках отражают изменения 2022–2024 гг.")


@st.cache_data(ttl=600)
def district_panel() -> pd.DataFrame:
    """Ввод жилья и производство смесей по федеральным округам и годам (для кросс-секции)."""
    h = housing_all_by_region()
    h = h[h["region"].str.contains("федеральный округ", case=False, na=False)].copy()
    h["okrug"] = h["region"].apply(_canonical_district)
    hh = h.groupby(["okrug", "year"])["value"].max().rename("housing")

    p = production_all()
    p = p[p["region"].str.contains("федеральный округ", case=False, na=False)].copy()
    p["okrug"] = p["region"].apply(_canonical_district)
    pp = p.groupby(["okrug", "year"])["value"].max().rename("production")
    return pd.concat([hh, pp], axis=1).dropna().reset_index()


def render_correlations():
    st.title("Корреляции: производство смесей ↔ ввод жилья")
    rf = pd.DataFrame({"Ввод жилья": annual_total(RF),
                       "Производство смесей": production_total(RF)}).dropna()
    if len(rf) < 3:
        st.info("Недостаточно совместных лет для анализа.")
        return

    r_lvl, _ = pearsonr(rf["Ввод жилья"], rf["Производство смесей"])
    growth = rf.pct_change().dropna() * 100
    r_growth = pearsonr(growth["Ввод жилья"], growth["Производство смесей"])[0] if len(growth) > 2 else float("nan")

    panel = district_panel()
    avg = panel.groupby("okrug")[["housing", "production"]].mean()
    r_distr, _ = pearsonr(avg["housing"], avg["production"])

    m1, m2, m3 = st.columns(3)
    m1.metric("РФ, уровни (Pearson r)", f"{r_lvl:.2f}", help="Корреляция абсолютных значений по годам")
    m2.metric("РФ, темпы YoY (r)", f"{r_growth:.2f}", help="Корреляция годовых темпов прироста — убирает тренд")
    m3.metric("По округам, уровни (r)", f"{r_distr:.2f}", help="Кросс-секция: средние по федокругам")

    st.subheader("РФ: совместная динамика (2017 = 100)")
    st.line_chart((rf / rf.iloc[0] * 100), y_label="индекс, 2017=100")
    st.caption(f"Уровни связаны сильно (r={r_lvl:.2f}), но годовые **темпы прироста** почти не "
               f"коррелируют (r={r_growth:.2f}) — связь уровней во многом объясняется общим "
               "восходящим трендом, а не синхронными колебаниями год к году.")

    st.subheader("РФ: производство vs ввод жилья (по годам)")
    st.scatter_chart(rf.reset_index(), x="Ввод жилья", y="Производство смесей",
                     x_label="Ввод жилья, тыс. кв.м", y_label="Производство смесей, тыс. тонн")

    st.subheader("Кросс-секция по федокругам (среднее 2017–2025)")
    avg_r = avg.reset_index().rename(columns={
        "okrug": "Округ", "housing": "Ввод жилья", "production": "Производство смесей"})
    st.scatter_chart(avg_r, x="Ввод жилья", y="Производство смесей", color="Округ",
                     x_label="Ввод жилья, тыс. кв.м", y_label="Производство смесей, тыс. тонн")
    st.caption(f"Между округами связь очень сильная (r={r_distr:.2f}): где больше строят жилья, "
               "там больше производят смесей. ЦФО — лидер по обоим, ДВФО — минимум.")
    st.caption("⚠️ Выборка мала (9 лет, 8 округов) — выводы иллюстративные. Корреляция ≠ причинность.")


PLATFORM_TYPE_RU = {"manufacturer": "Производитель", "dealer": "Дилер/сеть", "marketplace": "Маркетплейс"}


@st.cache_data(ttl=600)
def offer_products() -> pd.DataFrame:
    """Товары, у которых есть предложения (с производителем и категорией)."""
    offered = table("product_offers")["product_id"].unique()
    mp = merged_products()
    df = mp[mp["id"].isin(offered)][["id", "name", "producer", "category"]].rename(columns={"name": "product"})
    return df.sort_values(["category", "producer", "product"])


@st.cache_data(ttl=600)
def offers_full() -> pd.DataFrame:
    """Все предложения, склеенные с товаром (бренд/категория), площадкой (тип) и ₽/кг."""
    o = table("product_offers")
    mp = merged_products()[["id", "name", "producer", "category"]].rename(
        columns={"id": "product_id", "name": "product"})
    sp = table("sales_platforms")[["id", "platform_type"]].rename(columns={"id": "platform_id"})
    df = o.merge(mp, on="product_id").merge(sp, on="platform_id")
    df["pricekg"] = df["price_rub"] / df["package_kg"]
    return df


def render_category_comparison():
    """Блок: сравнение внутри одной категории между брендами и их товарами."""
    st.divider()
    st.subheader("Сравнение в категории: бренды и товары")
    full = offers_full()
    cats = sorted(full["category"].dropna().unique())
    c1, c2 = st.columns(2)
    cat = c1.selectbox("Категория для сравнения", cats, key="cmp_cat")
    ptype = c2.radio("Площадки", ["Все", "Маркетплейсы", "Дилеры"], horizontal=True, key="cmp_pt")

    sub = full[(full["category"] == cat) & full["price_rub"].notna()]
    if ptype == "Маркетплейсы":
        sub = sub[sub["platform_type"] == "marketplace"]
    elif ptype == "Дилеры":
        sub = sub[sub["platform_type"] == "dealer"]
    if sub.empty:
        st.info("Нет предложений по этому срезу.")
        return

    # Агрегаты по товарам (усреднение по выбранным площадкам)
    per_prod = sub.groupby(["producer", "product"]).agg(
        ср_цена=("pricekg", "mean"), мин_цена=("pricekg", "min"),
        рейтинг=("rating", "mean"), отзывов=("reviews_count", "sum")).reset_index()

    st.caption(f"Категория «{cat}»: {per_prod['producer'].nunique()} брендов, "
               f"{len(per_prod)} товаров. Цена усреднена по выбранным площадкам.")

    # График: ₽/кг по товарам, цвет = бренд (имена колонок без точек — иначе Vega пустой график)
    chart = per_prod.rename(columns={"producer": "Бренд", "product": "Товар", "ср_цена": "рубкг"})
    st.bar_chart(chart.sort_values("рубкг"), x="Товар", y="рубкг", color="Бренд",
                 horizontal=True, x_label="средняя ₽/кг", y_label="")

    # Таблица по товарам
    tbl = per_prod.rename(columns={
        "producer": "Бренд", "product": "Товар", "ср_цена": "Ср. ₽/кг",
        "мин_цена": "Мин ₽/кг", "рейтинг": "Ср. рейтинг", "отзывов": "Отзывов"})
    st.dataframe(
        tbl.sort_values("Ср. ₽/кг").style.format(
            {"Ср. ₽/кг": "{:.1f}", "Мин ₽/кг": "{:.1f}", "Ср. рейтинг": "{:.2f}", "Отзывов": "{:.0f}"}),
        width="stretch", hide_index=True)

    # Свод по брендам
    st.markdown("**Свод по брендам в категории**")
    per_brand = sub.groupby("producer").agg(
        ср_цена=("pricekg", "mean"), ср_рейтинг=("rating", "mean"),
        товаров=("product", "nunique")).reset_index().rename(columns={
            "producer": "Бренд", "ср_цена": "Ср. ₽/кг", "ср_рейтинг": "Ср. рейтинг", "товаров": "Товаров"})
    st.dataframe(
        per_brand.sort_values("Ср. ₽/кг").style.format({"Ср. ₽/кг": "{:.1f}", "Ср. рейтинг": "{:.2f}"}),
        width="stretch", hide_index=True)


def render_offers():
    st.title("Цены и оценки клиентов по площадкам продаж")
    st.caption("⚠️ Данные иллюстративные (репрезентативный снимок, не live): маркетплейсы и "
               "сети блокируют автосбор. Схема готова к подключению парсера/снимков.")
    prods = offer_products()
    if prods.empty:
        st.warning("Нет данных о ценах.")
        return

    # Каскадные фильтры: категория → бренд → товар
    f1, f2, f3 = st.columns(3)
    cats = ["(все)"] + sorted(prods["category"].unique())
    sel_cat = f1.selectbox("Категория", cats)
    by_cat = prods if sel_cat == "(все)" else prods[prods["category"] == sel_cat]

    brands = ["(все)"] + sorted(by_cat["producer"].unique())
    sel_brand = f2.selectbox("Бренд", brands)
    by_brand = by_cat if sel_brand == "(все)" else by_cat[by_cat["producer"] == sel_brand]

    by_brand = by_brand.sort_values(["producer", "product"])
    labels = [f"{r.product} ({r.producer})" for r in by_brand.itertuples()]
    choice = f3.selectbox("Товар", labels)
    pid = int(by_brand.iloc[labels.index(choice)]["id"])

    sp = table("sales_platforms")[["id", "name", "platform_type"]].rename(
        columns={"id": "platform_id", "name": "platform"})
    offers = table("product_offers")
    offers = offers[offers["product_id"] == pid].merge(sp, on="platform_id")
    offers["Тип"] = offers["platform_type"].map(PLATFORM_TYPE_RU)
    offers["руб/кг"] = (offers["price_rub"] / offers["package_kg"]).round(1)
    priced = offers.dropna(subset=["price_rub"])

    if not priced.empty:
        cheapest = priced.loc[priced["руб/кг"].idxmin()]
        spread = (priced["руб/кг"].max() / priced["руб/кг"].min() - 1) * 100
        best_rated = priced.dropna(subset=["rating"]).sort_values(["rating", "reviews_count"], ascending=False)
        m1, m2, m3 = st.columns(3)
        m1.metric("Дешевле всего", f"{cheapest['руб/кг']:.1f} ₽/кг", cheapest["platform"])
        m2.metric("Разброс цен", f"{spread:.0f}%", help="макс/мин цена за кг − 1")
        if not best_rated.empty:
            top = best_rated.iloc[0]
            m3.metric("Лучшая оценка", f"{top['rating']:.1f} ★", f"{top['platform']} ({int(top['reviews_count'])} отз.)")

    table_df = offers.rename(columns={
        "platform": "Площадка", "package": "Упаковка", "rating": "Рейтинг", "reviews_count": "Отзывов"})
    # Цена-ссылка: значение ячейки — URL поиска товара на площадке + цена во фрагменте (#),
    # LinkColumn покажет цену (display_text regex), клик откроет страницу поиска товара.
    def price_link(r):
        if pd.isna(r["price_rub"]) or not r["url"]:
            return None
        return f'{r["url"]}#{int(r["price_rub"])}'
    table_df["Цена, ₽"] = offers.apply(price_link, axis=1)
    show_cols = ["Площадка", "Тип", "Упаковка", "Цена, ₽", "руб/кг", "Рейтинг", "Отзывов"]
    st.dataframe(
        table_df[show_cols].sort_values("руб/кг", na_position="last"),
        width="stretch", hide_index=True,
        column_config={"Цена, ₽": st.column_config.LinkColumn(
            "Цена, ₽", display_text=r"#(\d+)$",
            help="Клик откроет поиск этого товара на площадке (точных карточек в датасете нет)")})

    if not priced.empty:
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Цена за кг по площадкам**")
            st.bar_chart(priced.set_index("platform")["руб/кг"].rename("рубкг"),
                         horizontal=True, x_label="₽/кг", y_label="")
        rated = priced.dropna(subset=["rating"])
        if not rated.empty:
            with c2:
                st.markdown("**Оценка клиентов по площадкам**")
                st.bar_chart(rated.set_index("platform")["rating"].rename("Рейтинг"),
                             horizontal=True, x_label="оценка (0–5)", y_label="")

    # Сводка по типам площадок (по всем товарам)
    st.divider()
    st.subheader("В среднем по типам площадок (все товары)")
    sp_full = table("sales_platforms")[["id", "platform_type"]].rename(columns={"id": "platform_id"})
    allp = table("product_offers").merge(sp_full, on="platform_id")
    allp = allp[allp["price_rub"].notna()].copy()
    allp["руб/кг"] = allp["price_rub"] / allp["package_kg"]
    agg = allp.groupby("platform_type").agg(
        ср_цена=("руб/кг", "mean"), ср_рейтинг=("rating", "mean"),
        предложений=("price_rub", "count")).reset_index()
    agg["Тип площадки"] = agg["platform_type"].map(PLATFORM_TYPE_RU)
    st.dataframe(
        agg[["Тип площадки", "ср_цена", "ср_рейтинг", "предложений"]]
        .rename(columns={"ср_цена": "Ср. цена, ₽/кг", "ср_рейтинг": "Ср. рейтинг", "предложений": "Предложений"})
        .style.format({"Ср. цена, ₽/кг": "{:.1f}", "Ср. рейтинг": "{:.2f}"}),
        width="stretch", hide_index=True)
    st.caption("Маркетплейсы обычно дороже за кг, но с большим числом отзывов; сети-дилеры — "
               "дешевле; производитель часто не продаёт напрямую (цена отсутствует). "
               "Сравнение цен между товарами усреднено грубо (разные категории).")

    render_category_comparison()


# --------------------------------------------------------------------------- #
SECTIONS = {
    "🏗️ Ввод жилья": render_housing,
    "🏭 Производство смесей": render_production,
    "📈 Корреляции": render_correlations,
    "📦 Производители и каталог": render_catalog,
    "🛒 Цены и оценки": render_offers,
}
section = st.sidebar.radio("Раздел", list(SECTIONS.keys()))
st.sidebar.divider()
SECTIONS[section]()
