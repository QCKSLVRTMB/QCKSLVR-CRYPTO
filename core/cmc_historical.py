from __future__ import annotations
import json
import streamlit as st
import requests
import re


@st.cache_data(ttl=86400, show_spinner="Загрузка исторических данных CMC...")
def fetch_cmc_historical_snapshot(date_str: str) -> dict:
    """
    Парсит исторические данные CMC за указанную дату.
    Извлекает данные из встроенного JSON (__NEXT_DATA__), 
    так как таблица рендерится через JavaScript.
    
    Возвращает словарь { "SYMBOL": price_float }
    """
    # Преобразуем "27.11.2022" в "20221127"
    try:
        d, m, y = date_str.split(".")
        url_date = f"{y}{m.zfill(2)}{d.zfill(2)}"
    except Exception:
        url_date = date_str.replace(".", "")

    url = f"https://coinmarketcap.com/ru/historical/{url_date}/"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    
    try:
        response = requests.get(url, headers=headers, timeout=20)
        response.raise_for_status()
    except Exception as e:
        st.error(f"Не удалось загрузить исторические данные CMC: {e}")
        return {}

    html = response.text
    prices = {}

    # === СПОСОБ 1: Извлекаем из __NEXT_DATA__ (самый надёжный) ===
    try:
        match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.DOTALL)
        if match:
            data = json.loads(match.group(1))
            # Навигация по структуре JSON CMC
            crypto_list = (
                data.get("props", {})
                    .get("pageProps", {})
                    .get("initialData", {})
                    .get("cryptoCurrencyList", [])
            )
            
            if not crypto_list:
                # Альтернативный путь в JSON
                crypto_list = (
                    data.get("props", {})
                        .get("pageProps", {})
                        .get("initialData", {})
                        .get("data", {})
                        .get("cryptoCurrencyList", [])
                )
            
            for item in crypto_list:
                # Извлекаем символ и цену
                symbol = item.get("symbol", "").upper()
                quote = item.get("quote", {}).get("USD", {})
                price = quote.get("price") or quote.get("close") or 0.0
                
                if symbol and price and price > 0:
                    prices[symbol] = float(price)
            
            if prices:
                return prices
    except (json.JSONDecodeError, KeyError, AttributeError, TypeError) as e:
        # Если JSON-парсинг не удался, пробуем fallback
        pass

    # === СПОСОБ 2: Fallback — парсинг HTML-таблицы ===
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, 'html.parser')
        
        # Ищем все таблицы на странице
        tables = soup.find_all('table')
        for table in tables:
            # Ищем строки напрямую (без требования tbody)
            rows = table.find_all('tr')
            for row in rows:
                cols = row.find_all('td')
                if len(cols) < 4:
                    continue
                
                # Извлекаем символ
                symbol_col = cols[1]
                symbol = ""
                
                # Ищем символ в span/p с классом, содержащим 'symbol'
                symbol_span = symbol_col.find('span', class_=re.compile(r'symbol|crypto|sc-'))
                if symbol_span:
                    symbol = symbol_span.text.strip().upper()
                else:
                    # Fallback: ищем текст в верхнем регистре
                    text = symbol_col.get_text(separator=' ', strip=True)
                    match = re.search(r'\b([A-Z0-9]{2,10})\b', text)
                    if match:
                        symbol = match.group(1)
                
                if not symbol or symbol in {"RANK", "NAME", "ТИКЕР", "SYMBOL"}:
                    continue

                # Извлекаем цену
                price_col = cols[2]
                price_text = price_col.get_text(strip=True).replace('\xa0', '').replace(' ', '')
                price_clean = re.sub(r'[^\d.]', '', price_text)
                
                try:
                    price = float(price_clean)
                    if price > 0:
                        prices[symbol] = price
                except ValueError:
                    continue
        
        if prices:
            return prices
    except Exception as e:
        st.warning(f"HTML-парсинг не удался: {e}")

    # Если ничего не нашли
    if not prices:
        st.warning(f"Не удалось извлечь данные за {date_str}. Возможно, CMC изменил структуру страницы.")
    
    return prices


def get_extreme_price(symbol: str, date_str: str) -> float:
    """Получает цену конкретной монеты на дату экстремума."""
    snapshot = fetch_cmc_historical_snapshot(date_str)
    return snapshot.get(symbol.upper(), 0.0)
