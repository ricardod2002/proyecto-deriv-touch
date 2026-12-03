import base64
import io
import logging
from typing import List, Tuple
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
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
) -> str:
    fig, ax = plt.subplots(figsize=(10, 5), dpi=110)
    fig.patch.set_facecolor("#11161d")
    ax.set_facecolor("#11161d")

    plot_candles = candles[-30:]
    n_candles = len(plot_candles)

    # Dibujar velas japonesas
    for idx, c in enumerate(plot_candles):
        color = "#26a69a" if c.close >= c.open else "#ef5350"
        ax.plot([idx, idx], [c.low, c.high], color=color, linewidth=1.1)
        body_low = min(c.open, c.close)
        body_h = max(abs(c.close - c.open), 1e-6)
        ax.bar(idx, body_h, bottom=body_low, width=0.6, color=color, edgecolor=color)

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

    # Líneas horizontales: Piso/Techo y Barrera
    lvl_label = "Piso detectado" if direction == "UP" else "Techo detectado"
    ax.axhline(level_price, color="#ffa726", linestyle="--", linewidth=1.3, label=f"{lvl_label}: {level_price:.4f}")
    ax.axhline(barrier_price, color="#ab47bc", linestyle="-.", linewidth=1.5, label=f"Barrera Touch: {barrier_price:.4f}")

    result_txt = "GANADA" if won else "PERDIDA"
    title_color = "#00e676" if won else "#ff5252"
    ax.set_title(
        f"{symbol} | TOUCH {direction} | Intento {attempt}/4 | Stake ${stake:.2f} | {result_txt} ({pnl_trade:+.2f}$)",
        color=title_color,
        fontsize=11,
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
