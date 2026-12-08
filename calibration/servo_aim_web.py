"""분사 조준 보정 웹 도구: 파이카메라 좌표 ↔ 서보 방향 맞추기.

불 박스 바닥 가운데(일반 카메라 픽셀)를 향해 서보를 돌리려면 (REQ-031, 038)
  ① 카메라 픽셀 → 바닥 좌표(cm)   : A4 용지 네 모서리 클릭
  ② 바닥 좌표 → 서보 각도         : 펌프 위치(줄자) + 점 짝으로 중앙 방향·반전·배율 자동 계산 + 트림 미세조정
을 정해야 한다. 결과는 output/actuators_config.py AIM_CALIBRATION_FILE (기본 calibration/servo_aim.json)에 저장하고,
output/output_controller.py가 calibration.servo_aim.loadAimCalculator()로 읽는다.

실행 (저장소 루트에서. 카메라·서보는 한 프로그램만 쓸 수 있으므로 main.py·열화상 보정 도구는 끈 상태로)
    python -m calibration.servo_aim_web            # 라즈베리파이
    python -m calibration.servo_aim_web --fake     # 노트북에서 가짜 화면·가짜 서보 핀으로 확인
브라우저: http://<라즈베리파이 IP>:<config.yaml web.port>

시험 분사 (물)
  버튼을 누를 때만 TEST_SPRAY_MAX_SEC 이하로 짧게 분사하고, 시간이 지나면 펌프를 끈다.
  물이 떨어진 곳을 클릭하면 → 방향 점 짝(서보 각도) + 분사표(거리 → 세기)가 함께 채워진다.
  펌프는 시작·종료·예외 때, 그리고 서보를 손으로 움직일 때 꺼진다 (REQ-038).
  물이 라즈베리파이·드라이버·어댑터에 튀지 않게 노즐 방향을 먼저 확인하고, 펌프는 물에 잠근 상태로 쓴다.

서보·펌프 전원은 외부 어댑터 5V, GND는 라즈베리파이와 공통 (output/servo.py, output/water_pump.py 참고).
"""
import argparse
import logging
import math
import threading
import time

import cv2
import numpy as np
import yaml
from flask import Flask, Response, jsonify, request

from calibration.servo_aim import (MIN_FIT_PAIRS, MIN_SPRAY_POINTS, SERVO_LIMIT, AimPair, AimParams,
                                   FloorCalib, ServoAimData, SprayPoint, buildAimCalculator, directionOf,
                                   fitAim, loadServoAim, saveServoAim)
from calibration.sources import LatestFrame, fakeServoScene, startCamera
from calibration.thermal_to_rgb import computeHomography, transformPoints

JPEG_QUALITY = 75
STREAM_FPS = 10
RAY_CM = 80.0                  # 화면에 그리는 노즐 방향선 길이 (cm)
GAIN_OK_RANGE = (0.7, 1.4)     # 자동 계산한 배율이 이 범위를 벗어나면 펌프 위치를 다시 재 보라고 안내
PAPER_DEFAULT_CM = (29.7, 21.0)
TEST_SPRAY_MIN_SEC = 0.3       # 시험 분사 시간 범위 (초). 최대값은 펌프의 자동 꺼짐 시간으로도 걸어 둠
TEST_SPRAY_MAX_SEC = 2.0
FAKE_REACH_CM = (10.0, 30.0)   # 가짜 입력: 물이 떨어지는 거리 = 10 + 30 × 세기 (cm)
FAKE_SPLASH_SEC = 4.0          # 가짜 입력: 물 자국을 화면에 보여 주는 시간
CORNER_NAMES = ["왼쪽 위", "오른쪽 위", "오른쪽 아래", "왼쪽 아래"]
CORNER_LABELS = ["TL", "TR", "BR", "BL"]

YELLOW, RED, GREEN, CYAN, WHITE, BLUE, GRAY, ORANGE = (
    (0, 255, 255), (0, 0, 255), (0, 220, 0), (255, 255, 0), (255, 255, 255), (255, 140, 0),
    (170, 170, 170), (0, 165, 255))


# ---------------------------------------------------------------------
# 그리기
# ---------------------------------------------------------------------
def drawText(img, s, org, color=WHITE, scale=0.5):
    org = (int(org[0]), int(org[1]))
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(img, s, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def ipt(p):
    """화면 좌표를 정수로. 너무 먼 점(수평선 너머)은 OpenCV가 다룰 수 있게 잘라 둠"""
    return int(np.clip(round(p[0]), -10000, 10000)), int(np.clip(round(p[1]), -10000, 10000))


def finite(p) -> bool:
    return bool(np.all(np.isfinite(p)))


def placeholder(w, h, msg):
    img = np.zeros((h, w, 3), np.uint8)
    drawText(img, msg, (10, h // 2))
    return img


def drawFloorLine(img, floor_to_px, a, b, color, thick):
    """바닥 좌표 a → b 선분을 카메라 화면에 그림 (원근 때문에 여러 점으로 나눠 변환)"""
    pts = transformPoints(floor_to_px, np.linspace(a, b, 12))
    pts = [ipt(p) for p in pts if finite(p)]
    if len(pts) >= 2:
        cv2.polylines(img, [np.int32(pts)], False, color, thick, cv2.LINE_AA)


# ---------------------------------------------------------------------
# 보정 도구 상태
# ---------------------------------------------------------------------
class ServoAimTool:
    def __init__(self, cfg: dict, aim_file: str, fake: bool = False):
        self.rgb_size = (int(cfg["rgb"]["width"]), int(cfg["rgb"]["height"]))
        self.path = aim_file
        self.lock = threading.RLock()
        self.camera = LatestFrame()
        self.fake = None
        self.mode = "pair"            # 카메라 클릭 동작: pair(점 짝 추가) / test(조준 테스트) / pump(펌프 위치)
        self.floor_active = False     # 바닥 보정(A4 모서리 클릭) 중인지
        self.floor_clicks = []
        self.floor_size = PAPER_DEFAULT_CM
        self.test = None             # 마지막 조준 테스트 결과
        self.dirty = False
        self.message = ""
        self.data = self._loadOrNew()

        from output.output_controller import HOME_ANGLE, PUMP_PWM_HZ, SERVO_DETACH_SEC   # 본 프로그램과 같은 값
        self.home_angle = float(HOME_ANGLE)
        self.angle = self.home_angle  # 마지막으로 보낸 서보 각도
        self.servo, self.servo_info, self.servo_error = None, "", None
        self.pump, self.pump_info, self.pump_error = None, "", None
        self.last_spray = None        # 마지막 시험 분사 (물 떨어진 곳 클릭을 기다리는 중이면 값이 있음)
        self.spray_run = 0            # 몇 번째 분사인지 (이전 분사의 끄기 타이머가 늦게 실행돼도 무시)
        self.prev_mode = "pair"       # 물 떨어진 곳을 찍은 뒤 돌아갈 클릭 모드
        self.splash = None            # 가짜 입력: (바닥 x, y, 시각)
        self._factory = self._pinFactory(fake)
        self._startServo(SERVO_DETACH_SEC)
        self._startPump(PUMP_PWM_HZ)

        if fake:
            self._setupFake()
        else:
            startCamera(self.rgb_size, self.camera)

    def _loadOrNew(self) -> ServoAimData:
        try:
            data = loadServoAim(self.path)
        except ValueError as e:
            self.message = f"{e} — 새로 시작합니다"
            data = None
        if data is not None and tuple(data.rgb_size) != self.rgb_size:
            self.message = f"저장된 보정은 {tuple(data.rgb_size)} 해상도용이라 새로 시작합니다"
            data = None
        elif data is not None:
            self.message = f"저장된 보정을 불러왔습니다 (점 짝 {len(data.pairs)}개)"
        return data or ServoAimData(rgb_size=self.rgb_size)

    @staticmethod
    def _pinFactory(fake):
        """가짜 입력이면 gpiozero 가짜 핀(PWM 가능), 아니면 None(실제 GPIO)"""
        if not fake:
            return None
        try:
            from gpiozero.pins.mock import MockFactory, MockPWMPin
            return MockFactory(pin_class=MockPWMPin)
        except Exception:
            return None

    def _startServo(self, detach_sec):
        """output.servo.Servo를 그대로 씀. 연결 실패하면 계산만 하고 화면은 계속 동작"""
        try:
            from output import Servo, actuators_config as ac
            self.servo = Servo(ac.SERVO_PIN, min_pulse=ac.SERVO_MIN_PULSE, max_pulse=ac.SERVO_MAX_PULSE,
                               pin_factory=self._factory, detach_sec=detach_sec)
            self.servo_info = f"GPIO{ac.SERVO_PIN}" + (" (가짜 핀)" if self._factory else "")
            self.servo.move(self.angle)
        except Exception as e:
            self.servo = None
            self.servo_error = f"서보 연결 실패: {e} — 계산·화면만 동작"

    def _startPump(self, pwm_hz):
        """output.water_pump.WaterPump를 그대로 씀 (만들 때 꺼진 상태). 자동 꺼짐 = TEST_SPRAY_MAX_SEC"""
        try:
            from output import WaterPump, actuators_config as ac
            pin = ac.PUMPS["pump1"]
            self.pump = WaterPump(pin, active_high=ac.PUMP_ACTIVE_HIGH, pin_factory=self._factory, name="pump1",
                                  pwm_frequency=pwm_hz, max_on_sec=TEST_SPRAY_MAX_SEC)
            self.pump_info = (f"GPIO{pin}, " + (f"PWM {pwm_hz}Hz (세기 조절)" if pwm_hz else "켜기/끄기만 (항상 100%)")
                              + (" (가짜 핀)" if self._factory else ""))
        except Exception as e:
            self.pump = None
            self.pump_error = f"펌프 연결 실패: {e} — 시험 분사 불가"

    def _setupFake(self):
        """가짜 장면: '진짜' 바닥·조준값을 정해 두고, 보정 결과가 그 값에 가까워지는지 본다"""
        corners = [(180, 130), (470, 118), (492, 338), (168, 350)]
        sx, sy = self.rgb_size[0] / 640, self.rgb_size[1] / 480
        corners = [(x * sx, y * sy) for x, y in corners]
        paper = [(0, 0), (PAPER_DEFAULT_CM[0], 0), PAPER_DEFAULT_CM, (0, PAPER_DEFAULT_CM[1])]
        self.fake = {
            "floor_to_px": computeHomography(paper, corners),
            "truth": AimParams(pump_x=-8.0, pump_y=32.0, center_heading=-35.0, reverse=True, gain=1.08, trim=3.0),
            "corners": corners,
        }

    def close(self):
        """펌프를 가장 먼저 끄고 핀 반납 (REQ-038)"""
        for dev in (self.pump, self.servo):
            if dev is not None:
                try:
                    dev.close()
                except Exception as e:
                    print(f"[종료] 장치 반납 실패: {e}")

    # ---- 펌프 ----
    def stopPump(self, note: str = "") -> None:
        with self.lock:
            self.spray_run += 1                # 진행 중인 끄기 타이머 무효화
            if self.pump is not None:
                try:
                    self.pump.off()
                except Exception as e:
                    self.pump_error = f"펌프 끄기 실패: {e}"
            if self.servo is not None:
                try:
                    self.servo.hold(False)     # 분사가 끝났으니 붙잡기를 풂 (SERVO_DETACH_SEC 뒤 신호 끊김)
                except Exception as e:
                    self.servo_error = f"서보 명령 실패: {e}"
            if note:
                self.message = note

    def spray(self, power: float, seconds: float, at_target: bool = False) -> None:
        """버튼을 눌렀을 때만: 짧게 분사하고 seconds 뒤에 끔. at_target이면 조준 테스트 목표 거리의 분사표 세기"""
        with self.lock:
            if self.pump is None:
                self.message = self.pump_error or "펌프가 없습니다"
                return
            seconds = float(min(max(seconds, TEST_SPRAY_MIN_SEC), TEST_SPRAY_MAX_SEC))
            target = None
            if at_target:
                if self.test is None:
                    self.message = "먼저 [조준 테스트] 모드에서 바닥을 클릭해 목표를 정하세요"
                    return
                target = self.test["floor"]
                table = self.data.sprayTable()
                power = float(np.interp(self.test["distance"], *zip(*table))) if table else 1.0
            power = float(min(max(power, 0.0), 1.0))
            if not self.pump.use_pwm:
                power = 1.0
            try:
                if self.servo is not None:
                    self.servo.hold(True)       # 분사하는 동안 서보를 붙잡음 (본 프로그램과 같은 조건. 힘이 풀리면 물 압력에 밀림)
                self.pump.off()                 # 자동 꺼짐 상태 풀기
                if not self.pump.on(power):
                    self.stopPump("펌프를 켜지 못했습니다")   # 서보 붙잡기도 풂
                    return
            except Exception as e:
                self.stopPump(f"분사 실패: {e}")
                return
            self.spray_run += 1
            run = self.spray_run
            self.last_spray = {"angle": self.angle, "power": round(power, 3), "seconds": seconds,
                               "target": target, "time": time.time()}
            if self.mode != "landing":
                self.prev_mode = self.mode
            self.mode = "landing"
            self.message = (f"분사 {power * 100:.0f}% {seconds:.1f}초"
                            + (f" (목표 거리 {self.test['distance']:.0f} cm, "
                               + ("분사표 세기" if self.data.sprayTable() else "분사표 없음 → 100%") + ")"
                               if at_target else "")
                            + " → 물이 떨어진 곳을 카메라 화면에서 클릭하세요")
            if self.fake is not None:
                self._fakeSplash(power)

        def end():
            with self.lock:
                if run == self.spray_run:
                    self.stopPump()
        timer = threading.Timer(seconds, end)
        timer.daemon = True
        timer.start()

    def _fakeSplash(self, power):
        t = self.fake["truth"]
        d = math.radians(directionOf(t, self.angle))
        reach = FAKE_REACH_CM[0] + FAKE_REACH_CM[1] * power
        self.splash = (t.pump_x + reach * math.cos(d), t.pump_y + reach * math.sin(d), time.time())

    def _landingClick(self, x, y, fx, fy):
        """시험 분사 뒤 물이 떨어진 곳: 방향 점 짝 + 분사 점을 함께 추가"""
        s = self.last_spray
        if s is None:
            self.message = "먼저 [시험 분사]를 하세요"
            return
        if abs(s["angle"] - self.angle) > 1e-6:
            self.message = "분사한 뒤 서보가 움직였습니다. 다시 분사하세요"
            self.last_spray = None
            return
        px = (round(x, 1), round(y, 1))
        self.data.pairs.append(AimPair(round(s["angle"], 2), px, "water"))
        self.data.spray_points.append(SprayPoint(round(s["angle"], 2), s["power"], px))
        self.last_spray, self.mode, self.dirty = None, self.prev_mode, True
        self._refit()
        p = self.data.params
        dist = math.hypot(fx - p.pump_x, fy - p.pump_y)
        note = f"\n물 떨어진 곳 ({fx:.1f}, {fy:.1f}) cm, 펌프에서 {dist:.1f} cm ← 세기 {s['power'] * 100:.0f}%"
        if s["target"] is not None:
            note += f" · 목표와 {math.hypot(fx - s['target'][0], fy - s['target'][1]):.1f} cm 차이"
        n = len(self.data.spray_points)
        if self.data.sprayTable() is None:
            note += f" · 분사표는 거리가 다른 점 {MIN_SPRAY_POINTS}개부터 (지금 {n}개)"
        self.message += note

    # ---- 서보 ----
    def moveServo(self, angle: float, keep_pump: bool = False) -> float:
        p = self.data.params
        angle = float(min(max(angle, p.servo_min, -SERVO_LIMIT), p.servo_max, SERVO_LIMIT))
        with self.lock:
            if not keep_pump and self.pump is not None and self.pump.is_on:
                self.stopPump("서보를 움직여서 분사를 멈췄습니다")   # 엉뚱한 곳에 뿌리지 않게
            self.angle = angle
            if self.servo is not None:
                try:
                    self.servo.move(angle)
                except Exception as e:
                    self.servo_error = f"서보 명령 실패: {e}"
        return angle

    # ---- 카메라 클릭 ----
    def click(self, x: float, y: float) -> None:
        with self.lock:
            if self.floor_active:
                self._floorClick(x, y)
                return
            h = self.data.homography()
            if h is None:
                self.message = "먼저 [1. 바닥 보정]에서 A4 네 모서리를 클릭하세요"
                return
            fx, fy = transformPoints(h, [[x, y]])[0]
            if not finite((fx, fy)):
                self.message = "그 점은 바닥 좌표로 바꿀 수 없습니다"
                return
            if self.mode == "pump":
                self.data.params.pump_x, self.data.params.pump_y = round(float(fx), 1), round(float(fy), 1)
                self.dirty = True
                self.message = f"펌프 위치 = ({fx:.1f}, {fy:.1f}) cm. 줄자로 잰 값과 비교해 보세요"
                if len(self.data.pairs) >= MIN_FIT_PAIRS:
                    self._refit()
            elif self.mode == "pair":
                self.data.pairs.append(AimPair(round(self.angle, 2), (round(x, 1), round(y, 1))))
                self.dirty = True
                self._refit()
            elif self.mode == "test":
                self._aimTest(x, y)
            elif self.mode == "landing":
                self._landingClick(x, y, float(fx), float(fy))

    def _floorClick(self, x, y):
        self.floor_clicks.append((round(x, 1), round(y, 1)))
        if len(self.floor_clicks) < 4:
            self.message = f"{CORNER_NAMES[len(self.floor_clicks)]} 모서리를 클릭하세요 ({len(self.floor_clicks)}/4)"
            return
        floor = FloorCalib(list(self.floor_clicks), self.floor_size[0], self.floor_size[1])
        try:
            floor.homography()
        except ValueError as e:
            self.floor_clicks = []
            self.message = f"다시 해 주세요: {e}"
            return
        self.data.floor = floor
        self.floor_active, self.floor_clicks = False, []
        self.dirty = True
        self.message = "바닥 보정 완료. 초록 테두리가 용지와 맞는지 확인하세요"
        if len(self.data.pairs) >= MIN_FIT_PAIRS:
            self._refit()

    def _aimTest(self, x, y):
        try:
            aim = buildAimCalculator(self.data)
        except Exception as e:     # 바닥 보정 없음, 값이 범위 밖 등
            self.message = f"조준 계산 불가: {e}"
            return
        r = aim.solve(x, y)
        if r is None:
            self.message = "그 점은 바닥 좌표로 바꿀 수 없습니다"
            return
        self.moveServo(r["angle"])
        self.test = {"px": [round(x, 1), round(y, 1)], "floor": [round(v, 1) for v in r["floor"]],
                     "distance": round(r["distance"], 1), "bearing": round(r["bearing"], 1),
                     "command": round(r["command"], 1), "angle": round(r["angle"], 1),
                     "out_of_range": r["out_of_range"]}
        self.message = (f"조준: 바닥 ({r['floor'][0]:.1f}, {r['floor'][1]:.1f}) cm, 거리 {r['distance']:.0f} cm "
                        f"→ 서보 {r['angle']:+.1f}°" + ("  ⚠ 서보 범위 밖 (본 프로그램은 분사 안 함)" if r["out_of_range"] else ""))

    def _refit(self):
        """점 짝으로 중앙 방향·반전·배율 다시 계산 (트림은 0으로)"""
        n = len(self.data.pairs)
        pts = self.data.pairFloorPoints()
        if pts is None:
            self.message = "바닥 보정을 먼저 하세요"
            return
        if n < MIN_FIT_PAIRS:
            self.message = f"점 짝 {n}개. {MIN_FIT_PAIRS - n}개 더 필요합니다 (서보를 다른 각도로 돌려서)"
            return
        try:
            self.data.params = fitAim(self.data.params, [p.angle for p in self.data.pairs], pts)
        except ValueError as e:
            self.message = str(e)
            return
        p = self.data.params
        errs = [abs(e) for e in self.data.pairErrors() if e is not None]
        self.message = (f"점 짝 {n}개로 계산: 중앙 방향 {p.center_heading:.1f}°, 반전 {'예' if p.reverse else '아니오'}, "
                        f"배율 {p.gain:.2f}, 평균 오차 {np.mean(errs):.1f}°")
        if n == MIN_FIT_PAIRS:
            self.message += " — 2개는 오차가 항상 0이니 1~3개 더 찍어 확인하세요"
        if not GAIN_OK_RANGE[0] <= p.gain <= GAIN_OK_RANGE[1]:
            self.message += " ⚠ 배율이 1에서 많이 벗어났습니다. 펌프 위치(줄자)를 다시 확인하세요"

    # ---- 버튼 ----
    def action(self, name: str, body: dict) -> None:
        with self.lock:
            if name == "floor_start":
                w, h = float(body.get("width_cm", 0)), float(body.get("height_cm", 0))
                if not (w > 0 and h > 0 and math.isfinite(w) and math.isfinite(h)):
                    self.message = "용지 가로·세로(cm)를 0보다 크게 입력하세요"
                    return
                self.floor_size = (w, h)
                self.floor_active, self.floor_clicks = True, []
                self.message = f"{CORNER_NAMES[0]} 모서리를 클릭하세요 (0/4)"
            elif name == "floor_undo" and self.floor_clicks:
                self.floor_clicks.pop()
            elif name == "floor_cancel":
                self.floor_active, self.floor_clicks = False, []
                self.message = "바닥 보정 취소"
            elif name == "pair_undo" and self.data.pairs:
                self.data.pairs.pop()
                self.dirty = True
                self._refit()
            elif name == "pair_clear":
                self.data.pairs.clear()
                self.dirty = True
                self.message = "점 짝을 모두 지웠습니다"
            elif name == "refit":
                self._refit()
                self.dirty = True
            elif name == "home":
                self.moveServo(self.home_angle)
            elif name == "pump_stop":
                self.stopPump("펌프 정지")
            elif name == "spray_undo" and self.data.spray_points:
                self.data.spray_points.pop()
                self.dirty = True
                self.message = "마지막 분사 점을 지웠습니다 (방향 점 짝은 [마지막 짝 지우기]로 따로 지움)"
            elif name == "spray_clear":
                self.data.spray_points.clear()
                self.dirty = True
                self.message = "분사 점을 모두 지웠습니다"
            elif name == "save":
                try:
                    saveServoAim(self.path, self.data)
                except OSError as e:
                    self.message = f"저장 실패: {e}"
                    return
                self.dirty = False
                self.message = f"저장했습니다: {self.path}"
            elif name == "reload":
                self.data, self.dirty, self.test = self._loadOrNew(), False, None

    def setMode(self, mode: str) -> None:
        if mode in ("pair", "test", "pump", "landing"):
            with self.lock:
                if mode != "landing" and self.mode != "landing":
                    self.prev_mode = mode
                self.mode = mode
                self.message = {"pair": "점 짝 추가: 서보를 돌린 뒤 노즐이 가리키는 바닥 점을 클릭",
                                "test": "조준 테스트: 바닥 아무 곳을 클릭하면 서보가 그쪽으로 돕니다",
                                "pump": "펌프 위치: 카메라 화면에서 서보 회전축을 클릭",
                                "landing": "물 떨어진 곳: 시험 분사 뒤 물이 떨어진 곳을 클릭"}[mode]

    def setParams(self, d: dict) -> None:
        """웹 입력칸의 값을 그대로 적용 (자동 계산 안 함)"""
        with self.lock:
            p = AimParams(**{k: v for k, v in vars(self.data.params).items()})
            try:
                for k in ("pump_x", "pump_y", "center_heading", "trim", "gain", "servo_min", "servo_max"):
                    if k in d:
                        v = float(d[k])
                        if not math.isfinite(v):
                            raise ValueError(k)
                        setattr(p, k, v)
                if "reverse" in d:
                    p.reverse = bool(d["reverse"])
            except (TypeError, ValueError) as e:
                self.message = f"숫자가 아닌 값이 있습니다: {e}"
                return
            if not (-SERVO_LIMIT <= p.servo_min < p.servo_max <= SERVO_LIMIT):
                self.message = f"서보 범위는 {-SERVO_LIMIT:g}~{SERVO_LIMIT:g}° 안에서 최소 < 최대여야 합니다"
                return
            if p.gain <= 0:
                self.message = "배율은 0보다 커야 합니다"
                return
            self.data.params, self.dirty = p, True
            self.message = "조준값을 적용했습니다 (저장은 아직)"
            self._reaim()

    def addTrim(self, delta: float) -> None:
        with self.lock:
            self.data.params.trim = round(self.data.params.trim + float(delta), 2)
            self.dirty = True
            self.message = f"트림 {self.data.params.trim:+.1f}°"
            self._reaim()

    def _reaim(self):
        """조준 테스트 중이면 같은 점을 새 값으로 다시 조준"""
        if self.mode == "test" and self.test is not None:
            self._aimTest(*self.test["px"])

    # ---- 화면 ----
    def _frame(self):
        if self.fake is not None:
            splash = self.splash
            if splash is not None and time.time() - splash[2] > FAKE_SPLASH_SEC:
                splash = None
            return fakeServoScene(self.rgb_size, self.fake["floor_to_px"], PAPER_DEFAULT_CM,
                                  self.fake["truth"], self.angle, splash_floor=splash and splash[:2])
        return self.camera.get()

    def renderCamera(self) -> np.ndarray:
        frame = self._frame()
        if frame is None:
            return placeholder(*self.rgb_size, self.camera.error or "waiting for camera...")
        view = frame[:, :, :3].copy()
        with self.lock:
            floor_active, clicks = self.floor_active, list(self.floor_clicks)
            h = self.data.homography()
            p = AimParams(**vars(self.data.params))
            pairs, angle, test, floor = list(self.data.pairs), self.angle, self.test, self.data.floor
            sprays = list(self.data.spray_points)
            pump_on = self.pump is not None and self.pump.is_on

        if floor_active:
            for i, c in enumerate(clicks):
                cv2.circle(view, ipt(c), 6, YELLOW, -1)
                drawText(view, CORNER_LABELS[i], (c[0] + 8, c[1] - 8), YELLOW)
            if len(clicks) > 1:
                cv2.polylines(view, [np.int32(clicks)], False, YELLOW, 1)
        elif h is not None:
            f2p = np.linalg.inv(h)
            w, hh = floor.width_cm, floor.height_cm
            for a, b in (((0, 0), (w, 0)), ((w, 0), (w, hh)), ((w, hh), (0, hh)), ((0, hh), (0, 0))):
                drawFloorLine(view, f2p, a, b, GREEN, 1)
            o = transformPoints(f2p, [(0, 0)])[0]
            if finite(o):
                drawText(view, "(0,0)", (o[0] + 4, o[1] - 6), GREEN)
            pump = (p.pump_x, p.pump_y)
            for heading, color, thick in ((p.center_heading, GRAY, 1), (directionOf(p, angle), RED, 2)):
                r = math.radians(heading)
                drawFloorLine(view, f2p, pump, (pump[0] + RAY_CM * math.cos(r), pump[1] + RAY_CM * math.sin(r)),
                              color, thick)
            pp = transformPoints(f2p, [pump])[0]
            if finite(pp):
                cv2.circle(view, ipt(pp), 7, BLUE, 2)
                drawText(view, "PUMP", (pp[0] + 9, pp[1] - 9), BLUE)
            if test is not None:
                cv2.drawMarker(view, ipt(test["px"]), ORANGE, cv2.MARKER_TILTED_CROSS, 20, 2)
                drawText(view, f"({test['floor'][0]:.0f}, {test['floor'][1]:.0f})cm",
                         (test["px"][0] + 10, test["px"][1] + 18), ORANGE)
        for i, pr in enumerate(pairs):
            cv2.circle(view, ipt(pr.px), 5, YELLOW, -1)
            drawText(view, f"{i + 1}", (pr.px[0] + 7, pr.px[1] - 7), YELLOW)
        for i, s in enumerate(sprays):
            cv2.circle(view, ipt(s.px), 9, CYAN, 2)
            drawText(view, f"S{i + 1} {s.power * 100:.0f}%", (s.px[0] + 10, s.px[1] + 16), CYAN)
        drawText(view, f"servo {angle:+.1f} deg", (10, 22), CYAN, 0.6)
        if pump_on:
            drawText(view, "PUMP ON", (10, 48), RED, 0.7)
        return view

    def stateJson(self) -> dict:
        with self.lock:
            d, p = self.data, self.data.params
            pts = d.pairFloorPoints()
            errs = d.pairErrors()
            pairs = [{"angle": pr.angle, "px": list(pr.px),
                      "floor": None if pts is None or not finite(pts[i]) else [round(float(v), 1) for v in pts[i]],
                      "err": None if errs[i] is None else round(errs[i], 1)}
                     for i, pr in enumerate(d.pairs)]
            valid = [abs(e) for e in errs if e is not None]
            dists = d.sprayDistances()
            sprays = [{"angle": s.angle, "power": s.power, "px": list(s.px),
                       "distance": None if dists[i] is None else round(dists[i], 1)}
                      for i, s in enumerate(d.spray_points)]
            fake = None
            if self.fake is not None:
                t = self.fake["truth"]
                fake = {"pump": [t.pump_x, t.pump_y], "center_heading": t.center_heading, "reverse": t.reverse,
                        "gain": t.gain, "trim": t.trim}
            return {
                "camera_ok": self._frame() is not None if self.fake is None else True,
                "camera_error": self.camera.error,
                "servo_ok": self.servo is not None, "servo_info": self.servo_info, "servo_error": self.servo_error,
                "angle": round(self.angle, 1), "home_angle": self.home_angle,
                "floor_ok": d.homography() is not None, "floor_active": self.floor_active,
                "floor_n": len(self.floor_clicks),
                "floor_size": list(PAPER_DEFAULT_CM) if d.floor is None else [d.floor.width_cm, d.floor.height_cm],
                "params": vars(p).copy(), "pairs": pairs, "min_pairs": MIN_FIT_PAIRS,
                "mean_err": round(float(np.mean(valid)), 1) if valid else None,
                "mode": self.mode, "test": self.test,
                "dirty": self.dirty, "saved_at": d.created, "file": self.path,
                "message": self.message, "rgb_size": list(self.rgb_size), "fake_truth": fake,
                "servo_limit": SERVO_LIMIT,
                "pump_ok": self.pump is not None, "pump_info": self.pump_info, "pump_error": self.pump_error,
                "pump_on": self.pump is not None and self.pump.is_on,
                "pump_pwm": self.pump is not None and self.pump.use_pwm,
                "waiting_landing": self.last_spray is not None,
                "sprays": sprays, "spray_table": d.sprayTable(), "min_spray_points": MIN_SPRAY_POINTS,
                "spray_sec": [TEST_SPRAY_MIN_SEC, TEST_SPRAY_MAX_SEC],
                "pair_sources": [pr.source for pr in d.pairs],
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


def createApp(tool: ServoAimTool) -> Flask:
    app = Flask(__name__)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    def body():
        return request.get_json(force=True) or {}

    @app.get("/")
    def index():
        return PAGE

    @app.get("/stream/camera")
    def stream():
        return Response(mjpeg(tool.renderCamera, STREAM_FPS), mimetype="multipart/x-mixed-replace; boundary=frame")

    @app.get("/api/state")
    def state():
        return jsonify(tool.stateJson())

    @app.post("/api/click")
    def click():
        b = body()
        tool.click(float(b.get("x", 0)), float(b.get("y", 0)))
        return jsonify(tool.stateJson())

    @app.post("/api/action")
    def action():
        b = body()
        tool.action(b.get("name", ""), b)
        return jsonify(tool.stateJson())

    @app.post("/api/mode")
    def mode():
        tool.setMode(body().get("mode", ""))
        return jsonify(tool.stateJson())

    @app.post("/api/servo")
    def servo():
        b = body()
        angle = tool.angle + float(b["delta"]) if "delta" in b else float(b.get("angle", tool.angle))
        tool.moveServo(angle)
        return jsonify(tool.stateJson())

    @app.post("/api/params")
    def params():
        tool.setParams(body())
        return jsonify(tool.stateJson())

    @app.post("/api/spray")
    def spray():
        b = body()
        tool.spray(float(b.get("power", 1.0)), float(b.get("seconds", TEST_SPRAY_MIN_SEC)),
                   at_target=bool(b.get("target")))
        return jsonify(tool.stateJson())

    @app.post("/api/trim")
    def trim():
        tool.addTrim(float(body().get("delta", 0)))
        return jsonify(tool.stateJson())

    return app


PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>분사 조준 보정 (카메라 ↔ 서보)</title>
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
           padding:6px 11px; font:inherit; cursor:pointer; }
  button:hover { border-color:var(--accent); }
  button.on { background:var(--accent); border-color:var(--accent); color:#fff; }
  button.save { background:#1f5d3a; border-color:#2b7a4d; }
  button.save.dirty { background:#8a5a12; border-color:#b07418; }
  main { padding:12px 16px 40px; }
  section { display:none; } section.on { display:block; }
  .wrap { display:flex; flex-wrap:wrap; gap:16px; align-items:flex-start; }
  .left { flex:1 1 560px; max-width:760px; } .right { flex:1 1 340px; max-width:440px; }
  img.cam { display:block; width:100%; border-radius:6px; background:#000; cursor:crosshair; }
  .guide { background:var(--panel); border-radius:8px; padding:10px 14px; margin:0 0 10px; }
  .guide ol { margin:4px 0; padding-left:20px; }
  .box { background:var(--panel); border-radius:8px; padding:10px 12px; margin-bottom:12px; }
  .box h3 { margin:0 0 8px; font-size:15px; color:#9cf; }
  .bar { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin:6px 0; }
  label.f { display:flex; justify-content:space-between; align-items:center; gap:8px; margin:4px 0; font-size:14px; }
  input[type=number] { width:100px; padding:4px; background:#000; color:var(--text); border:1px solid #555; border-radius:4px; font:inherit; }
  input[type=range] { width:100%; }
  #msg { background:#2a2f3a; border-left:4px solid var(--accent); padding:6px 12px; margin:0 0 10px; border-radius:4px; white-space:pre-line; }
  #status { color:var(--muted); font-size:13px; }
  .ok { color:var(--ok); } .warn { color:var(--warn); } .bad { color:var(--bad); }
  .hint { color:var(--muted); font-size:13px; }
  table { border-collapse:collapse; font-size:13px; width:100%; }
  td, th { padding:3px 6px; border-bottom:1px solid #333843; text-align:right; }
  .big { font-size:22px; font-variant-numeric:tabular-nums; }
</style></head><body>
<header>
  <h1>분사 조준 보정</h1>
  <nav>
    <button data-tab="floor">1. 바닥 보정</button>
    <button data-tab="servo" class="on">2. 서보 정렬</button>
  </nav>
  <button id="save" class="save" data-act="save">저장</button>
  <span id="status"></span>
</header>
<main>
  <div id="msg">-</div>

  <section id="tab-floor">
    <div class="guide"><ol>
      <li>A4 용지를 배터리를 놓는 바닥에 평평하게 놓습니다. <b>용지의 왼쪽 위 모서리가 바닥 좌표 (0, 0)</b>이 됩니다
        (오른쪽 = +x, 아래쪽 = +y, cm). 보정이 끝날 때까지 용지를 움직이지 마세요.</li>
      <li><b>보정 시작</b>을 누르고 카메라 화면에서 용지 모서리를 <b>왼쪽 위 → 오른쪽 위 → 오른쪽 아래 → 왼쪽 아래</b> 순서로 클릭합니다.</li>
      <li>네 번째 클릭에서 계산됩니다. 초록 테두리가 용지와 맞으면 완료입니다. (저장은 위의 <b>저장</b> 버튼)</li>
    </ol></div>
    <div class="bar">
      <label>가로(왼쪽 위→오른쪽 위) cm <input type="number" id="paper_w" step="0.1"></label>
      <label>세로(왼쪽 위→왼쪽 아래) cm <input type="number" id="paper_h" step="0.1"></label>
    </div>
    <div class="bar">
      <button id="floor-start">보정 시작</button>
      <button data-act="floor_undo">되돌리기</button>
      <button data-act="floor_cancel">취소</button>
    </div>
    <div class="left"><img class="cam" data-src="/stream/camera"></div>
  </section>

  <section id="tab-servo" class="on">
    <div class="guide"><ol>
      <li><b>펌프 위치</b>: 서보 회전축의 바닥 좌표를 줄자로 재서 입력합니다 (용지 왼쪽 위 기준, 오른쪽 +x, 아래 +y, cm).
        카메라에 회전축이 보이면 <b>[펌프 위치 클릭]</b> 모드로 찍어도 됩니다.</li>
      <li><b>[점 짝 추가]</b> 모드: 슬라이더로 서보를 돌린 뒤, 노즐이 가리키는 방향 위의 바닥 점을 클릭합니다.
        (서보는 좌우만 돌므로 노즐 연장선 위의 어느 점이든 됩니다.) 왼쪽·가운데·오른쪽 등 <b>3~5개 각도</b>로 반복하면
        중앙 방향·반전·배율이 자동으로 계산됩니다.</li>
      <li><b>[조준 테스트]</b> 모드: 바닥 아무 곳이나 클릭하면 서보가 그쪽으로 돕니다. 노즐이 항상 한쪽으로 빗나가면 <b>트림</b>,
        양 끝으로 갈수록 더/덜 돌면 <b>배율</b>을 조정하고 <b>저장</b>합니다.</li>
      <li><b>[시험 분사]</b>: 서보 각도·세기를 바꿔 가며 짧게 분사하고, 물이 떨어진 곳을 클릭합니다
        (분사하면 자동으로 [물 떨어진 곳 클릭] 모드). 한 번 클릭하면 <b>방향 점 짝 + 분사표(거리→세기)</b>가 함께 채워집니다.
        세기 3~4가지 × 좌·중·우로 찍고, 마지막에 [조준 테스트] → [목표에 분사]로 몇 cm 빗나가는지 확인합니다.</li>
    </ol></div>
    <div class="wrap">
      <div class="left">
        <img class="cam" data-src="/stream/camera">
        <div class="hint">빨간 선 = 지금 서보 각도에서 노즐이 가리킨다고 계산한 방향 · 회색 선 = 서보 0° 방향 · 파란 원 = 펌프 ·
          노란 점 = 점 짝 · 주황 X = 조준 테스트 목표. 빨간 선이 실제 노즐 방향과 겹치면 보정이 맞은 것입니다.</div>
      </div>
      <div class="right">
        <div class="box">
          <h3>카메라 클릭 동작</h3>
          <div class="bar">
            <button data-mode="pair">점 짝 추가</button>
            <button data-mode="test">조준 테스트</button>
            <button data-mode="pump">펌프 위치 클릭</button>
            <button data-mode="landing">물 떨어진 곳 클릭</button>
          </div>
        </div>
        <div class="box">
          <h3>시험 분사 (물) <span id="pump-state"></span></h3>
          <div class="hint warn">펌프는 물에 잠긴 상태로, 물이 라즈베리파이·드라이버·어댑터에 튀지 않는 방향에서만 분사하세요.</div>
          <label class="f">세기 <span><input type="range" id="spray_power" min="0" max="100" step="5" value="100" style="width:160px">
            <output id="spray_power-v">100</output>%</span></label>
          <label class="f">시간 (초) <input type="number" id="spray_sec" step="0.1" value="1.0"></label>
          <div class="bar">
            <button id="spray">시험 분사</button>
            <button id="spray-target">조준 목표에 분사 (분사표 세기)</button>
            <button data-act="pump_stop" style="background:#7a2a2a">펌프 정지</button>
          </div>
          <div class="hint" id="pump-info"></div>
        </div>
        <div class="box">
          <h3>서보 각도 <span class="big" id="angle-v">0</span>°</h3>
          <input type="range" id="angle" min="-90" max="90" step="1">
          <div class="bar">
            <button data-delta="-5">-5</button><button data-delta="-1">-1</button>
            <button data-act="home">중앙(0°)</button>
            <button data-delta="1">+1</button><button data-delta="5">+5</button>
          </div>
          <div class="hint" id="servo-info"></div>
        </div>
        <div class="box">
          <h3>트림 (항상 한쪽으로 빗나갈 때)</h3>
          <div class="bar">
            <button data-trim="-1">-1°</button><button data-trim="-0.5">-0.5°</button>
            <button data-trim="0.5">+0.5°</button><button data-trim="1">+1°</button>
            <span id="trim-v"></span>
          </div>
          <div id="test" class="hint"></div>
        </div>
        <div class="box">
          <h3>조준값</h3>
          <label class="f">펌프 x (cm) <input type="number" id="pump_x" step="0.5"></label>
          <label class="f">펌프 y (cm) <input type="number" id="pump_y" step="0.5"></label>
          <label class="f">서보 0°일 때 방향 (°) <input type="number" id="center_heading" step="0.5"></label>
          <label class="f">회전 방향 반전 <input type="checkbox" id="reverse"></label>
          <label class="f">트림 (°) <input type="number" id="trim" step="0.5"></label>
          <label class="f">배율 <input type="number" id="gain" step="0.01"></label>
          <label class="f">서보 최소 (°) <input type="number" id="servo_min" step="1"></label>
          <label class="f">서보 최대 (°) <input type="number" id="servo_max" step="1"></label>
          <div class="bar">
            <button id="apply">입력값 적용</button>
            <button data-act="refit">점 짝으로 다시 계산</button>
          </div>
          <div class="hint">펌프 위치를 바꾼 뒤에는 [점 짝으로 다시 계산]을 누르세요. 서보 최소·최대는 노즐이 부딪히는 곳이 있으면 좁힙니다.</div>
        </div>
        <div class="box">
          <h3>점 짝 <span id="pairs-n"></span></h3>
          <div class="bar">
            <button data-act="pair_undo">마지막 짝 지우기</button>
            <button data-act="pair_clear">모두 지우기</button>
          </div>
          <table id="pairs"></table>
          <div class="hint">오차 = 지금 조준값으로 계산한 서보 각도 - 실제로 돌렸던 각도 · 종류: 노즐 = 방향을 보고 찍음, 물 = 물 떨어진 곳</div>
        </div>
        <div class="box">
          <h3>분사표 (거리 → 세기) <span id="spray-n"></span></h3>
          <div class="bar">
            <button data-act="spray_undo">마지막 분사 점 지우기</button>
            <button data-act="spray_clear">모두 지우기</button>
          </div>
          <table id="sprays"></table>
          <div id="spray-table" class="hint"></div>
        </div>
      </div>
    </div>
  </section>
</main>
<script>
const BLANK = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==';
const $ = s => document.querySelector(s);
const FIELDS = ['pump_x', 'pump_y', 'center_heading', 'trim', 'gain', 'servo_min', 'servo_max'];
let st = {}, editing = false, paperFilled = false, sliding = null;

function showTab(name) {
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
  document.querySelectorAll('section').forEach(sec => {
    const on = sec.id === 'tab-' + name;
    sec.classList.toggle('on', on);
    sec.querySelectorAll('img[data-src]').forEach(img => { img.src = on ? img.dataset.src + '?' + Date.now() : BLANK; });
  });
  try { localStorage.setItem('aim_tab', name); } catch (e) {}
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => showTab(b.dataset.tab));

async function post(url, body) {
  try {
    const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
    render(await r.json());
  } catch (e) { $('#status').innerHTML = '<span class="bad">연결 끊김</span>'; }
}
document.querySelectorAll('[data-act]').forEach(b => b.onclick = () => {
  if (b.dataset.act === 'pair_clear' && !confirm('점 짝을 모두 지울까요?')) return;
  if (b.dataset.act === 'spray_clear' && !confirm('분사 점을 모두 지울까요?')) return;
  post('/api/action', {name: b.dataset.act});
});
document.querySelectorAll('[data-mode]').forEach(b => b.onclick = () => post('/api/mode', {mode: b.dataset.mode}));
document.querySelectorAll('[data-delta]').forEach(b => b.onclick = () => post('/api/servo', {delta: +b.dataset.delta}));
document.querySelectorAll('[data-trim]').forEach(b => b.onclick = () => post('/api/trim', {delta: +b.dataset.trim}));
$('#floor-start').onclick = () => post('/api/action', {name: 'floor_start', width_cm: +$('#paper_w').value, height_cm: +$('#paper_h').value});

document.querySelectorAll('img.cam').forEach(img => img.addEventListener('click', e => {
  if (!img.naturalWidth) return;
  const r = img.getBoundingClientRect();
  post('/api/click', {x: (e.clientX - r.left) * img.naturalWidth / r.width, y: (e.clientY - r.top) * img.naturalHeight / r.height});
}));

// 서보 슬라이더: 움직이는 동안 0.08초마다 보냄
$('#angle').addEventListener('input', () => {
  $('#angle-v').textContent = (+$('#angle').value).toFixed(1);
  clearTimeout(sliding);
  sliding = setTimeout(() => { sliding = null; post('/api/servo', {angle: +$('#angle').value}); }, 80);
});

$('#spray_power').addEventListener('input', () => { $('#spray_power-v').textContent = $('#spray_power').value; });
$('#spray').onclick = () => post('/api/spray', {power: +$('#spray_power').value / 100, seconds: +$('#spray_sec').value});
$('#spray-target').onclick = () => post('/api/spray', {target: true, seconds: +$('#spray_sec').value});

FIELDS.concat(['reverse']).forEach(k => $('#' + k).addEventListener('input', () => { editing = true; }));
$('#apply').onclick = () => {
  const b = {};
  FIELDS.forEach(k => b[k] = +$('#' + k).value);
  b.reverse = $('#reverse').checked;
  editing = false;
  post('/api/params', b);
};

function f(v, n) { return v == null ? '-' : Number(v).toFixed(n == null ? 1 : n); }

function render(j) {
  st = j;
  const p = j.params;
  const saved = j.saved_at ? new Date(j.saved_at * 1000).toLocaleString('ko-KR', {timeZone: 'Asia/Seoul'}) : '저장 기록 없음';
  $('#status').innerHTML =
      `카메라 ${j.camera_ok ? '<span class="ok">OK</span>' : `<span class="bad">${j.camera_error || '대기 중'}</span>`}`
    + ` · 서보 ${j.servo_ok ? '<span class="ok">' + j.servo_info + '</span>' : '<span class="bad">없음</span>'}`
    + ` · 바닥 보정 ${j.floor_ok ? '<span class="ok">완료</span>' : '<span class="bad">안 됨</span>'}`
    + ` · 점 짝 ${j.pairs.length}개` + (j.mean_err != null ? ` (평균 오차 ${j.mean_err}°)` : '')
    + ` · ${j.dirty ? '<span class="warn">저장 안 한 변경 있음</span>' : '저장됨: ' + saved}`;
  $('#save').classList.toggle('dirty', j.dirty);
  $('#msg').textContent = j.message || '-';
  document.querySelectorAll('[data-mode]').forEach(b => b.classList.toggle('on', b.dataset.mode === j.mode && !j.floor_active));
  document.title = (j.pump_on ? '[분사 중] ' : '') + '분사 조준 보정';
  if (!sliding && document.activeElement !== $('#angle')) $('#angle').value = j.angle;
  if (!sliding) $('#angle-v').textContent = f(j.angle);
  $('#angle').min = Math.max(p.servo_min, -j.servo_limit); $('#angle').max = Math.min(p.servo_max, j.servo_limit);
  $('#servo-info').textContent = j.servo_error || '';
  $('#trim-v').textContent = `지금 ${f(p.trim)}°`;
  if (!editing) {
    FIELDS.forEach(k => { if (document.activeElement !== $('#' + k)) $('#' + k).value = +Number(p[k]).toFixed(3); });
    $('#reverse').checked = p.reverse;
  }
  if (!paperFilled) { $('#paper_w').value = j.floor_size[0]; $('#paper_h').value = j.floor_size[1]; paperFilled = true; }
  const t = j.test;
  $('#test').textContent = t ? `조준 테스트: 바닥 (${t.floor[0]}, ${t.floor[1]}) cm, 거리 ${t.distance} cm, 방향 ${t.bearing}° → 서보 ${t.angle}°`
    + (t.out_of_range ? ` ⚠ 범위 밖 (필요 ${t.command}°)` : '') : '';
  $('#pairs-n').textContent = `(${j.pairs.length}개, 최소 ${j.min_pairs}개)`;
  $('#pairs').innerHTML = j.pairs.length ? '<tr><th>#</th><th>종류</th><th>서보 (°)</th><th>바닥 (cm)</th><th>오차 (°)</th></tr>'
    + j.pairs.map((q, i) => `<tr><td>${i + 1}</td><td>${j.pair_sources[i] === 'water' ? '물' : '노즐'}</td><td>${f(q.angle)}</td>`
      + `<td>${q.floor ? q.floor[0] + ', ' + q.floor[1] : '-'}</td><td>${q.err == null ? '-' : q.err}</td></tr>`).join('') : '';
  // 시험 분사·분사표
  $('#pump-state').innerHTML = j.pump_on ? '<span class="bad">분사 중</span>' : (j.waiting_landing ? '<span class="warn">물 떨어진 곳 클릭 대기</span>' : '');
  $('#pump-info').textContent = j.pump_error || (j.pump_info + (j.pump_pwm ? '' : ' — 세기를 바꿀 수 없어 분사표는 사거리 기록용입니다'));
  $('#spray_power').disabled = !j.pump_pwm;
  $('#spray_sec').min = j.spray_sec[0]; $('#spray_sec').max = j.spray_sec[1];
  $('#spray-n').textContent = `(분사 점 ${j.sprays.length}개)`;
  $('#sprays').innerHTML = j.sprays.length ? '<tr><th>#</th><th>서보 (°)</th><th>세기</th><th>펌프에서 거리 (cm)</th></tr>'
    + j.sprays.map((s, i) => `<tr><td>S${i + 1}</td><td>${f(s.angle)}</td><td>${Math.round(s.power * 100)}%</td>`
      + `<td>${s.distance == null ? '-' : s.distance}</td></tr>`).join('') : '';
  $('#spray-table').textContent = j.spray_table
    ? '분사표: ' + j.spray_table.map(r => `${r[0]}cm→${Math.round(r[1] * 100)}%`).join(', ')
      + ' (세기가 클수록 거리가 멀어야 정상)'
    : `분사표: 거리가 다른 분사 점 ${j.min_spray_points}개부터 만들어집니다`;
  if (j.fake_truth) {
    const ft = j.fake_truth;
    $('#msg').textContent += `\\n[가짜 입력 정답] 펌프 (${ft.pump}), 0° 방향 ${ft.center_heading}°, 반전 ${ft.reverse ? '예' : '아니오'}, 배율 ${ft.gain}, 트림 ${ft.trim}°`;
  }
}

async function poll() {
  try { render(await (await fetch('/api/state')).json()); }
  catch (e) { $('#status').innerHTML = '<span class="bad">연결 끊김</span>'; }
  setTimeout(poll, 700);
}
let first = 'servo';
try { first = localStorage.getItem('aim_tab') || 'servo'; } catch (e) {}
showTab(document.getElementById('tab-' + first) ? first : 'servo');
poll();
</script>
</body></html>
"""


def main():
    p = argparse.ArgumentParser(description="분사 조준 보정 웹 도구 (파이카메라 ↔ 서보)")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--port", type=int, help="기본값: config.yaml web.port")
    p.add_argument("--fake", action="store_true", help="카메라·서보 없이 가짜 화면과 가짜 핀으로 실행 (노트북 확인용)")
    p.add_argument("--file", help="보정 파일 경로 (기본값: output/actuators_config.py AIM_CALIBRATION_FILE)")
    args = p.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    from output import actuators_config
    aim_file = args.file or actuators_config.AIM_CALIBRATION_FILE
    tool = ServoAimTool(cfg, aim_file, fake=args.fake)
    host, port = cfg["web"]["host"], args.port or cfg["web"]["port"]
    print(f"브라우저에서 열기: http://<라즈베리파이 IP>:{port}   (끝내려면 Ctrl+C)")
    print("주의: 비밀번호가 없으므로 같은 네트워크의 누구나 접속해 서보를 움직일 수 있습니다")
    try:
        createApp(tool).run(host=host, port=port, threaded=True)
    finally:
        tool.close()      # 서보 신호를 끊고 핀 반납


if __name__ == "__main__":
    main()
