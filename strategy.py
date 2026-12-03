from dataclasses import dataclass
from typing import Dict, List, Optional
import time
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
    level_price: float
    touches: int
    timestamp: float


class SymbolMarketState:
    def __init__(self, symbol: str):
        self.symbol = symbol
        self.candles: List[Candle] = []
        self.last_price: Optional[float] = None
        self.last_epoch: Optional[int] = None
        self.floor_level: Optional[float] = None
        self.floor_touches: int = 0
        self.ceiling_level: Optional[float] = None
        self.ceiling_touches: int = 0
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
        self._recalculate_levels()

    def _recalculate_levels(self) -> None:
        # Solo usamos velas ya cerradas (excluimos la vela en formación)
        closed = self.candles[:-1] if len(self.candles) > 1 else self.candles
        if len(closed) < 10:
            self.floor_level = None
            self.ceiling_level = None
            return

        lows = [c.low for c in closed]
        highs = [c.high for c in closed]
        min_low = min(lows)
        max_high = max(highs)
        price_range = max_high - min_low
        if price_range <= 0:
            return

        tol = price_range * config.ZONE_TOLERANCE_RATIO
        low_band_limit = min_low + price_range * config.EXTREME_BAND_RATIO
        high_band_limit = max_high - price_range * config.EXTREME_BAND_RATIO

        # Buscar pivotes/mechas de piso en la zona extrema inferior
        pivot_lows = []
        for i in range(1, len(closed) - 1):
            c = closed[i]
            if c.low <= low_band_limit and c.low <= closed[i - 1].low and c.low <= closed[i + 1].low:
                pivot_lows.append(c.low)

        best_floor = None
        best_floor_touches = 0
        for lvl in pivot_lows:
            touches = sum(1 for c in closed if abs(c.low - lvl) <= tol)
            if touches >= config.MIN_ZONE_TOUCHES and (
                touches > best_floor_touches or (touches == best_floor_touches and (best_floor is None or lvl < best_floor))
            ):
                best_floor = lvl
                best_floor_touches = touches

        # Buscar pivotes/mechas de techo en la zona extrema superior
        pivot_highs = []
        for i in range(1, len(closed) - 1):
            c = closed[i]
            if c.high >= high_band_limit and c.high >= closed[i - 1].high and c.high >= closed[i + 1].high:
                pivot_highs.append(c.high)

        best_ceiling = None
        best_ceiling_touches = 0
        for lvl in pivot_highs:
            touches = sum(1 for c in closed if abs(c.high - lvl) <= tol)
            if touches >= config.MIN_ZONE_TOUCHES and (
                touches > best_ceiling_touches or (touches == best_ceiling_touches and (best_ceiling is None or lvl > best_ceiling))
            ):
                best_ceiling = lvl
                best_ceiling_touches = touches

        self.floor_level = best_floor
        self.floor_touches = best_floor_touches
        self.ceiling_level = best_ceiling
        self.ceiling_touches = best_ceiling_touches

    def on_tick(self, price: float, epoch: int) -> Optional[Signal]:
        prev_price = self.last_price
        self.last_price = price
        self.last_epoch = epoch

        # Actualizar o abrir nueva vela de 1m
        bucket = (epoch // config.CANDLE_GRANULARITY) * config.CANDLE_GRANULARITY
        if not self.candles or bucket > self.candles[-1].epoch:
            self.candles.append(Candle(bucket, price, price, price, price))
            if len(self.candles) > config.CANDLE_LOOKBACK:
                self.candles = self.candles[-config.CANDLE_LOOKBACK:]
            self._recalculate_levels()
        else:
            cur = self.candles[-1]
            cur.high = max(cur.high, price)
            cur.low = min(cur.low, price)
            cur.close = price

        if prev_price is None or time.time() < self.cooldown_until:
            return None

        # Disparo instantáneo por tick (sin esperar cierre de vela)
        if self.floor_level is not None and prev_price > self.floor_level >= price:
            self.cooldown_until = time.time() + config.LEVEL_COOLDOWN_SECONDS
            return Signal(
                symbol=self.symbol,
                direction="UP",
                entry_price=price,
                level_price=self.floor_level,
                touches=self.floor_touches,
                timestamp=time.time(),
            )

        if self.ceiling_level is not None and prev_price < self.ceiling_level <= price:
            self.cooldown_until = time.time() + config.LEVEL_COOLDOWN_SECONDS
            return Signal(
                symbol=self.symbol,
                direction="DOWN",
                entry_price=price,
                level_price=self.ceiling_level,
                touches=self.ceiling_touches,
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
