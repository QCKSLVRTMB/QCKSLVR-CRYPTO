# core/w_pattern.py
"""Детекция W-формации по дневным OHLC (источник: CMC)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _zigzag(highs: np.ndarray, lows: np.ndarray, pct: float = 0.05):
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
    df: свечи с колонками ['high', 'low', 'close'], сортировка по времени.
    Возвращает: 'вверх' | 'рейндж' | 'вниз'.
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


W_FORM_SCORES = {"вверх": 100, "рейндж": 50, "вниз": 0}


def build_w_forms(
    df_stocks: pd.DataFrame,
    days_back: int = 180,
    max_coins: int = 150,
    max_workers: int = 8,
) -> dict[str, str]:
    """
    Считает W-формацию для каждого тикера по OHLC CMC.

    df_stocks: DataFrame с колонками ['SECID', 'CMC_ID']
    days_back: глубина истории
    max_coins: лимит OHLC-запросов (топ-N по порядку в df_stocks)
    max_workers: параллельных потоков

    Тикеры за пределами max_coins получают 'рейндж' (не тратим запросы).
    """
    from concurrent.futures import ThreadPoolExecutor
    from core.cmc_historical import fetch_cmc_ohlc

    if df_stocks is None or df_stocks.empty:
        return {}

    result: dict[str, str] = {}

    # Все тикеры по умолчанию — 'рейндж'
    all_tickers = df_stocks["SECID"].dropna().astype(str).str.upper().unique().tolist()
    for t in all_tickers:
        result[t] = "рейндж"

    if "CMC_ID" not in df_stocks.columns:
        return result

    df_top = df_stocks.head(max_coins).reset_index(drop=True)

    def _one(row) -> tuple[str, str]:
        ticker = str(row["SECID"]).upper()
        cid = row.get("CMC_ID")
        try:
            if cid is None or pd.isna(cid):
                return ticker, "рейндж"
            df = fetch_cmc_ohlc(int(cid), days=days_back)
            if df.empty:
                return ticker, "рейндж"
            return ticker, detect_w_pattern(df)
        except Exception:
            return ticker, "рейндж"

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for ticker, pattern in ex.map(_one, [r for _, r in df_top.iterrows()]):
            result[ticker] = pattern

    return result
