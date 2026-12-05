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
TARGET_NET_PAYOUT = 1.60       # Pago neto objetivo 1.6:1
PAYOUT_TOLERANCE = 0.08        # Tolerancia aceptable alrededor de 1.60x
MIN_STAKE = 0.35               # Stake mínimo permitido por Deriv

# --- Gestión de riesgo diaria (editables por variables de entorno / GitHub Variables) ---
RIESGO_DIARIO = float(os.getenv("RIESGO_DIARIO", "50.0"))
META_DIARIA = float(os.getenv("META_DIARIA", str(RIESGO_DIARIO)))

# Escalera de 4 intentos break-even (suma exacta = 1.0000)
LADDER_WEIGHTS = [0.2330, 0.1456, 0.2366, 0.3848]

# Trailing Stop Progresivo sin techo fijo:
# (porcentaje_meta_alcanzado, nuevo_piso_protegido_como_porcentaje_meta)
TRAILING_LEVELS = [
    (0.60, 0.00),  # +60% (+$30) -> piso sube a $0 (BE)
    (0.80, 0.50),  # +80% (+$40) -> piso sube a +50% (+$25)
    (1.00, 0.75),  # +100% (+$50) -> piso sube a +75% (+$37.50) y sigue corriendo
]
# A partir de +100%, cada +50% extra (+$25) sube el piso +40% (+$20)
TRAILING_EXTRA_STEP_TRIGGER = 0.50
TRAILING_EXTRA_STEP_LOCK = 0.40

# --- Estrategia ganadora del Laboratorio: Vela Marubozu (>1.8 ATR) + EMA(20) ---
CANDLE_GRANULARITY = 60        # Velas de 1 minuto (60s)
CANDLE_LOOKBACK = 60           # Velas recientes para ATR(14) y EMA(20)
ATR_PERIOD = 14
EMA_PERIOD = 20
MARUBOZU_ATR_MULT = 1.8        # Rango de la vela >= 1.8x ATR
MARUBOZU_BODY_RATIO = 0.75     # Cuerpo >= 75% del rango total de la vela
LEVEL_COOLDOWN_SECONDS = 120   # Enfriamiento por símbolo tras operar

# --- Horario y límites de sesión ---
CARACAS_UTC_OFFSET = -4        # UTC-4 (Venezuela)
SESSION_CUTOFF_HOUR_CCS = 6    # Cierre forzoso a las 6:00 AM CCS (1h antes del nuevo día 7:00 AM)
MAX_SESSION_HOURS = float(os.getenv("MAX_SESSION_HOURS", "5.5"))

# --- Reporte a Google Sheets / Drive (Apps Script vía GitHub Secrets) ---
APPS_SCRIPT_URL = os.getenv("APPS_SCRIPT_URL", "")
APPS_SCRIPT_SECRET = os.getenv("APPS_SCRIPT_SECRET", "")
