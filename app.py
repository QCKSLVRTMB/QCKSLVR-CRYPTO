from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from core import state, storage
from core.candles import get_current_market_snapshot, fetch_extreme_close
from core.config import APP_TITLE, CURRENCIES
from core.ranking import calc_ranking
from core.w_pattern import build_w_forms, BYBIT_QUOTE_MAP
from ui.theme import inject_css

st.set_page_config(page_title=APP_TITLE, layout="wide", initial_sidebar_state="expanded")
inject_css()

S = state.get_state()
G = S["global"]


# ============================================================
# Пакетная обёртка над fetch_extreme_close
# (в core/candles.py нет fetch_many_extreme_closes — обходимся циклом)
# ============================================================
def _batch_extreme_closes(symbols: list[str], date_str: str) -> dict[str, float]:
    """
    Возвращает {symbol: close} на дату экстремума.
    Проблемные символы молча пропускаются, чтобы одна монета не роняла приложение.
    """
    result: dict[str, float] = {}
    for sym in symbols:
        try:
            val = fetch_extreme_close(sym, date_str)
            if val is not None:
                result[sym] = float(val)
        except Exception:
            continue
    return result


# ============================================================
# Загрузка рыночных данных (без CMC — историческое закрытие через Bybit)
# ============================================================
@st.cache_data(ttl=3600, show_spinner="Загрузка рыночных данных...")
def load_market_data(ext_date: str) -> pd.DataFrame:
    """
    Текущие котировки + цена закрытия на дату экстремума.
    Источник: Bybit (get_current_market_snapshot + fetch_extreme_close по циклу).
    CMC не используется.
    """
    current_df = get_current_market_snapshot()
    if current_df.empty:
        return current_df

    # dd.mm.yyyy → yyyy-mm-dd (Bybit ждёт ISO)
    try:
        ext_date_iso = datetime.strptime(ext_date, "%d.%m.%Y").strftime("%Y-%m-%d")
    except ValueError:
        ext_date_iso = ext_date  # уже в ISO или другом формате

    tickers = current_df["SECID"].dropna().astype(str).str.upper().unique().tolist()
    symbols = [t if t.endswith("USDT") else f"{t}USDT" for t in tickers]

    try:
        ext_map = _batch_extreme_closes(symbols, ext_date_iso) or {}
    except Exception as e:
        st.warning(f"Bybit: не удалось получить экстремумы на {ext_date_iso}: {e}")
        ext_map = {}

    def _ext_price(ticker: str) -> float:
        t = str(ticker).upper()
        sym = t if t.endswith("USDT") else f"{t}USDT"
        val = ext_map.get(sym) or ext_map.get(t) or 0.0
        try:
            return float(val)
        except (TypeError, ValueError):
            return 0.0

    current_df = current_df.copy()
    current_df["EXT_PRICE"] = current_df["SECID"].map(_ext_price)
    return current_df


# ============================================================
# W-формации — считаются по D1-свечам Bybit (без Excel)
# ============================================================
@st.cache_data(ttl=3600, show_spinner="Расчёт W-формаций по Bybit...")
def load_w_forms(tickers_tuple: tuple, base_currency: str, days_back: int = 180) -> dict:
    try:
        return build_w_forms(
            list(tickers_tuple),
            base_currency=base_currency,
            days_back=days_back,
            interval="1d",
        )
    except Exception as e:
        st.warning(f"Ошибка расчёта W-формаций: {e}")
        return {t: "рейндж" for t in tickers_tuple}


df_stocks = load_market_data(G["extreme_date"])

if not df_stocks.empty:
    _tickers = tuple(df_stocks["SECID"].dropna().astype(str).str.upper().unique())
else:
    _tickers = ()

_base_curr = (G.get("currency") or "USDT").upper()
_quote = BYBIT_QUOTE_MAP.get(_base_curr, "USDT")
_w_forms = load_w_forms(_tickers, _quote) if _tickers else {}

# Сохраняем в state, только если изменилось (иначе лишний autosave на каждый rerun)
if G.get("w_formations") != _w_forms:
    state.set_global("w_formations", _w_forms)


def _sync(key: str, gkey: str) -> None:
    state.set_global(gkey, st.session_state[key])


def _sync_extreme() -> None:
    val = st.session_state.sb_extreme
    try:
        datetime.strptime(val, "%d.%m.%Y")
        state.set_global("extreme_date", val)
        st.cache_data.clear()
        st.rerun()
    except ValueError:
        st.error("Формат даты: DD.MM.YYYY")


# ============================================================
# Сайдбар
# ============================================================
with st.sidebar:
    st.header("Настройки")

    st.text_input(
        "Дата экстремума (DD.MM.YYYY)",
        value=G.get("extreme_date", "27.11.2022"),
        key="sb_extreme",
        on_change=_sync_extreme,
        help="Цена закрытия W-свечи на эту дату (источник: Bybit, без CMC)",
    )

    curr_val = G.get("currency", "USDT")
    if curr_val not in CURRENCIES:
        curr_val = CURRENCIES[0]

    st.selectbox(
        "Валюта отображения",
        CURRENCIES,
        index=CURRENCIES.index(curr_val),
        key="sb_currency",
        on_change=_sync,
        args=("sb_currency", "currency"),
    )

    st.checkbox(
        "Мобильный вид",
        value=bool(G.get("mobile_view", False)),
        key="sb_mobile",
        on_change=_sync,
        args=("sb_mobile", "mobile_view"),
    )

    st.divider()
    st.caption(f"Пара для Bybit: `*{_quote}`")
    st.caption(f"W-формаций рассчитано: **{len(_w_forms)}**")

    if _w_forms:
        with st.expander("Показать W-формации"):
            st.dataframe(
                pd.DataFrame(
                    sorted(_w_forms.items()),
                    columns=["Тикер", "Формация"],
                ),
                use_container_width=True,
                height=220,
            )

    st.divider()

    if st.button("Экспорт состояния в JSON"):
        st.session_state["_export_blob"] = storage.dumps(state.get_state())

    blob = st.session_state.get("_export_blob")
    if blob:
        st.download_button(
            "Скачать backup.json",
            data=blob,
            file_name="qckslvr-crypto-backup.json",
            mime="application/json",
        )


# ============================================================
# Вкладки
# ============================================================
tab_market, tab_rating, tab_calc = st.tabs(
    ["Обзор рынка", "Рейтинг силы", "Калькулятор сделок"]
)

with tab_market:
    st.subheader("Обзор рынка")
    if not df_stocks.empty:
        cols = [
            c for c in ["SECID", "SHORTNAME", "PRICE", "EXT_PRICE", "VALTODAY", "CHANGE_24H"]
            if c in df_stocks.columns
        ]
        st.dataframe(df_stocks[cols].head(100), use_container_width=True)
    else:
        st.warning("Не удалось загрузить данные рынка.")

with tab_rating:
    st.subheader("Рейтинг силы активов")
    if not df_stocks.empty:
        btc_row = df_stocks[
            df_stocks["SECID"].astype(str).str.upper().isin(["BTC", "BTCUSDT"])
        ]
        if not btc_row.empty:
            btc_ext = float(btc_row["EXT_PRICE"].values[0] or 0.0)
            btc_curr = float(btc_row["PRICE"].values[0] or 0.0)
        else:
            btc_ext, btc_curr = 0.0, 0.0

        df_ranked = calc_ranking(
            df_stocks,
            _w_forms,
            G["extreme_date"],
            btc_ext,
            btc_curr,
        )
        df_ranked = df_ranked.sort_values(
            by=["total_score", "VALTODAY"], ascending=[False, False]
        )

        rank_cols = [
            c for c in [
                "SECID", "SHORTNAME", "PRICE", "EXT_PRICE",
                "rel_strength", "score_w", "score_strength", "total_score",
            ]
            if c in df_ranked.columns
        ]
        st.dataframe(df_ranked[rank_cols].head(100), use_container_width=True)
    else:
        st.warning("Не удалось загрузить данные для рейтинга.")

with tab_calc:
    st.subheader("Калькулятор сделок")
    st.info("Модуль калькулятора сделок будет добавлен в следующей версии.")

try:
    state.autosave()
except Exception:
    pass
