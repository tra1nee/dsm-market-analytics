"""
Курируемый датасет цен и оценок клиентов по площадкам продаж (производитель / дилеры-сети /
маркетплейсы) для ВСЕХ товаров каталога (таблица products).

ВАЖНО: данные ИЛЛЮСТРАТИВНЫЕ — реалистичные репрезентативные снимки, но НЕ live и не точные
до рубля. Маркетплейсы и DIY-сети блокируют автосбор и запрещают его в правилах.

Цены/рейтинги генерируются согласованно:
  base_price = типовая цена категории (CATEGORY_DEFAULTS) × бренд-фактор (BRAND_FACTOR)
               × детерминированная вариация по товару (стабильный хэш ±~12%)
  затем по каждой площадке применяются множители PLATFORM_FACTORS.
Схема (sales_platforms + product_offers) готова к подключению парсера/снимков позже.

Запуск:  python collectors/price_offers.py
"""

import hashlib
import sys
import urllib.parse
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from db.init_db import get_engine

load_dotenv()

SNAPSHOT = "2026-06-01"

PLATFORMS = [
    ("Сайт производителя", "manufacturer", None),
    ("Лемана ПРО", "dealer", "https://lemanapro.ru"),
    ("Петрович", "dealer", "https://petrovich.ru"),
    ("ВсеИнструменты.ру", "dealer", "https://vseinstrumenti.ru"),
    ("Wildberries", "marketplace", "https://wildberries.ru"),
    ("Ozon", "marketplace", "https://ozon.ru"),
    ("Яндекс Маркет", "marketplace", "https://market.yandex.ru"),
]

# (платформа, множитель цены, поправка рейтинга, множитель числа отзывов)
PLATFORM_FACTORS = [
    ("Лемана ПРО", 1.00, +0.00, 1.0),
    ("Петрович", 0.96, -0.10, 0.30),
    ("ВсеИнструменты.ру", 1.02, -0.05, 0.25),
    ("Wildberries", 1.06, +0.10, 4.0),
    ("Ozon", 1.03, +0.00, 3.0),
    ("Яндекс Маркет", 1.02, +0.00, 2.0),
]

# категория -> (упаковка, кг, типовая цена ₽ за упаковку, базовый рейтинг)
CATEGORY_DEFAULTS = {
    "Штукатурки гипсовые": ("30 кг", 30, 470, 4.6),
    "Штукатурки цементные": ("25 кг", 25, 420, 4.5),
    "Шпаклёвки": ("20 кг", 20, 470, 4.6),
    "Плиточные клеи": ("25 кг", 25, 470, 4.6),
    "Наливные полы и ровнители": ("25 кг", 25, 500, 4.5),
    "Кладочные смеси и пескобетон": ("40 кг", 40, 260, 4.4),
    "Затирки для швов": ("2 кг", 2, 360, 4.7),
    "Гидроизоляционные смеси": ("20 кг", 20, 1050, 4.6),
    "Фасадные системы (СФТК)": ("25 кг", 25, 720, 4.6),
}

# Премиальные/бюджетные бренды (множитель к типовой цене категории)
BRAND_FACTOR = {
    "Knauf": 1.20, "Ceresit": 1.22, "Mapei": 1.45, "Litokol": 1.25, "Vetonit (Weber)": 1.18,
    "Боларс": 0.85, "Глимс": 0.95, "Перфекта": 0.95, "Perfekta": 0.95,
}

# Бренды без прямой продажи на сайте (строка «Сайт производителя» с пустой ценой)
MANUFACTURER_NOPRICE = {"Knauf", "Ceresit", "Mapei", "Vetonit (Weber)"}

# Шаблоны URL поиска товара по площадкам. Точных карточек товара у нас нет (данные
# курируемые/иллюстративные), поэтому ссылка ведёт на поиск товара на площадке.
SEARCH_URL = {
    "Лемана ПРО": "https://lemanapro.ru/search/?q={q}",
    "Петрович": "https://petrovich.ru/catalog/search?q={q}",
    "ВсеИнструменты.ру": "https://www.vseinstrumenti.ru/search/?what={q}",
    "Wildberries": "https://www.wildberries.ru/catalog/0/search.aspx?search={q}",
    "Ozon": "https://www.ozon.ru/search/?text={q}",
    "Яндекс Маркет": "https://market.yandex.ru/search?text={q}",
}


def _search_url(platform: str, product: str) -> str | None:
    tpl = SEARCH_URL.get(platform)
    return tpl.format(q=urllib.parse.quote(product)) if tpl else None


def _variation(name: str) -> tuple[float, float, int]:
    """Стабильная (по хэшу имени) вариация: множитель цены ~0.88..1.12, поправка рейтинга, база отзывов."""
    h = int(hashlib.md5(name.encode("utf-8")).hexdigest(), 16)
    price_mult = 0.88 + (h % 25) / 100.0          # 0.88..1.12
    rating_adj = [-0.1, 0.0, 0.1][(h >> 5) % 3]
    base_reviews = 60 + (h % 900)                  # 60..959
    return price_mult, rating_adj, base_reviews


def seed():
    engine = get_engine()
    with engine.begin() as conn:
        for name, ptype, site in PLATFORMS:
            conn.execute(text(
                "INSERT INTO sales_platforms (name, platform_type, website) "
                "VALUES (:n, :t, :w) ON CONFLICT (name) DO UPDATE "
                "SET platform_type=EXCLUDED.platform_type, website=EXCLUDED.website"
            ), {"n": name, "t": ptype, "w": site})
        plat_ids = dict(conn.execute(text("SELECT name, id FROM sales_platforms")).all())

        products = conn.execute(text("""
            SELECT p.id, p.name AS product, pr.name AS producer, c.name AS category
            FROM products p
            JOIN producers pr ON pr.id = p.producer_id
            JOIN product_categories c ON c.id = p.category_id
        """)).mappings().all()

        insert = text("""
            INSERT INTO product_offers
              (product_id, platform_id, package, package_kg, price_rub, rating, reviews_count, snapshot_date, url, note)
            VALUES (:pid, :plid, :pkg, :kg, :price, :rating, :rev, :snap, :url, :note)
            ON CONFLICT (product_id, platform_id, package) DO UPDATE SET
              package_kg=EXCLUDED.package_kg, price_rub=EXCLUDED.price_rub, rating=EXCLUDED.rating,
              reviews_count=EXCLUDED.reviews_count, snapshot_date=EXCLUDED.snapshot_date, url=EXCLUDED.url
        """)

        n_offers = 0
        for row in products:
            defaults = CATEGORY_DEFAULTS.get(row["category"])
            if not defaults:
                continue
            package, kg, cat_price, cat_rating = defaults
            pmult, radj, base_reviews = _variation(row["product"])
            base_price = cat_price * BRAND_FACTOR.get(row["producer"], 1.0) * pmult
            base_rating = max(4.2, min(4.9, round(cat_rating + radj, 1)))

            if row["producer"] in MANUFACTURER_NOPRICE:
                conn.execute(insert, {"pid": row["id"], "plid": plat_ids["Сайт производителя"],
                                      "pkg": package, "kg": kg, "price": None, "rating": None,
                                      "rev": None, "snap": SNAPSHOT, "url": None,
                                      "note": "иллюстративный снимок"})
                n_offers += 1
            for platform, price_k, rating_d, rev_k in PLATFORM_FACTORS:
                conn.execute(insert, {
                    "pid": row["id"], "plid": plat_ids[platform], "pkg": package, "kg": kg,
                    "price": int(round(base_price * price_k)),
                    "rating": min(4.9, round(base_rating + rating_d, 1)),
                    "rev": int(round(base_reviews * rev_k)),
                    "snap": SNAPSHOT, "url": _search_url(platform, row["product"]),
                    "note": "иллюстративный снимок"})
                n_offers += 1

    print(f"Загружено: {len(PLATFORMS)} площадок, {len(products)} товаров, {n_offers} предложений (снимок {SNAPSHOT}).")


if __name__ == "__main__":
    seed()
