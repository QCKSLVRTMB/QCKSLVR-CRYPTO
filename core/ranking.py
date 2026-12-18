from __future__ import annotations

import pandas as pd

from core.cmc_historical import fetch_cmc_historical_snapshot
from core.config import DEFAULT_W_FORMATIONS


def calc_ranking(
    df: pd.DataFrame,
    state_w_forms: dict,
    extreme_date: str,
    btc_ext: float,
    btc_curr: float,
) -> pd.DataFrame:
    """Рейтинг по 2 критериям: W-форма (0/50/100) + Сила vs BTC (0/50/100). Макс. 200."""
    df = df.copy()

    # 1. W-форма
    w_forms = state_w_forms or DEFAULT_W_FORMATIONS
    w_scores = {"вверх": 100, "рейдж": 50, "рейндж": 50, "вниз": 0}
    df["w_form"] = df["SECID"].map(w_forms).fillna("-").astype(str).str.lower().str.strip()
    df["score_w"] = df["w_form"].map(w_scores).fillna(0)

    # 2. Сила vs BTC
    btc_chg = (btc_curr / btc_ext - 1) if btc_ext > 0 else 0.0

    # Один раз тянем снимок и мапим на все строки (векторизация вместо apply)
    snapshot = fetch_cmc_historical_snapshot(extreme_date)
    ext_prices = df["SECID"].astype(str).str.upper().map(lambda s: snapshot.get(s, 0.0))
    ext_prices = pd.to_numeric(ext_prices, errors="coerce").fillna(0.0)

    curr_prices = pd.to_numeric(df["PRICE"], errors="coerce").fillna(0.0)

    valid = (curr_prices > 0) & (ext_prices > 0)
    stock_chg = pd.Series(0.0, index=df.index)
    stock_chg[valid] = (curr_prices[valid] / ext_prices[valid] - 1)
    df["rel_strength"] = ((stock_chg - btc_chg) * 100).where(valid, 0.0)

    # Шкала силы: >0 → 100, -5%..0 → 50, <-5% → 0
    df["score_strength"] = df["rel_strength"].apply(
        lambda v: 100 if v > 0 else (50 if v >= -5 else 0)
    )

    # Итог
    df["total_score"] = df["score_w"] + df["score_strength"]
    return df


def get_asset_color(rel_strength: float, total_score: int) -> str:
    if total_score >= 150 and rel_strength > 0:
        return "green"
    if total_score >= 100:
        return "yellow"
    if rel_strength > 0:
        return "orange"
    return "red"
