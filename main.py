import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple

import config
from chart_reporter import (
    generate_trade_chart_base64,
    send_session_summary_to_sheets,
    send_trade_to_sheets,
)
from deriv_client import BarrierQuote, DerivPublicClient
from risk_manager import RiskManager
from strategy import HigherLowerStrategy, Signal

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("main")

CCS_TZ = timezone(timedelta(hours=config.CARACAS_UTC_OFFSET))


def now_ccs() -> datetime:
    return datetime.now(CCS_TZ)


def now_ccs_str() -> str:
    return now_ccs().strftime("%Y-%m-%d %H:%M:%S")


def today_ccs_str() -> str:
    return now_ccs().strftime("%Y-%m-%d")


def resolve_session() -> Tuple[str, str, float]:
    """Determina la sesión activa (MAÑANA, TARDE o NOCHE) y su tope de horas."""
    name = config.SESSION_NAME
    if name not in config.SESSIONS:
        h = now_ccs().hour + now_ccs().minute / 60.0
        if 6.5 <= h < 11.9:
            name = "MAÑANA"
        elif 11.9 <= h < 19.9:
            name = "TARDE"
        else:
            name = "NOCHE"
    info = config.SESSIONS[name]
    max_hours = config.MAX_SESSION_HOURS if config.MAX_SESSION_HOURS > 0 else info["max_hours"]
    return name, info["label"], max_hours


class CandleBuffer:
    """Mantiene velas M1 cerradas y la vela en formación a partir de ticks en vivo."""

    def __init__(self, max_len: int = config.CANDLE_LOOKBACK + 20):
        self.max_len = max_len
        self.closed: Dict[str, List[dict]] = {}
        self.building: Dict[str, dict] = {}

    def load_history(self, symbol: str, candles: List[dict]) -> None:
        if not candles:
            self.closed[symbol] = []
            return
        # La última vela de ticks_history suele estar aún en curso
        self.closed[symbol] = [
            {
                "epoch": int(c["epoch"]),
                "open": float(c["open"]),
                "high": float(c["high"]),
                "low": float(c["low"]),
                "close": float(c["close"]),
            }
            for c in candles[:-1]
        ][-self.max_len :]
        last = candles[-1]
        self.building[symbol] = {
            "epoch": int(last["epoch"]),
            "open": float(last["open"]),
            "high": float(last["high"]),
            "low": float(last["low"]),
            "close": float(last["close"]),
        }

    def update_tick(self, symbol: str, price: float, epoch: int) -> bool:
        """Actualiza la vela en curso. Retorna True justo cuando cierra una vela M1."""
        bucket = (epoch // config.CANDLE_GRANULARITY) * config.CANDLE_GRANULARITY
        cur = self.building.get(symbol)
        if cur is None:
            self.building[symbol] = {
                "epoch": bucket, "open": price, "high": price, "low": price, "close": price
            }
            return False

        if bucket > cur["epoch"]:
            # Cerró la vela anterior
            buf = self.closed.setdefault(symbol, [])
            buf.append(cur)
            if len(buf) > self.max_len:
                del buf[:-self.max_len]
            self.building[symbol] = {
                "epoch": bucket, "open": price, "high": price, "low": price, "close": price
            }
            return True

        cur["high"] = max(cur["high"], price)
        cur["low"] = min(cur["low"], price)
        cur["close"] = price
        return False

    def get_closed(self, symbol: str) -> List[dict]:
        return list(self.closed.get(symbol, []))


@dataclass
class ActivePaperTrade:
    signal: Signal
    attempt: int
    stake: float
    quote: BarrierQuote
    candles_snapshot: List[dict]
    start_ts: float
    end_ts: float
    ticks: List[Tuple[int, float]] = field(default_factory=list)


class HigherLowerPaperBot:
    def __init__(self) -> None:
        self.session_name, self.session_label, self.max_hours = resolve_session()
        self.client = DerivPublicClient()
        self.candles = CandleBuffer()
        self.strategy = HigherLowerStrategy()
        self.risk = RiskManager(config.RIESGO_SESION, config.META_SESION)
        self.active_trade: Optional[ActivePaperTrade] = None
        self._opening_trade: bool = False
        self.trade_lock = asyncio.Lock()
        self.session_start = time.time()
        self.last_tick_ts = time.time()
        self.ticks_count = 0
        self.stop_event = asyncio.Event()

    async def start(self) -> None:
        logger.info(
            "Iniciando Deriv Higher/Lower 2:1 (PAPER) | Sesión: %s | Riesgo: $%.2f | Meta: $%.2f | Tope: %.1fh",
            self.session_label,
            self.risk.session_risk,
            self.risk.session_target,
            self.max_hours,
        )
        self.client.set_tick_callback(self.on_tick)
        await self.client.connect()

        for sym in config.SYMBOLS:
            hist = await self.client.get_candles(sym, config.CANDLE_LOOKBACK)
            self.candles.load_history(sym, hist)
            await self.client.subscribe_ticks(sym)
            logger.info("Suscrito a %s (%d velas cargadas)", sym, len(hist))
            await asyncio.sleep(0.15)

        watcher = asyncio.create_task(self._session_watcher())
        await self.stop_event.wait()
        watcher.cancel()

        await self._finalize_session()
        try:
            await asyncio.wait_for(self.client.close(), timeout=10.0)
        except Exception:
            pass

    async def _session_watcher(self) -> None:
        max_secs = self.max_hours * 3600
        last_heartbeat = time.time()
        try:
            while not self.stop_event.is_set():
                await asyncio.sleep(0.5)
                try:
                    now = time.time()

                    # Heartbeat cada 15 min para confirmar que sigue vivo recibiendo ticks
                    if (now - last_heartbeat) >= 900:
                        last_heartbeat = now
                        elapsed_min = (now - self.session_start) / 60.0
                        logger.info(
                            "HEARTBEAT [%s] | %.0f/%.0f min | Ticks: %d | Ops: %d | P&L: %+.2f | Intento: %d/4",
                            self.session_name,
                            elapsed_min,
                            self.max_hours * 60.0,
                            self.ticks_count,
                            self.risk.total_trades,
                            self.risk.pnl_session,
                            self.risk.attempt,
                        )

                    # Watchdog: si pasan >90s sin ticks, forzar cierre del WS para reconectar
                    if (now - self.last_tick_ts) > 90 and self.client.ws is not None:
                        logger.warning("Sin ticks por >90s. Forzando reconexión WebSocket...")
                        self.last_tick_ts = now
                        try:
                            await self.client.ws.close()
                        except Exception:
                            pass

                    # Higher/Lower SIEMPRE se liquida al expirar los 3 minutos exactos
                    if self.active_trade and now >= self.active_trade.end_ts:
                        async with self.trade_lock:
                            if self.active_trade and time.time() >= self.active_trade.end_ts:
                                await self._close_active_trade()

                    if not self.active_trade and (now - self.session_start) >= max_secs:
                        if not self.risk.closed:
                            self.risk.closed = True
                            self.risk.close_reason = "LIMITE_HORARIO_SESION"
                        self.stop_event.set()
                except Exception as exc:
                    logger.exception("Error en _session_watcher (continúa vigilando): %r", exc)
        except asyncio.CancelledError:
            pass

    async def on_tick(self, symbol: str, price: float, epoch: int) -> None:
        if self.stop_event.is_set():
            return

        self.last_tick_ts = time.time()
        self.ticks_count += 1

        # 1. Registrar ticks si es el símbolo en operación (Higher/Lower no cierra antes de expirar)
        if self.active_trade is not None and symbol == self.active_trade.signal.symbol:
            async with self.trade_lock:
                if self.active_trade is not None:
                    self.active_trade.ticks.append((epoch, price))
                    if time.time() >= self.active_trade.end_ts:
                        await self._close_active_trade()

        # 2. Actualizar velas M1 siempre
        candle_closed = self.candles.update_tick(symbol, price, epoch)
        if not candle_closed or self.active_trade is not None or self._opening_trade:
            return

        # 3. Evaluar estrategia de 5 capas al cierre de cada vela M1
        closed_candles = self.candles.get_closed(symbol)
        signal = self.strategy.evaluate(symbol, closed_candles, price, epoch)
        if signal is None:
            return

        async with self.trade_lock:
            if (
                self.active_trade is not None
                or self._opening_trade
                or self.risk.check_session_status().closed
            ):
                return
            self._opening_trade = True
            try:
                await self._open_paper_trade(signal, closed_candles)
            finally:
                self._opening_trade = False

    async def _open_paper_trade(self, signal: Signal, closed_candles: List[dict]) -> None:
        stake = self.risk.get_next_stake(config.TARGET_NET_PAYOUT)
        if stake is None:
            self.stop_event.set()
            return

        quote = await self.client.find_target_barrier(
            symbol=signal.symbol,
            direction=signal.direction,
            entry_price=signal.entry_price,
            stake=stake,
            atr=signal.atr,
        )
        if quote is None:
            logger.warning("Sin cotización 2:1 válida para %s %s", signal.symbol, signal.direction)
            return

        # Ajustar stake al payout neto real devuelto por Deriv
        stake = self.risk.get_next_stake(quote.net_payout_ratio)
        if stake is None:
            self.stop_event.set()
            return

        now = time.time()
        self.active_trade = ActivePaperTrade(
            signal=signal,
            attempt=self.risk.attempt,
            stake=stake,
            quote=quote,
            candles_snapshot=closed_candles,
            start_ts=now,
            end_ts=now + config.DURATION_SECONDS,
            ticks=[(int(now), signal.entry_price)],
        )
        logger.info(
            "ENTRADA [%s] | %s %s | ADX %.1f RSI %.1f | Intento %d/4 | Stake $%.2f | "
            "Entrada %.4f | Barrera %s (%.4f) | Pago %.2fx",
            self.session_name,
            signal.symbol,
            signal.direction,
            signal.adx,
            signal.rsi,
            self.risk.attempt,
            stake,
            signal.entry_price,
            quote.barrier_offset,
            quote.barrier_price,
            quote.net_payout_ratio,
        )

    async def _close_active_trade(self) -> None:
        trade = self.active_trade
        self.active_trade = None
        if trade is None:
            return

        exit_price = trade.ticks[-1][1] if trade.ticks else trade.signal.entry_price
        if trade.signal.direction == "HIGHER":
            won = exit_price > trade.quote.barrier_price
        else:
            won = exit_price < trade.quote.barrier_price

        pnl_trade = self.risk.record_trade_result(
            stake=trade.stake,
            won=won,
            net_payout_ratio=trade.quote.net_payout_ratio,
        )
        result_str = "GANADA" if won else "PERDIDA"
        logger.info(
            "CIERRE [%s] | %s %s | %s | Cierre %.4f vs Barrera %.4f | P&L Trade: %+.2f | "
            "P&L Sesión: %+.2f | Piso: %.2f",
            self.session_name,
            trade.signal.symbol,
            trade.signal.direction,
            result_str,
            exit_price,
            trade.quote.barrier_price,
            pnl_trade,
            self.risk.pnl_session,
            self.risk.stop_floor,
        )

        img_b64 = await asyncio.to_thread(
            generate_trade_chart_base64,
            self.session_name,
            trade.signal,
            trade.candles_snapshot,
            trade.quote.barrier_price,
            trade.ticks,
            won,
            trade.attempt,
            trade.stake,
            pnl_trade,
        )
        ts_str = now_ccs_str()
        img_name = (
            f"{today_ccs_str()}_{self.session_name}_{trade.signal.symbol}_"
            f"{trade.signal.direction}_{result_str}.png"
        )

        try:
            resp = await asyncio.to_thread(
                send_trade_to_sheets,
                {
                    "timestamp": ts_str,
                    "session": self.session_name,
                    "session_label": self.session_label,
                    "symbol": trade.signal.symbol,
                    "direction": trade.signal.direction,
                    "attempt": trade.attempt,
                    "stake": trade.stake,
                    "payout_ratio": trade.quote.net_payout_ratio,
                    "barrier": f"{trade.quote.barrier_offset} ({trade.quote.barrier_price:.4f})",
                    "exit_price": round(exit_price, 5),
                    "adx": trade.signal.adx,
                    "rsi": trade.signal.rsi,
                    "result": result_str,
                    "pnl_trade": pnl_trade,
                    "pnl_session": self.risk.pnl_session,
                    "image_base64": img_b64,
                    "image_name": img_name,
                },
            )
            logger.info("Registrado en Google Sheets: %s", resp)
        except Exception as exc:
            logger.error("Error enviando trade a Google Sheets: %s", exc)

        status = self.risk.check_session_status()
        if status.closed:
            logger.info("Sesión %s cerrada automáticamente: %s", self.session_name, status.reason)
            self.stop_event.set()

    async def _finalize_session(self) -> None:
        reason = self.risk.close_reason or "FIN_SESION"
        if self.risk.pnl_session > 0:
            outcome = "GANADA"
        elif self.risk.pnl_session < 0:
            outcome = "PERDIDA"
        else:
            outcome = "NEUTRA"

        logger.info(
            "Resumen [%s] | Resultado: %s | Ops: %d (G:%d / P:%d) | P&L Final: $%+.2f | Motivo: %s",
            self.session_label,
            outcome,
            self.risk.total_trades,
            self.risk.wins,
            self.risk.losses,
            self.risk.pnl_session,
            reason,
        )
        try:
            resp = await asyncio.to_thread(
                send_session_summary_to_sheets,
                {
                    "date": today_ccs_str(),
                    "session": self.session_name,
                    "session_label": self.session_label,
                    "session_risk": self.risk.session_risk,
                    "session_target": self.risk.session_target,
                    "total_trades": self.risk.total_trades,
                    "wins": self.risk.wins,
                    "losses": self.risk.losses,
                    "final_pnl": self.risk.pnl_session,
                    "session_outcome": outcome,
                    "close_reason": reason,
                },
            )
            logger.info("Resumen de sesión enviado a Google Sheets: %s", resp)
        except Exception as exc:
            logger.error("Error enviando resumen de sesión: %s", exc)


if __name__ == "__main__":
    asyncio.run(HigherLowerPaperBot().start())
