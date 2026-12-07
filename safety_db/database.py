import sqlite3
import json
import time
from pathlib import Path

# DB 파일 경로
DB_PATH = Path(__file__).resolve().parent / "safety.db"


# JSON 변환
def to_json(value):
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


# 이벤트 저장 함수
def save_event(
    prev_stage,
    new_stage,
    reasons=None,
    cause_batteries=None,
    battery_temps=None,
    gas_value=None,
    gas_warmed_up=None,
    fire_bbox=None,
    fire_confidence=None,
    fire_roi_temp=None,
    worker_count=None,
    warn_elapsed=None,
    evac_remaining=None,
    reset_exception=None,
    warn_since=None,
    response_time_ms=None,
    rgb_snapshot_path=None,
    thermal_snapshot_path=None,
    timestamp=None
):

    # 단계가 같으면 저장하지 않음
    if prev_stage == new_stage:
        return None

    # DB 연결
    conn = sqlite3.connect(DB_PATH, timeout=5)

    try:
        cursor = conn.execute("""
            INSERT INTO event_logs (
                timestamp,
                prev_stage,
                new_stage,
                reasons,
                cause_batteries,
                battery_temps,
                gas_value,
                gas_warmed_up,
                fire_bbox,
                fire_confidence,
                fire_roi_temp,
                worker_count,
                warn_elapsed,
                evac_remaining,
                reset_exception,
                warn_since,
                response_time_ms,
                rgb_snapshot_path,
                thermal_snapshot_path
            )
            VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?
            )
        """, (
            time.time() if timestamp is None else timestamp,
            prev_stage,
            new_stage,
            to_json(reasons),
            to_json(cause_batteries),
            to_json(battery_temps),
            gas_value,
            gas_warmed_up,
            to_json(fire_bbox),
            fire_confidence,
            fire_roi_temp,
            worker_count,
            warn_elapsed,
            evac_remaining,
            reset_exception,
            warn_since,
            response_time_ms,
            rgb_snapshot_path,
            thermal_snapshot_path
        ))

        conn.commit()

        print(
            f"[DB] 저장 완료: "
            f"{prev_stage} -> {new_stage}"
        )

        return cursor.lastrowid

    finally:
        conn.close()


# 전체 이벤트 조회 함수
def get_events():

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        rows = conn.execute("""
            SELECT *
            FROM event_logs
            ORDER BY timestamp DESC
        """).fetchall()

        events = []

        for row in rows:
            event = dict(row)

            # JSON 문자열 복원
            for key in [
                "reasons",
                "cause_batteries",
                "battery_temps",
                "fire_bbox"
            ]:
                if event[key] is not None:
                    event[key] = json.loads(event[key])

            events.append(event)

        return events

    finally:
        conn.close()
