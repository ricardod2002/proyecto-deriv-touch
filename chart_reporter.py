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
    ema20_val: float,
    entry_price: float,
    barrier_price: float,
    trade_ticks: List[Tuple[int, float]],
    won: bool,
    attempt: int,
    stake: float,
    pnl_trade: float,
    atr_mult: float = 0.0,
    body_pct: float = 0.0,
) -> str:
    fig, ax = plt.subplots(figsize=(10, 5), dpi=110)
    fig.patch.set_facecolor("#11161d")
    ax.set_facecolor("#11161d")

    all_closes = np.array([c.close for c in candles], dtype=float)
    plot_count = min(35, len(candles))
    start_idx = len(candles) - plot_count
    plot_candles = candles[start_idx:]
    n_candles = len(plot_candles)

    # Dibujar velas japonesas
    for idx, c in enumerate(plot_candles):
        color = "#26a69a" if c.close >= c.open else "#ef5350"
        # Destacar la vela Marubozu señal (penúltima vela)
        edge = "#ffeb3b" if idx == n_candles - 2 else color
        lw = 1.8 if idx == n_candles - 2 else 1.1
        ax.plot([idx, idx], [c.low, c.high], color=edge, linewidth=lw)
        body_low = min(c.open, c.close)
        body_h = max(abs(c.close - c.open), 1e-6)
        ax.bar(idx, body_h, bottom=body_low, width=0.6, color=color, edgecolor=edge, linewidth=lw)

    # Dibujar EMA(20)
    if len(all_closes) >= config.EMA_PERIOD:
        alpha = 2.0 / (config.EMA_PERIOD + 1)
        ema_full = np.full(len(all_closes), np.nan)
        ema_full[config.EMA_PERIOD - 1] = float(np.mean(all_closes[:config.EMA_PERIOD]))
        for i in range(config.EMA_PERIOD, len(all_closes)):
            ema_full[i] = alpha * all_closes[i] + (1.0 - alpha) * ema_full[i - 1]
        ema_plot = ema_full[start_idx:]
        valid = ~np.isnan(ema_plot)
        if np.any(valid):
            ax.plot(np.arange(n_candles)[valid], ema_plot[valid], color="#ffa726", linewidth=1.6, label=f"EMA({config.EMA_PERIOD})")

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
        f"{symbol} | TOUCH {direction} | Marubozu {atr_mult:.1f}x ATR ({body_pct:.0f}%) | Intento {attempt}/4 | Stake {stake:.2f} USD | {result_txt} ({pnl_trade:+.2f} USD)",
        color=title_color,
        fontsize=10.0,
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
