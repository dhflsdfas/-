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

HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8080"))
BASE_DIR = Path(__file__).resolve().parent
HTML_FILE = BASE_DIR / "index.html"
DATA_FILE = BASE_DIR / "foodcourt_state.json"

FILE_LOCK = threading.Lock()
SIM_INTERVAL_SEC = 4

TOTAL_SEATS_TARGET = 700

BUILDING_CONFIG = {
    "A棟": {
        "total": 200,
        "subtitle": "大戶屋．爭鮮+．大師兄銷魂麵鋪．國際美食街",
        "empty": 42,
        "student": 98,
        "general": 52,
        "issue": 8,
    },
    "B棟": {
        "total": 400,
        "subtitle": "國際美食街",
        "empty": 96,
        "student": 70,
        "general": 220,
        "issue": 14,
    },
    "C棟": {
        "total": 100,
        "subtitle": "北村豆腐家．藍象廷泰式火鍋．花月嵐拉麵．CoCo壱番屋．國際美食街",
        "empty": 28,
        "student": 34,
        "general": 33,
        "issue": 5,
    },
}


def default_state():
    return {
        "total_seats": TOTAL_SEATS_TARGET,
        "buildings": {
            k: {
                "total": v["total"],
                "subtitle": v["subtitle"],
                "empty": v["empty"],
                "student": v["student"],
                "general": v["general"],
                "issue": v["issue"],
            }
            for k, v in BUILDING_CONFIG.items()
        },
        "updated_at": datetime.now().strftime("%H:%M:%S"),
    }


def normalize_building(bldg, cfg):
    total = int(cfg["total"])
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
        if not DATA_FILE.exists():
            state = default_state()
            DATA_FILE.write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return state
        try:
            raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            buildings = {}
            raw_b = raw.get("buildings", {})
            for name, cfg in BUILDING_CONFIG.items():
                buildings[name] = normalize_building(raw_b.get(name, cfg), cfg)
            return {
                "total_seats": TOTAL_SEATS_TARGET,
                "buildings": buildings,
                "updated_at": raw.get("updated_at", datetime.now().strftime("%H:%M:%S")),
            }
        except Exception:
            state = default_state()
            DATA_FILE.write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return state


def save_state(state):
    with FILE_LOCK:
        state["updated_at"] = datetime.now().strftime("%H:%M:%S")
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
    state = load_state()
    b_name = random.choice(list(BUILDING_CONFIG.keys()))
    b = state["buildings"][b_name]
    r = random.random()
    if r < 0.35:
        apply_delta(b, "arrive_student" if b_name == "A棟" else "arrive_general")
    elif r < 0.72:
        apply_delta(b, "leave")
    elif r < 0.86:
        apply_delta(b, "issue")
    else:
        apply_delta(b, "clean")
    save_state(state)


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
        state = load_state()

        if path == "/api/building-action":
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
                save_state(state)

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
    print(f"已開啟每 {SIM_INTERVAL_SEC} 秒自動模擬，按 Ctrl+C 結束。")
    if not os.environ.get("RENDER"):
        threading.Timer(0.8, lambda: webbrowser.open(local_url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止伺服器。")