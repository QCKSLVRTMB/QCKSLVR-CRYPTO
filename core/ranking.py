from __future__ import annotations
import pandas as pd
from core import state
from core.cmc_historical import get_extreme_price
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
    w_scores = {"вверх": 100, "рейндж": 50, "вниз": 0}
    df["w_form"] = df["SECID"].map(w_forms).fillna("-").astype(str).str.lower().str.strip()
    df["score_w"] = df["w_form"].map(w_scores).fillna(0)

    # 2. Сила vs BTC
    btc_chg = (btc_curr / btc_ext - 1) if btc_ext > 0 else 0.0

    def rel_strength(row):
        symbol = row["SECID"]
        # Берем цену из исторического снимка CMC
        ext_price = get_extreme_price(symbol, extreme_date)
        
        curr_price = row["PRICE"]
        if curr_price > 0 and ext_price > 0:
            stock_chg = (curr_price / ext_price - 1)
            return (stock_chg - btc_chg) * 100
        return 0.0

    df["rel_strength"] = df.apply(rel_strength, axis=1)

    # Шкала силы: >0 → 100, -5%..0 → 50, <-5% → 0
    def score_strength(v):
        if v > 0:   return 100
        if v >= -5: return 50
        return 0

    df["score_strength"] = df["rel_strength"].apply(score_strength)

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
