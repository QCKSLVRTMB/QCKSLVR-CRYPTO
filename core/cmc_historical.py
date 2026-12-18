from __future__ import annotations
import streamlit as st
import requests
import pandas as pd
from bs4 import BeautifulSoup
import re

# Кэшируем на 24 часа, так как исторические данные не меняются
@st.cache_data(ttl=86400, show_spinner="Загрузка исторических данных CMC...")
def fetch_cmc_historical_snapshot(date_str: str) -> dict:
    """
    Парсит страницу https://coinmarketcap.com/ru/historical/YYYYMMDD/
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
        "Accept-Language": "ru-RU,ru;q=0.9",
    }
    
    try:
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
    except Exception as e:
        st.error(f"Не удалось загрузить исторические данные CMC: {e}")
        return {}

    soup = BeautifulSoup(response.text, 'html.parser')
    
    # Ищем таблицу с данными. На CMC это обычно первая большая таблица в main
    table = soup.find('table')
    if not table:
        return {}

    prices = {}
    rows = table.find('tbody').find_all('tr')
    
    for row in rows:
        cols = row.find_all('td')
        if len(cols) < 4:
            continue
        
        # Обычно: [0]=Rank, [1]=Name+Symbol, [2]=Price, [3]=1h%, [4]=24h%, [5]=7d%, [6]=Market Cap
        # Символ находится внутри второго столбца в теге <span> или <p> с классом, содержащим 'symbol'
        symbol_col = cols[1]
        symbol_span = symbol_col.find('span', class_=re.compile('symbol|sc-')) 
        # Резервный поиск: просто ищем текст в верхнем регистре длиной 2-10 символов
        if symbol_span:
            symbol = symbol_span.text.strip().upper()
        else:
            # Фолбэк: берем весь текст и ищем тикер регуляркой
            text = symbol_col.get_text(separator=' ', strip=True)
            match = re.search(r'\b([A-Z]{2,10})\b', text)
            symbol = match.group(1) if match else ""
            
        if not symbol or symbol in {"RANK", "NAME", "ТИКЕР"}:
            continue

        price_col = cols[2]
        price_text = price_col.get_text(strip=True).replace('\xa0', '').replace(' ', '')
        # Убираем символы валют и запятые: "$16,500.50" -> "16500.50"
        price_clean = re.sub(r'[^\d.]', '', price_text)
        
        try:
            price = float(price_clean)
            if price > 0:
                prices[symbol] = price
        except ValueError:
            continue
            
    return prices


def get_extreme_price(symbol: str, date_str: str) -> float:
    """Получает цену конкретной монеты на дату экстремума."""
    snapshot = fetch_cmc_historical_snapshot(date_str)
    return snapshot.get(symbol.upper(), 0.0)
