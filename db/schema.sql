-- Старая одно-источниковая таблица заменена на универсальную модель ввода в эксплуатацию.
DROP TABLE IF EXISTS housing_input;

CREATE TABLE IF NOT EXISTS construction_input (
    id SERIAL PRIMARY KEY,
    category TEXT NOT NULL,        -- housing_all | housing_population | social
    variant TEXT NOT NULL,         -- annual | operational
    region TEXT NOT NULL,
    year INTEGER NOT NULL,
    month INTEGER,                 -- 1..12 для отдельных календарных месяцев operational, иначе NULL
    period_label TEXT NOT NULL,    -- год | январь | январь-март | ...
    object_type TEXT,              -- social - тип объекта, housing - NULL (единый headline-итог)
    unit TEXT NOT NULL,            -- 'тыс. кв.м' | 'Квадратный метр' | 'Место' | 'Койка' | ...
    value NUMERIC NOT NULL,
    source TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (category, variant, region, year, period_label, object_type, unit, source)
);

CREATE INDEX IF NOT EXISTS idx_ci_lookup
    ON construction_input (category, variant, region, year);

-- --------------------------------------------------------------------------- --
-- Справочник производителей сухих смесей и каталог флагманской продукции.
-- Данные курируются вручную (collectors/producers_catalog.py), не парсятся.
-- --------------------------------------------------------------------------- --
CREATE TABLE IF NOT EXISTS producers (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,       -- бренд/компания как на рынке (Knauf, Ceresit, Юнис)
    origin_country TEXT,             -- страна происхождения бренда
    owner TEXT,                      -- текущий владелец/холдинг (с учётом сделок 2022-2024)
    ownership_note TEXT,             -- пояснение по смене собственника
    website TEXT,
    specialization TEXT              -- основная специализация
);

CREATE TABLE IF NOT EXISTS product_categories (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT
);

CREATE TABLE IF NOT EXISTS products (
    id SERIAL PRIMARY KEY,
    producer_id INTEGER NOT NULL REFERENCES producers(id),
    category_id INTEGER NOT NULL REFERENCES product_categories(id),
    name TEXT NOT NULL,
    is_flagship BOOLEAN NOT NULL DEFAULT TRUE,
    note TEXT,
    UNIQUE (producer_id, name)
);

-- --------------------------------------------------------------------------- --
-- Производство и отгрузка строительных смесей/растворов (Росстат/ЕМИСС, ОКПД2
-- 23.64.10). Парсятся только целевые продукты, см. collectors/production_okpd.py.
-- Региональная детализация Росстата — до федеральных округов (субъектов нет).
-- --------------------------------------------------------------------------- --
CREATE TABLE IF NOT EXISTS production_okpd (
    id SERIAL PRIMARY KEY,
    metric TEXT NOT NULL,          -- production | shipment
    product TEXT NOT NULL,         -- Смеси строительные | Растворы строительные
    region TEXT NOT NULL,
    year INTEGER NOT NULL,
    month INTEGER,                 -- 1..12 для отдельных месяцев, NULL для годового
    period_label TEXT NOT NULL,    -- год | январь | ...
    unit TEXT NOT NULL,            -- тыс. тонн | тыс. куб. м
    value NUMERIC NOT NULL,
    source TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (metric, product, region, year, period_label, source)
);

CREATE INDEX IF NOT EXISTS idx_prod_lookup
    ON production_okpd (metric, product, region, year);

-- --------------------------------------------------------------------------- --
-- Цены и оценки клиентов по площадкам продаж (производитель / дилеры / маркетплейсы).
-- Данные курируются вручную (collectors/price_offers.py) — иллюстративные снимки,
-- не live. Схема готова к подключению парсера/периодических снимков.
-- --------------------------------------------------------------------------- --
CREATE TABLE IF NOT EXISTS sales_platforms (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    platform_type TEXT NOT NULL,   -- manufacturer | dealer | marketplace
    website TEXT
);

CREATE TABLE IF NOT EXISTS product_offers (
    id SERIAL PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    platform_id INTEGER NOT NULL REFERENCES sales_platforms(id),
    package TEXT,                   -- '30 кг'
    package_kg NUMERIC,            -- 30
    price_rub NUMERIC,             -- NULL, если площадка не продаёт напрямую
    rating NUMERIC,                -- оценка клиентов 0..5, NULL если нет
    reviews_count INTEGER,         -- число отзывов, NULL если нет
    snapshot_date DATE NOT NULL,
    url TEXT,
    note TEXT,
    UNIQUE (product_id, platform_id, package)
);

CREATE INDEX IF NOT EXISTS idx_offers_product ON product_offers (product_id);
