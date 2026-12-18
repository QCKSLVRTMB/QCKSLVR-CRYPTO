from __future__ import annotations
import hashlib
import streamlit as st
import pandas as pd
from core import state, storage
from core.config import APP_TITLE, CURRENCIES
from core.cmc import fetch_cmc_listings
from ui.theme import inject_css, seg

st.set_page_config(page_title=APP_TITLE, layout="wide", initial_sidebar_state="expanded")
inject_css()

S = state.get_state()
G = S["global"]

# Загрузка CMC
CMC_API_KEY = st.secrets.get("CMC_API_KEY", "")
if not CMC_API_KEY:
    st.error("Укажите CMC_API_KEY в .streamlit/secrets.toml")
    st.stop()

df_stocks = fetch_cmc_listings(CMC_API_KEY)


def _file_hash(f) -> str:
    return hashlib.md5(f.getvalue()).hexdigest()


def _sync(key, gkey):
    state.set_global(gkey, st.session_state[key])


def _sync_extreme():
    from datetime import datetime
    val = st.session_state.sb_extreme
    try:
        datetime.strptime(val, "%d.%m.%Y")
        state.set_global("extreme_date", val)
    except ValueError:
        st.error("Формат даты: DD.MM.YYYY")


# ============================================================
# Сайдбар
# ============================================================
with st.sidebar:
    st.header("Настройки")
    st.text_input("Экстремум (DD.MM.YYYY)",
                  value=G["extreme_date"], key="sb_extreme",
                  on_change=_sync_extreme)
    st.selectbox("Валюта", CURRENCIES,
                 index=CURRENCIES.index(G.get("currency", "USDT")),
                 key="sb_currency", on_change=_sync, args=("sb_currency", "currency"))
    st.checkbox("Мобильный вид", value=G.get("mobile_view", False),
                key="sb_mobile", on_change=_sync, args=("sb_mobile", "mobile_view"))

    st.divider()
    st.header("Импорт / Экспорт")

    # Импорт W-формаций
    w_file = st.file_uploader("Импорт W-формаций", type=["xlsx", "xls"], key="upl_w")
    if w_file is not None:
        _h = _file_hash(w_file)
        if st.session_state.get("_w_hash") != _h:
            try:
                xls = pd.ExcelFile(w_file)
                new_w = _parse_w_any(xls)
                if new_w:
                    state.set_global("w_formations", new_w)
                    st.session_state["_w_hash"] = _h
                    st.success(f"W-формации загружены: {len(new_w)}")
                    state.autosave()
                else:
                    st.error("Не найдены направления.")
            except Exception as e:
                st.error(f"Ошибка: {e}")

    # Экспорт JSON
    if st.button("Подготовить экспорт JSON"):
        st.session_state["_export_requested"] = True

    blob = st.session_state.get("_export_blob")
    if blob:
        st.download_button("Скачать JSON", data=blob,
                           file_name="qckslvr-crypto-backup.json",
                           mime="application/json")

    # Импорт JSON
    json_file = st.file_uploader("Импорт JSON", type=["json"])
    if json_file and st.button("Применить бэкап"):
        parsed = storage.loads(json_file.getvalue().decode("utf-8"))
        if parsed:
            state.replace_state(parsed)
            st.success("Загружено!")
            st.rerun()


# ============================================================
# Вкладки
# ============================================================
from tabs.main_table import render_main_tab
from tabs.rating import render_rating
from tabs.categories import render_categories
from tabs.dashboard import render_dashboard
from tabs.trade_planner import render_trade_planner

tab_market, tab_rating, tab_cat, tab_dash, tab_calc = st.tabs([
    "Обзор", "Рейтинг", "Категории", "Дашборд", "Калькулятор",
])

with tab_market:
    try:
        render_main_tab(df_stocks=df_stocks)
    except Exception as e:
        st.error(f"Ошибка: {e}")

with tab_rating:
    try:
        render_rating(df_stocks=df_stocks)
    except Exception as e:
        st.error(f"Ошибка: {e}")

with tab_cat:
    try:
        render_categories(df_stocks=df_stocks)
    except Exception as e:
        st.error(f"Ошибка: {e}")

with tab_dash:
    try:
        render_dashboard(df_stocks=df_stocks)
    except Exception as e:
        st.error(f"Ошибка: {e}")

with tab_calc:
    active_tickers = G.get("active_tickers", [])
    if not active_tickers and not df_stocks.empty:
        active_tickers = df_stocks["SECID"].head(50).tolist()
    if not active_tickers:
        st.info("Нет доступных тикеров.")
    else:
        active = seg("Инструмент", active_tickers, key="plan_ticker", default=active_tickers[0])
        if not active or active not in active_tickers:
            active = active_tickers[0]
        try:
            render_trade_planner(active, df_stocks)
        except Exception as e:
            st.error(f"Ошибка: {e}")

state.autosave()


# ============================================================
# Экспорт JSON
# ============================================================
if st.session_state.get("_export_requested"):
    st.session_state["_export_blob"] = storage.dumps(S)
    st.session_state["_export_requested"] = False
    st.rerun()


# ============================================================
# Парсер W-формаций (упрощён)
# ============================================================
import re

_TICKER_RE = re.compile(r"^[\w$.\-]{1,20}$", re.UNICODE)
_W_ALIASES = {
    "вверх": "вверх", "up": "вверх", "рост": "вверх",
    "вниз": "вниз", "down": "вниз", "падение": "вниз",
    "рейндж": "рейндж", "range": "рейндж", "боковик": "рейндж", "flat": "рейндж",
}


def _parse_w_any(xls: pd.ExcelFile) -> dict:
    sheet_name = "W-формации" if "W-формации" in xls.sheet_names else xls.sheet_names[0]
    df_w = pd.read_excel(xls, sheet_name=sheet_name, header=None)
    direction_idx = None
    for i in range(df_w.shape[1]):
        vals = df_w.iloc[:, i].dropna().astype(str).str.lower().str.strip()
        if vals.isin(set(_W_ALIASES.keys())).any():
            direction_idx = i
            break
    if direction_idx is None:
        return {}
    ticker_idx = -1
    if direction_idx > 0:
        left_col = df_w.iloc[:, direction_idx - 1].dropna().astype(str)
        if left_col.str.match(r"^[\w$.\-]{1,20}$", na=False).any():
            ticker_idx = direction_idx - 1
    if ticker_idx == -1 and direction_idx < df_w.shape[1] - 1:
        right_col = df_w.iloc[:, direction_idx + 1].dropna().astype(str)
        if right_col.str.match(r"^[\w$.\-]{1,20}$", na=False).any():
            ticker_idx = direction_idx + 1
    if ticker_idx == -1:
        return {}
    result = {}
    for _, row in df_w.iterrows():
        t_raw = row.iloc[ticker_idx]
        d_raw = row.iloc[direction_idx]
        if pd.isna(t_raw) or pd.isna(d_raw):
            continue
        ticker = str(t_raw).strip().upper()
        if not _TICKER_RE.match(ticker):
            continue
        direction = str(d_raw).strip().lower()
        if direction in _W_ALIASES:
            result[ticker] = _W_ALIASES[direction]
    return result
