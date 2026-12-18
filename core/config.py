from __future__ import annotations

SCHEMA_VERSION = 6
APP_TITLE = "Калькулятор криптовалют QCKSLVR"

# Новый экстремум по вашему запросу
DEFAULT_EXTREME_DATE = "27.11.2022"

# Валюты для отображения
CURRENCIES = ["USDT", "USD", "RUB"]
DEFAULT_CURRENCY = "USDT"

# Таймфреймы (без rangebreaks — рынок 24/7)
INTERVALS = {
    "W":  {"interval": "1w", "days_back": 1000, "is_intraday": False, "label": "W (Недели)"},
    "D1": {"interval": "1d", "days_back": 730,  "is_intraday": False, "label": "D1 (Дни)"},
    "H1": {"interval": "1h", "days_back": 730,  "is_intraday": True,  "label": "H1 (Часы)"},
}
TIMEFRAMES = list(INTERVALS.keys())

# Инструменты разметки
TOOLS = {
    "channel":        "Канал",
    "fib_w":          "Уровень 1/2 (W)",
    "fib_d1":         "Уровень 1/2 (D1)",
    "fib_h1":         "Уровень 1/2 (H1)",
    "zigzag":         "Зигзаг",
    "cluster_range":  "Диапазон кластеров",
}

# 11 категорий CMC
CATEGORY_META = {
    "layer-1":    {"name": "L1 блокчейны",       "color": "#f7931a"},
    "layer-2":    {"name": "L2 / Масштабирование","color": "#00BCD4"},
    "defi":       {"name": "DeFi",                "color": "#22c55e"},
    "ai":         {"name": "AI / DePIN",          "color": "#e879f9"},
    "memes":      {"name": "Мемы",                "color": "#f59e0b"},
    "privacy":    {"name": "Приватность",         "color": "#6366f1"},
    "exchange":   {"name": "Биржевые токены",     "color": "#fbbf24"},
    "rwa":        {"name": "RWA / Золото",        "color": "#eab308"},
    "infrastructure": {"name": "Инфраструктура",  "color": "#1976D2"},
    "stablecoin": {"name": "Стейблкоины",         "color": "#94a3b8"},
    "other":      {"name": "Прочее",              "color": "#64748b"},
}
DEFAULT_CATEGORIES = list(CATEGORY_META.keys())

DEFAULT_W_FORMATIONS = {}

# Глобальное состояние по умолчанию
DEFAULT_GLOBAL = {
    "extreme_date":      DEFAULT_EXTREME_DATE,
    "currency":          DEFAULT_CURRENCY,
    "mobile_view":       False,
    "active_tickers":    [],
    "w_formations":      DEFAULT_W_FORMATIONS,
    "category_weights":  {cat: 0 for cat in DEFAULT_CATEGORIES},
}

# Фильтры для первоначальной загрузки (чтобы не парсить 10 000 монет)
CMC_HISTORICAL_LIMIT = 300  # Берём топ-300 с исторической страницы
CMC_TOP_N = 500             # Лимит топа по капитализации (для core/cmc.py)
