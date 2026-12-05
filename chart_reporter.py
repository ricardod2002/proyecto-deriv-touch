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
from strategy import Signal, compute_ema

logger = logging.getLogger("chart_reporter")


def generate_trade_chart_base64(
    session_name: str,
    signal: Signal,
    candles: List[dict],
    barrier_price: float,
    trade_ticks: List[Tuple[int, float]],
    won: bool,
    attempt: int,
    stake: float,
    pnl_trade: float,
) -> str:
    fig, ax = plt.subplots(figsize=(10.5, 5.2), dpi=110)
    fig.patch.set_facecolor("#11161d")
    ax.set_facecolor("#11161d")

    all_closes = np.array([float(c["close"]) for c in candles], dtype=float)
    ema_f = compute_ema(all_closes, config.EMA_FAST)
    ema_m = compute_ema(all_closes, config.EMA_MID)
    ema_s = compute_ema(all_closes, config.EMA_SLOW)

    plot_count = min(35, len(candles))
    start_idx = len(candles) - plot_count
    plot_candles = candles[start_idx:]
    n_candles = len(plot_candles)

    # Velas japonesas M1
    for idx, c in enumerate(plot_candles):
        o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
        color = "#26a69a" if cl >= o else "#ef5350"
        ax.plot([idx, idx], [l, h], color=color, linewidth=1.1)
        body_low = min(o, cl)
        body_h = max(abs(cl - o), 1e-6)
        ax.bar(idx, body_h, bottom=body_low, width=0.6, color=color, edgecolor=color)

    xs_c = np.arange(n_candles)
    ax.plot(xs_c, ema_f[start_idx:], color="#4fc3f7", linewidth=1.1, label=f"EMA({config.EMA_FAST})")
    ax.plot(xs_c, ema_m[start_idx:], color="#ffb74d", linewidth=1.2, label=f"EMA({config.EMA_MID})")
    ax.plot(xs_c, ema_s[start_idx:], color="#ce93d8", linewidth=1.2, linestyle="--", label=f"EMA({config.EMA_SLOW})")

    # Nivel Donchian roto
    ax.axhline(
        signal.donchian_level,
        color="#78909c",
        linestyle=":",
        linewidth=1.0,
        label=f"Donchian({config.DONCHIAN_PERIOD}): {signal.donchian_level:.4f}",
    )

    # Trayectoria de ticks durante los 3 minutos del contrato Higher/Lower
    if trade_ticks:
        xs = [n_candles - 1 + (i / max(len(trade_ticks) - 1, 1)) * 7.0 for i in range(len(trade_ticks))]
        ys = [p for _, p in trade_ticks]
        ax.plot(xs, ys, color="#64b5f6", linewidth=1.6, label=f"Ticks ({config.DURATION_MINUTES}m)")
        ax.scatter([xs[0]], [signal.entry_price], color="#ffeb3b", s=60, zorder=6, label=f"Entrada: {signal.entry_price:.4f}")
        ax.scatter([xs[-1]], [ys[-1]], color="#00e676" if won else "#ff5252", s=65, zorder=6, label=f"Cierre: {ys[-1]:.4f}")
        max_x = xs[-1] + 1
    else:
        ax.scatter([n_candles - 1], [signal.entry_price], color="#ffeb3b", s=60, zorder=6, label=f"Entrada: {signal.entry_price:.4f}")
        max_x = n_candles + 2

    # Línea de barrera desplazada Higher/Lower
    ax.axhline(
        barrier_price,
        color="#ab47bc",
        linestyle="-.",
        linewidth=1.6,
        label=f"Barrera {signal.direction}: {barrier_price:.4f}",
    )

    result_txt = "GANADA" if won else "PERDIDA"
    title_color = "#00e676" if won else "#ff5252"
    ax.set_title(
        f"[{session_name}] {signal.symbol} | {signal.direction} 2:1 | ADX {signal.adx:.1f} RSI {signal.rsi:.1f} | "
        f"Intento {attempt}/4 | Stake ${stake:.2f} | {result_txt} ({pnl_trade:+.2f}$)",
        color=title_color,
        fontsize=9.8,
        fontweight="bold",
        pad=10,
    )
    ax.set_xlim(-1, max_x)
    ax.tick_params(colors="#b0bec5", labelsize=8)
    ax.grid(color="#263238", linestyle=":", linewidth=0.7)
    for spine in ax.spines.values():
        spine.set_color("#37474f")

    legend = ax.legend(loc="upper left", fontsize=7.8, facecolor="#1c2430", edgecolor="#37474f")
    for text in legend.get_texts():
        text.set_color("#eceff1")

    buf = io.BytesIO()
    plt.tight_layout()
    plt.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return base64.b64encode(buf.read()).decode("utf-8")


def _post_apps_script(body: dict) -> dict:
    resp = requests.post(config.APPS_SCRIPT_URL, json=body, timeout=30)
    resp.raise_for_status()
    try:
        return resp.json()
    except ValueError as exc:
        preview = (resp.text or "")[:200].replace("\n", " ")
        raise RuntimeError(f"Apps Script devolvió respuesta no-JSON (HTTP {resp.status_code}): {preview}") from exc


def send_trade_to_sheets(payload: dict) -> dict:
    if not config.APPS_SCRIPT_URL:
        logger.warning("APPS_SCRIPT_URL no configurada; se omite envío de trade a Sheets.")
        return {"skipped": True}
    body = dict(payload)
    body["action"] = "log_trade"
    body["secret"] = config.APPS_SCRIPT_SECRET
    return _post_apps_script(body)


def send_session_summary_to_sheets(payload: dict) -> dict:
    if not config.APPS_SCRIPT_URL:
        logger.warning("APPS_SCRIPT_URL no configurada; se omite envío de resumen a Sheets.")
        return {"skipped": True}
    body = dict(payload)
    body["action"] = "log_summary"
    body["secret"] = config.APPS_SCRIPT_SECRET
    return _post_apps_script(body)
