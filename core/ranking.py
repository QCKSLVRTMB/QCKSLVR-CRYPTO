from __future__ import annotations
import pandas as pd
from core import state
from core.candles import fetch_many_extreme_closes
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
    closes = fetch_many_extreme_closes(df["SECID"].tolist(), extreme_date)
    btc_chg = (btc_curr / btc_ext - 1) if btc_ext > 0 else 0.0

    def rel_strength(row):
        ext = closes.get(row["SECID"], 0.0)
        if row["PRICE"] > 0 and ext > 0:
            return ((row["PRICE"] / ext - 1) - btc_chg) * 100
        return 0.0

    df["rel_strength"] = df.apply(rel_strength, axis=1)

    # Шкала: >0 → 100, -5%..0 → 50, <-5% → 0
    def score_strength(v):
        if v > 0:   return 100
        if v >= -5: return 50
        return 0

    df["score_strength"] = df["rel_strength"].apply(score_strength)

    # Итог
    df["total_score"] = df["score_w"] + df["score_strength"]
    return df


def get_asset_color(rel_strength: float, total_score: int) -> str:
    """Цвет строки в таблице рейтинга."""
    if total_score >= 150 and rel_strength > 0:
        return "green"
    if total_score >= 100:
        return "yellow"
    if rel_strength > 0:
        return "orange"
    return "red"
