from __future__ import annotations
import hashlib
import streamlit as st
import pandas as pd
from datetime import datetime
from core import state, storage
from core.config import APP_TITLE, CURRENCIES
from core.cmc_historical import fetch_cmc_historical_snapshot
from core.candles import fetch_current_prices # Предполагаем, что эта функция есть в candles.py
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
    # 1. Исторические данные за дату экстремума (для расчёта силы)
    ext_date = G["extreme_date"]
    hist_snapshot = fetch_cmc_historical_snapshot(ext_date)
    
    # 2. Текущие данные (берём топ-300 с Binance или другого бесплатного источника для актуальных цен)
    # Для простоты здесь заглушка: в реальном файле здесь будет вызов fetch_current_prices()
    # который вернет DataFrame с колонками: SECID, SHORTNAME, PRICE, MCAP, VALTODAY
    from core.candles import get_current_market_snapshot
    current_df = get_current_market_snapshot()
    
    # Объединяем: добавляем историческую цену в текущий датафрейм для удобства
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
        st.cache_data.clear() # Очищаем кэш при смене даты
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
                # Используем ваш существующий парсер _parse_w_any
                from app import _parse_w_any 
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
# Вкладки (упрощённый набор)
# ============================================================
tab_market, tab_rating, tab_calc = st.tabs(["Обзор рынка", "Рейтинг силы", "Калькулятор сделок"])

with tab_market:
    st.subheader("Обзор рынка")
    st.dataframe(df_stocks[["SECID", "SHORTNAME", "PRICE", "EXT_PRICE", "MCAP"]].head(50), use_container_width=True)

with tab_rating:
    st.subheader("Рейтинг силы активов")
    if not df_stocks.empty:
        from core.ranking import calc_ranking
        # Находим цену BTC на экстремум и сейчас
        btc_ext = df_stocks[df_stocks["SECID"] == "BTC"]["EXT_PRICE"].values[0] if "BTC" in df_stocks["SECID"].values else 16500.0
        btc_curr = df_stocks[df_stocks["SECID"] == "BTC"]["PRICE"].values[0] if "BTC" in df_stocks["SECID"].values else 44000.0
        
        df_ranked = calc_ranking(df_stocks, G["w_formations"], G["extreme_date"], btc_ext, btc_curr)
        
        # Сортировка по总分, затем по объёму
        df_ranked = df_ranked.sort_values(by=["total_score", "VALTODAY"], ascending=[False, False])
        
        st.dataframe(df_ranked[["SECID", "SHORTNAME", "PRICE", "EXT_PRICE", "rel_strength", "score_w", "score_strength", "total_score"]], use_container_width=True)

with tab_calc:
    st.subheader("Калькулятор сделок")
    st.info("Здесь будет интегрирован trade_planner.py с графиками Binance и кластерами объёмов.")

# ============================================================
# Экспорт
# ============================================================
if st.session_state.get("_export_requested"):
    st.session_state["_export_blob"] = storage.dumps(S)
    st.session_state["_export_requested"] = False
    st.rerun()

state.autosave()
