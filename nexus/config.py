"""Central configuration. Every value is traced to the PyroNet Adaptive report
(section numbers in comments) or marked [SIM] when it is a simulation choice."""

# ---- Site layout [SIM]: world is 600 m (x, east) by 500 m (y, north) ----------
WORLD_W, WORLD_H = 600.0, 500.0
NODE_LAYOUT = {
    # id: (x, y, clock offset in seconds [SIM: shows gateway time is the reference, 5.5])
    1: (200.0, 380.0, 0.0),
    2: (400.0, 380.0, 37.0),
    3: (400.0, 180.0, -12.0),
}
GATEWAY_POS = (470.0, 70.0)
VILLAGE_POS = (480.0, 90.0)
VILLAGE_NAME = "Aïn Draham-Est (demo village)"
NEIGHBOUR_FACTOR = 1.5          # 4.3: neighbours within 1.5 x nominal spacing
NOMINAL_SPACING = 200.0         # 4.3

# ---- Node sampling modes (5.3) -------------------------------------------------
MODE_NORMAL, MODE_VIGILANCE, MODE_FIRE = 0, 1, 2
MODE_NAMES = {0: "Normal", 1: "Vigilance", 2: "Fire"}
NORMAL_PERIOD = 60.0            # 5.3: "every 1 to 5 min"
NORMAL_HEARTBEAT = 300.0        # 4.4: heartbeat 5 min
VIGILANCE_PERIOD = 30.0         # 5.3
FIRE_PERIOD = 10.0              # 5.3
RX_SLOT_PERIOD = 30.0           # 5.3: fixed receive-window schedule (Phase 2 strategy)
VIGILANCE_HOLD = 600.0          # [SIM] neighbour stays in Vigilance this long without anomaly
LOW_BATT_PCT = 20.0             # 6.2 low-battery mode
ALERT_RETRIES = 3               # 4.4: at most three retransmissions
ACK_TIMEOUT = 2.5               # [SIM]

# ---- Score (5.2) ------------------------------------------------------------------
PTS_TEMP, PTS_SMOKE, PTS_CO, PTS_RISE = 20, 25, 20, 15
PTS_NEIGHBOUR = 20
FLAME_BONUS = 10                # "confirming bonus only" (value is a [SIM] choice)
NODE_SCORE_CAP = 79
LVL_VIGILANCE, LVL_ALERT, LVL_CONFIRMED = 30, 60, 80
# Detection thresholds on baseline-corrected values [SIM, "must be calibrated" per 5.2]
TH_TEMP_DELTA = 4.0             # deg C above baseline
TH_PM25_DELTA = 35.0            # ug/m3 above baseline
TH_CO_DELTA = 5.0               # ppm above baseline
TH_RISE_30S = 2.5               # deg C per 30 s

# ---- Energy (4.5) -----------------------------------------------------------------
BATT_CAPACITY_MAH = 2 * 3000 * 0.8     # 2 x 18650, 80 % usable
I_ACTIVE_MA = 100.0
ACTIVE_CYCLE_S = 15.0
I_SLEEP_MA = 1.0
I_TX_MA = 120.0
I_RX_MA = 12.0                  # [SIM] SX1276 RX current
SOLAR_PANEL_W = 3.0
SOLAR_EFFICIENCY = 0.60
BATT_VOLTAGE = 3.7

# ---- Radio (4.3, 4.4) --------------------------------------------------------------
LORA_BW = 125e3
LORA_SF = 7
LORA_CR = 1                     # 4/5
LORA_PREAMBLE = 8
DUTY_CYCLE_LIMIT = 0.01         # 4.4 (to be confirmed for Tunisia)
DUTY_WINDOW = 3600.0
RADIO_RANGE_DESIGN = 1000.0     # 4.3: design for < 1 km node-gateway
TX_POWER_DBM = 14
PATH_LOSS_EXP = 3.2             # [SIM] dense vegetation
CAPTURE_DB = 6.0                # [SIM] LoRa capture effect

# ---- Gateway decision engine (5.6) -----------------------------------------------------
CONFIRM_WINDOW = 120.0          # 5.6 says initial 60 s "to be tested"; see README
CONFIRM_QUORUM = 2              # distinct nodes with compatible anomaly (see README)
SET_MODE_MIN_GAP = 60.0         # rate limit per node (6.2)
SET_MODE_MAX_PER_HOUR = 20
SILENT_FACTOR = 2.2             # silent after 2.2 x heartbeat
STALE_LIMIT = 300.0             # reports older/younger than this vs gateway clock: flagged
INCIDENT_EXPIRE = 300.0         # [SIM] unconfirmed candidate expires if origin normal this long
INCIDENT_CLEAR = 600.0

# ---- Central / connectivity ------------------------------------------------------------
SYNC_PERIOD = 5.0
LATENCY_INTERNET = 0.4
ACK_LOSS_PROB = 0.15            # [SIM] lost sync acks -> gateway re-sends -> central de-duplicates
SMS_LATENCY = (4.0, 18.0)       # [SIM]

# ---- Spread model [SIM, exploratory, 5.6] ---------------------------------------------------
CA_CELL = 20.0
ROS_BASE = 0.05                 # m/s
ROS_WIND_GAIN = 0.55            # per m/s along wind

# ---- Keys: per-node keys provisioned at installation (8) --------------------------------------
NODE_KEYS = {i: bytes([0x4E, 0x58, i, 0x55, 0x53, 0x21, 7 * i, 0x99]) for i in NODE_LAYOUT}

START_CLOCK = 14 * 3600 + 30 * 60   # simulation starts at 14:30:00 (as in worked example 5.7)
