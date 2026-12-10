"""LoRa physical-layer helpers and the compact authenticated packet (report 4.4, 8)."""
import hmac
import hashlib
import math
import struct

from . import config as C

# node_id, seq, ts, temp x100, RH %, PM2.5 x10, CO x10, score, byte A, evidence, battery %
_FMT = ">BHIhBHHBBBB"
PAYLOAD_LEN = struct.calcsize(_FMT)     # 18 bytes
MAC_LEN = 4
PACKET_LEN = PAYLOAD_LEN + MAC_LEN      # 22 bytes with authentication

EV_TEMP, EV_SMOKE, EV_CO, EV_RISE, EV_FLAME = 1, 2, 4, 8, 16


def airtime(n_bytes, sf=C.LORA_SF, bw=C.LORA_BW, cr=C.LORA_CR, preamble=C.LORA_PREAMBLE):
    """Semtech SX127x time-on-air formula, explicit header, CRC on."""
    tsym = (2 ** sf) / bw
    de = 1 if tsym > 0.016 else 0
    num = 8 * n_bytes - 4 * sf + 28 + 16
    n_payload = 8 + max(math.ceil(num / (4 * (sf - 2 * de))) * (cr + 4), 0)
    return (preamble + 4.25) * tsym + n_payload * tsym


def rssi_dbm(dist_m):
    d = max(dist_m, 1.0)
    return C.TX_POWER_DBM - (31.0 + 10 * C.PATH_LOSS_EXP * math.log10(d))


def sensitivity_dbm(sf=C.LORA_SF):
    return {7: -123.0, 8: -126.0, 9: -129.0, 10: -132.0, 11: -134.5, 12: -137.0}[sf]


def packet_error_rate(dist_m, sf=C.LORA_SF, extra_loss_db=0.0):
    """Logistic PER around the link margin. ~0 inside design range, ~1 beyond sensitivity."""
    margin = rssi_dbm(dist_m) - extra_loss_db - sensitivity_dbm(sf)
    return 1.0 / (1.0 + math.exp(1.2 * (margin - 2.0)))


def _mac(key, payload):
    return hmac.new(key, payload, hashlib.sha256).digest()[:MAC_LEN]


def encode(key, node_id, seq, ts, temp, rh, pm25, co, score, level, mode, degraded, alert, evidence, batt_pct):
    a = (level & 3) | ((mode & 3) << 2) | ((1 if degraded else 0) << 4) | ((1 if alert else 0) << 5)
    payload = struct.pack(
        _FMT, node_id, seq & 0xFFFF, int(ts) & 0xFFFFFFFF,
        -32768 if temp is None else int(round(max(-327, min(327, temp)) * 100)),
        int(max(0, min(100, round(rh)))),
        0xFFFF if pm25 is None else int(max(0, min(6553, pm25 * 10))),     # 0xFFFF = invalid, never "looks normal"
        0xFFFF if co is None else int(max(0, min(6553, co * 10))), int(max(0, min(255, score))), a,
        evidence & 0xFF, int(max(0, min(100, round(batt_pct)))))
    return payload + _mac(key, payload)


def decode(raw, keys):
    """Return (dict, None) or (None, reason). Authenticates with the per-node key."""
    if len(raw) != PACKET_LEN:
        return None, "bad length"
    payload, mac = raw[:PAYLOAD_LEN], raw[PAYLOAD_LEN:]
    node_id = payload[0]
    key = keys.get(node_id)
    if key is None:
        return None, "unknown node"
    if not hmac.compare_digest(mac, _mac(key, payload)):
        return None, "bad MAC"
    nid, seq, ts, t100, rh, pm10, co10, score, a, ev, batt = struct.unpack(_FMT, payload)
    return {
        "node": nid, "seq": seq, "ts": ts, "temp": None if t100 == -32768 else t100 / 100.0, "rh": rh,
        "pm25": None if pm10 == 0xFFFF else pm10 / 10.0, "co": None if co10 == 0xFFFF else co10 / 10.0, "score": score, "level": a & 3, "mode": (a >> 2) & 3,
        "degraded": bool(a & 16), "alert": bool(a & 32), "evidence": ev, "batt": batt,
    }, None


# ---- Downlink (gateway -> node): SET_MODE command and alert ACK ------------------------
DL_SET_MODE, DL_ACK = 1, 2
_DL_FMT = ">BBBB"
DL_LEN = struct.calcsize(_DL_FMT) + MAC_LEN     # 8 bytes


def dl_encode(key, typ, node_id, cmd_id, arg):
    payload = struct.pack(_DL_FMT, typ, node_id, cmd_id & 0xFF, arg & 0xFF)
    return payload + _mac(key, payload)


def dl_decode(raw, key):
    if len(raw) != DL_LEN:
        return None
    payload, mac = raw[:4], raw[4:]
    if not hmac.compare_digest(mac, _mac(key, payload)):
        return None
    typ, nid, cmd_id, arg = struct.unpack(_DL_FMT, payload)
    return {"type": typ, "node": nid, "cmd_id": cmd_id, "arg": arg}
