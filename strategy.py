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
    level_price: float  # Banda de Bollinger tocada (inferior o superior)
    rsi: float
    timestamp: float


def compute_rsi(closes: List[float], period: int = config.RSI_PERIOD) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    diffs = np.diff(np.array(closes[-(period + 15):], dtype=float))
    gains = np.where(diffs > 0, diffs, 0.0)
    losses = np.where(diffs < 0, -diffs, 0.0)

    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + float(gains[i])) / period
        avg_loss = (avg_loss * (period - 1) + float(losses[i])) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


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

    def on_tick(self, price: float, epoch: int) -> Optional[Signal]:
        self.last_price = price
        self.last_epoch = epoch

        # Actualizar o abrir nueva vela de 1m
        bucket = (epoch // config.CANDLE_GRANULARITY) * config.CANDLE_GRANULARITY
        if not self.candles or bucket > self.candles[-1].epoch:
            self.candles.append(Candle(bucket, price, price, price, price))
            if len(self.candles) > config.CANDLE_LOOKBACK:
                self.candles = self.candles[-config.CANDLE_LOOKBACK:]
        else:
            cur = self.candles[-1]
            cur.high = max(cur.high, price)
            cur.low = min(cur.low, price)
            cur.close = price

        if time.time() < self.cooldown_until:
            return None

        # Necesitamos al menos BB_PERIOD velas para calcular Bollinger y RSI
        if len(self.candles) < max(config.BB_PERIOD, config.RSI_PERIOD + 2):
            return None

        closes = [c.close for c in self.candles]
        window = np.array(closes[-config.BB_PERIOD:], dtype=float)
        mid = float(np.mean(window))
        std = float(np.std(window, ddof=0))
        if std <= 0:
            return None

        upper_band = mid + config.BB_STD_DEV * std
        lower_band = mid - config.BB_STD_DEV * std

        rsi = compute_rsi(closes, config.RSI_PERIOD)
        if rsi is None:
            return None

        # Disparo instantáneo por tick en extremos matemáticos:
        # 1. Tick toca/rompe Banda Inferior + RSI <= 25 -> Touch ARRIBA (+barrera)
        if price <= lower_band and rsi <= config.RSI_OVERSOLD:
            self.cooldown_until = time.time() + config.LEVEL_COOLDOWN_SECONDS
            return Signal(
                symbol=self.symbol,
                direction="UP",
                entry_price=price,
                level_price=lower_band,
                rsi=round(rsi, 1),
                timestamp=time.time(),
            )

        # 2. Tick toca/rompe Banda Superior + RSI >= 75 -> Touch ABAJO (-barrera)
        if price >= upper_band and rsi >= config.RSI_OVERBOUGHT:
            self.cooldown_until = time.time() + config.LEVEL_COOLDOWN_SECONDS
            return Signal(
                symbol=self.symbol,
                direction="DOWN",
                entry_price=price,
                level_price=upper_band,
                rsi=round(rsi, 1),
                timestamp=time.time(),
            )

        return None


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
