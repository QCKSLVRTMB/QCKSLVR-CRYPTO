from __future__ import annotations
import hashlib
import streamlit as st
import pandas as pd
from datetime import datetime
from core import state, storage
from core.config import APP_TITLE, CURRENCIES
from core.cmc_historical import fetch_cmc_historical_snapshot
from core.candles import get_current_market_snapshot
from ui.theme import inject_css, seg

st.set_page_config(page_title=APP_TITLE, layout="wide", initial_sidebar_state="expanded")
inject_css()

S = state.get_state()
G = S["global"]

# ============================================================
# Загрузка данных
# ============================================================
@st.cache_data(ttl=3600, show_spinner="Загрузка рыночных данных...")
def load_market_data():
    # 1. Исторические данные за дату экстремума
    ext_date = G["extreme_date"]
    hist_snapshot = fetch_cmc_historical_snapshot(ext_date)
    
    # 2. Текущие данные с Binance
    current_df = get_current_market_snapshot()
    
    # Объединяем: добавляем историческую цену
    current_df["EXT_PRICE"] = current_df["SECID"].map(lambda x: hist_snapshot.get(x, 0.0))
    return current_df

df_stocks = load_market_data()

def _file_hash(f) -> str:
    return hashlib.md5(f.getvalue()).hexdigest()

def _sync(key, gkey):
    state.set_global(gkey, st.session_state[key])

def _sync_extreme():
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
    st.text_input("Дата экстремума (DD.MM.YYYY)",
                  value=G["extreme_date"], key="sb_extreme",
                  on_change=_sync_extreme,
                  help="Цена закрытия на эту дату будет взята с CMC Historical")
    
    st.selectbox("Валюта отображения", CURRENCIES,
                 index=CURRENCIES.index(G.get("currency", "USDT")),
                 key="sb_currency", on_change=_sync, args=("sb_currency", "currency"))
    
    st.checkbox("Мобильный вид", value=G.get("mobile_view", False),
                key="sb_mobile", on_change=_sync, args=("sb_mobile", "mobile_view"))

    st.divider()
    st.header("Импорт W-формаций")
    w_file = st.file_uploader("Загрузить Excel с W-формациями", type=["xlsx", "xls"], key="upl_w")
    if w_file is not None:
        _h = _file_hash(w_file)
        if st.session_state.get("_w_hash") != _h:
            try:
                xls = pd.ExcelFile(w_file)
                new_w = _parse_w_any(xls)
                if new_w:
                    state.set_global("w_formations", new_w)
                    st.session_state["_w_hash"] = _h
                    st.success(f"Загружено W-формаций: {len(new_w)}")
                    state.autosave()
            except Exception as e:
                st.error(f"Ошибка парсинга: {e}")

    st.divider()
    if st.button("Экспорт состояния в JSON"):
        st.session_state["_export_requested"] = True

    blob = st.session_state.get("_export_blob")
    if blob:
        st.download_button("Скачать backup.json", data=blob,
                           file_name="qckslvr-crypto-backup.json",
                           mime="application/json")

# ============================================================
# Вкладки
# ============================================================
tab_market, tab_rating, tab_calc = st.tabs(["Обзор рынка", "Рейтинг силы", "Калькулятор сделок"])

with tab_market:
    st.subheader("Обзор рынка")
    if not df_stocks.empty:
        st.dataframe(
            df_stocks[["SECID", "SHORTNAME", "PRICE", "EXT_PRICE", "VALTODAY", "CHANGE_24H"]].head(100),
            use_container_width=True
        )
    else:
        st.warning("Не удалось загрузить данные рынка.")

with tab_rating:
    st.subheader("Рейтинг силы активов")
    if not df_stocks.empty:
        from core.ranking import calc_ranking
        
        # Находим цену BTC
        btc_row = df_stocks[df_stocks["SECID"] == "BTC"]
        if not btc_row.empty:
            btc_ext = btc_row["EXT_PRICE"].values[0]
            btc_curr = btc_row["PRICE"].values[0]
        else:
            btc_ext = 16500.0
            btc_curr = 44000.0
        
        df_ranked = calc_ranking(df_stocks, G["w_formations"], G["extreme_date"], btc_ext, btc_curr)
        df_ranked = df_ranked.sort_values(by=["total_score", "VALTODAY"], ascending=[False, False])
        
        st.dataframe(
            df_ranked[["SECID", "SHORTNAME", "PRICE", "EXT_PRICE", "rel_strength", 
                      "score_w", "score_strength", "total_score"]].head(100),
            use_container_width=True
        )
    else:
        st.warning("Не удалось загрузить данные для рейтинга.")

with tab_calc:
    st.subheader("Калькулятор сделок")
    st.info("Модуль калькулятора сделок будет добавлен в следующей версии.")

# ============================================================
# Экспорт
# ============================================================
if st.session_state.get("_export_requested"):
    st.session_state["_export_blob"] = storage.dumps(S)
    st.session_state["_export_requested"] = False
    st.rerun()

state.autosave()


# ============================================================
# Парсер W-формаций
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
