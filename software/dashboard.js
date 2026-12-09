"use strict";
const el = id => document.getElementById(id);
const missing = "미수신";
const levels = {NORMAL:"정상", CHECK:"주의", WARN:"경보", DANGER:"대피"};
const colors = {NORMAL:"var(--green)", CHECK:"var(--yellow)", WARN:"var(--yellow)", DANGER:"var(--red)"};
const sensors = {vision:"RGB 카메라", thermal:"열화상 카메라", gas:"가스 센서"};
const causeNames = {temp:"고온", gas:"가스", fire:"화재", timeout:"시간 초과"};
const eventNames = {reset:"리셋", check:"주의", popup:"알림", fire_cleared:"화재", sensor:"센서", level:"단계", cause:"원인", warmup:"센서", device:"장치", fire:"화재", emergency:"긴급", danger:"대피", warn:"경고"};
const kst = new Intl.DateTimeFormat("ko-KR", {
  hour:"2-digit", minute:"2-digit", second:"2-digit", hourCycle:"h23", timeZone:"Asia/Seoul"
});
const dateKst = new Intl.DateTimeFormat("ko-KR", {
  year:"numeric", month:"2-digit", day:"2-digit", timeZone:"Asia/Seoul"
});
const finite = Number.isFinite;
const tempText = t => finite(t) ? t.toFixed(1) + "℃" : missing;
const batteryName = id => "배터리 " + String(id).padStart(2, "0");   // 배터리 01, 배터리 02 ...
const checkLevels = {CHECK:1, WARN:1, DANGER:1};   // 배터리가 이 단계의 ROI와 겹치면 '확인 필요' 표시
const svgNS = "http://www.w3.org/2000/svg";
// 점 p가 다각형 poly(꼭짓점 [[x,y],...]) 안에 있는지 (software/battery.py _inside와 같은 방식)
function insidePolygon([x, y], poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [x1, y1] = poly[i], [x2, y2] = poly[j];
    if ((y1 > y) !== (y2 > y) && x < (x2 - x1) * (y - y1) / (y2 - y1) + x1) inside = !inside;
  }
  return inside;
}
function shape(tag, attrs, text) {
  const node = document.createElementNS(svgNS, tag);
  for (const [key,value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text != null) node.textContent = text;
  return node;
}
const LABEL_SIZE = 8;   // 현장 영상 위 글씨 크기 (영상 좌표 기준. 예전 13의 약 60%)
function caption(x, y, text, color) {
  return shape("text", {x, y, fill:color, "font-size":LABEL_SIZE, "font-weight":"bold",
    stroke:"#0b111a", "stroke-width":2, "paint-order":"stroke"}, text);
}
function renderMap(s, size) {
  const [w,h] = size;
  el("scene").setAttribute("viewBox", [0,0,w,h].join(" "));
  el("frame").setAttribute("width",w);
  el("frame").setAttribute("height",h);
  const shapes = [], checks = [];
  for (const [id,corners] of Object.entries(s.zones ?? {})) {
    if (!corners?.length) continue;
    const level = s.batteries?.[id];
    const color = level === "NORMAL" && !finite(s.temperatures?.[id]) ? "var(--gray)" : colors[level] ?? "var(--gray)";
    // 판단 엔진이 이 배터리와 겹치는 ROI(주의·경고·대피)를 찾은 경우 = 확인 필요 (software/battery.py battery_levels)
    const needCheck = level in checkLevels;
    if (needCheck) checks.push({id, level});
    const label = batteryName(id)
      + " · " + (levels[level] ?? missing)
      + " · " + tempText(s.temperatures?.[id])
      + (needCheck ? " · 확인 필요" : "");
    const outline = shape("polygon", needCheck
      ? {points:corners.map(p=>p.join(",")).join(" "), fill:color, "fill-opacity":0.18,
         stroke:color, "stroke-width":2, "stroke-opacity":0.8, class:"needCheck"}
      : {points:corners.map(p=>p.join(",")).join(" "), fill:"none", stroke:color, "stroke-opacity":0.55, "stroke-dasharray":"6 4"});
    shapes.push(outline, caption(corners[0][0],Math.max(LABEL_SIZE+2,corners[0][1]-3),label,color));
  }
  renderBatteryCheck(checks);
  for (const r of s.rois ?? []) {
    if (r.extinguished) continue;   // ← 추가: 진화된 불의 ROI는 화면에 안 그림
    // 온도 ROI의 중심(가장 뜨거운 점)이 배터리 영역 안이면 원은 숨기고 배터리 강조만 보여 줌.
    // 불 ROI(위치·분사 지점)와 배터리 밖의 열은 그대로 표시. 판단은 바뀌지 않음 (화면 표시만)
    if (!r.from_fire && Object.values(s.zones ?? {}).some(z => z?.length && insidePolygon(r.center, z))) continue;
    const [x,y] = r.center, color = colors[r.level] ?? "var(--gray)";
    const label = r.roi_id + " " + tempText(r.temp);
    const circle = shape("circle", {cx:x,cy:y,r:r.radius,fill:color,"fill-opacity":0.09,
      stroke:color,"stroke-dasharray":"5 3"});
    circle.append(shape("title",{},[label,levels[r.level],r.reason].filter(Boolean).join(" · ")));
    shapes.push(circle, caption(x,Math.max(LABEL_SIZE+2,y-r.radius),label,color));
  }
  // 0.25초마다 새로 그리므로, 디졸브가 매번 처음부터 시작하지 않게 페이지 시계 기준으로 이어서 재생
  el("zones").style.setProperty("--phase", (performance.now()/1000).toFixed(2));
  el("zones").replaceChildren(...shapes);
}

// 현장 영상 위 서보 조준 표시: 펌프(서보) 위치 점, 조준 중이면 펌프 → 불 조준선과 조준점 십자
// s.aim = {pump:[x,y] 또는 null, target:[x,y] 또는 null} (RGB 픽셀, dashboard_server.py _aimInfo)
function renderAim(aim) {
  const parts = [];
  const pump = aim?.pump, target = aim?.target;
  if (pump && target) {
    parts.push(shape("line", {x1:pump[0], y1:pump[1], x2:target[0], y2:target[1],
      stroke:"var(--aim)", "stroke-width":2.5, "stroke-dasharray":"8 5"}));
  }
  if (pump) {
    // 기호는 물방울 이모지, 이름은 기호 바로 위 가운데
    const name = caption(pump[0], pump[1] - 8, "서보펌프", "var(--blue)");
    name.setAttribute("text-anchor", "middle");
    parts.push(shape("text", {x:pump[0], y:pump[1], "font-size":12, "text-anchor":"middle",
      "dominant-baseline":"central"}, "💧"), name);
  }
  if (target) {
    const [x,y] = target;
    parts.push(shape("circle", {cx:x, cy:y, r:10, fill:"none", stroke:"var(--aim)", "stroke-width":2.5}),
      shape("path", {d:`M${x-15} ${y}H${x+15}M${x} ${y-15}V${y+15}`, stroke:"var(--aim)", "stroke-width":2}));
  }
  el("aim").replaceChildren(...parts);
}

// 관리자 확인 · 배터리 상태 박스: 배터리마다 영역 최고 온도·온도 막대·확인 필요 여부
const BAR_MAX_TEMP = 100;   // 온도 막대 끝 (℃). 이보다 뜨거우면 막대가 가득 참
function renderBatteries(s, events) {
  const ids = Object.keys(s.zones ?? {}).sort((a,b)=>Number(a)-Number(b));
  const pct = t => Math.min(100, Math.max(0, t / BAR_MAX_TEMP * 100)) + "%";
  let checks = 0, danger = false;
  const rows = ids.map(id => {
    const level = s.batteries?.[id], temp = s.temperatures?.[id];
    const needCheck = level in checkLevels;      // 지도 위 '확인 필요'와 같은 기준
    checks += needCheck; danger ||= level === "DANGER";
    const row = document.createElement("div");
    row.className = "bRow";
    row.style.setProperty("--c", needCheck ? colors[level] : finite(temp) ? colors.NORMAL : "var(--gray)");
    const name = document.createElement("b");
    name.textContent = batteryName(id);
    const value = document.createElement("span");
    value.className = "t";
    value.textContent = tempText(temp);
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.style.setProperty("--w", finite(temp) ? pct(temp) : "0%");
    if (finite(s.thresholds?.[0])) bar.style.setProperty("--limit", pct(s.thresholds[0]));
    bar.append(document.createElement("i"));
    const tag = document.createElement("span");
    tag.className = "tag" + (needCheck ? " need" : "");
    tag.textContent = needCheck ? "확인 필요" : finite(temp) ? "정상" : missing;
    row.append(name, value, bar, tag);
    return row;
  });
  if (!rows.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = s.zones ? "배터리 영역 미설정 (보정 웹 3번 탭에서 지정)" : missing;
    rows.push(empty);
  }
  el("batteryList").replaceChildren(...rows);
  const panel = el("batteryPanel");
  el("checkCount").textContent = !s.zones ? missing : checks ? "확인 필요 " + checks + "건" : "이상 없음";
  panel.style.setProperty("--accent", danger ? colors.DANGER : checks ? colors.CHECK : s.zones ? colors.NORMAL : "var(--gray)");
  // 주의·대피는 리셋 버튼으로만 끝남 (REQ-008). 그 단계에 들어간 시각은 이벤트 로그의 단계 변경에서 찾음
  const level = s.level, admin = el("adminState");
  if (level === "CHECK" || level === "DANGER") {
    const since = events?.find(e => e.type === "level" && e.level === level)?.time;
    admin.textContent = "● 관리자 확인 대기 중" + (finite(since) ? " · " + kst.format(since*1000) + "부터" : "");
    panel.style.setProperty("--admin", colors[level]);
  } else {
    admin.textContent = level === "WARN" ? "● 경고 추적 중" : level === "NORMAL" ? "● 확인할 항목 없음" : missing;
    panel.style.setProperty("--admin", colors[level] ?? "var(--gray)");
  }
}

// 화면 위 안내: "확인 필요 · B-01, B-03". 대피인 배터리가 하나라도 있으면 빨강, 아니면 노랑
function renderBatteryCheck(checks) {
  const box = el("batteryCheck");
  box.hidden = checks.length === 0;
  box.textContent = box.hidden ? "" : "확인 필요 · " + checks.map(c=>batteryName(c.id)).join(", ");
  box.style.setProperty("--accent", checks.some(c=>c.level === "DANGER") ? "var(--red)" : "var(--yellow)");
}

let displayedFrame = null;
function clearCamera() {
  displayedFrame = null;
  el("frame").removeAttribute("href");
  if (frameBlob) { URL.revokeObjectURL(frameBlob); frameBlob = null; }
  el("boxes").replaceChildren();
  el("noFrame").hidden = false;
  el("live").textContent = missing;
}
async function renderCamera(camera) {
  if (!camera) { clearCamera(); return; }
  if (camera.url === displayedFrame) return;
  try {
    // 같은 JPEG와 박스가 함께 준비된 뒤 교체한다.
    const response = await fetch(camera.url,{signal:AbortSignal.timeout(2500)});
    if (!response.ok) throw Error();
    const url = URL.createObjectURL(await response.blob());
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      el("frame").setAttribute("href",url);
      const boxes = (camera.detections ?? []).flatMap(d => {
        const [x,y,right,bottom] = d.bbox;
        const color = d.class === "fire" ? "var(--red)" : "var(--worker-color)";
        return [shape("rect",{x,y,width:right-x,height:bottom-y,fill:"none",stroke:color}),
          caption(x,Math.max(LABEL_SIZE+2,y-3),d.class === "fire" ? "Fire" : "Worker",color)];
      });
      el("boxes").replaceChildren(...boxes);
      el("live").textContent = "● LIVE";
      el("noFrame").hidden = true;
      displayedFrame = camera.url;
    } finally {
      // SVG image가 소스를 읽은 뒤 해제할 수 있도록 현재 URL은 다음 교체까지 유지한다.
      if (displayedFrame !== camera.url) URL.revokeObjectURL(url);
      else { if (frameBlob) URL.revokeObjectURL(frameBlob); frameBlob = url; }
    }
  } catch { clearCamera(); }
}
let frameBlob = null;

function metric(id, value, unit, level) {
  const node = el(id);
  node.replaceChildren(document.createTextNode(value ?? missing));
  if (value != null) {
    const suffix = document.createElement("small");
    suffix.textContent = " " + unit;
    node.append(suffix);
  }
  // 영역 온도가 없는 초기 NORMAL은 미수신. 유효한 위험 단계는 독립적으로 표시한다.
  const visibleLevel = value == null && level === "NORMAL" ? null : level;
  el(id+"Level").textContent = levels[visibleLevel] ?? missing;
  node.parentElement.style.setProperty("--accent",colors[visibleLevel] ?? "var(--gray)");
}
function renderState(s) {
  metric("temp", finite(s.max_temp) ? s.max_temp.toFixed(1) : null, "℃", s.temp_level);
  metric("gas", finite(s.gas) ? String(s.gas) : null, "ADC", s.gas_level);
  el("tempLimits").textContent = s.thresholds ? "전체 최고 · 경고 "+s.thresholds[0]+"℃ · 대피 "+s.thresholds[1]+"℃" : "전체 열화상 기준";
  el("gasLimit").textContent = s.thresholds ? "대피 기준 "+s.thresholds[2]+" ADC" : "대피 기준 미수신";
  if (s.gas_warming && !s.sensors?.gas) {
    el("gas").textContent = "예열 중";
    el("gasLevel").textContent = "예열";
    el("gasLimit").textContent = finite(s.gas_remaining) ? "남은 시간 "+s.gas_remaining+"초" : "예열 중";
    el("gas").parentElement.style.setProperty("--accent", "var(--yellow)");
  }
  const level = s.level;
  el("level").textContent = levels[level] ?? missing;
  el("stage").dataset.level = level ?? "";
  el("stage").style.setProperty("--accent",colors[level] ?? "#94a3b8");
  const active = {NORMAL:0,CHECK:1,WARN:1,DANGER:2}[level];
  document.querySelectorAll(".lamps i").forEach((lamp,i)=>lamp.classList.toggle("on",i===active));
  // 원인과 색상을 판단 결과에서 읽는다. 온도·가스 수치로 원인을 재판정하지 않는다.
  const causes = Object.keys(causeNames).filter(key=>(s.display_causes ?? s.causes)?.includes(key));
  const showCauses = (level === "WARN" || level === "DANGER") && causes.length > 0;
  el("causeLine").hidden = !showCauses;
  el("causes").replaceChildren(...(showCauses ? causes : []).map(key=>{
    const badge = document.createElement("b");
    badge.textContent = "▲ " + causeNames[key];
    return badge;
  }));
  el("scene").style.setProperty("--worker-color", "#00BFFF");
  const seconds = s.remaining_sec;
  const timer = finite(seconds) ? Math.floor(seconds/60)+":"+String(seconds%60).padStart(2,"0") : missing;
  el("action").textContent = {NORMAL:"정상 모니터링 중", CHECK:"관리자 확인 필요",
    WARN:"대피 격상까지　"+timer, DANGER:"119 신고 필요"}[level] ?? missing;
  const count = Number.isInteger(s.workers) ? s.workers+"명" : missing;
  el("workers").textContent = "작업자　"+count;
  el("alert").hidden = !(level === "DANGER" && s.workers > 0);
  el("alert").textContent = el("alert").hidden ? "" : "대피 중 작업자 잔류 감지 · "+count;
}
function renderDevices(s) {
  const devices = s.devices ?? {};
  for (const id of ["fan","pump","buzzer"]) {
    const value = devices[id];
    el(id).textContent = value == null ? missing : value ? "● ON" : "● OFF";
    el(id).style.color = value === true ? colors.NORMAL : "";
  }
  el("speaker").textContent = devices.speaker ?? missing;
  el("speaker").style.color = devices.speaker === "● ON" ? colors.NORMAL : "";
  el("sensors").replaceChildren(...Object.entries(sensors).map(([id,name]) => {
    const span = document.createElement("span");
    const known = Object.hasOwn(s.sensors ?? {},id);
    const reason = s.sensors?.[id];
    const warming = id === "gas" && s.gas_warming && !reason;
    const status = warming ? (finite(s.gas_remaining) ? "예열 중("+s.gas_remaining+"초)" : "예열 중") :
      !known || reason === "데이터 없음" ? missing : reason ?? "수신";
    span.textContent = name+" · "+status;
    span.style.setProperty("--dot",warming ? colors.WARN : status === missing ? "#94a3b8" : reason ? colors.DANGER : colors.NORMAL);
    return span;
  }));
}
const eventColors = {
  popup:"var(--red)", fire_cleared:"var(--red)", fire:"var(--red)", emergency:"var(--red)",
  danger:"var(--red)", "대피":"var(--red)", "화재":"var(--red)", "긴급":"var(--red)",
  check:"var(--yellow)", warn:"var(--yellow)", "경고":"var(--yellow)", "주의":"var(--yellow)",
  warmup:"var(--green)", reset:"var(--blue)", cause:"var(--red)",
  device:"var(--blue)", "장치":"var(--blue)"
};
let previousEvents = "";
function renderEvents(events, received) {
  const key = JSON.stringify([events,received]);
  if (key === previousEvents) return;
  previousEvents = key;
  const body = el("events");
  body.replaceChildren();
  if (!events?.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = 3;
    cell.textContent = received ? "수신된 이벤트 없음" : missing;
    return;
  }
  for (const event of events) {
    const row = body.insertRow();
    const color = event.type === "level" || event.type === "cause" ? colors[event.level] :
      event.type === "sensor" ? (event.message === "수신 복구" ? colors.NORMAL : colors.DANGER) : eventColors[event.type];
    if (color) row.style.setProperty("--event-color",color);
    const time = row.insertCell();
    time.textContent = kst.format(event.time*1000);
    time.title = dateKst.format(event.time*1000);
    row.insertCell().textContent = event.type === "level" ? (levels[event.level] ?? "단계") : (eventNames[event.type] ?? event.type);
    const cell = row.insertCell();
    if (event.type === "level" || event.type === "cause") {
      const causes = event.causes ?? [];
      const descriptions = {temp:"이상 고온", gas:"가스 기준 초과", fire:"화재 감지", timeout:"경고 시간 초과"};
      const details = causes.map(c=>descriptions[c] ?? c);
      if (causes.some(c=>c !== "gas") && finite(event.max_temp)) details.push("전체 최고 "+tempText(event.max_temp));
      if (causes.includes("gas") && finite(event.gas)) details.push(event.gas+" ADC");
      const change = event.type === "cause" ? "추가 원인" :
        event.previous ? levels[event.previous]+" → "+levels[event.level] : levels[event.level]+" 감지";
      cell.textContent = [change, ...details].join(" · ");
      continue;
    }
    if (event.type === "reset") {
      cell.textContent = "리셋 버튼 입력" + (event.result_level ? " · 처리 후 "+levels[event.result_level] : "");
    } else if (event.type === "popup") {
      cell.textContent = "온도 위험 · 현장 확인 필요";
    } else if (event.type === "fire_cleared") {
      cell.textContent = "불꽃 감지 해제";
    } else if (event.type === "check") {
      cell.textContent = ["관리자 확인 필요", event.roi_id,
        finite(event.temp) ? tempText(event.temp) : ""].filter(Boolean).join(" · ");
    } else {
      cell.textContent = [sensors[event.sensor], event.message ?? event.reason,
        event.roi_id, event.batteries?.map(batteryName).join(", "),
        finite(event.temp) ? tempText(event.temp) : ""].filter(Boolean).join(" · ") || event.type;
    }
  }
}
let interval = 500;
async function poll() {
  let payload;
  try {
    const res = await fetch("/api/status",{cache:"no-store",signal:AbortSignal.timeout(3000)});
    if (!res.ok) throw Error();
    payload = await res.json();
  } catch { /* 연결 복구 시 다음 응답으로 자동 갱신 */ }
  const s = payload?.status ?? {};
  el("connection").textContent = payload ? "서버 연결" : "서버 연결 끊김";
  el("connection").style.setProperty("--dot",payload ? colors.NORMAL : colors.DANGER);
  const fieldReceived = s.sensors?.thermal === null || s.sensors?.vision === null ||
    finite(s.gas) || Boolean(payload?.camera);
  el("field").textContent = fieldReceived ? "현장 데이터 수신" : "현장 데이터 미수신";
  el("field").style.setProperty("--dot",fieldReceived ? colors.NORMAL : "var(--gray)");
  if (payload?.updated) {
    el("updated").textContent = "최근 갱신　"+dateKst.format(payload.updated*1000)+" "+kst.format(payload.updated*1000)+" KST";
  }
  renderState(s);
  renderMap(s,payload?.rgb_size ?? [640,480]);
  renderAim(s.aim);
  renderBatteries(s,payload?.events);
  renderDevices(s);
  if (payload) renderEvents(payload.events,Boolean(payload.updated));
  await renderCamera(payload?.camera);
  if (payload?.interval > 0) interval = payload.interval*1000;
  setTimeout(poll,interval);
}
poll();
