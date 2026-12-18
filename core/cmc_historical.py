from __future__ import annotations

import requests
import pandas as pd
import streamlit as st

# Внутренний API CoinMarketCap для исторических снимков (не требует ключа)
CMC_HISTORICAL_API = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listings/historical"


@st.cache_data(ttl=3600, show_spinner="Загрузка исторических цен с CoinMarketCap...")
def fetch_cmc_historical_snapshot(date_str: str, limit: int = 500) -> dict[str, float]:
    """
    Получает исторический снимок цен на указанную дату через внутренний API CMC.
    Дата принимается в формате DD.MM.YYYY (например, "27.11.2022").
    Возвращает словарь { "SYMBOL": price_float }.
    """
    try:
        dt = pd.to_datetime(date_str, format="%d.%m.%Y")
        iso_date = dt.strftime("%Y-%m-%d")
    except Exception:
        st.error(f"Неверный формат даты: {date_str}. Ожидается DD.MM.YYYY")
        return {}

    params = {"date": iso_date, "limit": limit}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }

    try:
        response = requests.get(CMC_HISTORICAL_API, params=params, headers=headers, timeout=20)
        response.raise_for_status()
        payload = response.json()
    except Exception as e:
        st.error(f"Ошибка запроса к API CoinMarketCap: {e}")
        return {}

    data = payload.get("data") or []
    if not data:
        st.warning(f"API CoinMarketCap не вернул данные за {date_str}.")
        return {}

    prices: dict[str, float] = {}
    for coin in data:
        symbol = str(coin.get("symbol", "")).upper()
        if not symbol:
            continue
        quotes = coin.get("quotes") or []
        if quotes:
            price = quotes[0].get("price")
            if price is not None:
                prices[symbol] = float(price)

    if not prices:
        st.warning(f"Не удалось извлечь цены из ответа API за {date_str}.")

    return prices


def get_extreme_price(symbol: str, date_str: str) -> float:
    """Получает цену конкретной монеты на дату экстремума."""
    snapshot = fetch_cmc_historical_snapshot(date_str)
    return snapshot.get(symbol.upper(), 0.0)
