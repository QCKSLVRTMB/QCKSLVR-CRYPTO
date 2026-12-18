from __future__ import annotations

from typing import Callable

import pandas as pd
import streamlit as st

# ============================================================
# CSS СТИЛИ
# ============================================================
CSS = """
<style>
#MainMenu {visibility: hidden;}
footer {visibility: hidden;}
header {visibility: hidden;}
.block-container {padding-top: 2rem; padding-bottom: 3rem;}

::-webkit-scrollbar {width: 8px; height: 8px;}
::-webkit-scrollbar-track {background: #0f172a; border-radius: 4px;}
::-webkit-scrollbar-thumb {background: #334155; border-radius: 4px;}
::-webkit-scrollbar-thumb:hover {background: #475569;}

div[data-testid="stDataFrame"] {border-radius: 8px; border: 1px solid #e2e8f0;}

.text-green {color: #16a34a; font-weight: 600;}
.text-red {color: #dc2626; font-weight: 600;}
.text-yellow {color: #d97706; font-weight: 600;}
.text-blue {color: #1976D2; font-weight: 600;}
.text-gray {color: #64748b;}

.metric-card {
    background-color: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
    padding: 1rem;
    box-shadow: 0 1px 3px rgba(0,0,0,0.05);
}
</style>
"""


def inject_css():
    """Внедряет кастомные CSS стили в приложение."""
    st.markdown(CSS, unsafe_allow_html=True)


# ============================================================
# ФОРМАТИРОВАНИЕ ЧИСЕЛ
# ============================================================
def fmt_ru(v: float | int | None, decimals: int = 2) -> str:
    """Форматирует число в русском стиле: 11 131,21"""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)

    if decimals == 0:
        return f"{int(v):,}".replace(",", " ")

    formatted = f"{v:,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", " ")
    return formatted


def fmt_price(v: float | int | None) -> str:
    """Адаптивное форматирование цены криптовалюты."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)

    if v >= 1000:
        return fmt_ru(v, 2)
    elif v >= 10:
        return fmt_ru(v, 4)
    elif v >= 1:
        return fmt_ru(v, 4)
    elif v >= 0.01:
        return fmt_ru(v, 6)
    else:
        return fmt_ru(v, 8)


def fmt_pct(v: float | int | None, decimals: int = 2) -> str:
    """Форматирует проценты со знаком + или -."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)

    sign = "+" if v > 0 else ""
    return f"{sign}{fmt_ru(v, decimals)}%"


def get_color_class(value: float, threshold: float = 0.0) -> str:
    """Возвращает CSS-класс цвета в зависимости от значения."""
    if value > threshold:
        return "text-green"
    elif value < threshold:
        return "text-red"
    return "text-gray"


# ============================================================
# UI КОМПОНЕНТЫ
# ============================================================
def seg(label: str, options: list, key: str,
        default: str | None = None,
        fmt: Callable | None = None) -> str | None:
    """
    Обертка над st.segmented_control.
    Возвращает None, если пользователь снял выбор.
    """
    labels = [fmt(opt) for opt in options] if fmt else list(options)

    default_label = None
    if default is not None:
        if fmt and default in options:
            default_label = labels[options.index(default)]
        elif default in labels:
            default_label = default
    if default_label is None and labels:
        default_label = labels[0]

    selected = st.segmented_control(
        label,
        options=labels,
        default=default_label,
        key=key,
        label_visibility="collapsed" if label == "" else "visible",
    )

    if selected is None:
        return None
    if fmt:
        return options[labels.index(selected)]
    return selected


def kv_data(data: dict, title: str = None):
    """Отображает словарь в виде компактной таблицы Ключ-Значение."""
    if not data:
        return

    if title:
        st.markdown(f"**{title}**")

    rows = []
    for k, v in data.items():
        rows.append({"Параметр": str(k).replace("_", " ").title(), "Значение": str(v)})

    df = pd.DataFrame(rows)
    st.dataframe(
        df,
        use_container_width=True,
        hide_index=True,
        column_config={
            "Параметр": st.column_config.TextColumn(width="medium"),
            "Значение": st.column_config.TextColumn(width="large"),
        },
    )
