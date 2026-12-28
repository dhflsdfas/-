from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import socket
import threading
import time
from urllib.parse import urlparse
import webbrowser
from zoneinfo import ZoneInfo

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))
BASE_DIR = Path(__file__).resolve().parent
HTML_FILE = BASE_DIR / "index.html"
DATA_FILE = BASE_DIR / "foodcourt_state.json"
TZ = ZoneInfo("Asia/Taipei")

FILE_LOCK = threading.Lock()
SIM_INTERVAL_SEC = 4

TOTAL_SEATS_TARGET = 700
WEEKDAY_NAMES = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]
FULL_HOURS_LABEL = "週一至週四及週日 11:00–21:30；週五、週六 11:00–22:00"

BUILDING_CONFIG = {
    "A棟": {
        "total": 200,
        "subtitle": "大戶屋．爭鮮+．大師兄銷魂麵鋪．國際美食街",
        "student_share": 0.62,
    },
    "B棟": {
        "total": 400,
        "subtitle": "國際美食街",
        "student_share": 0.25,
    },
    "C棟": {
        "total": 100,
        "subtitle": "北村豆腐家．藍象廷泰式火鍋．花月嵐拉麵．CoCo壱番屋．國際美食街",
        "student_share": 0.50,
    },
}


def now_tw():
    return datetime.now(TZ)


def get_schedule_info(dt):
    # weekday(): 0=Mon ... 4=Fri, 5=Sat, 6=Sun
    wd = dt.weekday()
    wd_label = WEEKDAY_NAMES[wd]
    time_label = dt.strftime("%H:%M")
    is_fri_sat = wd in (4, 5)
    open_minutes = 11 * 60
    close_minutes = 22 * 60 if is_fri_sat else 21 * 60 + 30
    cur_minutes = dt.hour * 60 + dt.minute + dt.second / 60.0

    if cur_minutes < open_minutes or cur_minutes >= close_minutes:
        return {
            "is_open": False,
            "target_ratio": 0.0,
            "hours_label": FULL_HOURS_LABEL,
            "phase_label": f"{wd_label} {time_label}・已打烊（入座率 0%）",
        }

    h = (cur_minutes - open_minutes) / 60.0  # 0.0 = 11:00

    if h < 1.0:
        # 11:00 -> 12:00：午間人潮慢慢攀升
        ratio = 0.30 + 0.42 * h
        peak_tag = "離峰時段（午間攀升中）"
    elif h < 3.0:
        # 12:00 -> 14:00：午餐尖峰
        if h < 2.0:
            ratio = 0.72 + 0.12 * (h - 1.0)
        else:
            ratio = max(0.56, 0.84 - 0.28 * (h - 2.0))
        peak_tag = "尖峰時段（午餐）"
    elif h < 6.0:
        # 14:00 -> 17:00：午後離峰回落
        ratio = 0.38 + 0.12 * ((h - 3.0) / 3.0)
        peak_tag = "離峰時段（午後）"
    elif h < 9.5:
        # 17:00 -> 20:30：晚餐尖峰
        ratio = 0.50 + 0.36 * min(1.0, (h - 6.0) / 2.5)
        peak_tag = "尖峰時段（晚餐）"
    else:
        # 20:30 -> 打烊：逐步退場至 0
        remain_hours = (close_minutes - cur_minutes) / 60.0
        span = (close_minutes - (20 * 60 + 30)) / 60.0
        ratio = max(0.0, 0.55 * (remain_hours / max(0.5, span)))
        peak_tag = "離峰時段（接近打烊）"

    return {
        "is_open": True,
        "target_ratio": round(min(0.95, max(0.0, ratio)), 4),
        "hours_label": FULL_HOURS_LABEL,
        "phase_label": f"{wd_label} {time_label}・{peak_tag}",
    }


def build_buildings_for_ratio(ratio, is_open):
    buildings = {}
    for name, cfg in BUILDING_CONFIG.items():
        total = cfg["total"]
        if not is_open or ratio <= 0:
            buildings[name] = {
                "total": total,
                "subtitle": cfg["subtitle"],
                "empty": total,
                "student": 0,
                "general": 0,
                "issue": 0,
            }
            continue

        b_ratio = ratio
        if name == "A棟":
            b_ratio = min(0.96, ratio * 1.04)
        elif name == "B棟":
            b_ratio = min(0.95, ratio * 0.96)
        elif name == "C棟":
            b_ratio = min(0.97, ratio * 1.02)

        occ = min(total, max(0, round(total * b_ratio)))
        issue = 0 if occ == 0 else min(max(1, round(total * 0.02)), max(0, total - occ))
        empty = max(0, total - occ - issue)
        student = round(occ * cfg["student_share"])
        general = max(0, occ - student)

        buildings[name] = {
            "total": total,
            "subtitle": cfg["subtitle"],
            "empty": empty,
            "student": student,
            "general": general,
            "issue": issue,
        }
    return buildings


def default_state():
    dt = now_tw()
    sched = get_schedule_info(dt)
    return {
        "total_seats": TOTAL_SEATS_TARGET,
        "is_open": sched["is_open"],
        "hours_label": sched["hours_label"],
        "phase_label": sched["phase_label"],
        "target_ratio": sched["target_ratio"],
        "buildings": build_buildings_for_ratio(sched["target_ratio"], sched["is_open"]),
        "updated_at": dt.strftime("%Y-%m-%d %H:%M:%S"),
    }


def normalize_building(bldg, cfg, is_open):
    total = int(cfg["total"])
    if not is_open:
        return {
            "total": total,
            "subtitle": cfg["subtitle"],
            "empty": total,
            "student": 0,
            "general": 0,
            "issue": 0,
        }
    empty = max(0, min(total, int(bldg.get("empty", 0))))
    student = max(0, min(total - empty, int(bldg.get("student", 0))))
    general = max(0, min(total - empty - student, int(bldg.get("general", 0))))
    issue = max(0, total - empty - student - general)
    s = empty + student + general + issue
    if s != total and s > 0:
        empty = round(empty * total / s)
        student = round(student * total / s)
        general = round(general * total / s)
        issue = max(0, total - empty - student - general)
    return {
        "total": total,
        "subtitle": cfg["subtitle"],
        "empty": empty,
        "student": student,
        "general": general,
        "issue": issue,
    }


def load_state():
    with FILE_LOCK:
        dt = now_tw()
        sched = get_schedule_info(dt)

        if not DATA_FILE.exists():
            state = default_state()
            DATA_FILE.write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return state
        try:
            raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            raw_b = raw.get("buildings", {})
            buildings = {}
            for name, cfg in BUILDING_CONFIG.items():
                buildings[name] = normalize_building(raw_b.get(name, {}), cfg, sched["is_open"])

            state = {
                "total_seats": TOTAL_SEATS_TARGET,
                "is_open": sched["is_open"],
                "hours_label": sched["hours_label"],
                "phase_label": sched["phase_label"],
                "target_ratio": sched["target_ratio"],
                "buildings": buildings if sched["is_open"] else build_buildings_for_ratio(0.0, False),
                "updated_at": dt.strftime("%H:%M:%S"),
            }
            return state
        except Exception:
            state = default_state()
            DATA_FILE.write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return state


def save_state(state, dt=None):
    with FILE_LOCK:
        ts = (dt or now_tw()).strftime("%H:%M:%S")
        state["updated_at"] = ts
        DATA_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def apply_delta(b, action):
    if action == "arrive_student" and b["empty"] > 0:
        b["empty"] -= 1
        b["student"] += 1
    elif action == "arrive_general" and b["empty"] > 0:
        b["empty"] -= 1
        b["general"] += 1
    elif action == "leave":
        pool = []
        if b["student"] > 0:
            pool.append("student")
        if b["general"] > 0:
            pool.append("general")
        if pool:
            k = random.choice(pool)
            b[k] -= 1
            b["empty"] += 1
    elif action == "issue" and b["empty"] > 0:
        b["empty"] -= 1
        b["issue"] += 1
    elif action == "clean" and b["issue"] > 0:
        b["issue"] -= 1
        b["empty"] += 1


def sim_step():
    dt = now_tw()
    sched = get_schedule_info(dt)
    state = load_state()

    if not sched["is_open"]:
        state["is_open"] = False
        state["hours_label"] = sched["hours_label"]
        state["phase_label"] = sched["phase_label"]
        state["target_ratio"] = 0.0
        state["buildings"] = build_buildings_for_ratio(0.0, False)
        save_state(state, dt)
        return

    b_name = random.choice(list(BUILDING_CONFIG.keys()))
    b = state["buildings"][b_name]
    cfg = BUILDING_CONFIG[b_name]
    total = b["total"]
    occ = b["student"] + b["general"]
    cur_ratio = occ / total if total else 0.0
    target_ratio = sched["target_ratio"]

    if cur_ratio < target_ratio - 0.03:
        action = "arrive_student" if random.random() < cfg["student_share"] else "arrive_general"
    elif cur_ratio > target_ratio + 0.03:
        action = "leave"
    else:
        r = random.random()
        if r < 0.36:
            action = "arrive_student" if random.random() < cfg["student_share"] else "arrive_general"
        elif r < 0.72:
            action = "leave"
        elif r < 0.86:
            action = "issue"
        else:
            action = "clean"

    apply_delta(b, action)
    state["is_open"] = True
    state["hours_label"] = sched["hours_label"]
    state["phase_label"] = sched["phase_label"]
    state["target_ratio"] = target_ratio
    save_state(state, dt)


def sim_loop():
    while True:
        time.sleep(SIM_INTERVAL_SEC)
        try:
            sim_step()
        except Exception:
            pass


def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, payload, code=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            self._send_json(load_state())
            return
        if not HTML_FILE.exists():
            self._send_json({"error": "index.html not found"}, code=404)
            return
        raw = HTML_FILE.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        path = urlparse(self.path).path
        data = self._read_json()
        dt = now_tw()
        sched = get_schedule_info(dt)
        state = load_state()

        if path == "/api/building-action" and sched["is_open"]:
            b_name = data.get("building")
            action = data.get("action")
            if b_name in state["buildings"] and action in (
                "arrive_student",
                "arrive_general",
                "leave",
                "issue",
                "clean",
            ):
                apply_delta(state["buildings"][b_name], action)
                save_state(state, dt)

        self._send_json(state)

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    threading.Thread(target=sim_loop, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    local_url = f"http://127.0.0.1:{PORT}"
    lan_url = f"http://{get_lan_ip()}:{PORT}"
    print(f"本機網址：{local_url}")
    print(f"手機（同 Wi-Fi）網址：{lan_url}")
    print(f"已開啟每 {SIM_INTERVAL_SEC} 秒自動模擬（台灣時間），按 Ctrl+C 結束。")
    if not os.environ.get("RENDER"):
        threading.Timer(0.8, lambda: webbrowser.open(local_url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止伺服器。")