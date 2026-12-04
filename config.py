import os

# --- Conexión Deriv (API pública v1) ---
DERIV_WS_URL = "wss://api.derivws.com/trading/v1/options/ws/public"

# --- 10 índices sintéticos de Deriv ---
SYMBOLS = [
    "R_10", "R_25", "R_50", "R_75", "R_100",
    "1HZ10V", "1HZ25V", "1HZ50V", "1HZ75V", "1HZ100V",
]

# --- Parámetros del contrato Touch ---
CONTRACT_TYPE = "ONETOUCH"
DURATION_MINUTES = 2
DURATION_SECONDS = DURATION_MINUTES * 60
TARGET_NET_PAYOUT = 1.60       # Pago neto objetivo 1.6:1 (payout total = 2.6x stake)
PAYOUT_TOLERANCE = 0.08        # Tolerancia aceptable alrededor de 1.60x
MIN_STAKE = 0.35               # Stake mínimo permitido por Deriv

# --- Gestión de riesgo diaria (editables por variables de entorno) ---
RIESGO_DIARIO = float(os.getenv("RIESGO_DIARIO", "50.0"))
META_DIARIA = float(os.getenv("META_DIARIA", str(RIESGO_DIARIO)))

# Escalera de 4 intentos break-even (suma exacta = 1.0000)
LADDER_WEIGHTS = [0.2330, 0.1456, 0.2366, 0.3848]

# Trailing Stop diario: (porcentaje_de_meta_alcanzado, nuevo_piso_como_porcentaje_de_meta)
TRAILING_LEVELS = [
    (0.60, 0.00),  # Al +60% de la meta -> stop sube a $0 (break-even)
    (0.80, 0.50),  # Al +80% de la meta -> stop sube a +50% de la meta
]

# --- Estrategia matemática: Bandas de Bollinger Extremas + RSI ---
CANDLE_GRANULARITY = 60        # Velas de 1 minuto (60s)
CANDLE_LOOKBACK = 60           # Velas recientes para calcular indicadores con precisión
BB_PERIOD = 20                 # Periodo de Bandas de Bollinger
BB_STD_DEV = 2.5               # Desviación estándar extrema (2.5σ)
RSI_PERIOD = 14                # Periodo del RSI
RSI_OVERSOLD = 25.0            # RSI <= 25 + Banda Inferior -> Touch ARRIBA
RSI_OVERBOUGHT = 75.0          # RSI >= 75 + Banda Superior -> Touch ABAJO
LEVEL_COOLDOWN_SECONDS = 120   # Enfriamiento por símbolo tras operar

# --- Horario y límites de sesión ---
CARACAS_UTC_OFFSET = -4        # UTC-4 (Venezuela)
MAX_SESSION_HOURS = float(os.getenv("MAX_SESSION_HOURS", "5.5"))  # Límite seguro para GitHub Actions (máx 6h)

# --- Reporte a Google Sheets / Drive (Apps Script vía variables de entorno / GitHub Secrets) ---
APPS_SCRIPT_URL = os.getenv("APPS_SCRIPT_URL", "")
APPS_SCRIPT_SECRET = os.getenv("APPS_SCRIPT_SECRET", "")
