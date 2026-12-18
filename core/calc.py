from __future__ import annotations
from dataclasses import dataclass, field
import math
import numpy as np
import pandas as pd


@dataclass(slots=True)
class Instrument:
    ticker: str
    name: str = "-"
    price: float = 0.0
    min_step: float = 0.0          # tickSize биржи
    qty_step: float = 0.0001       # stepSize
    min_notional: float = 10.0     # мин. сумма заявки $
    decimals: int = 2
    extra: dict = field(default_factory=dict)

    @property
    def lot_size(self) -> int:
        return 1  # крипта: всегда 1 базовая единица

    @property
    def lot_value(self) -> float:
        return self.price

    def round_price(self, p: float) -> float:
        d = _decimals_from_tick(self.min_step, self.price or p)
        if not self.min_step:
            return round(p, d)
        return round(round(p / self.min_step) * self.min_step, d)

    def round_qty(self, q: float) -> float:
        s = self.qty_step or 0.0001
        return math.floor(q / s) * s


def _decimals_from_tick(tick: float, price: float) -> int:
    """Адаптивная точность: для BTC — 2 знака, для PEPE — 8+."""
    if tick > 0:
        d = max(0, -int(math.floor(math.log10(tick))))
    else:
        d = 2
    if 0 < price < 1:
        d = max(d, -int(math.floor(math.log10(price))) + 3)
    return min(d, 12)


def get_instrument(ticker: str, df_stocks: pd.DataFrame) -> Instrument:
    """Создаёт Instrument из строки CMC-DataFrame."""
    if df_stocks is None or df_stocks.empty:
        return Instrument(ticker=ticker)
    row = df_stocks[df_stocks["SECID"] == ticker]
    if row.empty:
        return Instrument(ticker=ticker)
    r = row.iloc[0]
    price = float(r["PRICE"])
    # Адаптивный tickSize: для крупных монет 0.01, для мелких — 0.0001
    if price >= 1000:
        tick = 0.01
    elif price >= 1:
        tick = 0.001
    elif price >= 0.01:
        tick = 0.0001
    else:
        tick = 0.0000001
    return Instrument(
        ticker=ticker,
        name=str(r.get("SHORTNAME", "-")),
        price=price,
        min_step=tick,
        qty_step=0.0001,
        min_notional=10.0,
        decimals=_decimals_from_tick(tick, price),
    )


# ============================================================
# Volume profile (переносится 1:1 из MOEX-версии)
# ============================================================

class _Bars:
    __slots__ = ("idx", "high", "low", "vol", "cvol")
    def __init__(self, df: pd.DataFrame):
        self.idx = df.index
        self.high = pd.to_numeric(df["High"], errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)
        self.low  = pd.to_numeric(df["Low"],  errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)
        self.vol  = pd.to_numeric(df["Volume"], errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)
        self.cvol = np.concatenate(([0.0], np.cumsum(self.vol)))

    def span(self, t0, t1):
        i0 = int(self.idx.searchsorted(t0, side="left"))
        i1 = int(self.idx.searchsorted(t1, side="right"))
        return i0, max(i0, i1)

    def vsum(self, i0, i1):
        return float(self.cvol[i1] - self.cvol[i0])


def _anomaly_color(tf_name: str):
    return {"H1": "red", "D1": "green", "W": "purple"}.get(tf_name)


def get_volume_colors(df, tf_name, sensitivity=3.0):
    if df is None or df.empty or "Volume" not in df.columns:
        return []
    v = pd.to_numeric(df["Volume"], errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)
    n = v.size
    colors = np.full(n, "gray", dtype=object)
    if n > 2:
        m = np.zeros(n, dtype=bool)
        m[2:] = (v[2:] > v[1:-1]) & (v[2:] > v[:-2])
        colors[m] = "black"
    anomaly = _anomaly_color(tf_name)
    if anomaly and n:
        avg = pd.Series(v).rolling(20, min_periods=5).mean().shift(1).to_numpy(dtype="float64")
        with np.errstate(invalid="ignore"):
            mask = np.isfinite(avg) & (avg > 0) & (v > avg * float(sensitivity))
        colors[mask] = anomaly
    return colors.tolist()


def calculate_volume_profile(df, tf_name="H1", threshold_pct=50, sensitivity=3.0, colors=None):
    if df is None or df.empty or "Volume" not in df.columns:
        return []
    colors = np.asarray(colors if colors is not None else get_volume_colors(df, tf_name, sensitivity), dtype=object)
    if colors.size != len(df):
        return []
    anomaly = _anomaly_color(tf_name)
    mask = (colors == "black") | ((colors == anomaly) if anomaly else False)
    if not mask.any():
        return []
    o = pd.to_numeric(df["Open"],  errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)[mask]
    c = pd.to_numeric(df["Close"], errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)[mask]
    h = pd.to_numeric(df["High"],  errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)[mask]
    l = pd.to_numeric(df["Low"],   errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)[mask]
    vol = pd.to_numeric(df["Volume"], errors="coerce").fillna(0).to_numpy(dtype="float64", copy=False)[mask]
    is_buy = c > o
    low  = np.where(is_buy, l, c)
    high = np.where(is_buy, c, h)
    ok = (high > low) & (vol > 0)
    low, high, vol = low[ok], high[ok], vol[ok]
    if low.size == 0:
        return []
    edges = np.unique(np.concatenate((low, high)))
    if edges.size < 2:
        return []
    diff = np.zeros(edges.size, dtype="float64")
    np.add.at(diff, np.searchsorted(edges, low), vol)
    np.add.at(diff, np.searchsorted(edges, high), -vol)
    band_vol = np.cumsum(diff)[:-1]
    keep = band_vol > 0
    if not keep.any():
        return []
    max_vol, min_vol = float(band_vol[keep].max()), float(band_vol[keep].min())
    if max_vol > min_vol:
        threshold = min_vol + (max_vol - min_vol) * (int(threshold_pct) - 10) / 90.0
    else:
        threshold = min_vol
    sel = keep & (band_vol >= threshold)
    if not sel.any():
        return []
    if max_vol > threshold:
        opacity = 0.15 + 0.45 * (band_vol - threshold) / (max_vol - threshold)
    else:
        opacity = np.full(band_vol.size, 0.60)
    out, i, idx = [], 0, np.flatnonzero(sel)
    while i < idx.size:
        j = i
        while (j + 1 < idx.size and idx[j + 1] == idx[j] + 1 and band_vol[idx[j + 1]] == band_vol[idx[j]]):
            j += 1
        out.append({"low": float(edges[idx[i]]), "high": float(edges[idx[j] + 1]), "opacity": float(opacity[idx[i]])})
        i = j + 1
    return out
