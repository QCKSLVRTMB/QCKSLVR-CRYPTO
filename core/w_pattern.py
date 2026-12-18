# core/w_pattern.py
"""Детекция W-формации по дневным свечам Bybit."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _zigzag(highs: np.ndarray, lows: np.ndarray, pct: float = 0.05):
    """
    Возвращает список свингов [(index, price, 'H'|'L'), ...].
    Разворот фиксируется при движении >= pct (по умолчанию 5%).
    """
    if len(highs) < 3:
        return []

    swings = []
    last_idx, last_price, last_dir = 0, float(lows[0]), "L"

    for i in range(1, len(highs)):
        h, l = float(highs[i]), float(lows[i])
        if last_dir == "L":
            if h >= last_price * (1 + pct):
                swings.append((last_idx, last_price, "L"))
                last_idx, last_price, last_dir = i, h, "H"
            elif l < last_price:
                last_idx, last_price = i, l
        else:
            if l <= last_price * (1 - pct):
                swings.append((last_idx, last_price, "H"))
                last_idx, last_price, last_dir = i, l, "L"
            elif h > last_price:
                last_idx, last_price = i, h

    swings.append((last_idx, last_price, last_dir))
    return swings


def detect_w_pattern(df: pd.DataFrame, zigzag_pct: float = 0.05) -> str:
    """
    df: свечи D1 с колонками ['high', 'low', 'close'], отсортированы по времени.

    Возвращает:
      'вверх'  — W-дно (L → H → L)              → 100 баллов
      'рейндж' — нейтрально / недостаточно данных →  50 баллов
      'вниз'   — M-вершина (H → L → H)          →   0 баллов
    """
    if df is None or len(df) < 10:
        return "рейндж"

    highs = df["high"].astype(float).to_numpy()
    lows = df["low"].astype(float).to_numpy()
    swings = _zigzag(highs, lows, zigzag_pct)

    if len(swings) < 3:
        return "рейндж"

    dirs = [s[2] for s in swings[-3:]]
    if dirs == ["L", "H", "L"]:
        return "вверх"
    if dirs == ["H", "L", "H"]:
        return "вниз"
    return "рейндж"


# Соответствие "вверх/рейндж/вниз" → баллы (для ranking)
W_FORM_SCORES = {"вверх": 100, "рейндж": 50, "вниз": 0}


# Маппинг валюты отображения → валюта котировки Bybit
# (Bybit не торгует USD-пары; USD ≈ USDT для целей парсинга)
BYBIT_QUOTE_MAP = {
    "USDT": "USDT",
    "USD":  "USDT",
    "USDC": "USDC",
    "BTC":  "BTC",
    "ETH":  "ETH",
    "RUB":  "USDT",   # RUB-пар на Bybit нет → fallback на USDT
}


def build_w_forms(
    tickers: list[str],
    base_currency: str = "USDT",
    days_back: int = 180,
    interval: str = "1d",
) -> dict[str, str]:
    """
    Считает W-формацию для каждого тикера по свечам Bybit.

    Параметры:
      tickers       — список тикеров из основного Excel (например, ['BTC','ETH',...])
      base_currency — выбранная в сайдбаре базовая валюта (USDT/USD/BTC/ETH/RUB)
      days_back     — глубина истории в днях (по умолчанию 180)
      interval      — '1d' (D1) или '1w' (W)

    Возвращает: {'BTC': 'вверх', 'ETH': 'рейндж', ...}
    """
    # Локальный импорт, чтобы не было циклов
    from core.candles import fetch_candles

    quote = BYBIT_QUOTE_MAP.get(base_currency.upper(), "USDT")
    result: dict[str, str] = {}

    for ticker in tickers:
        symbol = f"{ticker.upper()}{quote}"
        try:
            df = fetch_candles(symbol, interval, days_back)
            result[ticker] = detect_w_pattern(df) if df is not None and not df.empty else "рейндж"
        except Exception:
            # Одна проблемная монета не должна ронять приложение
            result[ticker] = "рейндж"

    return result
