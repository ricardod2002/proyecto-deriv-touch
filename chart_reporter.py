import base64
import io
import logging
from typing import List, Tuple
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import requests
import config
from strategy import Candle

logger = logging.getLogger("chart_reporter")


def generate_trade_chart_base64(
    symbol: str,
    direction: str,
    candles: List[Candle],
    level_price: float,
    entry_price: float,
    barrier_price: float,
    trade_ticks: List[Tuple[int, float]],
    won: bool,
    attempt: int,
    stake: float,
    pnl_trade: float,
    rsi: float = 0.0,
) -> str:
    fig, ax = plt.subplots(figsize=(10, 5), dpi=110)
    fig.patch.set_facecolor("#11161d")
    ax.set_facecolor("#11161d")

    all_closes = [c.close for c in candles]
    plot_count = min(35, len(candles))
    start_idx = len(candles) - plot_count
    plot_candles = candles[start_idx:]
    n_candles = len(plot_candles)

    # Dibujar velas japonesas
    for idx, c in enumerate(plot_candles):
        color = "#26a69a" if c.close >= c.open else "#ef5350"
        ax.plot([idx, idx], [c.low, c.high], color=color, linewidth=1.1)
        body_low = min(c.open, c.close)
        body_h = max(abs(c.close - c.open), 1e-6)
        ax.bar(idx, body_h, bottom=body_low, width=0.6, color=color, edgecolor=color)

    # Dibujar Bandas de Bollinger (20, 2.5) sobre las velas
    bb_x, bb_up, bb_mid, bb_lo = [], [], [], []
    for idx in range(n_candles):
        full_i = start_idx + idx
        if full_i + 1 >= config.BB_PERIOD:
            win = np.array(all_closes[full_i + 1 - config.BB_PERIOD: full_i + 1], dtype=float)
            m = float(np.mean(win))
            s = float(np.std(win, ddof=0))
            bb_x.append(idx)
            bb_mid.append(m)
            bb_up.append(m + config.BB_STD_DEV * s)
            bb_lo.append(m - config.BB_STD_DEV * s)

    if bb_x:
        ax.plot(bb_x, bb_up, color="#ffa726", linestyle="--", linewidth=1.2, label=f"BB Superior ({config.BB_PERIOD}, {config.BB_STD_DEV})")
        ax.plot(bb_x, bb_mid, color="#78909c", linestyle=":", linewidth=1.0, label="BB Media")
        ax.plot(bb_x, bb_lo, color="#ffa726", linestyle="--", linewidth=1.2, label="BB Inferior")
        ax.fill_between(bb_x, bb_lo, bb_up, color="#ffa726", alpha=0.06)

    # Trayectoria de ticks durante los 2 minutos del contrato
    if trade_ticks:
        xs = [n_candles - 1 + (i / max(len(trade_ticks) - 1, 1)) * 6.0 for i in range(len(trade_ticks))]
        ys = [p for _, p in trade_ticks]
        ax.plot(xs, ys, color="#64b5f6", linewidth=1.6, label="Ticks en operación (2m)")
        ax.scatter([xs[0]], [entry_price], color="#ffeb3b", s=60, zorder=6, label=f"Entrada: {entry_price:.4f}")
        ax.scatter([xs[-1]], [ys[-1]], color="#00e676" if won else "#ff5252", s=60, zorder=6, label=f"Cierre: {ys[-1]:.4f}")
        max_x = xs[-1] + 1
    else:
        ax.scatter([n_candles - 1], [entry_price], color="#ffeb3b", s=60, zorder=6, label=f"Entrada: {entry_price:.4f}")
        max_x = n_candles + 2

    # Línea de Barrera Touch
    ax.axhline(barrier_price, color="#ab47bc", linestyle="-.", linewidth=1.5, label=f"Barrera Touch: {barrier_price:.4f}")

    result_txt = "GANADA" if won else "PERDIDA"
    title_color = "#00e676" if won else "#ff5252"
    ax.set_title(
        f"{symbol} | TOUCH {direction} | RSI {rsi:.1f} | Intento {attempt}/4 | Stake ${stake:.2f} | {result_txt} ({pnl_trade:+.2f}$)",
        color=title_color,
        fontsize=10.5,
        fontweight="bold",
        pad=10,
    )
    ax.set_xlim(-1, max_x)
    ax.tick_params(colors="#b0bec5", labelsize=8)
    ax.grid(color="#263238", linestyle=":", linewidth=0.7)
    for spine in ax.spines.values():
        spine.set_color("#37474f")

    legend = ax.legend(loc="upper left", fontsize=8, facecolor="#1c2430", edgecolor="#37474f")
    for text in legend.get_texts():
        text.set_color("#eceff1")

    buf = io.BytesIO()
    plt.tight_layout()
    plt.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return base64.b64encode(buf.read()).decode("utf-8")


def send_trade_to_sheets(payload: dict) -> dict:
    body = dict(payload)
    body["action"] = "log_trade"
    body["secret"] = config.APPS_SCRIPT_SECRET
    resp = requests.post(config.APPS_SCRIPT_URL, json=body, timeout=30)
    resp.raise_for_status()
    return resp.json()


def send_daily_summary_to_sheets(payload: dict) -> dict:
    body = dict(payload)
    body["action"] = "log_summary"
    body["secret"] = config.APPS_SCRIPT_SECRET
    resp = requests.post(config.APPS_SCRIPT_URL, json=body, timeout=30)
    resp.raise_for_status()
    return resp.json()


def get_daily_state(date_str: str) -> dict | None:
    resp = requests.post(
        config.APPS_SCRIPT_URL,
        json={
            "action": "get_state",
            "secret": config.APPS_SCRIPT_SECRET,
            "date": date_str,
        },
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    return data.get("state") if data.get("ok") else None


def save_daily_state(date_str: str, state: dict) -> dict:
    resp = requests.post(
        config.APPS_SCRIPT_URL,
        json={
            "action": "save_state",
            "secret": config.APPS_SCRIPT_SECRET,
            "date": date_str,
            "state": state,
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()
