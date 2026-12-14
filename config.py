"""
config.py — общие настройки КриптоТрекера.

Здесь только константы: пути, список монет, параметры API и цвета темы.
Модули бэкенда и UI импортируют их отсюда, чтобы не дублировать значения.
"""
from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "crypto_tracker.db"

# Тикер -> id монеты в CoinGecko. Порядок = порядок в Combobox.
COINS: dict[str, str] = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "SOL": "solana",
    "BNB": "binancecoin",
    "TON": "the-open-network",
    "XRP": "ripple",
    "ADA": "cardano",
    "DOGE": "dogecoin",
}

# Полные названия — для подсказок и выпадающих списков.
COIN_NAMES: dict[str, str] = {
    "BTC": "Bitcoin",
    "ETH": "Ethereum",
    "SOL": "Solana",
    "BNB": "BNB",
    "TON": "Toncoin",
    "XRP": "XRP",
    "ADA": "Cardano",
    "DOGE": "Dogecoin",
}

# Цвета монет (иконки, круговая диаграмма). Яркие оттенки — чтобы читались на тёмном фоне
# (у XRP и ADA фирменные цвета почти чёрный / тёмно-синий, поэтому они осветлены).
COIN_COLORS: dict[str, str] = {
    "BTC": "#F7931A",
    "ETH": "#627EEA",
    "SOL": "#9945FF",
    "BNB": "#F3BA2F",
    "TON": "#0098EA",
    "XRP": "#9AA4B2",
    "ADA": "#3468D1",
    "DOGE": "#C2A633",
}
OTHER_COLOR = "#6E7681"  # сектор «Другие»

# Демо-цены (USD, ориентир — курсы на декабрь 2026) на случай, если нет ни интернета, ни сохранённого кэша.
DEMO_PRICES: dict[str, float] = {
    "BTC": 46_900.0,
    "ETH": 1_470.0,
    "SOL": 57.30,
    "BNB": 444.0,
    "TON": 0.76,
    "XRP": 0.78,
    "ADA": 0.124,
    "DOGE": 0.0475,
}

# --- CoinGecko ---
API_BASE_URL = "https://api.coingecko.com/api/v3"
API_TIMEOUT = 10                 # секунд на один HTTP-запрос
MIN_REQUEST_INTERVAL = 60        # не чаще 1 запроса к ресурсу в 60 секунд
HISTORY_CACHE_TTL = 30 * 60      # история курса считается свежей 30 минут
HISTORY_PERIODS = (30, 90, 365)  # периоды графика в окне «Аналитика»
PORTFOLIO_HISTORY_DAYS = 365    # история курсов для графика стоимости портфеля

# --- Тема (понадобится на шаге с UI) ---
COLORS = {
    "background": "#0E1117",
    "card": "#161B22",
    "profit": "#00C853",
    "loss": "#FF5252",
}
