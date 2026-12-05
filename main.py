import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Tuple

import config
from chart_reporter import (
    generate_trade_chart_base64,
    get_daily_state,
    save_daily_state,
    send_daily_summary_to_sheets,
    send_trade_to_sheets,
)
from deriv_client import BarrierQuote, DerivPublicClient
from risk_manager import RiskManager
from strategy import Candle, Signal, StrategyEngine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("main")

CCS_TZ = timezone(timedelta(hours=config.CARACAS_UTC_OFFSET))


def now_ccs_str() -> str:
    return datetime.now(CCS_TZ).strftime("%Y-%m-%d %H:%M:%S")


def today_ccs_str() -> str:
    """Fecha de la jornada operativa (7:00 AM hoy hasta 6:00 AM mañana = mismo día)."""
    shifted = datetime.now(CCS_TZ) - timedelta(hours=config.SESSION_CUTOFF_HOUR_CCS)
    return shifted.strftime("%Y-%m-%d")


@dataclass
class ActivePaperTrade:
    signal: Signal
    attempt: int
    stake: float
    quote: BarrierQuote
    candles_snapshot: List[Candle]
    start_ts: float
    end_ts: float
    ticks: List[Tuple[int, float]] = field(default_factory=list)


class PaperTradingBot:
    def __init__(self):
        self.client = DerivPublicClient()
        self.strategy = StrategyEngine(config.SYMBOLS)
        self.risk = RiskManager(config.RIESGO_DIARIO, config.META_DIARIA)
        self.active_trade: Optional[ActivePaperTrade] = None
        self._opening_trade: bool = False
        self.trade_lock = asyncio.Lock()
        self.session_start = time.time()
        self.stop_event = asyncio.Event()

    async def start(self) -> None:
        today = today_ccs_str()
        try:
            saved = await asyncio.to_thread(get_daily_state, today)
            if saved:
                self.risk.load_from_dict(saved)
                if self.risk.closed:
                    logger.info(
                        "El día %s ya cerró anteriormente (%s | P&L: $%.2f). Saliendo.",
                        today,
                        self.risk.close_reason,
                        self.risk.pnl_daily,
                    )
                    return
                logger.info(
                    "Continuando sesión de %s | P&L: $%.2f | Intento: %d/4 | Stop Piso: $%.2f",
                    today,
                    self.risk.pnl_daily,
                    self.risk.attempt,
                    self.risk.stop_floor,
                )
        except Exception as exc:
            logger.warning("No se pudo leer estado previo (iniciando limpio): %s", exc)

        logger.info(
            "Iniciando Proyecto Deriv Touch (PAPER TRADING) | Riesgo: $%.2f | Meta: $%.2f",
            self.risk.daily_risk,
            self.risk.daily_target,
        )
        self.client.set_tick_callback(self.on_tick)
        await self.client.connect()

        # Cargar velas iniciales y suscribirse a los 10 mercados
        for sym in config.SYMBOLS:
            candles = await self.client.get_candles(sym, config.CANDLE_LOOKBACK)
            self.strategy.load_history(sym, candles)
            await self.client.subscribe_ticks(sym)
            logger.info("Suscrito a %s (%d velas cargadas)", sym, len(candles))
            await asyncio.sleep(0.15)

        # Vigilar expiración de trade activo y límite horario de sesión
        watcher = asyncio.create_task(self._session_watcher())
        await self.stop_event.wait()
        watcher.cancel()

        await self._finalize_day()
        await self.client.close()

    async def _session_watcher(self) -> None:
        max_secs = config.MAX_SESSION_HOURS * 3600
        last_heartbeat = time.time()
        try:
            while not self.stop_event.is_set():
                await asyncio.sleep(1.0)
                now = time.time()

                # Latido informativo cada 15 minutos
                if now - last_heartbeat >= 900:
                    last_heartbeat = now
                    tick_age = int(now - self.client.last_tick_ts)
                    logger.info(
                        "Bot activo escaneando 10 mercados | Ops hoy: %d | P&L Diario: $%.2f | Stop Piso: $%.2f | Ticks: %d (último hace %ds)",
                        self.risk.total_trades,
                        self.risk.pnl_daily,
                        self.risk.stop_floor,
                        self.client.tick_count,
                        tick_age,
                    )

                # Watchdog: si pasan más de 90s sin ningún tick, forzar reconexión WebSocket
                if now - self.client.last_tick_ts > 90:
                    logger.warning("Sin ticks durante >90s. Forzando reconexión WebSocket...")
                    self.client.last_tick_ts = now
                    await self.client.force_reconnect()

                # Si hay operación abierta y expiró el tiempo de 2 minutos sin tocar barrera -> PERDIDA
                if self.active_trade and now >= self.active_trade.end_ts:
                    async with self.trade_lock:
                        if self.active_trade and time.time() >= self.active_trade.end_ts:
                            await self._close_active_trade(won=False)

                # Cierre forzoso a las 6:00 AM CCS (1 hora antes del nuevo día 7:00 AM)
                if not self.active_trade and datetime.now(CCS_TZ).hour == config.SESSION_CUTOFF_HOUR_CCS:
                    if not self.risk.closed:
                        self.risk.closed = True
                        self.risk.close_reason = "FIN_JORNADA_6AM"
                    logger.info("Son las 6:00 AM CCS (1h antes del nuevo día). Cerrando jornada.")
                    self.stop_event.set()

                # Si se superó el límite de duración del bloque (5.5h) y no hay operación abierta -> relevo al siguiente turno
                if not self.active_trade and (now - self.session_start) >= max_secs:
                    logger.info("Fin del bloque de %.1f horas. Guardando estado para el siguiente turno.", config.MAX_SESSION_HOURS)
                    self.stop_event.set()
        except asyncio.CancelledError:
            pass

    async def on_tick(self, symbol: str, price: float, epoch: int) -> None:
        if self.stop_event.is_set():
            return

        # 1. Si hay una operación activa, monitorearla (e ignorar señales de otros mercados)
        if self.active_trade is not None:
            if symbol == self.active_trade.signal.symbol:
                async with self.trade_lock:
                    if self.active_trade is None:
                        return
                    self.active_trade.ticks.append((epoch, price))
                    touched = (
                        price >= self.active_trade.quote.barrier_price
                        if self.active_trade.signal.direction == "UP"
                        else price <= self.active_trade.quote.barrier_price
                    )
                    if touched:
                        await self._close_active_trade(won=True)
                    elif time.time() >= self.active_trade.end_ts:
                        await self._close_active_trade(won=False)
            # Siempre actualizamos velas aunque haya operación abierta
            self.strategy.process_tick(symbol, price, epoch)
            return

        # 2. Procesar tick y evaluar señal
        signal = self.strategy.process_tick(symbol, price, epoch)
        if signal is None or self._opening_trade:
            return

        async with self.trade_lock:
            if self.active_trade is not None or self._opening_trade or self.risk.check_day_status().closed:
                return
            self._opening_trade = True
            try:
                await self._open_paper_trade(signal)
            finally:
                self._opening_trade = False

    async def _open_paper_trade(self, signal: Signal) -> None:
        stake = self.risk.get_next_stake(config.TARGET_NET_PAYOUT)
        if stake is None:
            self.stop_event.set()
            return

        candles = self.strategy.get_candles(signal.symbol)
        recent_range = (
            max(c.high for c in candles) - min(c.low for c in candles)
            if candles else signal.entry_price * 0.002
        )

        quote = await self.client.find_target_barrier(
            symbol=signal.symbol,
            direction=signal.direction,
            entry_price=signal.entry_price,
            stake=stake,
            recent_range=recent_range,
        )
        if quote is None:
            logger.warning("No se obtuvo cotización válida de barrera para %s", signal.symbol)
            return

        # Recalcular stake exacto con el ratio real devuelto por Deriv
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
            candles_snapshot=candles,
            start_ts=now,
            end_ts=now + config.DURATION_SECONDS,
            ticks=[(int(now), signal.entry_price)],
        )
        logger.info(
            "ENTRADA SIMULADA | %s %s | Marubozu %.1fx ATR (%.0f%%) | Intento %d/4 | Stake $%.2f | Entrada %.4f | Barrera %s (%.4f) | Pago %.2fx",
            signal.symbol,
            signal.direction,
            signal.atr_mult,
            signal.body_pct,
            self.risk.attempt,
            stake,
            signal.entry_price,
            quote.barrier_offset,
            quote.barrier_price,
            quote.net_payout_ratio,
        )

    async def _close_active_trade(self, won: bool) -> None:
        trade = self.active_trade
        self.active_trade = None
        if trade is None:
            return

        pnl_trade = self.risk.record_trade_result(
            stake=trade.stake,
            won=won,
            net_payout_ratio=trade.quote.net_payout_ratio,
        )
        result_str = "GANADA" if won else "PERDIDA"
        logger.info(
            "CIERRE SIMULADO | %s %s | %s | P&L Trade: %+.2f | P&L Diario: %+.2f | Stop Piso: %.2f",
            trade.signal.symbol,
            trade.signal.direction,
            result_str,
            pnl_trade,
            self.risk.pnl_daily,
            self.risk.stop_floor,
        )

        # Generar gráfico y enviarlo a Google Sheets / Drive en segundo plano
        img_b64 = await asyncio.to_thread(
            generate_trade_chart_base64,
            trade.signal.symbol,
            trade.signal.direction,
            trade.candles_snapshot,
            trade.signal.ema20,
            trade.signal.entry_price,
            trade.quote.barrier_price,
            trade.ticks,
            won,
            trade.attempt,
            trade.stake,
            pnl_trade,
            trade.signal.atr_mult,
            trade.signal.body_pct,
        )
        ts_str = now_ccs_str()
        img_name = f"{today_ccs_str()}_{trade.signal.symbol}_{trade.signal.direction}_{result_str}.png"

        try:
            resp = await asyncio.wait_for(
                asyncio.to_thread(
                    send_trade_to_sheets,
                    {
                        "timestamp": ts_str,
                        "symbol": trade.signal.symbol,
                        "direction": f"TOUCH {trade.signal.direction}",
                        "attempt": trade.attempt,
                        "stake": trade.stake,
                        "barrier": f"{trade.quote.barrier_offset} ({trade.quote.barrier_price:.4f})",
                        "result": result_str,
                        "pnl_trade": pnl_trade,
                        "pnl_daily": self.risk.pnl_daily,
                        "image_base64": img_b64,
                        "image_name": img_name,
                    },
                ),
                timeout=35.0,
            )
            logger.info("Registrado en Google Sheets: %s", resp)
        except Exception as exc:
            logger.error("Error enviando trade a Google Sheets: %s", exc)

        try:
            await asyncio.wait_for(
                asyncio.to_thread(save_daily_state, today_ccs_str(), self.risk.to_dict()),
                timeout=25.0,
            )
        except Exception as exc:
            logger.error("Error guardando estado diario: %s", exc)

        status = self.risk.check_day_status()
        if status.closed:
            logger.info("Día cerrado automáticamente: %s", status.reason)
            self.stop_event.set()

    async def _finalize_day(self) -> None:
        today = today_ccs_str()
        is_cutoff = datetime.now(CCS_TZ).hour == config.SESSION_CUTOFF_HOUR_CCS

        if not self.risk.closed and is_cutoff:
            self.risk.closed = True
            self.risk.close_reason = "FIN_JORNADA_6AM"

        try:
            await asyncio.to_thread(save_daily_state, today, self.risk.to_dict())
        except Exception as exc:
            logger.error("Error guardando estado final: %s", exc)

        if not self.risk.closed:
            logger.info(
                "Turno finalizado (día sigue abierto para el siguiente relevo) | Ops: %d | P&L: $%.2f",
                self.risk.total_trades,
                self.risk.pnl_daily,
            )
            return

        reason = self.risk.close_reason or "FIN_SESION"
        logger.info(
            "Resumen Diario | Ops: %d (G:%d / P:%d) | P&L Final: $%.2f | Motivo: %s",
            self.risk.total_trades,
            self.risk.wins,
            self.risk.losses,
            self.risk.pnl_daily,
            reason,
        )
        try:
            resp = await asyncio.to_thread(
                send_daily_summary_to_sheets,
                {
                    "date": today,
                    "daily_risk": self.risk.daily_risk,
                    "daily_target": self.risk.daily_target,
                    "total_trades": self.risk.total_trades,
                    "wins": self.risk.wins,
                    "losses": self.risk.losses,
                    "final_pnl": self.risk.pnl_daily,
                    "close_reason": reason,
                },
            )
            logger.info("Resumen diario enviado a Google Sheets: %s", resp)
        except Exception as exc:
            logger.error("Error enviando resumen diario: %s", exc)


if __name__ == "__main__":
    asyncio.run(PaperTradingBot().start())
