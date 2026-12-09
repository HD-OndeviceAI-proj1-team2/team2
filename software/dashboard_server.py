"""라즈베리파이 관제용 읽기 전용 HTTP 서버. 별도 프로세스에서 보드를 복제하지 않는다."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np

from software.outputs import ControlRoomBoard

ASSETS = {
    "/": ("dashboard.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
}


class DashboardFeed:
    """단일 판단 루프가 갱신하고 여러 HTTP 요청이 완성된 스냅샷을 읽는다."""

    def __init__(self, board: ControlRoomBoard, cfg: dict):
        self.board = board
        self.interval = cfg["web"]["report_sec"]
        self.stream_scale = cfg["web"].get("stream_scale", 1.0)    # 보내는 영상 크기 배율
        self.jpeg_quality = cfg["web"].get("jpeg_quality", 75)     # JPEG 화질 (0~100)
        self.max_age = cfg["decision"]["fault_sec"]
        self.rgb_size = [cfg["rgb"]["width"], cfg["rgb"]["height"]]
        self._lock = threading.Lock()
        self._status = {}
        self._received = None
        self._frames = deque(maxlen=8)
        self._frame_id = 0
        self._faults = {}
        self._history = deque(maxlen=200)
        self._event_seq = 0
        self._pump_px = False        # 펌프(서보) 화면 위치. False = 아직 계산 안 함 (조준 보정은 실행 중 바뀌지 않음)
        self._pump_display = cfg["web"].get("pump_display_px")   # 화면 표시용 펌프 위치. 없으면 조준 보정 위치

    def publishCamera(self, jpeg: bytes, detections, captured_at: float):
        """영상 담당 연결점. jpeg와 RGB 픽셀 bbox는 같은 프레임, 시각은 monotonic 초."""
        boxes = None if detections is None else [
            {"class": d["class"], "bbox": list(d["bbox"])} for d in detections
            if d["class"] in ("worker", "fire")
        ]
        with self._lock:
            self._frame_id += 1
            self._frames.append((self._frame_id, captured_at, bytes(jpeg), boxes))

    def publishLog(self, message: str):
        """main에서 실시간 로그 수신."""
        with self._lock:
            self._history.append({
                "time": time.time(),
                "type": "실시간",
                "message": message
            })

    def readFrame(self, path):
        with self._lock:
            for ident, stamp, jpeg, _ in reversed(self._frames):
                if path == f"/api/frame/{ident}.jpg" and time.monotonic() - stamp <= self.max_age:
                    return jpeg
        return None

    def capture(self, frame, faults, hw, conv, engine_cfg, decision, now, *, speaker=None,
                gas_warmed_up=None, gas_remaining=None):
        """board.publish 직후 호출. 실패해도 다음 판단·출력 회차를 방해하지 않는다."""
        try:
            self._capture(frame, faults, hw, conv, engine_cfg, decision, now, speaker,
                          gas_warmed_up, gas_remaining)
        except Exception:
            logging.exception("관제 스냅샷 수집 실패")

    def _capture(self, frame, faults, hw, conv, engine_cfg, decision, now, speaker,
                 gas_warmed_up=None, gas_remaining=None):
        status = self.board.status().copy()
        thermal_ok = faults["thermal"] is None
        sensors = dict(faults)
        if gas_warmed_up is True and status["gas"] is None and not sensors.get("gas"):
            sensors["gas"] = "ADC 읽기 실패"
        # 전체 열화상 최고값은 계측용이며, 판단 엔진의 기준은 변경하지 않는다.
        valid_temps = (float(t) for row in frame.temps for t in row
                       if math.isfinite(float(t))) if thermal_ok else ()
        max_temp = max(valid_temps, default=None)
        temperatures = {}
        for battery in frame.batteries:
            value = conv.zoneMaxTemp(frame.temps, battery.battery_id) if thermal_ok else None
            temperatures[str(battery.battery_id)] = (
                round(value, 1) if value is not None and math.isfinite(value) else None
            )
        timers = [r.warn_since for r in decision.rois if r.warn_since is not None]
        buzzer = hw.buzzer.status()
        if hw.speaker is not None:
            sp = hw.speaker.status()
            speaker = "오류" if sp["error"] else "● ON" if sp["playing"] else "● OFF"
        status.update(
            workers=frame.workers if faults["vision"] is None else None,
            sensors=sensors, temperatures=temperatures,
            max_temp=round(max_temp, 1) if max_temp is not None else None,
            gas_warming=gas_warmed_up is False,
            gas_remaining=(max(0, math.ceil(gas_remaining))
                           if gas_warmed_up is False and gas_remaining is not None else None),
            zones={str(b.battery_id): b.corners for b in frame.batteries},
            devices={"fan": hw.fan.status()["on"], "pump": hw.pump.status()["on"],
                     "buzzer": buzzer["speed"] is not None, "speaker": speaker},
            thresholds=[engine_cfg.T_WARN, engine_cfg.T_DANGER, engine_cfg.GAS_DANGER],
            remaining_sec=(max(0, math.ceil(min(timers) + engine_cfg.WARN_TRACK_SEC - now))
                           if status["level"] == "WARN" and timers else None),
            aim=self._aimInfo(hw),
        )
        # 원본 causes는 유지하고 관제 표시용 원인만 세분화한다.
        display_causes = set(status["causes"])
        if status["level"] == "DANGER" and "temp" in display_causes:
            danger_rois = [r for r in status["rois"] if r["level"] == "DANGER"]
            if danger_rois:
                display_causes.discard("temp")
                for roi in danger_rois:
                    reason = roi.get("reason") or ""
                    if reason.startswith("불 감지"):
                        display_causes.add("fire")
                    elif "초 후에도" in reason:
                        display_causes.add("timeout")
                    else:
                        display_causes.add("temp")
            # 이미 고온 대피 중이어도 엔진이 유효한 불을 인정하면 함께 표시.
            if decision.hardware.fire_present:
                display_causes.add("fire")
        status["display_causes"] = sorted(display_causes)
        if not thermal_ok:
            status.update(rois=None, temp_level=None)
        if status["gas"] is None:
            status["gas_level"] = None
        # 입력 없이 초기 자리값으로 계산된 정상은 관제에 발행하지 않는다.
        # 이미 발행된 주의·경고·대피(래치 포함)는 원래 엔진 값을 유지한다.
        if not thermal_ok and status["gas"] is None and status["level"] == "NORMAL":
            status["level"] = None
        new_events = self.board.events_since(self._event_seq)
        if new_events:
            self._event_seq = new_events[-1]["seq"]
        previous_level = self._status.get("level")
        level = status["level"]
        stamp = status["updated"]
        # 초기 정상은 기록하지 않지만 첫 데이터부터 위험이면 기록한다.
        if level and level != previous_level and (previous_level or level != "NORMAL"):
            new_events.append({"time": stamp, "type": "level",
                               "previous": previous_level, "level": level,
                               "causes": status["display_causes"], "gas": status["gas"],
                               "workers": status["workers"], "temperatures": temperatures,
                               "max_temp": status["max_temp"]})
        elif level == "DANGER" and previous_level == level:
            added = display_causes - set(self._status.get("display_causes", []))
            if added:
                new_events.append({"time": stamp, "type": "cause", "level": level,
                                   "causes": sorted(added), "gas": status["gas"],
                                   "max_temp": status["max_temp"]})
        new_events = [dict(e, result_level=level) if e["type"] == "reset" else e
                      for e in new_events]
        if self._status.get("gas_warming") is True and gas_warmed_up is True:
            new_events.append({"time": stamp, "type": "warmup", "message": "가스 센서 예열 완료"})
        previous_devices = self._status.get("devices", {})
        for key, name in (("fan", "환풍기"), ("pump", "워터펌프"), ("buzzer", "부저")):
            value, previous = status["devices"][key], previous_devices.get(key)
            if isinstance(value, bool) and (value is True if previous is None else value != previous):
                action = ("분사 시작" if value else "분사 정지") if key == "pump" else ("작동" if value else "정지")
                new_events.append({"time": stamp, "type": "device", "message": f"{name} {action}"})
        for name, reason in sensors.items():
            # 초 수가 붙는 오류 문구는 최초 한 번만 기록한다.
            if name not in self._faults and reason is None:
                continue
            if name not in self._faults or (reason is None) != (self._faults[name] is None):
                new_events.append({"time": status["updated"], "type": "sensor", "sensor": name,
                                   "message": reason or "수신 복구"})
        self._faults = sensors
        with self._lock:
            self._history.extend(new_events)
            self._received = time.monotonic()
            self._status = status

    def _aimInfo(self, hw):
        """관제 화면 조준 표시용 (RGB 픽셀): pump = 펌프(서보 회전축) 화면 위치, target = 지금 조준 중인 불.
        조준 보정이 없으면 None. target은 카운트다운·분사 중일 때만 (output/output_controller.py 상태 이름)"""
        aim = getattr(getattr(hw, "servo", None), "aim", None)
        if aim is None:
            return None
        if self._pump_px is False and self._pump_display:
            # 화면에만 다른 자리에 표시 (실제 조준 계산은 그대로 보정 위치를 씀)
            self._pump_px = [float(self._pump_display[0]), float(self._pump_display[1])]
        if self._pump_px is False:
            # 조준 보정 행렬은 픽셀 → 바닥 cm. 그 역행렬로 펌프의 바닥 좌표를 화면 픽셀로 바꿈
            try:
                v = np.linalg.inv(aim.h) @ np.array([aim.pump_x, aim.pump_y, 1.0])
                self._pump_px = [round(float(v[0] / v[2]), 1), round(float(v[1] / v[2]), 1)] if abs(v[2]) > 1e-9 else None
            except np.linalg.LinAlgError:
                self._pump_px = None
        target = None
        if getattr(hw, "state", None) in ("카운트다운", "분사중"):
            # 조준 중인 불 (fix/servo-aim-hold의 hw.target). 없으면 판단 결과의 첫 번째 불
            target = getattr(hw, "target", None) or (hw.cmd.get("fire_points") or [None])[0]
        return {"pump": self._pump_px,
                "target": [round(float(target[0]), 1), round(float(target[1]), 1)] if target else None}

    def snapshot(self):
        with self._lock:
            now = time.monotonic()
            fresh = self._received is not None and now - self._received <= self.max_age
            camera = None
            if self._frames and now - self._frames[-1][1] <= self.max_age:
                ident, _, _, boxes = self._frames[-1]
                camera = {"url": f"/api/frame/{ident}.jpg", "detections": boxes}
            return {"status": self._status if fresh else {}, "updated": self._status.get("updated"),
                    "events": sorted(reversed(self._history), key=lambda event: event["time"], reverse=True),
                    "camera": camera,
                    "rgb_size": self.rgb_size, "interval": self.interval}


def startDashboard(feed, host, port):
    """포트를 열지 못하면 메인 루프는 관제 없이 계속 실행한다."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/status":
                body = json.dumps(feed.snapshot(), ensure_ascii=False, allow_nan=False).encode()
                mime = "application/json; charset=utf-8"
            elif path in ASSETS:
                filename, mime = ASSETS[path]
                body = Path(__file__).with_name(filename).read_bytes()
            elif path.startswith("/api/frame/"):
                body, mime = feed.readFrame(path), "image/jpeg"
                if body is None:
                    self.send_error(404)
                    return
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_request(self, code="-", size="-"):
            pass  # 0.5초마다 폴링하는 정상 요청은 현장 로그에 쌓지 않는다.

    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        logging.error("관제 웹 시작 실패 (%s:%s): %s", host, port, exc)
        return None
    threading.Thread(target=server.serve_forever, name="dashboard-http", daemon=True).start()
    return server


if __name__ == "__main__":
    # 하드웨어 없이 보는 화면. 보드에 발행자가 없으므로 현장 값은 모두 미수신이다.
    import argparse
    import yaml

    parser = argparse.ArgumentParser(description="관제 화면 단독 실행 (현장 데이터 미수신)")
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    with Path(__file__).resolve().parents[1].joinpath("config.yaml").open(encoding="utf-8") as f:
        config = yaml.safe_load(f)
    web = startDashboard(DashboardFeed(ControlRoomBoard(), config), args.host, config["web"]["port"])
    if web is None:
        raise SystemExit(1)
    print(f"관제 화면 http://{args.host}:{web.server_port}", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        web.shutdown()
        web.server_close()
