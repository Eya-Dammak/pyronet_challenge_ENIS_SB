"""Ground truth of the simulated forest: wind, fires, false-alarm sources, and
what each sensor would read (the "physics" behind the field nodes).

This is a deliberately simple, explainable model, NOT a validated smoke-dispersion
or fire-behaviour model (the report says as much in 5.6)."""
import math

from . import config as C


def wind_to_vector(wind_from_deg):
    """Unit vector the wind blows TOWARD. x east, y north; bearing clockwise from north."""
    b = math.radians((wind_from_deg + 180.0) % 360.0)
    return math.sin(b), math.cos(b)


def bearing_deg(dx, dy):
    return (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0


COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def compass(deg):
    return COMPASS[int((deg % 360) / 22.5 + 0.5) % 16]


class World:
    def __init__(self):
        self.wind_from = 315.0      # NW wind, blowing toward SE
        self.wind_speed = 5.0       # m/s
        self.humidity = 35.0
        self.fires = []             # dicts: x, y, t0, out (None or time extinguished)
        self.sources = []           # false-alarm sources: node, kind, t0, t1
        self.cloudy = False

    # ---- controls ---------------------------------------------------------
    def ignite(self, x, y, t):
        self.fires.append({"x": float(x), "y": float(y), "t0": float(t), "out": None})

    def extinguish(self, t):
        for f in self.fires:
            if f["out"] is None:
                f["out"] = t

    def add_source(self, node, kind, t, duration):
        self.sources.append({"node": int(node), "kind": kind, "t0": t, "t1": t + duration})

    # ---- helpers ------------------------------------------------------------
    @staticmethod
    def fire_intensity(f, t):
        """0..3. Grows over 6 min, decays 60 s after extinguishing."""
        if t < f["t0"]:
            return 0.0
        i = min(3.0, (t - f["t0"]) / 120.0)
        if f["out"] is not None and t > f["out"]:
            i_out = min(3.0, (f["out"] - f["t0"]) / 120.0)
            i = max(0.0, i_out * (1.0 - (t - f["out"]) / 60.0))
        return i

    def active_fire(self, t):
        for f in self.fires:
            if self.fire_intensity(f, t) > 0.0:
                return f
        return None

    def _fire_effects(self, x, y, t):
        wx, wy = wind_to_vector(self.wind_from)
        u = self.wind_speed
        temp = smoke = co = 0.0
        flame = False
        for f in self.fires:
            vx, vy = x - f["x"], y - f["y"]
            d = max(math.hypot(vx, vy), 1.0)
            along = vx * wx + vy * wy
            cross = abs(vx * wy - vy * wx)
            cosphi = along / d
            speed = 0.8 + u * max(0.0, cosphi)
            tau = d / speed
            i_delayed = self.fire_intensity(f, t - tau)
            i_now = self.fire_intensity(f, t)
            iso = 0.5 * math.exp(-d / 100.0)
            plume = 0.0
            if along > -30.0:
                sigma = 40.0 + 0.3 * max(along, 0.0)
                plume = 0.5 * math.exp(-(cross ** 2) / (2 * sigma ** 2)) * math.exp(-max(along, 0.0) / 250.0)
            shape = iso + plume
            smoke += 900.0 * i_delayed * shape
            co += 70.0 * i_delayed * shape
            temp += 15.0 * i_now * math.exp(-d / 70.0)
            if d < 20.0 and i_now > 0.2:
                flame = True
        return temp, smoke, co, flame

    def _source_effects(self, node, t):
        temp = smoke = co = dsun = 0.0
        for s in self.sources:
            if s["node"] != node or t < s["t0"]:
                continue
            ramp = min(1.0, (t - s["t0"]) / 20.0)
            decay = 1.0 if t <= s["t1"] else max(0.0, 1.0 - (t - s["t1"]) / 60.0)
            k = ramp * decay
            if s["kind"] == "barbecue":
                smoke += 700.0 * k
                co += 22.0 * k
                temp += 6.0 * k
            elif s["kind"] == "sun":
                temp += 9.0 * k
                dsun += k
            elif s["kind"] == "dust":
                smoke += 450.0 * k
        return temp, smoke, co, dsun

    def ambient_temp(self, clock_s):
        return 32.0 + 3.0 * math.sin(2 * math.pi * (clock_s - 9 * 3600.0) / 86400.0)

    # ---- the sensors ---------------------------------------------------------------
    def sense(self, node, x, y, t, clock_s, rng):
        ft, fs, fc, flame = self._fire_effects(x, y, t)
        st, ss, sc, dsun = self._source_effects(node, t)
        temp = self.ambient_temp(clock_s) + ft + st + rng.gauss(0, 0.15)
        rh = max(5.0, self.humidity - 0.4 * (ft + st) - 3.0 * dsun + rng.gauss(0, 0.6))
        pm25 = 12.0 + fs + ss + abs(rng.gauss(0, 1.2))
        co = 0.4 + fc + sc + abs(rng.gauss(0, 0.12))
        return {"temp": temp, "rh": rh, "pm25": pm25, "co": co, "flame": flame}

    def weather_station(self, rng):
        return {
            "wind_from": (self.wind_from + rng.gauss(0, 4.0)) % 360.0,
            "wind_speed": max(0.0, self.wind_speed + rng.gauss(0, 0.4)),
            "rh": max(5.0, self.humidity + rng.gauss(0, 1.0)),
        }

    def solar_factor(self, clock_s):
        """0..1 of rated output; zero at night, reduced when cloudy."""
        h = (clock_s % 86400.0) / 3600.0
        if h < 6.5 or h > 19.0:
            return 0.0
        f = math.sin(math.pi * (h - 6.5) / 12.5)
        return f * (0.15 if self.cloudy else 1.0)

    def to_dict(self):
        """Full ground truth, sent to remote node agents so they can compute what their own sensors would read."""
        return {"wind_from": self.wind_from, "wind_speed": self.wind_speed, "humidity": self.humidity, "cloudy": self.cloudy,
                "fires": [dict(f) for f in self.fires], "sources": [dict(s) for s in self.sources]}

    def load_dict(self, d):
        self.wind_from, self.wind_speed = d["wind_from"], d["wind_speed"]
        self.humidity, self.cloudy = d["humidity"], d["cloudy"]
        self.fires, self.sources = d["fires"], d["sources"]

    def snapshot(self, t):
        return {
            "wind_from": self.wind_from, "wind_speed": self.wind_speed, "humidity": self.humidity,
            "cloudy": self.cloudy,
            "fires": [{"x": f["x"], "y": f["y"], "t0": f["t0"], "intensity": round(self.fire_intensity(f, t), 2),
                       "out": f["out"] is not None} for f in self.fires if self.fire_intensity(f, t) > 0 or f["out"] is None],
            "sources": [{"node": s["node"], "kind": s["kind"]} for s in self.sources if s["t0"] <= t <= s["t1"] + 60],
        }
