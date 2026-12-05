from dataclasses import dataclass
from typing import Dict, List, Optional
import time
import numpy as np
import config


@dataclass
class Candle:
    epoch: int
    open: float
    high: float
    low: float
    close: float


@dataclass
class Signal:
    symbol: str
    direction: str      # "UP" (+barrera) o "DOWN" (-barrera)
    entry_price: float
    ema20: float
    atr_mult: float
    body_pct: float
    timestamp: float


def compute_ema(values: np.ndarray, period: int) -> np.ndarray:
    out = np.full(len(values), np.nan)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    out[period - 1] = float(np.mean(values[:period]))
    for i in range(period, len(values)):
        out[i] = alpha * float(values[i]) + (1.0 - alpha) * out[i - 1]
    return out


def compute_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int) -> Optional[float]:
    n = len(closes)
    if n <= period:
        return None
    tr = np.zeros(n)
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    atr = float(np.mean(tr[:period]))
    for i in range(period, n):
        atr = (atr * (period - 1) + float(tr[i])) / period
    return atr


class SymbolMarketState:
    def __init__(self, symbol: str):
        self.symbol = symbol
        self.candles: List[Candle] = []
        self.last_price: Optional[float] = None
        self.last_epoch: Optional[int] = None
        self.cooldown_until: float = 0.0

    def load_history(self, raw_candles: List[dict]) -> None:
        self.candles = [
            Candle(
                epoch=int(c["epoch"]),
                open=float(c["open"]),
                high=float(c["high"]),
                low=float(c["low"]),
                close=float(c["close"]),
            )
            for c in raw_candles
        ][-config.CANDLE_LOOKBACK:]
        if self.candles:
            self.last_price = self.candles[-1].close
            self.last_epoch = self.candles[-1].epoch

    def _evaluate_closed_marubozu(self, entry_price: float) -> Optional[Signal]:
        # Velas cerradas = todas menos la vela nueva que acaba de abrir
        closed = self.candles[:-1]
        if len(closed) < max(config.EMA_PERIOD, config.ATR_PERIOD) + 2:
            return None

        highs = np.array([c.high for c in closed], dtype=float)
        lows = np.array([c.low for c in closed], dtype=float)
        closes = np.array([c.close for c in closed], dtype=float)

        atr = compute_atr(highs, lows, closes, config.ATR_PERIOD)
        ema_arr = compute_ema(closes, config.EMA_PERIOD)
        ema20 = float(ema_arr[-1])
        if atr is None or atr <= 0 or np.isnan(ema20):
            return None

        last_c = closed[-1]
        rng = last_c.high - last_c.low
        if rng <= 0:
            return None

        body = abs(last_c.close - last_c.open)
        atr_mult = rng / atr
        body_ratio = body / rng

        if atr_mult < config.MARUBOZU_ATR_MULT or body_ratio < config.MARUBOZU_BODY_RATIO:
            return None

        # Continuación Marubozu + filtro EMA(20)
        if last_c.close > last_c.open and last_c.close > ema20:
            self.cooldown_until = time.time() + config.LEVEL_COOLDOWN_SECONDS
            return Signal(
                symbol=self.symbol,
                direction="UP",
                entry_price=entry_price,
                ema20=ema20,
                atr_mult=round(atr_mult, 2),
                body_pct=round(body_ratio * 100.0, 1),
                timestamp=time.time(),
            )

        if last_c.close < last_c.open and last_c.close < ema20:
            self.cooldown_until = time.time() + config.LEVEL_COOLDOWN_SECONDS
            return Signal(
                symbol=self.symbol,
                direction="DOWN",
                entry_price=entry_price,
                ema20=ema20,
                atr_mult=round(atr_mult, 2),
                body_pct=round(body_ratio * 100.0, 1),
                timestamp=time.time(),
            )

        return None

    def on_tick(self, price: float, epoch: int) -> Optional[Signal]:
        self.last_price = price
        self.last_epoch = epoch

        bucket = (epoch // config.CANDLE_GRANULARITY) * config.CANDLE_GRANULARITY
        new_candle_opened = False

        if not self.candles or bucket > self.candles[-1].epoch:
            if self.candles:
                new_candle_opened = True
            self.candles.append(Candle(bucket, price, price, price, price))
            if len(self.candles) > config.CANDLE_LOOKBACK:
                self.candles = self.candles[-config.CANDLE_LOOKBACK:]
        else:
            cur = self.candles[-1]
            cur.high = max(cur.high, price)
            cur.low = min(cur.low, price)
            cur.close = price

        if not new_candle_opened or time.time() < self.cooldown_until:
            return None

        return self._evaluate_closed_marubozu(entry_price=price)


class StrategyEngine:
    def __init__(self, symbols: List[str]):
        self.markets: Dict[str, SymbolMarketState] = {s: SymbolMarketState(s) for s in symbols}

    def load_history(self, symbol: str, raw_candles: List[dict]) -> None:
        if symbol in self.markets:
            self.markets[symbol].load_history(raw_candles)

    def process_tick(self, symbol: str, price: float, epoch: int) -> Optional[Signal]:
        state = self.markets.get(symbol)
        if not state:
            return None
        return state.on_tick(price, epoch)

    def get_candles(self, symbol: str) -> List[Candle]:
        return list(self.markets[symbol].candles) if symbol in self.markets else []
