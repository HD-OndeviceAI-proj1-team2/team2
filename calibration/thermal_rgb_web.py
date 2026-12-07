"""열화상 ↔ 파이카메라(IMX500) 좌표 보정 웹 도구.

불 박스(일반 카메라)와 200℃ ROI(열화상)의 겹침을 판단하려면 열화상 좌표를 일반 카메라
좌표로 바꿔야 한다 (REQ-026, DOC-03 #24 2번). 이 도구로 그 변환 행렬을 만든다.

실행 (저장소 루트에서. 카메라는 한 프로그램만 쓸 수 있으므로 main.py는 끈 상태로)
    python -m calibration.thermal_rgb_web            # 라즈베리파이
    python -m calibration.thermal_rgb_web --fake     # 노트북에서 가짜 화면으로 확인
브라우저: http://<라즈베리파이 IP>:<config.yaml web.port>

순서
  1) [점 짝 모으기] 캡톤 히터를 바닥(배터리 놓는 높이)의 한 곳에 둔다
     → 열화상에서 가장 뜨거운 점이 자동으로 잡힌다 (다른 열원이 있으면 열화상 화면을 클릭해 직접 고름)
     → 카메라 화면에서 히터 위치를 클릭하면 (열화상 점, 카메라 점) 한 쌍이 생긴다
     → 히터를 옮겨 가며 5~6곳 반복 (네 모서리 쪽으로 넓게, 세 곳이 한 줄이 되지 않게)
  2) [겹쳐 보기·미세조정] 카메라 화면 위에 변환한 열화상을 겹쳐 보고 슬라이더로 이동·확대·회전
  3) [배터리 영역] 카메라 화면에서 배터리마다 모서리 4개를 클릭 (config.yaml calibration.battery_count개)
  4) [저장] → config.yaml calibration.file (기본 calibration/thermal_to_rgb.json). 행렬과 배터리 영역을 함께 저장
본 프로그램은 calibration.thermal_to_rgb.ThermalToRgb.load()로 그 파일을 읽는다.
"""
import argparse
import logging
import threading
import time

import cv2
import numpy as np
import yaml
from flask import Flask, Response, jsonify, request

from calibration.sources import LatestFrame, fakeTrueMatrix, startCamera, startFake, startThermal
from calibration.thermal_to_rgb import (MIN_PAIRS, THERMAL_SIZE, ZONE_CORNERS, Adjust, BatteryZone,
                                        CalibrationData, PointPair, cellsInZone, loadCalibration,
                                        maxTempInCells, saveCalibration, sortCorners, transformPoints)

VIEW_SCALE = 15            # 열화상 32x24 칸 → 화면 480x360 픽셀
REFINE_RADIUS = 1          # 뜨거운 점 중심을 다듬을 때 주변 몇 칸까지 볼지
JPEG_QUALITY = 75
STREAM_FPS = {"camera": 10, "thermal": 6, "overlay": 8, "zones": 8}

# 화면에 그리는 색 (OpenCV는 B, G, R 순서)
YELLOW, RED, GREEN, CYAN, WHITE, BLUE = (0, 255, 255), (0, 0, 255), (0, 220, 0), (255, 255, 0), (255, 255, 255), (255, 140, 0)
MAGENTA = (255, 0, 255)


# ---------------------------------------------------------------------
# 열화상에서 히터 찾기
# ---------------------------------------------------------------------
def refineSpot(t: np.ndarray, cx: int, cy: int, r: int = REFINE_RADIUS):
    """(cx, cy) 칸 주변의 온도 가중 중심. 칸 중심 = 정수 좌표"""
    rows, cols = t.shape
    y0, y1 = max(0, cy - r), min(rows, cy + r + 1)
    x0, x1 = max(0, cx - r), min(cols, cx + r + 1)
    win = t[y0:y1, x0:x1]
    wgt = np.clip(win - np.median(win), 0, None)
    if wgt.sum() <= 0:
        return float(cx), float(cy)
    ys, xs = np.mgrid[y0:y1, x0:x1]
    return float((wgt * xs).sum() / wgt.sum()), float((wgt * ys).sum() / wgt.sum())


def findHotSpot(t: np.ndarray, min_delta: float):
    """가장 뜨거운 점 (x, y, ℃). 화면 중앙값보다 min_delta℃ 이상 높지 않으면 None"""
    hi = float(t.max())
    if hi - float(np.median(t)) < min_delta:
        return None
    cy, cx = np.unravel_index(int(np.argmax(t)), t.shape)
    return (*refineSpot(t, int(cx), int(cy)), hi)


def tempAt(t: np.ndarray, x: float, y: float) -> float:
    rows, cols = t.shape
    return float(t[min(max(int(round(y)), 0), rows - 1), min(max(int(round(x)), 0), cols - 1)])


# ---------------------------------------------------------------------
# 그리기
# ---------------------------------------------------------------------
def drawText(img, s, org, color=WHITE, scale=0.5):
    org = (int(org[0]), int(org[1]))
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def ipt(p):
    return int(round(p[0])), int(round(p[1]))


def colorize(t: np.ndarray) -> np.ndarray:
    lo, hi = float(t.min()), float(t.max())
    norm = np.uint8(np.clip((t - lo) / max(hi - lo, 1e-3) * 255, 0, 255))
    return cv2.applyColorMap(norm, cv2.COLORMAP_INFERNO)


def placeholder(w, h, msg):
    img = np.zeros((h, w, 3), np.uint8)
    drawText(img, msg, (10, h // 2))
    return img


def finite(p) -> bool:
    return bool(np.all(np.isfinite(p)))


# ---------------------------------------------------------------------
# 보정 도구 상태
# ---------------------------------------------------------------------
class CalibrationTool:
    def __init__(self, cfg: dict, fake: bool = False):
        self.rgb_size = (int(cfg["rgb"]["width"]), int(cfg["rgb"]["height"]))
        self.path = cfg["calibration"]["file"]
        self.hot_min_delta = float(cfg["calibration"]["hot_min_delta"])
        self.battery_count = int(cfg["calibration"]["battery_count"])
        self.zone_points = []     # 지금 찍고 있는 배터리 영역의 점 (4개가 되면 영역 1개 완성)
        self.camera, self.thermal = LatestFrame(), LatestFrame()
        self.lock = threading.RLock()
        self.pick = None          # 열화상 화면에서 직접 고른 점 (None이면 가장 뜨거운 점 자동)
        self.alpha = 0.5          # 겹쳐 보기 투명도 (화면 표시용, 저장 안 함)
        self.show_zones = True
        self.dirty = False        # 저장하지 않은 변경이 있는지
        self.message = ""
        self.data = self._loadOrNew()
        self.true_matrix = None
        if fake:
            self.true_matrix = fakeTrueMatrix(self.rgb_size)
            startFake(self.rgb_size, self.thermal, self.camera, self.true_matrix)
        else:
            startThermal(cfg["thermal"]["refresh_hz"], self.thermal,
                         bool(cfg["thermal"].get("flip_horizontal", False)))
            startCamera(self.rgb_size, self.camera)

    def _loadOrNew(self) -> CalibrationData:
        try:
            data = loadCalibration(self.path)
        except ValueError as e:
            self.message = f"{e} — 새로 시작합니다"
            data = None
        if data is not None and tuple(data.rgb_size) != self.rgb_size:
            self.message = f"저장된 보정은 {tuple(data.rgb_size)} 해상도용이라 새로 시작합니다"
            data = None
        elif data is not None:
            self.message = f"저장된 보정을 불러왔습니다 ({len(data.pairs)}쌍)"
        return data or CalibrationData(rgb_size=self.rgb_size)

    # ---- 열화상 점 ----
    def thermalPoint(self):
        """짝으로 쓸 열화상 점 (x, y, ℃, "auto"/"pick") 또는 None"""
        t = self.thermal.get()
        if t is None:
            return None
        with self.lock:
            pick = self.pick
        if pick is not None:
            return pick[0], pick[1], tempAt(t, *pick), "pick"
        hot = findHotSpot(t, self.hot_min_delta)
        return None if hot is None else (*hot, "auto")

    # ---- 사용자 조작 ----
    def clickCamera(self, x: float, y: float) -> None:
        tp = self.thermalPoint()
        with self.lock:
            if tp is None:
                self.message = (f"열화상에서 히터를 찾지 못했습니다 "
                                f"(화면 중앙값보다 {self.hot_min_delta:g}℃ 이상 뜨거운 칸이 없음)")
                return
            self.data.pairs.append(PointPair((round(tp[0], 2), round(tp[1], 2)), (round(x, 1), round(y, 1))))
            self.pick = None
            self._pairsChanged()

    def clickThermal(self, x: float, y: float) -> None:
        t = self.thermal.get()
        if t is None:
            return
        cx = min(max(int(x // VIEW_SCALE), 0), THERMAL_SIZE[0] - 1)
        cy = min(max(int(y // VIEW_SCALE), 0), THERMAL_SIZE[1] - 1)
        with self.lock:
            self.pick = refineSpot(t, cx, cy)
            self.message = f"열화상 점을 직접 골랐습니다 ({self.pick[0]:.1f}, {self.pick[1]:.1f}). 이제 카메라 화면에서 같은 곳을 클릭하세요"

    def clickZone(self, x: float, y: float) -> None:
        """배터리 모서리 한 점. 4점이 모이면 영역 1개 완성 (클릭 순서는 상관없음)"""
        with self.lock:
            self.zone_points.append((round(x, 1), round(y, 1)))
            zid = len(self.data.battery_zones) + 1
            if len(self.zone_points) < ZONE_CORNERS:
                self.message = f"배터리 {zid}: 점 {len(self.zone_points)}/{ZONE_CORNERS}. 같은 배터리의 다음 모서리를 클릭하세요"
                return
            self.data.battery_zones.append(BatteryZone(zid, sortCorners(self.zone_points)))
            self.zone_points = []
            self.dirty = True
            n = len(self.data.battery_zones)
            self.message = (f"배터리 {zid} 영역을 만들었습니다 ({n}/{self.battery_count}). "
                            + ("다음 배터리의 모서리를 클릭하세요" if n < self.battery_count else "다 찍었으면 저장하세요"))

    def action(self, name: str) -> None:
        with self.lock:
            if name == "undo" and self.data.pairs:
                self.data.pairs.pop()
                self._pairsChanged()
            elif name == "clear":
                self.data.pairs.clear()
                self._pairsChanged()
            elif name == "auto":
                self.pick = None
                self.message = "열화상 점: 가장 뜨거운 점 자동"
            elif name == "reset_adjust":
                self.data.adjust = Adjust()
                self.dirty = True
                self.message = "미세조정을 초기화했습니다"
            elif name == "save":
                try:
                    saveCalibration(self.path, self.data)
                except OSError as e:
                    self.message = f"저장 실패: {e}"
                    return
                self.dirty = False
                self.message = f"저장했습니다: {self.path}"
                n = len(self.data.battery_zones)
                if n != self.battery_count:
                    self.message += f" — 주의: 배터리 영역 {n}개 (config.yaml battery_count는 {self.battery_count}개)"
            elif name == "reload":
                self.data = self._loadOrNew()
                self.zone_points = []
                self.dirty = False
            elif name == "zone_undo":
                if self.zone_points:
                    self.zone_points.pop()
                    self.message = f"점을 하나 지웠습니다 ({len(self.zone_points)}/{ZONE_CORNERS})"
                elif self.data.battery_zones:
                    z = self.data.battery_zones.pop()
                    self.dirty = True
                    self.message = f"배터리 {z.id} 영역을 지웠습니다"
            elif name == "zone_clear":
                self.zone_points = []
                if self.data.battery_zones:
                    self.data.battery_zones.clear()
                    self.dirty = True
                self.message = "배터리 영역을 모두 지웠습니다"

    def setAdjust(self, d: dict) -> None:
        with self.lock:
            a = self.data.adjust
            new = Adjust(float(d.get("dx", a.dx)), float(d.get("dy", a.dy)),
                         float(d.get("scale", a.scale)), float(d.get("rot_deg", a.rot_deg)))
            if new != a:
                self.data.adjust, self.dirty = new, True
            self.alpha = float(d.get("alpha", self.alpha))
            self.show_zones = bool(d.get("show_zones", self.show_zones))

    def _pairsChanged(self) -> None:
        """점 짝이 바뀌면 행렬을 다시 계산. 미세조정은 새 행렬 기준이 아니므로 초기화"""
        err = self.data.recompute()
        self.data.adjust = Adjust()
        self.dirty = True
        n = len(self.data.pairs)
        if err:
            self.message = err
        elif n < MIN_PAIRS:
            self.message = f"{n}쌍. {MIN_PAIRS - n}쌍 더 필요합니다 (그전에는 단순 확대 초기값으로 표시)"
        elif n == MIN_PAIRS:
            self.message = "4쌍으로 계산했습니다. 4쌍은 오차가 항상 0으로 나오니 1~2쌍 더 넣어 확인하세요"
        else:
            self.message = f"{n}쌍으로 계산했습니다. 평균 오차 {np.mean(self.data.errors()):.1f}px"

    # ---- 화면 ----
    def _snapshot(self):
        with self.lock:
            return list(self.data.pairs), self.data.matrix(), self.alpha, self.show_zones

    def _zoneSnapshot(self):
        with self.lock:
            return list(self.data.battery_zones), list(self.zone_points)

    def _drawZones(self, view, m, t):
        """배터리 영역(파란 사각형), 온도를 재는 열화상 칸 중심(파란 작은 점), 영역 최고 온도, 찍는 중인 점(분홍)"""
        zones, points = self._zoneSnapshot()
        for z in zones:
            poly = np.asarray(z.corners, np.float64)
            cv2.polylines(view, [np.int32(np.round(poly))], True, BLUE, 2)
            cells = cellsInZone(m, z.corners)
            for c in (transformPoints(m, cells) if len(cells) else []):
                if finite(c):
                    cv2.circle(view, ipt(c), 2, BLUE, -1)
            hi = maxTempInCells(t, cells)
            label = f"B{z.id} " + (f"{hi:.1f}C" if hi is not None else "out of thermal view")
            drawText(view, label, (poly[0][0] + 4, max(poly[0][1] - 6, 14)), BLUE)
        for i, p in enumerate(points):
            cv2.circle(view, ipt(p), 5, MAGENTA, -1)
            if i:
                cv2.line(view, ipt(points[i - 1]), ipt(p), MAGENTA, 1)

    def _drawPairsOnCamera(self, view, pairs, m):
        warped = transformPoints(m, [p.thermal for p in pairs]) if pairs else []
        for i, (p, w) in enumerate(zip(pairs, warped)):
            cv2.circle(view, ipt(p.rgb), 6, YELLOW, -1)
            drawText(view, str(i + 1), (p.rgb[0] + 8, p.rgb[1] - 8), YELLOW)
            if finite(w):
                cv2.line(view, ipt(p.rgb), ipt(w), RED, 1)
                cv2.drawMarker(view, ipt(w), RED, cv2.MARKER_TILTED_CROSS, 10, 2)

    def _drawThermalPointOnCamera(self, view, m):
        tp = self.thermalPoint()
        if tp is None:
            return
        w = transformPoints(m, [tp[:2]])[0]
        if finite(w):
            cv2.drawMarker(view, ipt(w), CYAN, cv2.MARKER_CROSS, 26, 2)
            drawText(view, f"thermal {tp[2]:.1f}C", (w[0] + 12, w[1] - 12), CYAN)

    def renderCamera(self) -> np.ndarray:
        frame = self.camera.get()
        if frame is None:
            return placeholder(*self.rgb_size, self.camera.error or "waiting for camera...")
        pairs, m, _, _ = self._snapshot()
        view = frame[:, :, :3].copy()
        self._drawPairsOnCamera(view, pairs, m)
        self._drawThermalPointOnCamera(view, m)
        return view

    def renderThermal(self) -> np.ndarray:
        t = self.thermal.get()
        w, h = THERMAL_SIZE[0] * VIEW_SCALE, THERMAL_SIZE[1] * VIEW_SCALE
        if t is None:
            return placeholder(w, h, self.thermal.error or "waiting for MLX90640...")
        pairs, _, _, _ = self._snapshot()
        view = cv2.resize(colorize(t), (w, h), interpolation=cv2.INTER_NEAREST)

        def disp(p):   # 칸 좌표(중심 = 정수) → 화면 픽셀
            return (p[0] + 0.5) * VIEW_SCALE, (p[1] + 0.5) * VIEW_SCALE

        for i, p in enumerate(pairs):
            cv2.circle(view, ipt(disp(p.thermal)), 6, GREEN, 2)
            drawText(view, str(i + 1), (disp(p.thermal)[0] + 8, disp(p.thermal)[1] - 8), GREEN)
        tp = self.thermalPoint()
        if tp is not None:
            color = CYAN if tp[3] == "pick" else WHITE
            cv2.circle(view, ipt(disp(tp)), 10, color, 2)
            drawText(view, f"{tp[2]:.1f}C" + (" (pick)" if tp[3] == "pick" else ""),
                     (disp(tp)[0] + 12, disp(tp)[1] - 12), color)
        drawText(view, f"min {t.min():.1f}C  max {t.max():.1f}C", (8, h - 10))
        return view

    def renderOverlay(self, force_zones: bool = False) -> np.ndarray:
        """카메라 위에 열화상을 겹친 화면. force_zones면 '배터리 영역 표시'가 꺼져 있어도 영역을 그림 (3번 탭)"""
        frame, t = self.camera.get(), self.thermal.get()
        if frame is None or t is None:
            return placeholder(*self.rgb_size, "need both camera and thermal")
        pairs, m, alpha, show_zones = self._snapshot()
        size = self.rgb_size
        heat = cv2.warpPerspective(colorize(t), m, size, flags=cv2.INTER_LINEAR)
        cover = cv2.warpPerspective(np.ones(t.shape, np.float32), m, size, flags=cv2.INTER_LINEAR)
        mask = (cover * alpha)[:, :, None]
        view = (frame[:, :, :3] * (1 - mask) + heat * mask).astype(np.uint8)

        tw, th = THERMAL_SIZE
        border = transformPoints(m, [[-0.5, -0.5], [tw - 0.5, -0.5], [tw - 0.5, th - 0.5], [-0.5, th - 0.5]])
        if finite(border):
            cv2.polylines(view, [np.int32(np.round(border))], True, GREEN, 1)
        if show_zones or force_zones:
            self._drawZones(view, m, t)
        self._drawPairsOnCamera(view, pairs, m)
        self._drawThermalPointOnCamera(view, m)
        return view

    # ---- 상태 (웹 화면이 0.7초마다 읽음) ----
    def stateJson(self) -> dict:
        t = self.thermal.get()
        tp = self.thermalPoint()
        with self.lock:
            m = self.data.matrix()
            errs = self.data.errors()
            pairs = [{"thermal": list(p.thermal), "rgb": list(p.rgb), "err": round(e, 1)}
                     for p, e in zip(self.data.pairs, errs)]
            fake_err = None
            if self.true_matrix is not None:   # 가짜 입력일 때만: 진짜 행렬과 몇 픽셀 차이인지
                grid = [[x, y] for x in range(0, 32, 4) for y in range(0, 24, 4)]
                diff = transformPoints(m, grid) - transformPoints(self.true_matrix, grid)
                fake_err = round(float(np.linalg.norm(diff, axis=1).mean()), 1)
            zones = []
            for z in self.data.battery_zones:
                cells = cellsInZone(m, z.corners)
                hi = maxTempInCells(t, cells)
                zones.append({"id": z.id, "corners": [list(c) for c in z.corners], "cells": int(len(cells)),
                              "max_temp": None if hi is None else round(hi, 1)})
            return {
                "camera_ok": self.camera.get() is not None, "camera_error": self.camera.error,
                "thermal_ok": t is not None, "thermal_error": self.thermal.error,
                "tmin": None if t is None else round(float(t.min()), 1),
                "tmax": None if t is None else round(float(t.max()), 1),
                "point": None if tp is None else {"x": round(tp[0], 2), "y": round(tp[1], 2),
                                                  "temp": round(tp[2], 1), "mode": tp[3]},
                "pairs": pairs, "min_pairs": MIN_PAIRS,
                "mean_err": round(float(np.mean(errs)), 1) if errs else None,
                "computed": self.data.base_matrix is not None,
                "adjust": {"dx": self.data.adjust.dx, "dy": self.data.adjust.dy,
                           "scale": self.data.adjust.scale, "rot_deg": self.data.adjust.rot_deg},
                "alpha": self.alpha, "show_zones": self.show_zones,
                "matrix": [[round(v, 5) for v in row] for row in m.tolist()],
                "dirty": self.dirty, "saved_at": self.data.created, "file": self.path,
                "rgb_size": list(self.rgb_size), "message": self.message, "fake_err": fake_err,
                "zones": zones, "zone_points": len(self.zone_points), "zone_corners": ZONE_CORNERS,
                "battery_count": self.battery_count,
            }


# ---------------------------------------------------------------------
# 웹
# ---------------------------------------------------------------------
def mjpeg(render, fps):
    while True:
        start = time.time()
        ok, jpg = cv2.imencode(".jpg", render(), [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if ok:
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg.tobytes() + b"\r\n"
        time.sleep(max(0.0, 1 / fps - (time.time() - start)))


def createApp(tool: CalibrationTool) -> Flask:
    app = Flask(__name__)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)   # 요청마다 한 줄씩 찍히지 않게
    renders = {"camera": tool.renderCamera, "thermal": tool.renderThermal, "overlay": tool.renderOverlay,
               "zones": lambda: tool.renderOverlay(force_zones=True)}

    @app.get("/")
    def index():
        return PAGE

    @app.get("/stream/<name>")
    def stream(name):
        if name not in renders:
            return Response("not found", 404)
        return Response(mjpeg(renders[name], STREAM_FPS[name]),
                        mimetype="multipart/x-mixed-replace; boundary=frame")

    @app.get("/api/state")
    def state():
        return jsonify(tool.stateJson())

    @app.post("/api/click")
    def click():
        d = request.get_json(force=True)
        x, y = float(d.get("x", 0)), float(d.get("y", 0))
        if d.get("kind") == "camera":
            tool.clickCamera(x, y)
        elif d.get("kind") == "thermal":
            tool.clickThermal(x, y)
        elif d.get("kind") == "zone":
            tool.clickZone(x, y)
        return jsonify(tool.stateJson())

    @app.post("/api/action")
    def action():
        tool.action(request.get_json(force=True).get("name", ""))
        return jsonify(tool.stateJson())

    @app.post("/api/adjust")
    def adjust():
        tool.setAdjust(request.get_json(force=True))
        return jsonify(tool.stateJson())

    return app


PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>열화상 ↔ 카메라 좌표 보정</title>
<style>
  :root { --bg:#16181d; --panel:#22252c; --text:#e8e8ea; --muted:#9aa0aa; --accent:#4f8cff;
          --ok:#3ccf7a; --warn:#ffb84d; --bad:#ff5c5c; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font:15px/1.5 system-ui, sans-serif; }
  header { padding:10px 16px; display:flex; flex-wrap:wrap; gap:8px 14px; align-items:center;
           background:var(--panel); position:sticky; top:0; z-index:1; }
  header h1 { font-size:17px; margin:0 6px 0 0; }
  nav { display:flex; gap:6px; }
  button { background:#333843; color:var(--text); border:1px solid #444a56; border-radius:6px;
           padding:6px 12px; font:inherit; cursor:pointer; }
  button:hover { border-color:var(--accent); }
  button.on { background:var(--accent); border-color:var(--accent); color:#fff; }
  button.save { background:#1f5d3a; border-color:#2b7a4d; }
  button.save.dirty { background:#8a5a12; border-color:#b07418; }
  main { padding:12px 16px 40px; }
  section { display:none; } section.on { display:block; }
  .imgs { display:flex; flex-wrap:wrap; gap:12px; align-items:flex-start; }
  figure { margin:0; } figcaption { color:var(--muted); font-size:13px; margin-top:4px; }
  figure img { display:block; max-width:100%; border-radius:6px; background:#000; }
  img[data-click] { cursor:crosshair; outline:2px solid var(--warn); }
  .bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:10px 0; }
  .guide { background:var(--panel); border-radius:8px; padding:10px 14px; margin:0 0 10px; }
  .guide ol { margin:4px 0; padding-left:20px; }
  #msg { background:#2a2f3a; border-left:4px solid var(--accent); padding:6px 12px; margin:0 0 10px; border-radius:4px; }
  #status { color:var(--muted); font-size:13px; }
  .ok { color:var(--ok); } .warn { color:var(--warn); } .bad { color:var(--bad); }
  table { border-collapse:collapse; font-size:13px; margin-top:8px; }
  td, th { padding:3px 10px; border-bottom:1px solid #333843; text-align:right; }
  .sliders { display:grid; grid-template-columns:auto minmax(160px, 360px) 70px; gap:6px 10px; align-items:center;
             background:var(--panel); padding:10px 14px; border-radius:8px; max-width:560px; }
  .sliders output { font-variant-numeric:tabular-nums; }
  .legend span { margin-right:12px; font-size:13px; }
  pre { background:var(--panel); padding:8px; border-radius:6px; font-size:12px; margin:8px 0 0; display:inline-block; }
</style></head><body>
<header>
  <h1>열화상 ↔ 카메라 좌표 보정</h1>
  <nav>
    <button data-tab="pairs" class="on">1. 점 짝 모으기</button>
    <button data-tab="overlay">2. 겹쳐 보기·미세조정</button>
    <button data-tab="zones">3. 배터리 영역</button>
  </nav>
  <button id="save" class="save" data-act="save">저장</button>
  <span id="status"></span>
</header>
<main>
  <div id="msg">-</div>

  <section id="tab-pairs" class="on">
    <div class="guide"><ol>
      <li>캡톤 히터를 배터리를 놓는 높이의 바닥 한 곳에 둡니다. 열화상의 <b>흰 원</b>이 히터에 잡히는지 봅니다.
        (다른 열원이 잡히면 열화상 화면에서 히터를 클릭해 직접 고름 → <b>하늘색 원</b>)</li>
      <li><b>카메라 화면</b>에서 히터 위치를 클릭하면 한 쌍이 저장됩니다.</li>
      <li>히터를 옮겨 <b>5~6곳</b> 반복합니다. 네 모서리 쪽으로 넓게, 세 곳이 한 줄이 되지 않게 놓으세요.</li>
      <li>4쌍부터 행렬이 계산되고, 카메라 화면의 <b>빨간 X</b>(변환한 열화상 점)가 <b>노란 점</b>(클릭한 점)에 가까울수록 정확합니다.</li>
    </ol></div>
    <div class="bar">
      <button data-act="undo">마지막 쌍 지우기</button>
      <button data-act="clear">모두 지우기</button>
      <button data-act="auto">열화상 점: 자동(가장 뜨거운 점)</button>
      <span id="point"></span>
    </div>
    <div class="imgs">
      <figure><img data-src="/stream/camera" data-click="camera"><figcaption>카메라 (히터 위치 클릭)</figcaption></figure>
      <figure><img data-src="/stream/thermal" data-click="thermal"><figcaption>열화상 (자동이 틀릴 때만 클릭)</figcaption></figure>
    </div>
    <table id="pairs"></table>
  </section>

  <section id="tab-overlay">
    <div class="guide">카메라 화면 위에 변환한 열화상을 겹쳤습니다. 히터를 여러 곳에 두고 <b>뜨거운 색이 히터 위에 오는지</b> 확인하고,
      어긋나면 슬라이더로 맞춘 뒤 <b>저장</b>하세요. 슬라이더를 클릭한 뒤 방향키로 1칸씩 움직일 수 있습니다.
      점 짝을 더하거나 지우면 미세조정은 초기화됩니다.</div>
    <div class="sliders">
      <label for="dx">좌우 이동 (px)</label><input type="range" id="dx" min="-160" max="160" step="1"><output id="dx-v"></output>
      <label for="dy">상하 이동 (px)</label><input type="range" id="dy" min="-120" max="120" step="1"><output id="dy-v"></output>
      <label for="scale">확대 (%)</label><input type="range" id="scale" min="80" max="120" step="0.2"><output id="scale-v"></output>
      <label for="rot_deg">회전 (°)</label><input type="range" id="rot_deg" min="-15" max="15" step="0.1"><output id="rot_deg-v"></output>
      <label for="alpha">열화상 진하기 (%)</label><input type="range" id="alpha" min="0" max="100" step="5"><output id="alpha-v"></output>
      <label for="show_zones">배터리 영역 표시</label><input type="checkbox" id="show_zones"><span></span>
    </div>
    <div class="bar"><button data-act="reset_adjust">미세조정 초기화</button></div>
    <div class="legend"><span style="color:#3ccf7a">초록 테두리 = 열화상 시야</span>
      <span style="color:#008cff">파란 사각형 = 배터리 영역(3번 탭)</span>
      <span style="color:#00ffff">하늘색 + = 지금 열화상 점</span>
      <span style="color:#ffff00">노란 점 = 클릭한 점</span> <span style="color:#ff0000">빨간 X = 변환한 열화상 점</span></div>
    <div class="imgs" style="margin-top:8px">
      <figure><img data-src="/stream/overlay"><figcaption>겹쳐 보기</figcaption></figure>
    </div>
    <div>변환 행렬 (열화상 칸 → 카메라 픽셀)<br><pre id="matrix">-</pre></div>
  </section>

  <section id="tab-zones">
    <div class="guide"><ol>
      <li>1·2번 보정을 먼저 끝냅니다. 배터리 온도는 그 행렬로 찾은 열화상 칸에서 잽니다.</li>
      <li>화면에서 배터리 한 개의 <b>모서리 4개</b>를 클릭합니다 (순서 상관없음, <b>분홍 점</b>).
        4번째 점을 찍으면 영역이 생깁니다 (<b>파란 사각형</b>). 번호는 찍은 순서대로 1, 2, 3…</li>
      <li>배터리 수만큼 반복한 뒤 <b>저장</b>합니다. 잘못 찍었으면 [마지막 점/영역 지우기].</li>
      <li><b>파란 작은 점</b> = 온도를 재는 열화상 칸 중심. 히터를 배터리 자리에 올려 그 배터리 온도만 오르는지 확인하세요.</li>
    </ol></div>
    <div class="bar">
      <button data-act="zone_undo">마지막 점/영역 지우기</button>
      <button data-act="zone_clear">영역 모두 지우기</button>
      <span id="zone-info"></span>
    </div>
    <div class="imgs">
      <figure><img data-src="/stream/zones" data-click="zone"><figcaption>카메라 + 열화상 (배터리 모서리 클릭)</figcaption></figure>
    </div>
    <table id="zones"></table>
  </section>
</main>
<script>
const BLANK = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==';
const $ = s => document.querySelector(s);
let st = {};

function showTab(name) {
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('section').forEach(sec => {
    const on = sec.id === 'tab-' + name;
    sec.classList.toggle('on', on);
    // 보이는 탭의 영상만 받아서 라즈베리파이 부담을 줄임
    sec.querySelectorAll('img[data-src]').forEach(img => { img.src = on ? img.dataset.src + '?' + Date.now() : BLANK; });
  });
  try { localStorage.setItem('calib_tab', name); } catch (e) {}
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => showTab(b.dataset.tab));

async function post(url, body) {
  try {
    const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    render(await r.json());
  } catch (e) { $('#status').innerHTML = '<span class="bad">연결 끊김</span>'; }
}
document.querySelectorAll('[data-act]').forEach(b => b.onclick = () => {
  if (b.dataset.act === 'clear' && !confirm('점 짝을 모두 지울까요?')) return;
  if (b.dataset.act === 'zone_clear' && !confirm('배터리 영역을 모두 지울까요?')) return;
  post('/api/action', {name: b.dataset.act});
});
document.querySelectorAll('img[data-click]').forEach(img => img.addEventListener('click', e => {
  if (!img.naturalWidth) return;
  const r = img.getBoundingClientRect();
  post('/api/click', {kind: img.dataset.click,
    x: (e.clientX - r.left) * img.naturalWidth / r.width,
    y: (e.clientY - r.top) * img.naturalHeight / r.height});
}));

// 슬라이더: 움직이는 동안 0.1초마다 서버로 보냄
const SL = {dx: [1, 0], dy: [1, 0], scale: [100, 1], rot_deg: [1, 1], alpha: [100, 0]};
let pending = null, timer = null;
function sliderValues() {
  const v = {};
  for (const k in SL) v[k] = +$('#' + k).value / SL[k][0];
  v.show_zones = $('#show_zones').checked;
  return v;
}
function showSliderText() { for (const k in SL) $('#' + k + '-v').textContent = (+$('#' + k).value).toFixed(SL[k][1]); }
for (const k of [...Object.keys(SL), 'show_zones']) {
  $('#' + k).addEventListener('input', () => {
    showSliderText();
    pending = sliderValues();
    if (!timer) timer = setTimeout(() => { timer = null; const p = pending; pending = null; post('/api/adjust', p); }, 100);
  });
}

function render(j) {
  st = j;
  const dev = (ok, err, name) => ok ? `${name} <span class="ok">OK</span>` : `${name} <span class="bad">${err || '대기 중'}</span>`;
  const temps = j.tmax == null ? '' : ` (${j.tmin}~${j.tmax}°C)`;
  const saved = j.saved_at ? new Date(j.saved_at * 1000).toLocaleString('ko-KR', {timeZone: 'Asia/Seoul'}) : '저장 기록 없음';
  $('#status').innerHTML = dev(j.camera_ok, j.camera_error, '카메라') + ' · ' + dev(j.thermal_ok, j.thermal_error, '열화상') + temps
    + ` · 점 짝 ${j.pairs.length}개` + (j.computed ? ' <span class="ok">계산됨</span>' : ` <span class="warn">${j.min_pairs}개 필요</span>`)
    + (j.mean_err != null ? ` · 평균 오차 ${j.mean_err}px` : '')
    + (j.fake_err != null ? ` · [가짜 입력] 정답과 차이 ${j.fake_err}px` : '')
    + ` · 배터리 영역 ` + (j.zones.length === j.battery_count ? `<span class="ok">${j.zones.length}/${j.battery_count}</span>`
                                                            : `<span class="warn">${j.zones.length}/${j.battery_count}</span>`)
    + ` · ${j.dirty ? '<span class="warn">저장 안 한 변경 있음</span>' : '저장됨: ' + saved}`;
  $('#save').classList.toggle('dirty', j.dirty);
  $('#msg').textContent = j.message || '-';
  $('#point').innerHTML = j.point
    ? `열화상 점 (${j.point.x}, ${j.point.y}) ${j.point.temp}°C · ${j.point.mode === 'pick' ? '<b>직접 고름</b>' : '자동'}`
    : '<span class="warn">열화상에서 히터를 찾지 못함</span>';
  $('#pairs').innerHTML = j.pairs.length ? '<tr><th>#</th><th>열화상 (칸)</th><th>카메라 (px)</th><th>오차 (px)</th></tr>'
    + j.pairs.map((p, i) => `<tr><td>${i + 1}</td><td>${p.thermal[0].toFixed(2)}, ${p.thermal[1].toFixed(2)}</td>`
      + `<td>${p.rgb[0].toFixed(0)}, ${p.rgb[1].toFixed(0)}</td><td>${p.err}</td></tr>`).join('') : '';
  $('#zone-info').textContent = j.zone_points
    ? `배터리 ${j.zones.length + 1}: 점 ${j.zone_points}/${j.zone_corners}`
    : `다음: 배터리 ${j.zones.length + 1}의 모서리 클릭`;
  $('#zones').innerHTML = j.zones.length ? '<tr><th>배터리</th><th>모서리 (카메라 px)</th><th>열화상 칸 수</th><th>최고 온도</th></tr>'
    + j.zones.map(z => `<tr><td>${z.id}</td><td>${z.corners.map(c => c[0].toFixed(0) + ',' + c[1].toFixed(0)).join(' / ')}</td>`
      + `<td>${z.cells || '<span class="bad">0 (시야 밖)</span>'}</td><td>${z.max_temp == null ? '-' : z.max_temp + '°C'}</td></tr>`).join('') : '';
  // 사용자가 슬라이더를 움직이는 중이 아니면 서버 값으로 맞춤
  if (!timer && !pending) {
    const a = {...j.adjust, alpha: j.alpha};
    for (const k in SL) if (document.activeElement !== $('#' + k)) $('#' + k).value = a[k] * SL[k][0];
    $('#show_zones').checked = j.show_zones;
    showSliderText();
  }
  $('#matrix').textContent = j.matrix.map(r => r.map(v => v.toFixed(5).padStart(12)).join(' ')).join('\\n');
}

async function poll() {
  try { render(await (await fetch('/api/state')).json()); }
  catch (e) { $('#status').innerHTML = '<span class="bad">연결 끊김</span>'; }
  setTimeout(poll, 700);
}
let first = 'pairs';
try { first = localStorage.getItem('calib_tab') || 'pairs'; } catch (e) {}
showTab(document.getElementById('tab-' + first) ? first : 'pairs');
poll();
</script>
</body></html>
"""


def main():
    p = argparse.ArgumentParser(description="열화상 ↔ 파이카메라 좌표 보정 웹 도구")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--port", type=int, help="기본값: config.yaml web.port")
    p.add_argument("--fake", action="store_true", help="카메라 없이 가짜 화면으로 실행 (노트북 확인용)")
    args = p.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    tool = CalibrationTool(cfg, fake=args.fake)
    host, port = cfg["web"]["host"], args.port or cfg["web"]["port"]
    print(f"브라우저에서 열기: http://<라즈베리파이 IP>:{port}   (끝내려면 Ctrl+C)")
    print("주의: 비밀번호가 없으므로 같은 네트워크의 누구나 접속할 수 있습니다")
    createApp(tool).run(host=host, port=port, threaded=True)


if __name__ == "__main__":
    main()
