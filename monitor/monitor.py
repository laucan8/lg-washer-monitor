#!/usr/bin/env python3
"""LG ThinQ washer monitor & controller (ThinQ Connect API, stdlib only).

Usage:
  python monitor.py poll              # one poll: read state, evaluate rules, notify, write data/
  python monitor.py poll --loop 60    # poll every 60 s (run on a laptop / mini PC for faster alerts)
  python monitor.py control START     # START | STOP | POWER_OFF | WAKE_UP
  python monitor.py test-notify       # send a test notification

Environment:
  THINQ_PAT        Personal Access Token from https://connect-pat.lgthinq.com  (required)
  THINQ_COUNTRY    ISO country code of the LG account (default ID)
  THINQ_DEVICE_ID  optional; first washer on the account is used if empty
  THINQ_API_BASE   optional override (default picked from country)
  NTFY_TOPIC       ntfy.sh topic for push notifications (optional)
  NTFY_SERVER      default https://ntfy.sh
  TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID  optional second channel
  STUCK_MINUTES    minutes without progress before "stuck" alert (default 20)
  DATA_DIR         where status/history/state JSON is written (default ./data)
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

API_KEY = "v6GFvkweNo7DK7yD3ylIZ9w52aKBU0eJ7wLXkSR3"  # public ThinQ Connect API key (same for all users)
WIB = timezone(timedelta(hours=7))

REGION = {  # ThinQ Connect regional endpoints
    "AIC": "https://api-aic.lgthinq.com",  # Americas
    "EIC": "https://api-eic.lgthinq.com",  # Europe, Middle East, Africa
    "KIC": "https://api-kic.lgthinq.com",  # Asia-Pacific (incl. Indonesia)
}
AMERICAS = set("US CA MX BR AR CL CO PE EC VE PA CR GT HN SV NI DO PR JM TT BO PY UY".split())
EMEA = set("GB DE FR IT ES PT NL BE LU CH AT IE DK SE NO FI IS PL CZ SK HU RO BG GR HR SI RS BA ME MK AL "
           "UA BY MD LT LV EE TR CY MT IL AE SA QA KW BH OM JO LB EG MA DZ TN NG KE ZA GH".split())

ACTIVE = {"DETECTING", "RUNNING", "RINSING", "SPINNING", "DRYING", "COOL_DOWN", "REFRESHING"}
IDLE = {"POWER_OFF", "INITIAL", "SLEEP", "END", "RESERVED"}

STATE_ID = {
    "DETECTING": "Mendeteksi beban / isi air awal",
    "RUNNING": "Mencuci",
    "RINSING": "Membilas",
    "SPINNING": "Memeras (spin)",
    "DRYING": "Mengeringkan",
    "COOL_DOWN": "Pendinginan",
    "REFRESHING": "Steam refresh",
    "RINSE_HOLD": "Tahan bilas (menunggu)",
    "PAUSE": "Dijeda",
    "ERROR": "ERROR",
    "END": "Selesai",
    "RESERVED": "Terjadwal (delay end)",
    "POWER_OFF": "Mati",
    "INITIAL": "Standby",
    "SLEEP": "Sleep",
}

ERROR_ID = {
    "WATER_SUPPLY_ERROR": ("IE", "Suplai air kurang. Cek kran terbuka, tekanan air, dan saringan selang masuk."),
    "WATER_LEVEL_SENSOR_ERROR": ("PE", "Sensor level air bermasalah. Cek siphoning selang buang, lalu selang/sensor tekanan (servis)."),
    "WATER_DRAIN_ERROR": ("OE", "Air tidak terbuang. Bersihkan filter pompa (pojok kiri bawah), cek selang buang tertekuk/tersumbat."),
    "OVERFILL_ERROR": ("FE", "Kelebihan air. Kemungkinan valve inlet bocor atau sensor level. Matikan kran & hubungi servis."),
    "OUT_OF_BALANCE_ERROR": ("UE", "Cucian tidak seimbang. Ratakan cucian / kurangi atau tambah beban."),
    "DOOR_OPEN_ERROR": ("dE", "Pintu terbuka / tidak tertutup rapat."),
    "UNABLE_TO_LOCK_ERROR": ("dE", "Pintu tidak bisa terkunci. Tutup ulang pintu, cek kunci pintu."),
    "TEMPERATURE_SENSOR_ERROR": ("tE", "Sensor suhu bermasalah. Hubungi servis."),
    "LOCKED_MOTOR_ERROR": ("LE", "Motor terkunci / beban berlebih. Kurangi cucian; jika berulang hubungi servis."),
    "POWER_FAIL_ERROR": ("PF", "Listrik sempat padam saat siklus berjalan."),
}


# ----------------------------------------------------------------------------- helpers
def now() -> datetime:
    return datetime.now(WIB)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def data_dir() -> str:
    d = env("DATA_DIR", os.path.join(os.getcwd(), "data"))
    os.makedirs(d, exist_ok=True)
    return d


def load(name: str, default):
    try:
        with open(os.path.join(data_dir(), name)) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(name: str, obj) -> None:
    path = os.path.join(data_dir(), name)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ----------------------------------------------------------------------------- API
class ThinQ:
    def __init__(self) -> None:
        self.pat = env("THINQ_PAT")
        if not self.pat:
            sys.exit("THINQ_PAT belum di-set")
        self.country = env("THINQ_COUNTRY", "ID").upper()
        region = "AIC" if self.country in AMERICAS else "EIC" if self.country in EMEA else "KIC"
        self.base = env("THINQ_API_BASE", REGION[region]).rstrip("/")
        self.client_id = env("THINQ_CLIENT_ID") or "lgwm-" + hashlib.sha256(self.pat.encode()).hexdigest()[:24]

    def _req(self, method: str, path: str, body: dict | None = None, extra: dict | None = None):
        mid = base64.urlsafe_b64encode(uuid.uuid4().bytes).decode()[:22]
        headers = {
            "Authorization": f"Bearer {self.pat}",
            "x-country": self.country,
            "x-message-id": mid,
            "x-client-id": self.client_id,
            "x-api-key": API_KEY,
            "x-service-phase": "OP",
            "Content-Type": "application/json",
        }
        headers.update(extra or {})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read() or b"{}").get("response")
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                err = json.loads(raw).get("error", {})
                msg = f"{err.get('code')} {err.get('message')}"
            except Exception:
                msg = raw[:200]
            raise RuntimeError(f"HTTP {e.code}: {msg}") from None

    def devices(self):
        return self._req("GET", "/devices") or []

    def state(self, device_id: str):
        r = self._req("GET", f"/devices/{device_id}/state")
        return r[0] if isinstance(r, list) and r else (r or {})

    def profile(self, device_id: str):
        return self._req("GET", f"/devices/{device_id}/profile")

    def control(self, device_id: str, body: dict):
        return self._req("POST", f"/devices/{device_id}/control", body, {"x-conditional-control": "true"})

    def washer(self) -> dict:
        want = env("THINQ_DEVICE_ID")
        devs = self.devices()
        for d in devs:
            if want and d["deviceId"] == want:
                return d
        for d in devs:
            if "WASHER" in d["deviceInfo"].get("deviceType", "") or "WASHTOWER" in d["deviceInfo"].get("deviceType", ""):
                return d
        raise RuntimeError("Tidak ada mesin cuci di akun ThinQ ini")


# ----------------------------------------------------------------------------- notifications
def notify(title: str, message: str, priority: str = "default", tags: str = "") -> list[str]:
    sent = []
    topic = env("NTFY_TOPIC")
    if topic:
        url = env("NTFY_SERVER", "https://ntfy.sh").rstrip("/") + "/" + urllib.parse.quote(topic)
        req = urllib.request.Request(url, data=message.encode(), method="POST", headers={
            "Title": title.encode("utf-8").decode("latin-1", "replace"),
            "Priority": priority, "Tags": tags,
        })
        if env("DASHBOARD_URL"):
            req.add_header("Click", env("DASHBOARD_URL"))
        try:
            urllib.request.urlopen(req, timeout=15).read()
            sent.append("ntfy")
        except Exception as e:
            print("ntfy gagal:", e, file=sys.stderr)
    tok, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if tok and chat:
        body = urllib.parse.urlencode({"chat_id": chat, "text": f"{title}\n{message}"}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", body, timeout=15).read()
            sent.append("telegram")
        except Exception as e:
            print("telegram gagal:", e, file=sys.stderr)
    print(f"[notify:{','.join(sent) or 'none'}] {title} — {message}")
    return sent


# ----------------------------------------------------------------------------- rules
def extract_errors(st: dict) -> list[str]:
    found = []
    def walk(o, key=""):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, k)
        elif isinstance(o, list):
            for v in o:
                walk(v, key)
        elif isinstance(o, str) and (o.endswith("_ERROR") or "error" in key.lower()) and o not in ("NO_ERROR", "NONE", ""):
            found.append(o)
    walk(st)
    return sorted(set(found))


def evaluate(st: dict, mem: dict, t: datetime) -> tuple[str, list[dict]]:
    """Return (health, alerts). mem is mutated (persistent state between polls)."""
    stuck_min = int(env("STUCK_MINUTES", "20"))
    run = st.get("runState", {}).get("currentState", "UNKNOWN")
    tm = st.get("timer", {})
    remain = tm.get("remainHour", 0) * 60 + tm.get("remainMinute", 0)
    total = tm.get("totalHour", 0) * 60 + tm.get("totalMinute", 0)
    errors = extract_errors(st)
    alerts: list[dict] = []
    prev = mem.get("run")

    def once(key: str, every_min: int | None, alert: dict):
        last = parse(mem.setdefault("alerted", {}).get(key))
        if last is None or (every_min and t - last >= timedelta(minutes=every_min)):
            mem["alerted"][key] = iso(t)
            alerts.append(alert)

    # --- cycle bookkeeping
    if run in ACTIVE | {"PAUSE", "RINSE_HOLD"} and (prev in IDLE or prev in (None, "ERROR", "UNKNOWN")):
        mem["cycle_start"] = iso(t)
        mem["cycle_total"] = total
        mem["alerted"] = {}
    if run in IDLE:
        mem.pop("cycle_start", None)

    # --- progress tracking: (state, remaining) must change regularly while active
    key = f"{run}|{remain}"
    if key != mem.get("progress_key"):
        mem["progress_key"], mem["progress_since"] = key, iso(t)
    since = parse(mem.get("progress_since")) or t
    frozen = (t - since).total_seconds() / 60

    health = "OK"
    # --- errors
    if run == "ERROR" or errors:
        health = "ERROR"
        lines = [f"{ERROR_ID.get(e, ('?', e))[0]}: {ERROR_ID.get(e, ('', e))[1]}" for e in errors] or ["Mesin melaporkan ERROR."]
        once("error:" + ",".join(errors), 30, {"title": "⚠️ Mesin cuci ERROR", "msg": "\n".join(lines),
                                              "priority": "urgent", "tags": "warning"})
    # --- stuck: no progress while active (the "fill water loop" symptom)
    elif run in ACTIVE and frozen >= stuck_min:
        health = "STUCK"
        hint = ("Pola ini cocok dengan loop isi air: cek selang buang (siphoning) dan busa deterjen."
                if run in ("DETECTING", "RUNNING") else "Timer tidak bergerak; cek mesin secara langsung.")
        once("stuck", 30, {"title": "🔁 Mesin cuci macet?",
                           "msg": f"Tahap '{STATE_ID.get(run, run)}' tidak maju {int(frozen)} menit (sisa {remain} mnt tetap). {hint}",
                           "priority": "high", "tags": "rotating_light"})
    # --- overrun: cycle much longer than its programmed total
    elif run in ACTIVE and mem.get("cycle_start"):
        elapsed = (t - parse(mem["cycle_start"])).total_seconds() / 60
        planned = max(mem.get("cycle_total") or 0, total)
        if planned and elapsed > planned + 30:
            health = "SLOW"
            once("overrun", 60, {"title": "⏱️ Siklus terlalu lama",
                                 "msg": f"Sudah {int(elapsed)} menit, program {planned} menit. Cek apakah mesin tertahan di isi air/bilas.",
                                 "priority": "high", "tags": "hourglass"})
    # --- long pause / rinse hold
    if run in ("PAUSE", "RINSE_HOLD") and frozen >= 30:
        once("pause", 60, {"title": "⏸️ Mesin cuci tertahan",
                           "msg": f"Status '{STATE_ID[run]}' sudah {int(frozen)} menit. Cucian basah menunggu.",
                           "priority": "default", "tags": "pause_button"})
    # --- done
    if run == "END" and prev not in ("END", None):
        alerts.append({"title": "✅ Cucian selesai", "msg": "Siklus selesai. Segera angkat cucian.",
                       "priority": "default", "tags": "white_check_mark"})

    mem["run"] = run
    mem["frozen_min"] = round(frozen, 1)
    return health, alerts


# ----------------------------------------------------------------------------- commands
def poll_once(api: ThinQ) -> dict:
    t = now()
    mem = load("state.json", {})
    hist = load("history.json", [])
    status = {"updated": iso(t), "source": env("RUNNER", "local")}
    try:
        dev = mem.get("device") or api.washer()
        mem["device"] = dev
        # capability profile (supported error sensors, detergent, push types) — refresh daily
        if not mem.get("profile") or (t - (parse(mem.get("profile_at")) or t - timedelta(days=2))) > timedelta(days=1):
            try:
                pr = api.profile(dev["deviceId"]) or {}
                flat = {}
                for prop in pr.get("property", []):
                    for grp, fields in prop.items():
                        for name, spec in fields.items():
                            flat[f"{grp}.{name}"] = spec if not isinstance(spec, dict) else {
                                "type": spec.get("type"), "mode": spec.get("mode"), "value": spec.get("value")}
                mem["profile"] = {"errors": pr.get("error", []), "notifications": pr.get("notification", {}),
                                  "properties": flat}
                mem["profile_at"] = iso(t)
            except Exception as e:
                print("profile gagal:", e, file=sys.stderr)
        t0 = time.monotonic()
        st = api.state(dev["deviceId"])
        latency = round((time.monotonic() - t0) * 1000)
        mem["polls"] = mem.get("polls", 0) + 1
        health, alerts = evaluate(st, mem, t)
        mem["fail_count"] = 0
        run = st.get("runState", {}).get("currentState", "UNKNOWN")
        tm = st.get("timer", {})
        status.update({
            "device": {"alias": dev["deviceInfo"].get("alias"), "model": dev["deviceInfo"].get("modelName"),
                       "type": dev["deviceInfo"].get("deviceType")},
            "health": health,
            "run_state": run,
            "run_state_id": STATE_ID.get(run, run),
            "remain_min": tm.get("remainHour", 0) * 60 + tm.get("remainMinute", 0),
            "total_min": tm.get("totalHour", 0) * 60 + tm.get("totalMinute", 0),
            "delay_end_min": tm.get("relativeHourToStop", 0) * 60 + tm.get("relativeMinuteToStop", 0),
            "remote_control": st.get("remoteControlEnable", {}).get("remoteControlEnabled"),
            "cycle_count": st.get("cycle", {}).get("cycleCount"),
            "errors": [{"code": e, "panel": ERROR_ID.get(e, ("?", ""))[0], "info": ERROR_ID.get(e, ("", e))[1]}
                       for e in extract_errors(st)],
            "cycle_start": mem.get("cycle_start"),
            "cycle_elapsed_min": round((t - parse(mem["cycle_start"])).total_seconds() / 60) if mem.get("cycle_start") else None,
            "eta": iso(t + timedelta(minutes=tm.get("remainHour", 0) * 60 + tm.get("remainMinute", 0))) if run in ACTIVE else None,
            "no_progress_min": mem.get("frozen_min"),
            "stuck_threshold_min": int(env("STUCK_MINUTES", "20")),
            "location": st.get("location", {}).get("locationName"),
            "device_id": dev["deviceId"],
            "reportable": dev["deviceInfo"].get("reportable"),
            "profile": mem.get("profile"),
            "api": {"base": api.base, "country": api.country, "latency_ms": latency, "polls": mem["polls"]},
            "raw": st,
        })
        for a in alerts:
            a["sent"] = notify(a["title"], a["msg"], a["priority"], a["tags"])
            a["at"] = iso(t)
        status["alerts"] = alerts
        if alerts:
            log = load("alerts.json", [])
            log = (alerts + log)[:100]
            save("alerts.json", log)
        hist.append({"t": iso(t), "s": run, "r": status["remain_min"], "h": health,
                     "rc": status["remote_control"], "e": [e["panel"] for e in status["errors"]]})
    except Exception as e:
        mem["fail_count"] = mem.get("fail_count", 0) + 1
        status.update({"health": "OFFLINE", "error_msg": str(e)})
        if mem["fail_count"] == 3:
            notify("📡 Monitor mesin cuci gagal", f"3x gagal membaca status: {e}", "default", "satellite")
        hist.append({"t": iso(t), "s": "OFFLINE", "r": None, "h": "OFFLINE"})
        print("poll error:", e, file=sys.stderr)
    cutoff = t - timedelta(hours=48)
    hist = [h for h in hist if parse(h["t"]) >= cutoff]
    status["last_control"] = mem.get("last_control")
    save("state.json", mem)
    save("history.json", hist)
    save("status.json", status)
    print(json.dumps({k: status.get(k) for k in ("updated", "health", "run_state", "remain_min", "total_min",
                                                  "remote_control", "errors", "no_progress_min")}, ensure_ascii=False))
    return status


def control(api: ThinQ, cmd: str) -> int:
    cmd = cmd.upper()
    if cmd not in ("START", "STOP", "POWER_OFF", "WAKE_UP"):
        sys.exit("Perintah harus START, STOP, POWER_OFF, atau WAKE_UP")
    mem = load("state.json", {})
    dev = mem.get("device") or api.washer()
    st = api.state(dev["deviceId"])
    rc = st.get("remoteControlEnable", {}).get("remoteControlEnabled")
    result = {"cmd": cmd, "at": iso(now()), "remote_control": rc}
    try:
        r = api.control(dev["deviceId"], {"operation": {"washerOperationMode": cmd}})
        result.update(ok=True, response=r)
    except Exception as e:
        hint = " (Remote Control nonaktif: tekan tombol Remote Start di mesin dulu)" if rc is False else ""
        result.update(ok=False, error=str(e) + hint)
    mem["last_control"] = result
    save("state.json", mem)
    print(json.dumps(result, ensure_ascii=False))
    time.sleep(3)
    poll_once(api)
    return 0 if result["ok"] else 1


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "poll"
    if cmd == "test-notify":
        return 0 if notify("🧪 Tes notifikasi", "Monitor mesin cuci LG terhubung.", "default", "test_tube") else 1
    api = ThinQ()
    if cmd == "poll":
        loop = int(argv[argv.index("--loop") + 1]) if "--loop" in argv else 0
        while True:
            poll_once(api)
            if not loop:
                return 0
            time.sleep(loop)
    if cmd == "control":
        return control(api, argv[2] if len(argv) > 2 else "")
    if cmd == "profile":
        print(json.dumps(api.profile(api.washer()["deviceId"]), indent=1))
        return 0
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
