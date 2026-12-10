"""
부산 여행 코스 추천 사이트 (Streamlit)
실행 방법:  streamlit run app.py

동작 순서
1) busan_data.json 파일에서 관광지·식당 데이터를 읽어온다 (파일 입출력)
2) 사용자가 고른 장소들을 '가까운 곳부터' 방문하도록 순서를 정한다 (최근접 이웃 + 2-opt 개선)
3) 전체 일정(일 수)에 맞게 하루 단위로 나눈다
4) 시간표를 만들면서 점심·카페·저녁 시간에 근처 식당을 넣고, 꼭 지켜야 할 일정(고정 일정)을 끼워 넣는다
5) 일정마다 위험도(여유·주의·빡빡·불가능)를 계산하고, 불가능하면 대안을 추천한다
6) 표와 지도로 결과를 보여주고, 사용자가 시간표를 직접 고쳐서 다시 검사할 수 있다
"""

import json
import math
import os
from datetime import datetime, timedelta, time
from urllib.parse import quote

import pandas as pd
import pydeck as pdk          # streamlit 설치 시 함께 설치됨 (따로 설치 불필요)
import streamlit as st

# app.py와 같은 폴더의 데이터 파일 (실행 위치가 달라도 찾을 수 있게)
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "busan_data.json")

# 지도 색 (R, G, B) - 부산 바다 느낌의 푸른색 계열
NAVY = [21, 101, 192]       # 관광지
SEA = [30, 136, 229]        # 이동 경로 선
SKY = [79, 195, 247]        # 식당·카페
START = [0, 150, 136]       # 출발점
NIGHT = [126, 87, 194]      # 야경 명소
FIXED = [233, 30, 99]       # 고정 일정

# 부산 지리를 몰라도 고를 수 있도록 지역을 세 권역으로 묶음
AREA_GROUPS = {
    "해운대·기장": ["해운대", "기장"],
    "수영·서면·남구": ["수영", "서면", "남구", "금정"],
    "남포·영도·서부": ["남포", "부산역", "영도", "서구", "사하"],
}
GROUP_COLORS = {"해운대·기장": [21, 101, 192], "수영·서면·남구": [66, 165, 245], "남포·영도·서부": [0, 150, 160]}
TAG_ICONS = {"실내": "☔", "핫플": "🔥", "야경": "🌃"}

# 빠른 추천 코스 (버튼 한 번으로 장소와 조건을 채움)
PRESETS = {
    "🔰 첫 부산 1박2일": {
        "desc": "해운대·광안리부터 원도심·영도까지 대표 명소",
        "places": ["해운대해수욕장", "동백섬·누리마루 APEC하우스", "광안리해수욕장", "감천문화마을",
                   "자갈치시장", "국제시장", "흰여울문화마을"],
        "days": 2, "rain": False},
    "☔ 비 오는 날 실내 코스": {
        "desc": "미디어아트·수족관·복합문화공간 위주",
        "places": ["아르떼뮤지엄 부산", "F1963", "씨라이프 부산아쿠아리움", "밀락더마켓"],
        "days": 1, "rain": True},
    "🔥 핫플·액티비티": {
        "desc": "루지·해변열차·미디어아트 등 요즘 뜨는 곳",
        "places": ["스카이라인 루지 부산", "해동용궁사", "해운대 블루라인파크(해변열차)", "해리단길",
                   "아르떼뮤지엄 부산", "흰여울문화마을", "밀락더마켓"],
        "days": 2, "rain": False},
    "🌃 야경 투어": {
        "desc": "광안대교·마린시티·황령산 야경 (차량 이동)",
        "places": ["광안리해수욕장", "밀락더마켓", "부산엑스더스카이(LCT)", "더베이101", "황령산 봉수대"],
        "days": 1, "rain": False, "mode": "자가용·택시"},
}
FEATURED = ["아르떼뮤지엄 부산", "스카이라인 루지 부산", "밀락더마켓", "씨라이프 부산아쿠아리움"]

# 버튼·선택 옵션의 보라색 테마. config.toml을 못 읽는 실행 환경(다른 폴더에서 실행 등)에서도 적용되도록 코드에서 설정
THEME = {
    "theme.primaryColor": "#7E57C2",
    "theme.light.primaryColor": "#7E57C2", "theme.light.backgroundColor": "#F5FAFF",
    "theme.light.secondaryBackgroundColor": "#E8EEF9", "theme.light.textColor": "#0D2B45",
    "theme.light.sidebar.backgroundColor": "#E3F2FD", "theme.light.sidebar.secondaryBackgroundColor": "#F5FAFF",
    "theme.dark.primaryColor": "#9575CD", "theme.dark.backgroundColor": "#0E1726",
    "theme.dark.secondaryBackgroundColor": "#1A2740", "theme.dark.textColor": "#E6EEF8",
    "theme.dark.sidebar.backgroundColor": "#132036", "theme.dark.sidebar.secondaryBackgroundColor": "#1A2740",
}
TIMES_10 = [f"{h:02d}:{m:02d}" for h in range(6, 24) for m in range(0, 60, 10)]   # 10분 단위 시각 목록
RISK = [("🟢", "여유"), ("🟡", "주의"), ("🟠", "빡빡"), ("🔴", "불가능")]


# ──────────────────────────────────────────────
# 1. 데이터 불러오기
# ──────────────────────────────────────────────
@st.cache_data
def load_data(path=DATA_FILE):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    # 예전 형식의 데이터 파일이어도 오류가 나지 않도록 빠진 항목을 기본값으로 채움
    for p in data["places"]:
        p.setdefault("tags", [])
        p.setdefault("stay", 60)
        p.setdefault("category", "관광")
        p.setdefault("desc", "")
    for r in data["restaurants"]:
        r.setdefault("desc", "")
    return data


def area_group(area):
    for group, areas in AREA_GROUPS.items():
        if area in areas:
            return group
    return "기타"


def to_dt(hhmm):
    """'13:30' 같은 문자열을 오늘 날짜의 datetime으로"""
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(datetime.today(), time(h, m))


def hm(dt):
    """datetime을 '13:30'으로. 자정을 넘기면 '+1일'을 붙임"""
    s = dt.strftime("%H:%M")
    return s + " (+1일)" if dt.date() > datetime.today().date() else s


# ──────────────────────────────────────────────
# 2. 거리·이동시간 계산
# ──────────────────────────────────────────────
def distance_km(a, b):
    """두 지점(위도, 경도) 사이의 직선거리(km) - 하버사인 공식"""
    lat1, lon1 = a
    lat2, lon2 = b
    r = 6371
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def travel_minutes(a, b, mode):
    """직선거리를 실제 도로거리(약 1.4배)로 보정해서 이동시간(분)을 추정"""
    km = distance_km(a, b) * 1.4
    if km < 1.2:                      # 가까우면 걸어서
        return max(5, round(km / 4.5 * 60)), "도보"
    if mode == "자가용·택시":
        return round(km / 30 * 60 + 5), "차량"
    return round(km / 20 * 60 + 10), "대중교통"   # 환승·대기 10분 포함


def pos(item):
    return (item["lat"], item["lon"])


# ──────────────────────────────────────────────
# 3. 방문 순서 정하기
# ──────────────────────────────────────────────
def route_length(start, route):
    total, cur = 0, start
    for p in route:
        total += distance_km(cur, pos(p))
        cur = pos(p)
    return total


def nearest_neighbor(start, places):
    """출발점에서 가장 가까운 곳 → 그다음 가까운 곳… 순서로 방문"""
    remaining = places[:]
    route, cur = [], start
    while remaining:
        nxt = min(remaining, key=lambda p: distance_km(cur, pos(p)))
        route.append(nxt)
        remaining.remove(nxt)
        cur = pos(nxt)
    return route


def two_opt(start, route):
    """구간을 뒤집어 보며 총 거리가 줄어들면 바꾸는 간단한 경로 개선"""
    best = route[:]
    improved = True
    while improved:
        improved = False
        for i in range(len(best) - 1):
            for j in range(i + 1, len(best)):
                new = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                if route_length(start, new) < route_length(start, best) - 0.01:
                    best, improved = new, True
    return best


def order_day(start, places):
    """낮 명소는 최단 동선으로, 야경 명소는 하루의 마지막으로 보낸다"""
    day = two_opt(start, nearest_neighbor(start, [p for p in places if not p.get("night")]))
    last = pos(day[-1]) if day else start
    night = two_opt(last, nearest_neighbor(last, [p for p in places if p.get("night")]))
    return day + night


def split_into_days(start, route, days, mode, weights=None):
    """방문 순서를 유지한 채, 하루 소요시간이 각 날의 쓸 수 있는 시간에 비례하도록 나눈다"""
    weights = weights or [1] * days
    costs, cur = [], start
    for p in route:
        costs.append(p["stay"] + travel_minutes(cur, pos(p), mode)[0])
        cur = pos(p)
    total = sum(costs)
    result, chunk, acc = [], [], 0
    for p, c in zip(route, costs):
        remaining_days = days - len(result)
        target = total * weights[len(result)] / sum(weights)
        if chunk and acc + c / 2 > target and remaining_days > 1:
            result.append(chunk)
            chunk, acc = [], 0
        chunk.append(p)
        acc += c
    result.append(chunk)
    while len(result) < days:          # 장소가 일 수보다 적은 경우
        result.append([])
    return result


# ──────────────────────────────────────────────
# 4. 시간표 만들기 (식당 추천 + 고정 일정)
# ──────────────────────────────────────────────
def make_row(kind, label, item, how, mins, arrive, start, stay, want=None):
    """시간표의 한 줄. 위험도 계산에 필요한 값(도착·희망 시각 등)도 함께 저장"""
    return {"시작": hm(start), "종료": hm(start + timedelta(minutes=stay)), "구분": label,
            "장소": item["name"], "이동": "-" if mins is None else f"{how} 약 {mins}분",
            "정보": item.get("info", ""), "kind": kind, "lat": item["lat"], "lon": item["lon"],
            "stay": stay, "travel": mins or 0, "how": how, "arrive": arrive, "start_dt": start,
            "end_dt": start + timedelta(minutes=stay), "want": want, "close": item.get("close")}


def free_row(start, end, at):
    return make_row("free", "🕐 자유", {"name": "자유시간 / 대기", "info": "주변 산책, 쇼핑, 휴식",
                                         "lat": at[0], "lon": at[1]},
                    "-", None, start, start, int((end - start).total_seconds() // 60))


def pick_restaurant(cur, restaurants, prefs, used, cafe=False):
    """현재 위치에서 가깝고, 좋아하는 음식이면 가산점을 주어 식당 선택"""
    pool = [r for r in restaurants if r["name"] not in used and ((r["food"] == "카페") == cafe)]
    if not pool:
        return None

    def score(r):
        bonus = 3 if r["food"] in prefs else 0      # 선호 음식이면 3km 가까운 셈 쳐줌
        return distance_km(cur, pos(r)) - bonus

    return min(pool, key=score)


def build_day_schedule(day_start_pos, places, restaurants, prefs, used, settings, auto_names, fixed,
                       end_target=None):
    """하루 자동 시간표. fixed = 꼭 지켜야 할 일정(시각 순), end_target = 마지막 날 도착해야 할 곳과 시각.
    rows, path, 종료 시각, 낮 일정 종료 시각, 시간이 없어 못 넣은 장소를 돌려준다"""
    mode = settings["mode"]
    t = datetime.combine(datetime.today(), settings["start_time"])
    dropped = []
    cur = day_start_pos
    rows, path = [], [list(day_start_pos[::-1])]
    state = {"lunch": False, "dinner": False, "cafe": False}
    pending = list(fixed)
    daytime_end = None

    margin = end_margin(end_target["name"]) if end_target else 0

    def reachable(minutes, end_pos):
        """이 일을 하고도 마지막 도착 장소에 권장 여유(역 30분·공항 60분)를 두고 갈 수 있는가"""
        if not end_target:
            return True
        back = travel_minutes(end_pos, pos(end_target), mode)[0]
        return t + timedelta(minutes=minutes + back + margin) <= end_target["deadline"]

    def go_fixed(f):
        """고정 일정 수행: 일찍 도착하면 기다리고, 늦으면 늦은 채로 기록(위험도에서 경고)"""
        nonlocal t, cur
        mins, how = travel_minutes(cur, pos(f), mode)
        arrive = t + timedelta(minutes=mins)
        if f["want"] - arrive >= timedelta(minutes=10):
            rows.append(free_row(arrive, f["want"], pos(f)))
        start = max(arrive, f["want"])
        rows.append(make_row(f["kind"], "📌 고정", f, how, mins, arrive, start, f["stay"], want=f["want"]))
        if f["kind"] in ("meal", "cafe"):
            used.add(f["name"])
            if f["kind"] == "cafe":
                state["cafe"] = True
            elif time(10, 30) <= f["want"].time() <= time(15, 0):
                state["lunch"] = True
            elif f["want"].time() >= time(16, 30):
                state["dinner"] = True
        t = start + timedelta(minutes=f["stay"])
        cur = pos(f)
        path.append([f["lon"], f["lat"]])

    def ensure_room(minutes, end_pos):
        """다음 일을 하고 나서 고정 일정에 늦을 것 같으면, 고정 일정을 먼저 한다 (20분 여유 포함)"""
        while pending:
            f = pending[0]
            if t + timedelta(minutes=minutes + travel_minutes(end_pos, pos(f), mode)[0] + 20) <= f["want"]:
                return
            go_fixed(pending.pop(0))

    def add_meal(key, label, cafe=False):
        nonlocal t, cur
        if state[key]:
            return
        r = pick_restaurant(cur, restaurants, prefs, used, cafe)
        if r is None:
            return
        full = 50 if cafe else 70
        stay = full

        def room(rest):
            """고정 일정 전까지 이 식당에서 쓸 수 있는 시간(분)"""
            if not pending:
                return full
            f = pending[0]
            spare = (f["want"] - t).total_seconds() / 60 - travel_minutes(cur, pos(rest), mode)[0] \
                - travel_minutes(pos(rest), pos(f), mode)[0] - 20
            return min(full, int(spare))

        if room(r) < 40 and pending:
            # 고정 일정 장소 근처 식당이면 시간이 되는지 확인
            near = pick_restaurant(pos(pending[0]), restaurants, prefs, used, cafe)
            if near and room(near) > room(r):
                r = near
        if not reachable(travel_minutes(cur, pos(r), mode)[0] + 40, pos(r)):
            return                              # 마지막 도착 시각 때문에 식사할 시간이 없음
        if end_target:                          # 도착 시각 전까지 식사 시간 조절
            back = travel_minutes(pos(r), pos(end_target), mode)[0]
            spare = (end_target["deadline"] - t).total_seconds() / 60 - travel_minutes(cur, pos(r), mode)[0] - back - margin
            stay = min(stay, int(spare))
        if room(r) >= 40:                       # 시간이 빠듯하면 식사를 짧게(최소 40분)
            stay = min(stay, room(r))
        else:
            ensure_room(travel_minutes(cur, pos(r), mode)[0] + stay, pos(r))
            if state[key]:                      # 고정 일정이 식사를 대신한 경우
                return
            r = pick_restaurant(cur, restaurants, prefs, used, cafe)
        mins, how = travel_minutes(cur, pos(r), mode)
        arrive = t + timedelta(minutes=mins)
        rows.append(make_row("cafe" if cafe else "meal", label, dict(r, info=f'{r["food"]} · {r["desc"]}'),
                             how, mins, arrive, arrive, stay))
        used.add(r["name"])
        state[key] = True
        t = arrive + timedelta(minutes=stay)
        cur = pos(r)
        path.append([r["lon"], r["lat"]])

    def wait_until(hh, mm):
        nonlocal t
        target = datetime.combine(t.date(), time(hh, mm))
        if end_target and target + timedelta(minutes=60) > end_target["deadline"]:
            return                              # 마지막 날: 기다릴 시간이 없음
        while pending and pending[0]["want"] <= target:     # 그 사이의 고정 일정 먼저
            go_fixed(pending.pop(0))
        if t < target:
            rows.append(free_row(t, target, cur))
            t = target

    def check_meals(p):
        """다음 장소를 다 보고 나면 끼니가 너무 늦어지는 경우, 먼저 식사 (점심은 15:30 전까지만)"""
        finish = (t + timedelta(minutes=travel_minutes(cur, pos(p), mode)[0] + p["stay"])).time()
        if (t.time() >= time(11, 30) or (t.time() >= time(11, 0) and finish > time(13, 30))) \
                and t.time() < time(15, 30):
            add_meal("lunch", "🍚 점심")
        if settings["cafe"] and state["lunch"] and time(15, 0) <= t.time() < time(18, 0):
            add_meal("cafe", "☕ 카페", cafe=True)
        if t.time() >= time(17, 30) or (t.time() >= time(17, 0) and finish > time(19, 0)):
            add_meal("dinner", "🍽️ 저녁")

    for p in places:
        if end_target and not reachable(travel_minutes(cur, pos(p), mode)[0] + p["stay"], pos(p)):
            dropped.append(p["name"])           # 마지막 도착 시각 안에 못 들르는 곳
            continue
        if p.get("night") and end_target and end_target["deadline"].time() < time(19, 30):
            dropped.append(p["name"])           # 야경을 보기 전에 떠나야 함
            continue
        if p.get("night") and not state["dinner"]:
            # 야경 명소 앞에서는 저녁을 먼저 먹고 어두워진 뒤 방문
            daytime_end = t
            if t.time() < time(15, 0):
                add_meal("lunch", "🍚 점심")
            if settings["cafe"] and time(14, 0) <= t.time() < time(17, 0):
                add_meal("cafe", "☕ 카페", cafe=True)
            wait_until(17, 30)
            add_meal("dinner", "🍽️ 저녁")
        check_meals(p)                                                          # 끼니 먼저
        ensure_room(travel_minutes(cur, pos(p), mode)[0] + p["stay"], pos(p))   # 다음 장소 때문에 고정 일정에 늦으면 고정 일정 먼저
        check_meals(p)                                                          # 고정 일정 뒤 끼니 다시 확인
        ensure_room(travel_minutes(cur, pos(p), mode)[0] + p["stay"], pos(p))
        if end_target and not reachable(travel_minutes(cur, pos(p), mode)[0] + p["stay"], pos(p)):
            dropped.append(p["name"])
            continue
        mins, how = travel_minutes(cur, pos(p), mode)
        arrive = t + timedelta(minutes=mins)
        label = "🌃 야경" if p.get("night") else ("📍 관광(추천)" if p["name"] in auto_names else "📍 관광")
        rows.append(make_row("tour", label, dict(p, info=f'{p["category"]} · {p["desc"]}'),
                             how, mins, arrive, arrive, p["stay"]))
        t = arrive + timedelta(minutes=p["stay"])
        cur = pos(p)
        path.append([p["lon"], p["lat"]])

    if daytime_end is None:
        daytime_end = t

    # 관광이 일찍 끝났어도 식사는 챙기고, 남은 고정 일정 처리
    if places or fixed:
        if time(11, 0) <= t.time() < time(15, 0):
            add_meal("lunch", "🍚 점심")
        if settings["cafe"] and time(14, 0) <= t.time() < time(17, 0):
            add_meal("cafe", "☕ 카페", cafe=True)
        if not state["dinner"]:
            wait_until(17, 30)
            if t.time() >= time(16, 30):
                add_meal("dinner", "🍽️ 저녁")
        while pending:
            go_fixed(pending.pop(0))

    if end_target:                              # 마지막 날: 도착 장소로 이동
        rows.append(end_row(cur, end_target, t, mode))
        t = rows[-1]["arrive"]
        path.append([end_target["lon"], end_target["lat"]])

    return rows, path, t, daytime_end, dropped


def end_margin(name):
    """마지막 도착 장소의 권장 여유 시간(분): 공항은 수속 때문에 60분, 역·터미널은 30분, 숙소는 0분"""
    if "공항" in name:
        return 60
    return 0 if "숙소" in name else 30


def end_row(cur, end_target, t, mode):
    mins, how = travel_minutes(cur, pos(end_target), mode)
    arrive = t + timedelta(minutes=mins)
    row = make_row("end", "🏁 도착", dict(end_target, info=f'{end_target["deadline"].strftime("%H:%M")}까지 도착'),
                   how, mins, arrive, arrive, 0)
    row["due"] = end_target["deadline"]
    return row


def simulate_custom(start_pos, items, mode, start_time, end_target=None):
    """사용자가 직접 고친 시간표(순서·머무는 시간·고정 시각)를 그대로 따라가며 시각을 다시 계산"""
    t = datetime.combine(datetime.today(), start_time)
    cur = start_pos
    rows, path = [], [list(start_pos[::-1])]
    for it in items:
        mins, how = travel_minutes(cur, pos(it), mode)
        arrive = t + timedelta(minutes=mins)
        want = it.get("want")
        if want and want - arrive >= timedelta(minutes=10):
            rows.append(free_row(arrive, want, pos(it)))
        start = max(arrive, want) if want else arrive
        label = "📌 고정" if want else {"tour": "📍 관광", "meal": "🍽️ 식사", "cafe": "☕ 카페"}[it["kind"]]
        rows.append(make_row(it["kind"], label, it, how, mins, arrive, start, it["stay"], want=want))
        t = start + timedelta(minutes=it["stay"])
        cur = pos(it)
        path.append([it["lon"], it["lat"]])
    if end_target:
        rows.append(end_row(cur, end_target, t, mode))
        t = rows[-1]["arrive"]
        path.append([end_target["lon"], end_target["lat"]])
    return rows, path, t


# ──────────────────────────────────────────────
# 5. 위험도 진단 + 대안 추천
# ──────────────────────────────────────────────
def assess_day(rows, mode, places, restaurants, day_start, days=1):
    """하루 시간표의 위험도(0 여유 ~ 3 불가능)와 문제·대안 목록을 계산"""
    issues = []
    real = [r for r in rows if r["kind"] != "free"]
    if not real:
        return 0, issues
    names_in_day = {r["장소"] for r in real}

    def add(level, title, alts=()):
        issues.append({"level": level, "title": title, "alts": list(alts)})

    def taxi_alt(r):
        """대중교통 구간을 택시로 바꾸면 몇 분 줄어드는지"""
        if mode != "대중교통" or r["how"] != "대중교통":
            return None
        i = rows.index(r)
        prev = next((q for q in reversed(rows[:i]) if q["kind"] != "free"), None)
        src = (prev["lat"], prev["lon"]) if prev else day_start
        taxi = travel_minutes(src, (r["lat"], r["lon"]), "자가용·택시")[0]
        saved = r["travel"] - taxi
        return (taxi, saved) if saved > 0 else None

    def prev_real(r):
        i = rows.index(r)
        return next((q for q in reversed(rows[:i]) if q["kind"] != "free"), None)

    # ① 고정 일정에 제시간 도착할 수 있는가
    for r in real:
        if not r["want"]:
            continue
        slack = int((r["want"] - r["arrive"]).total_seconds() // 60)
        prev = prev_real(r)
        alts = []
        tx = taxi_alt(r)
        if slack < 0:
            late = -slack
            alts.append(f"약속 시간을 **{hm(r['arrive'])} 이후**로 늦추기")
            if prev is None:
                need = r["want"] - timedelta(minutes=r["travel"] + 10)
                alts.append(f"하루 시작 시각을 **{need.strftime('%H:%M')} 이전**으로 앞당기기")
            if days > 1:
                alts.append("이 일정을 **다른 날**로 옮기기 (④ 표에서 일차 변경)")
            if prev and not prev["want"]:
                if prev["stay"] - late >= 30:
                    alts.append(f"직전 일정 '{prev['장소']}'에서 머무는 시간을 {prev['stay']}분 → **{prev['stay'] - late}분**으로 줄이기")
                else:
                    alts.append(f"직전 일정 '{prev['장소']}'을(를) **빼거나 다른 날로 옮기기**")
            if tx:
                ok = " → 제시간 도착 가능" if tx[1] >= late else ""
                alts.append(f"이 구간만 **택시 이용** (약 {tx[0]}분, {tx[1]}분 단축){ok}")
            add(3, f"📌 '{r['장소']}' {hm(r['want'])}까지 도착할 수 없어요 (약 {late}분 늦음)", alts)
        elif slack < 10:
            if tx:
                alts.append(f"이 구간만 택시 이용 (약 {tx[1]}분 단축)")
            if prev and not prev["want"] and prev["stay"] > 45:
                alts.append(f"직전 일정 '{prev['장소']}'을(를) 15분 일찍 마치기")
            add(2, f"📌 '{r['장소']}' 도착 여유가 {slack}분뿐이에요. 길이 막히면 늦을 수 있어요", alts)
        elif slack < 20:
            add(1, f"📌 '{r['장소']}' 도착 여유 {slack}분 — 조금 일찍 출발하는 걸 추천해요")

    # ①-2 마지막 날 도착 장소(역·공항 등)에 제시간 도착하는가
    for r in real:
        if r["kind"] != "end":
            continue
        slack = int((r["due"] - r["arrive"]).total_seconds() // 60)
        margin = end_margin(r["장소"])
        tours = sorted([q for q in real if q["kind"] == "tour" and not q["want"]], key=lambda q: -q["stay"])
        tx = taxi_alt(r)
        if slack < 0:
            late = -slack
            alts = [f"마지막 도착 시각을 **{hm(r['arrive'] + timedelta(minutes=margin))} 이후**로 늦추기"]
            drop, saved = [], 0
            for q in tours:
                if saved >= late + margin:
                    break
                drop.append(q["장소"])
                saved += q["stay"] + 15
            if drop:
                alts.append("**" + ", ".join(f"'{d}'" for d in drop) + f"** 빼기 (약 {saved}분 확보)")
            if tx:
                alts.append(f"마지막 이동만 **택시 이용** (약 {tx[0]}분, {tx[1]}분 단축)")
            alts.append("이 날의 출발 시각을 앞당기기")
            add(3, f"🏁 '{r['장소']}'에 {r['due'].strftime('%H:%M')}까지 도착할 수 없어요 (약 {late}분 늦음)", alts)
        elif slack < margin / 2:
            alts = []
            if tx:
                alts.append(f"마지막 이동만 택시 이용 ({tx[1]}분 단축)")
            last_tour = [q for q in real if q["kind"] == "tour" and not q["want"]]
            if last_tour:
                alts.append(f"마지막 관광 '{last_tour[-1]['장소']}'을(를) 일찍 마치기")
            add(2, f"🏁 '{r['장소']}' 도착 여유가 {slack}분뿐이에요", alts)
        elif slack < margin:
            add(1, f"🏁 '{r['장소']}' 도착 여유 {slack}분 — {margin}분 전 도착을 추천해요")

    # ② 입장 마감 시간
    for r in real:
        if not r["close"]:
            continue
        close = to_dt(r["close"])
        if r["start_dt"] > close:
            alts = ["이 날 **가장 먼저** 방문하도록 순서 바꾸기"]
            src = next(p for p in places if p["name"] == r["장소"]) if any(p["name"] == r["장소"] for p in places) else None
            if src:
                similar = [p for p in places if p["name"] not in names_in_day and not p.get("close")
                           and (set(p["tags"]) & set(src["tags"]) or p["category"] == src["category"])]
                if similar:
                    alt = min(similar, key=lambda p: distance_km(pos(p), pos(src)))
                    alts.append(f"대신 **'{alt['name']}'** 가기 ({distance_km(pos(alt), pos(src)):.1f}km, 마감 걱정 없음)")
            add(3, f"⏰ '{r['장소']}' 입장 마감({r['close']}) 이후 도착 ({r['시작']})", alts)
        elif r["start_dt"] > close - timedelta(minutes=30):
            add(2, f"⏰ '{r['장소']}' 마감({r['close']}) 직전 도착 ({r['시작']})", ["순서를 앞으로 당기기"])

    # ③ 하루 안에 끝나는가
    end = rows[-1]["end_dt"]
    limit = datetime.combine(datetime.today(), time(22, 0))
    if end > limit:
        over = int((end - limit).total_seconds() // 60)
        droppable = sorted([r for r in real if r["kind"] == "tour" and not r["want"]],
                           key=lambda r: r["stay"], reverse=True)
        drop, saved = [], 0
        for r in droppable:
            if saved >= over:
                break
            drop.append(r["장소"])
            saved += r["stay"] + 15
        alts = ["여행 일수를 하루 늘리기"]
        if drop:
            alts.append("**" + ", ".join(f"'{d}'" for d in drop) + f"** 빼기 (약 {saved}분 확보)")
        if day_start_time(rows) > time(8, 0):
            alts.append("하루 시작 시각을 1~2시간 앞당기기")
        if end.date() > datetime.today().date() or end > limit + timedelta(hours=1, minutes=30):
            add(3, f"🌙 하루 안에 끝낼 수 없는 일정이에요 (종료 {hm(end)})", alts)
        else:
            add(2, f"🌙 밤 늦게 끝나요 (종료 {hm(end)})", alts)
    elif end > limit - timedelta(hours=1):
        add(1, f"🌙 21시 이후에 끝나는 일정이에요 (종료 {hm(end)})")

    # ④ 이동이 너무 많은가
    total = max(1, (end - rows[0]["arrive"]).total_seconds() / 60 + rows[0]["travel"])
    moving = sum(r["travel"] for r in real)
    if moving / total > 0.35:
        alts = []
        if mode == "대중교통":
            alts.append("이동 수단을 '자가용·택시'로 바꾸면 이동시간이 크게 줄어요")
        alts.append("같은 권역의 장소끼리 같은 날로 묶기 (지역 필터 활용)")
        add(1, f"🚌 이동 시간이 하루의 {moving / total * 100:.0f}%예요 (약 {moving}분)", alts)

    # ⑤ 점심 시간 확보
    spans_lunch = rows[0]["arrive"].time() < time(12, 0) and end.time() > time(14, 0)
    has_lunch = any(r["kind"] == "meal" and time(10, 30) <= r["start_dt"].time() <= time(15, 0) for r in real)
    if spans_lunch and not has_lunch:
        noon = min(real, key=lambda r: abs((r["start_dt"] - datetime.combine(datetime.today(), time(12, 30))).total_seconds()))
        near = min([q for q in restaurants if q["food"] != "카페"] or restaurants,
                   key=lambda q: distance_km(pos(q), (noon["lat"], noon["lon"])))
        add(1, "🍚 점심 시간이 비어 있어요", [f"'{noon['장소']}' 근처 **'{near['name']}'**에서 점심 넣기"])

    level = max([i["level"] for i in issues], default=0)
    issues.sort(key=lambda i: -i["level"])
    return level, issues


def day_start_time(rows):
    return (rows[0]["arrive"] - timedelta(minutes=rows[0]["travel"])).time()


# ──────────────────────────────────────────────
# 6. 전체 코스 만들기
# ──────────────────────────────────────────────
def lookup_item(name, places, restaurants):
    """장소·식당 이름으로 정보 찾기 (고정 일정·직접 수정에 사용)"""
    for p in places:
        if p["name"] == name:
            return dict(p, kind="tour", info=f'{p["category"]} · {p["desc"]}')
    for r in restaurants:
        if r["name"] == name:
            return dict(r, kind="cafe" if r["food"] == "카페" else "meal", stay=60,
                        info=f'{r["food"]} · {r["desc"]}')
    return None


def match_fixed_days(day_plans, fixed, places, restaurants):
    """고정 일정이 있는 날에는, 그 장소와 가까운 장소 묶음이 오도록 일차별 묶음 순서를 바꾼다"""
    from itertools import permutations
    if not fixed or len(day_plans) < 2 or len(day_plans) > 6:
        return day_plans
    spots = {}
    for f in fixed:
        item = lookup_item(f["name"], places, restaurants)
        spots.setdefault(f["day"] - 1, []).append(pos(item))

    def cost(order):
        total = 0
        for day, chunk_idx in enumerate(order):
            chunk = day_plans[chunk_idx]
            for sp in spots.get(day, []):
                if chunk:
                    total += min(distance_km(sp, pos(p)) for p in chunk)
        return total

    best = min(permutations(range(len(day_plans))), key=cost)
    return [day_plans[i] for i in best]


def make_plan(places, restaurants, starts, opt):
    """선택한 장소로 여러 날의 코스를 만든다 (화면과 분리된 계산 부분)"""
    fixed_names = {f["name"] for f in opt["fixed"]}
    n_days = opt["days"]

    def start_of(i):
        return opt["first_time"] if i == 0 else opt["hotel_time"]

    # 마지막 날 도착 장소·시각
    end_target = None
    if opt["end_place"] and opt["end_time"]:
        lat, lon = starts[opt["end_place"]]
        end_target = {"name": opt["end_place"], "lat": lat, "lon": lon, "deadline": to_dt(opt["end_time"])}

    # 날마다 쓸 수 있는 시간(분) → 장소를 이 비율로 나눔 (마지막 날 오후에 떠나면 그날은 적게)
    weights = []
    for i in range(n_days):
        begin = datetime.combine(datetime.today(), start_of(i))
        finish = datetime.combine(datetime.today(), time(21, 0))
        if i == n_days - 1 and end_target:
            finish = end_target["deadline"] - timedelta(minutes=45)
        minutes = (finish - begin).total_seconds() / 60
        meals = (70 if begin.time() < time(13, 0) and finish.time() > time(12, 0) else 0) \
            + (120 if finish.time() > time(19, 0) else 0)          # 점심 / 카페·저녁에 쓰는 시간 제외
        weights.append(max(60, minutes - meals))
    selected = [p for p in places if p["name"] in opt["picked"] and p["name"] not in fixed_names]
    mode = opt["mode"]
    hotel_pos, first_pos = tuple(starts[opt["hotel"]]), tuple(starts[opt["arrive"]])
    route = two_opt(first_pos, nearest_neighbor(first_pos, selected))
    day_plans = split_into_days(first_pos, route, n_days, mode, weights)
    day_plans = match_fixed_days(day_plans, opt["fixed"], places, restaurants)

    used, day_results, auto_added, dropped_all = set(), [], [], []
    in_plan = {p["name"] for p in selected} | fixed_names

    def can_add(c):                     # 자동 추가 후보 조건
        if c["name"] in in_plan or c.get("night"):
            return False
        if c.get("car_only") and mode == "대중교통":
            return False
        return (not opt["rain"]) or ("실내" in c["tags"])

    for i, day_places in enumerate(day_plans):
        start_pos = first_pos if i == 0 else hotel_pos
        settings = {"mode": mode, "start_time": start_of(i), "cafe": opt["cafe"]}
        target = end_target if i == n_days - 1 else None
        fixed = []
        for f in opt["fixed"]:
            if f["day"] == i + 1:
                item = lookup_item(f["name"], places, restaurants)
                fixed.append(dict(item, want=to_dt(f["time"]), stay=f["stay"]))
        fixed.sort(key=lambda f: f["want"])

        def schedule(order):
            trial = set(used)
            return order, trial, build_day_schedule(start_pos, order, restaurants, opt["prefs"], trial,
                                                    settings, set(auto_added), fixed, target)

        prev = None                     # 자동 추가 직전 상태 (추가가 해가 되면 되돌리기 위해)
        while True:
            day_places, trial_used, built = schedule(order_day(start_pos, day_places))
            # 입장 마감에 늦는 곳이 있으면, 마감 있는 곳을 먼저 가는 순서도 시도해서 더 나은 쪽 선택
            closers = sorted([p for p in day_places if p.get("close") and not p.get("night")],
                             key=lambda p: p["close"])
            late = [r for r in built[0] if r["close"] and r["start_dt"] > to_dt(r["close"])]
            if late and closers:
                others = [p for p in day_places if p not in closers]
                alt = schedule(closers + order_day(pos(closers[-1]), others))
                alt_late = [r for r in alt[2][0] if r["close"] and r["start_dt"] > to_dt(r["close"])]
                if len(alt_late) < len(late):
                    day_places, trial_used, built = alt
            user_dropped = {n for n in built[4] if n not in auto_added}
            if prev and (user_dropped - prev[3] or auto_added[-1] in built[4]):
                # 방금 추가한 명소 때문에 고른 장소가 빠지거나 추가한 곳이 안 들어가면 되돌리고 그만
                auto_added.pop()
                day_places, trial_used, built, _ = prev
                break
            # 낮 관광이 16시 전에 끝나면 6km 이내의 근처 명소를 하나씩 추가
            anchors = [p for p in day_places if p["name"] not in built[4]] + fixed     # 실제로 들어간 곳 기준
            candidates = [c for c in places if can_add(c) and anchors
                          and min(distance_km(pos(c), pos(p)) for p in anchors) <= 6]
            limit = datetime.combine(datetime.today().date(), time(16, 0))
            if not (opt["fill"] and anchors and candidates and built[3] < limit):
                break
            prev = (day_places[:], trial_used, built, user_dropped)
            extra = min(candidates, key=lambda c: min(distance_km(pos(c), pos(p)) for p in anchors))
            day_places = day_places + [extra]
            in_plan.add(extra["name"])
            auto_added.append(extra["name"])
        rows, path, end_t, daytime_end, dropped = built
        used = trial_used
        dropped_all += [n for n in dropped if n not in auto_added and n not in dropped_all]
        day_results.append(finish_day(rows, path, start_pos, opt["arrive"] if i == 0 else opt["hotel"],
                                      hotel_pos, opt, places, restaurants, target, start_of(i)))
    placed = {r["장소"] for d in day_results for r in d["rows"]}
    return {"days": day_results, "total": len([n for n in in_plan if n in placed]), "auto": auto_added,
            "dropped": dropped_all}


def finish_day(rows, path, start_pos, start_name, hotel_pos, opt, places, restaurants, end_target=None,
               start_time=None):
    """하루 결과 묶기 + 위험도 계산"""
    level, issues = assess_day(rows, opt["mode"], places, restaurants, start_pos, opt["days"]) if rows else (0, [])
    back = travel_minutes(tuple(path[-1][::-1]), hotel_pos, opt["mode"])[0]
    km = sum(distance_km(tuple(a[::-1]), tuple(b[::-1])) for a, b in zip(path, path[1:]))
    return {"rows": rows, "path": path, "end": rows[-1]["end_dt"] if rows else None, "back": back,
            "start": start_pos, "start_name": start_name, "km": km, "level": level, "issues": issues,
            "end_target": end_target, "start_time": start_time}


# ──────────────────────────────────────────────
# 7. 지도 그리기
# ──────────────────────────────────────────────
def is_dark():
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def map_links(name):
    q = quote("부산 " + name)
    return f"https://map.kakao.com/link/search/{q}", f"https://map.naver.com/p/search/{q}"


def fit_view(points, width=650, height=380, right_margin=110):
    """모든 점이 화면에 들어오는 중심·확대 수준 계산 (deck.gl은 줌 0에서 세계 폭 512px)"""
    lats = [p["lat"] for p in points]
    lons = [p["lon"] for p in points]
    lat_span = max(max(lats) - min(lats), 0.004) * 1.25          # 메르카토르 보정
    lon_span = max(max(lons) - min(lons), 0.004)
    zoom = min(math.log2(width * 360 / 512 / lon_span), math.log2(height * 360 / 512 / lat_span))
    zoom = max(9, min(15, zoom - 0.2))
    center_lon = (max(lons) + min(lons)) / 2 + right_margin * 360 / 512 / 2 ** zoom   # 라벨 공간
    return (max(lats) + min(lats)) / 2, center_lon, zoom


def place_labels(points, zoom, font=14, skip_overlap=False):
    """라벨이 서로 겹치지 않도록 오른쪽·왼쪽·위·아래 중 빈 자리를 찾아 배치"""
    scale = 512 * 2 ** zoom / 360

    def to_px(p):
        y = math.degrees(math.log(math.tan(math.pi / 4 + math.radians(p["lat"]) / 2)))
        return p["lon"] * scale, -y * scale

    labels = []                          # 거의 같은 자리(14px 이내)는 한 라벨로 묶기
    for p in points:
        x, y = to_px(p)
        for g in labels:
            if abs(g["x"] - x) < 14 and abs(g["y"] - y) < 14:
                g["label"] += "\n" + p["label"]
                break
        else:
            labels.append(dict(p, x=x, y=y))

    char_w = font * 0.95

    def text_width(text):
        return max(sum(char_w if ord(ch) > 0x3000 else char_w * 0.55 for ch in line)
                   for line in text.split("\n")) + 14

    def overlap(b1, b2):
        return max(0, min(b1[2], b2[2]) - max(b1[0], b2[0])) * max(0, min(b1[3], b2[3]) - max(b1[1], b2[1]))

    obstacles = [(q["x"] - 10, q["y"] - 10, q["x"] + 10, q["y"] + 10) for q in labels]
    line_h = font + 6
    tries = [(14, 0, "start"), (-14, 0, "end"), (10, -line_h, "start"), (10, line_h, "start"),
             (-10, -line_h, "end"), (-10, line_h, "end"), (10, -2 * line_h, "start"), (10, 2 * line_h, "start")]
    for g in labels:
        w, h = text_width(g["label"]), line_h * (g["label"].count("\n") + 1)
        best = None
        for dx, dy, anchor in tries:
            left = g["x"] + dx if anchor == "start" else g["x"] + dx - w
            box = (left, g["y"] + dy - h / 2, left + w, g["y"] + dy + h / 2)
            cost = sum(overlap(box, o) for o in obstacles)
            if best is None or cost < best[0]:
                best = (cost, box, dx, dy, anchor)
            if cost == 0:
                break
        cost, box, dx, dy, anchor = best
        g.update(offset=[dx, dy], anchor=anchor, show=not (skip_overlap and cost > 0))
        if g["show"]:
            obstacles.append(box)
        del g["x"], g["y"]
    return [g for g in labels if g["show"]]     # 겹치는 라벨은 생략 (마우스를 올리면 이름 표시)


def render_map(points, path=None, font=14, height=460, width_px=650, skip_overlap=False):
    dark = is_dark()
    lat, lon, zoom = fit_view(points, width=width_px, height=height - 80)
    labels = place_labels(points, zoom, font, skip_overlap)
    layers = []
    if path and len(path) > 1:
        layers.append(pdk.Layer("PathLayer", [{"path": path}], get_path="path",
                                get_color=[100, 181, 246] if dark else SEA, width_min_pixels=4, opacity=0.85))
    layers += [
        pdk.Layer("ScatterplotLayer", points, get_position="[lon, lat]", get_fill_color="color",
                  get_radius="radius", radius_units="'pixels'", stroked=True,
                  get_line_color=[14, 23, 38] if dark else [255, 255, 255], line_width_min_pixels=2,
                  pickable=True),
        pdk.Layer("TextLayer", labels, get_position="[lon, lat]", get_text="label",
                  get_size=font, get_color=[230, 238, 248] if dark else [13, 43, 69], get_text_anchor="anchor",
                  get_alignment_baseline="'center'", get_pixel_offset="offset",
                  # pydeck은 문자열 옵션을 함수로 바꾸므로, 글자 그대로 넘길 값은 따옴표로 한 번 더 감싼다
                  character_set="'auto'",                       # 한글 표시용
                  font_family="'Malgun Gothic, Apple SD Gothic Neo, Noto Sans KR, sans-serif'",
                  background=True, get_background_color=[26, 39, 64, 230] if dark else [255, 255, 255, 230],
                  background_padding=[5, 2], font_weight=700),
    ]
    view = pdk.ViewState(latitude=lat, longitude=lon, zoom=zoom)
    style = pdk.map_styles.CARTO_DARK if dark else pdk.map_styles.CARTO_LIGHT
    st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=view, height=height, map_style=style,
                             tooltip={"text": "{tip}"}), height=height)


def draw_day_map(day):
    """하루 동선을 선으로 잇고, 각 점에 순번과 장소명을 표시"""
    points = [{"lat": day["start"][0], "lon": day["start"][1], "label": "출발 " + day["start_name"],
               "tip": "출발 " + day["start_name"], "color": START, "radius": 9}]
    n = 0
    for r in day["rows"]:
        if r["kind"] == "free":
            continue
        if r["kind"] == "end":                  # 마지막 날 도착 장소
            points.append({"lat": r["lat"], "lon": r["lon"], "label": "도착 " + r["장소"],
                           "tip": f'도착 {r["장소"]} ({r["시작"]})', "color": START, "radius": 9})
            continue
        n += 1
        if r["want"]:
            color = FIXED
        elif r["kind"] == "tour":
            color = NIGHT if "야경" in r["구분"] else NAVY
        else:
            color = SKY
        points.append({"lat": r["lat"], "lon": r["lon"], "label": f'{n}. {r["장소"]}',
                       "tip": f'{n}. {r["장소"]} ({r["시작"]}~{r["종료"]})',
                       "color": color, "radius": 9 if r["kind"] == "tour" or r["want"] else 7})
    render_map(points, path=day["path"])


def draw_overview_map(places, picked):
    """초기 화면: 명소 위치 미리보기 (권역별 색, 담은 장소는 크게). 필터에 맞는 장소만 보여준다"""
    points = [{"lat": p["lat"], "lon": p["lon"],
               "label": ("★ " if p["name"] in picked else "") + p["name"].split("(")[0],
               "tip": f'{p["name"]} · {p["area"]} / {p["category"]}',
               "color": GROUP_COLORS.get(area_group(p["area"]), NAVY),
               "radius": 10 if p["name"] in picked else 6} for p in places]
    points.sort(key=lambda q: q["radius"], reverse=True)          # 담은 장소 라벨을 먼저 배치
    render_map(points, font=12, height=520, width_px=800, skip_overlap=True)


# ──────────────────────────────────────────────
# 8. 화면 구성
# ──────────────────────────────────────────────
# 라이트·다크 모드 모두에서 자연스럽도록 반투명 색만 사용 (배경·글자색은 테마가 담당)
CSS = """
<style>
.hero {background: linear-gradient(120deg, #0B3D6E 0%, #1565C0 55%, #4FC3F7 100%);
       padding: 26px 32px; border-radius: 16px; color: white; margin-bottom: 18px;}
.hero h1 {color: white !important; margin: 0; font-size: 2.1rem;}
.hero p {color: #E3F2FD !important; margin: 6px 0 0 0;}
[data-testid="stMetric"] {background: rgba(126, 87, 194, 0.10); border: 1px solid rgba(126, 87, 194, 0.25);
                          border-radius: 12px; padding: 10px 14px;}
.legend span {display: inline-block; width: 12px; height: 12px; border-radius: 50%; margin: 0 4px 0 12px;
              vertical-align: middle;}
</style>
"""

DEFAULTS = {"picked": [], "days": 2, "mode": "대중교통", "rain": False, "result": None, "result_opt": None,
            "fixed_ver": 0, "result_ver": 0,
            "fixed_base": pd.DataFrame({"일차": pd.Series(dtype="Int64"), "시작": pd.Series(dtype="object"),
                                        "장소": pd.Series(dtype="object"),
                                        "머무는 시간(분)": pd.Series(dtype="Int64"), "메모": pd.Series(dtype="object")})}
TABLE_COLS = ["시작", "종료", "구분", "장소", "이동", "정보"]
NOT_SET = "정하지 않음"


def apply_preset(name, valid):
    """빠른 추천 코스 버튼: 장소와 조건을 한 번에 채운다 (위젯이 그려지기 전에 실행되는 콜백)"""
    p = PRESETS[name]
    st.session_state.picked = [n for n in p["places"] if n in valid]
    st.session_state.days = p["days"]
    st.session_state.rain = p["rain"]
    if "mode" in p:
        st.session_state.mode = p["mode"]
    st.session_state.result = None


def add_place(name):
    if name not in st.session_state.picked:
        st.session_state.picked = st.session_state.picked + [name]


def clear_places():
    st.session_state.picked = []
    st.session_state.result = None


def fill_fixed_example(valid):
    """고정 일정 예시 한 줄 넣기"""
    name = "씨라이프 부산아쿠아리움" if "씨라이프 부산아쿠아리움" in valid else sorted(valid)[0]
    st.session_state.fixed_base = pd.DataFrame({"일차": pd.Series([1], dtype="Int64"), "시작": ["14:00"],
                                                "장소": [name], "머무는 시간(분)": pd.Series([90], dtype="Int64"),
                                                "메모": ["예매 완료"]})
    st.session_state.fixed_ver += 1


def tag_text(p):
    return " ".join(TAG_ICONS[t] + t for t in p.get("tags", []) if t in TAG_ICONS)


def tag_icons(p):
    return "".join(TAG_ICONS[t] for t in p.get("tags", []) if t in TAG_ICONS)


def time_select(label, options, default, key):
    """시각을 목록에서 고르는 선택 상자 (오전/오후 표시)"""
    def fmt(v):
        if v == NOT_SET:
            return v
        h, m = map(int, v.split(":"))
        return f'{"오전" if h < 12 else "오후"} {h if h <= 12 else h - 12}:{m:02d}'
    return st.selectbox(label, options, index=options.index(default), format_func=fmt, key=key)


def show_intro(places, info, filtered):
    """코스를 만들기 전 초기 화면: 명소 지도 + 인기 핫플"""
    st.markdown("#### 🗺️ 부산 명소 한눈에 보기")
    legend = "".join(f'<span style="background: rgb{tuple(c)}"></span>{g}' for g, c in GROUP_COLORS.items())
    st.markdown(f'<div class="legend">{legend}</div>', unsafe_allow_html=True)
    shown = [info[n] for n in filtered] or places
    draw_overview_map(shown, st.session_state.picked)

    featured = [n for n in FEATURED if n in info]
    if featured:
        st.markdown("#### 🔥 요즘 뜨는 부산 핫플")
        for col, name in zip(st.columns(len(featured)), featured):
            p = info[name]
            with col.container(border=True):
                st.markdown(f"**{p['name']}**")
                st.caption(f"{p['area']} · {p['category']}  \n{tag_text(p)}")
                st.write(p["desc"])
                picked = name in st.session_state.picked
                st.button("✔ 담았어요" if picked else "➕ 코스에 담기", key=f"feat_{name}", disabled=picked,
                          on_click=add_place, args=(name,), width="stretch")


def show_risk(level, issues):
    """위험도 결과와 대안 표시"""
    icon, word = RISK[level]
    if not issues:
        st.success(f"{icon} 위험도 **{word}** — 무리 없는 일정이에요.")
        return
    box = {0: st.success, 1: st.info, 2: st.warning, 3: st.error}[level]
    lines = []
    for it in issues:
        lines.append(f"- {RISK[it['level']][0]} {it['title']}")
        lines += [f"    - 💡 {a}" for a in it["alts"]]
    box(f"**{icon} 위험도: {word}**\n\n" + "\n".join(lines))


def custom_editor(i, d, opt, places, restaurants, all_names):
    """시간표를 표에서 직접 고치고(순서·머무는 시간·고정 시각) 다시 검사"""
    base = pd.DataFrame([{"순서": n + 1, "장소": r["장소"], "머무는 시간(분)": int(r["stay"]),
                          "고정 시작": r["want"].strftime("%H:%M") if r["want"] else None}
                         for n, r in enumerate([r for r in d["rows"] if r["kind"] not in ("free", "end")])])
    base["순서"] = base["순서"].astype("Int64")
    base["머무는 시간(분)"] = base["머무는 시간(분)"].astype("Int64")
    base["고정 시작"] = base["고정 시작"].astype("object")
    edited = st.data_editor(
        base, key=f"edit_{i}_{st.session_state.result_ver}", num_rows="dynamic", hide_index=True, width="stretch",
        column_config={
            "순서": st.column_config.NumberColumn("순서", min_value=1, step=1, required=True, width="small"),
            "장소": st.column_config.SelectboxColumn("장소", options=all_names, required=True, width="large"),
            "머무는 시간(분)": st.column_config.NumberColumn("머무는 시간(분)", min_value=10, max_value=480,
                                                         step=10, default=60, required=True),
            "고정 시작": st.column_config.SelectboxColumn("고정 시작 (선택)", options=TIMES_10),
        })
    if st.button("🔍 수정한 시간표 검사하기", key=f"check_{i}", type="primary"):
        items = []
        for _, row in edited.dropna(subset=["장소"]).sort_values("순서", na_position="last").iterrows():
            it = lookup_item(row["장소"], places, restaurants)
            if it is None:
                continue
            stay = row["머무는 시간(분)"]
            it["stay"] = int(stay) if pd.notna(stay) else 60
            want = row.get("고정 시작")
            it["want"] = to_dt(want) if isinstance(want, str) and want else None
            items.append(it)
        if not items:
            st.warning("장소가 한 곳 이상 있어야 해요.")
            return
        rows, path, _ = simulate_custom(d["start"], items, opt["mode"], d["start_time"], d["end_target"])
        hotel_pos = tuple(load_data()["start_points"][opt["hotel"]])
        st.session_state[f"custom_{i}"] = dict(
            finish_day(rows, path, d["start"], d["start_name"], hotel_pos, opt, places, restaurants,
                       d["end_target"], d["start_time"]), ver=st.session_state.result_ver)

    custom = st.session_state.get(f"custom_{i}")
    if custom and custom["ver"] == st.session_state.result_ver:     # 코스를 새로 만들면 이전 수정본은 숨김
        st.markdown("**수정한 시간표 검사 결과**")
        show_risk(custom["level"], custom["issues"])
        st.dataframe(pd.DataFrame(custom["rows"])[TABLE_COLS], hide_index=True, width="stretch")
        if st.button("✅ 이 시간표로 바꾸기", key=f"apply_{i}"):
            st.session_state.result["days"][i] = custom
            del st.session_state[f"custom_{i}"]
            st.rerun()


def show_result(result, opt, places, restaurants):
    st.success(f"총 {result['total']}곳 · {opt['days']}일 코스를 만들었어요!")
    if result["auto"]:
        st.caption("➕ 시간이 남아 근처 명소를 추가했어요: " + ", ".join(result["auto"]))
    if result.get("dropped"):
        tips = ["여행 일수를 하루 늘리기", "숙소 출발 시각을 앞당기기"]
        if opt["end_time"]:
            tips.insert(0, "마지막 날 도착 시각을 늦추기")
        st.warning("⏳ 시간이 부족해 넣지 못한 장소: **" + ", ".join(result["dropped"]) + "**\n\n"
                   + "\n".join(f"- 💡 {t}" for t in tips))

    # 비 오는 날 모드: 실외 장소마다 가까운 실내 대안 제시
    if opt["rain"]:
        indoor = [p for p in places if "실내" in p["tags"]]
        outdoor = [p for p in places if p["name"] in opt["picked"] and "실내" not in p["tags"]]
        if outdoor and indoor:
            lines = []
            for p in outdoor:
                alt = min(indoor, key=lambda q: distance_km(pos(p), pos(q)))
                lines.append(f"- {p['name']} → 근처 실내 대안: **{alt['name']}** ({distance_km(pos(p), pos(alt)):.1f}km)")
            st.warning("☔ 비 오는 날 모드: 실외 장소가 포함되어 있어요.\n" + "\n".join(lines))
    if opt["mode"] == "대중교통" and "황령산 봉수대" in opt["picked"]:
        st.info("🚗 황령산 봉수대는 대중교통으로 가기 어려워요. 택시 이용을 추천해요.")

    summary = " · ".join(f"{i + 1}일차 {RISK[d['level']][0]} {RISK[d['level']][1]}"
                         for i, d in enumerate(result["days"]) if d["rows"])
    if summary:
        st.markdown(f"**일정 위험도** — {summary}")

    all_names = [p["name"] for p in places] + [r["name"] for r in restaurants]
    tabs = st.tabs([f"{i + 1}일차 {RISK[d['level']][0] if d['rows'] else ''}" for i, d in enumerate(result["days"])])
    all_rows = []
    for i, (tab, d) in enumerate(zip(tabs, result["days"])):
        with tab:
            if not d["rows"]:
                st.write("이날은 자유 일정이에요.")
                continue
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("방문 장소", f'{sum(r["kind"] == "tour" for r in d["rows"])}곳')
            c2.metric("총 이동거리(직선)", f'{d["km"]:.1f} km')
            if d["end_target"]:
                c3.metric(f'{d["end_target"]["name"]} 도착', hm(d["end"]))
            else:
                c3.metric("일정 종료", hm(d["end"]))
            c4.metric("위험도", f'{RISK[d["level"]][0]} {RISK[d["level"]][1]}')
            show_risk(d["level"], d["issues"])

            draw_day_map(d)
            back = "" if d["end_target"] else f" · 숙소까지 약 {d['back']}분"
            st.caption("파랑 관광 · 보라 야경 · 분홍 고정 일정 · 하늘 식사·카페 · 청록 출발/도착" + back)

            st.dataframe(pd.DataFrame(d["rows"])[TABLE_COLS], hide_index=True, width="stretch")
            all_rows += [dict(r, 일차=f"{i + 1}일차") for r in d["rows"]]

            with st.expander("✏️ 시간표 직접 수정"):
                custom_editor(i, d, opt, places, restaurants, all_names)

            with st.expander("🔗 지도 앱에서 열기"):
                for r in d["rows"]:
                    if r["kind"] == "free":
                        continue
                    kakao, naver = map_links(r["장소"])
                    st.markdown(f'{r["구분"]} **{r["장소"]}** — [카카오맵]({kakao}) · [네이버지도]({naver})')

    if all_rows:
        csv = pd.DataFrame(all_rows)[["일차"] + TABLE_COLS].to_csv(index=False)
        st.download_button("📥 전체 일정 CSV로 저장", csv.encode("utf-8-sig"), "busan_trip_plan.csv",
                           "text/csv", width="stretch")


def apply_theme():
    """테마 색을 설정하고, 처음 적용될 때 한 번 새로고침해서 화면에 반영"""
    from streamlit import config as st_config
    changed = False
    for key, value in THEME.items():
        try:
            if st_config.get_option(key) != value:
                st_config.set_option(key, value, "app.py")
                changed = True
        except Exception:
            pass
    if changed:
        st.rerun()


def main():
    apply_theme()
    st.set_page_config(page_title="부산 여행 코스 추천", page_icon="🌊", layout="wide")
    for k, v in DEFAULTS.items():
        st.session_state.setdefault(k, v)

    data = load_data()
    places, restaurants, starts = data["places"], data["restaurants"], data["start_points"]
    info = {p["name"]: p for p in places}
    # 데이터 파일이 바뀌어 사라진 장소가 선택되어 있으면 정리 (오류 방지)
    st.session_state.picked = [n for n in st.session_state.picked if n in info]

    st.markdown(CSS, unsafe_allow_html=True)
    # 오른쪽 위: 사용 설명서(README) 내려받기
    readme = os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md")
    if os.path.exists(readme):
        _, right = st.columns([5, 1])
        with open(readme, "rb") as f:
            right.download_button("📖 사용 설명서", f.read(), "부산여행코스추천_사용설명서.md", "text/markdown",
                                  width="stretch", help="README 파일 다운로드")
    st.markdown('<div class="hero"><h1>🌊 부산 여행 코스 추천</h1>'
                '<p>가고 싶은 곳만 고르면 동선·식사·시간표를 한 번에</p></div>', unsafe_allow_html=True)

    # ---- 사이드바: 여행 조건 입력 ----
    hotels = [k for k in starts if "숙소" in k]
    others = [k for k in starts if "숙소" not in k]
    times_start = [f"{h:02d}:{m:02d}" for h in range(6, 17) for m in (0, 30)]
    times_end = [f"{h:02d}:{m:02d}" for h in range(9, 24) for m in (0, 30)]
    with st.sidebar:
        st.header("① 여행 일정")
        days = st.number_input("여행 일수", 1, 5, key="days")

        st.markdown("**🛫 첫날**")
        arrive = st.selectbox("출발 장소", others + hotels)
        first_time = time_select("출발 시각", times_start, "10:00", "first_time")

        st.markdown("**🏨 숙소**")
        hotel = st.selectbox("숙소 위치", hotels + ["부산역"])
        hotel_time = time_select("숙소에서 나서는 시각 (2일차부터)", times_start, "09:30", "hotel_time")

        st.markdown("**🏁 마지막 날**")
        end_place = st.selectbox("마지막에 도착할 곳", [NOT_SET] + others + hotels)
        end_time = time_select("도착해야 하는 시각", times_end, "17:00", "end_time") if end_place != NOT_SET else None

        st.divider()
        mode = st.radio("이동 수단", ["대중교통", "자가용·택시"], horizontal=True, key="mode")

        st.header("② 취향")
        foods = sorted({r["food"] for r in restaurants if r["food"] != "카페"})
        prefs = st.multiselect("먹고 싶은 음식", foods, default=[f for f in ["돼지국밥", "밀면", "해산물"] if f in foods])
        cafe = st.checkbox("오후에 카페 들르기", True)
        fill = st.checkbox("빈 시간에 근처 명소 추가", True)
        rain = st.toggle("☔ 비 오는 날 모드", key="rain")

    # ---- 본문: 장소 고르기 ----
    st.subheader("③ 가고 싶은 장소")

    st.markdown("**⚡ 빠른 추천 코스**")
    for col, (name, p) in zip(st.columns(len(PRESETS)), PRESETS.items()):
        col.button(name, key=f"preset_{name}", on_click=apply_preset, args=(name, set(info)),
                   width="stretch", help=p["desc"])

    f1, f2 = st.columns([3, 2])
    region = f1.segmented_control("지역", ["전체"] + list(AREA_GROUPS), default="전체", key="region")
    themes = f2.pills("테마", [f"{TAG_ICONS[t]} {t}" for t in TAG_ICONS], selection_mode="multi", key="themes")
    themes = [t.split(" ")[1] for t in themes]

    def visible(p):
        if region and region != "전체" and area_group(p["area"]) != region:
            return False
        return all(t in p["tags"] for t in themes)

    group_order = list(AREA_GROUPS)
    filtered = [p["name"] for p in sorted(places, key=lambda p: (group_order.index(area_group(p["area"]))
                                                                  if area_group(p["area"]) in group_order else 9,
                                                                  p["area"], p["name"])) if visible(p)]
    options = filtered + [n for n in st.session_state.picked if n not in filtered]   # 이미 고른 곳은 유지
    picked = st.multiselect(
        f"장소 검색 ({len(filtered)}곳)", options, key="picked",
        format_func=lambda n: f'{n} · {info[n]["area"]} {tag_icons(info[n])}',
        placeholder="장소 이름이나 지역으로 검색")

    s1, s2 = st.columns([5, 1])
    s1.caption(f"선택한 장소 {len(picked)}곳" + (" · " + ", ".join(picked) if picked else ""))
    s2.button("선택 초기화", on_click=clear_places, width="stretch", disabled=not picked)

    with st.expander("📋 장소 목록"):
        table = pd.DataFrame([{"권역": area_group(info[n]["area"]), "지역": info[n]["area"], "장소": n,
                               "종류": info[n]["category"], "테마": tag_text(info[n]),
                               "체류(분)": info[n]["stay"], "설명": info[n]["desc"]} for n in filtered])
        if table.empty:
            st.write("조건에 맞는 장소가 없어요.")
        else:
            st.dataframe(table, hide_index=True, width="stretch")

    # ---- 고정 일정 입력 ----
    all_names = [p["name"] for p in places] + [r["name"] for r in restaurants]
    st.subheader("④ 꼭 지켜야 할 일정")
    with st.expander("📌 고정 일정 입력 (선택)"):
        fixed_df = st.data_editor(
            st.session_state.fixed_base, key=f"fixed_{st.session_state.fixed_ver}", num_rows="dynamic",
            hide_index=True, width="stretch",
            column_config={
                "일차": st.column_config.SelectboxColumn("일차", options=list(range(1, 6)), required=True,
                                                       default=1, width="small"),
                "시작": st.column_config.SelectboxColumn("시작 시각", options=TIMES_10, required=True,
                                                       default="13:00", width="small"),
                "장소": st.column_config.SelectboxColumn("장소·식당", options=all_names, required=True, width="large"),
                "머무는 시간(분)": st.column_config.NumberColumn("머무는 시간(분)", min_value=10, max_value=480,
                                                             step=10, default=60, required=True),
                "메모": st.column_config.TextColumn("메모"),
            })
        st.button("예시 넣기", on_click=fill_fixed_example, args=(set(info),))

    fixed, fixed_msgs = [], []
    for _, row in fixed_df.iterrows():
        if pd.isna(row["장소"]) or pd.isna(row["시작"]) or pd.isna(row["일차"]):
            continue
        if int(row["일차"]) > days:
            fixed_msgs.append(f"'{row['장소']}'은(는) {int(row['일차'])}일차라서 여행 일수({days}일) 밖이에요.")
            continue
        if row["장소"] not in all_names:
            continue
        stay = row["머무는 시간(분)"]
        fixed.append({"day": int(row["일차"]), "time": row["시작"], "name": row["장소"],
                      "stay": int(stay) if pd.notna(stay) else 60})
    # 같은 날 고정 일정끼리 겹치는지, 마지막 날 도착 시각보다 늦는지 바로 확인
    for a in fixed:
        for b in fixed:
            if a is not b and a["day"] == b["day"] and a["time"] < b["time"] \
                    and to_dt(a["time"]) + timedelta(minutes=a["stay"]) > to_dt(b["time"]):
                fixed_msgs.append(f"{a['day']}일차 '{a['name']}'({a['time']}, {a['stay']}분)이 "
                                  f"'{b['name']}'({b['time']})와 시간이 겹쳐요.")
        if end_time and a["day"] == days and to_dt(a["time"]) + timedelta(minutes=a["stay"]) > to_dt(end_time):
            fixed_msgs.append(f"'{a['name']}'({a['time']})이 마지막 날 도착 시각({end_time})보다 늦게 끝나요.")
    for m in fixed_msgs:
        st.warning(m)
    if fixed:
        st.caption("📌 " + ", ".join(f"{f['day']}일차 {f['time']} {f['name']}" for f in fixed))

    opt = {"picked": list(picked), "days": int(days), "arrive": arrive, "hotel": hotel,
           "first_time": to_dt(first_time).time(), "hotel_time": to_dt(hotel_time).time(),
           "end_place": end_place if end_place != NOT_SET else None, "end_time": end_time,
           "mode": mode, "prefs": list(prefs), "cafe": cafe, "fill": fill, "rain": rain, "fixed": fixed}

    if st.button("🗺️ 여행 코스 만들기", type="primary", width="stretch"):
        if not picked and not fixed:
            st.warning("장소를 한 곳 이상 골라 주세요.")
            st.session_state.result = None
        else:
            with st.spinner("동선을 계산하고 있어요..."):
                st.session_state.result = make_plan(places, restaurants, starts, opt)
                st.session_state.result_opt = opt
                st.session_state.result_ver += 1

    if st.session_state.result:
        if st.session_state.result_opt != opt:
            st.info("🔄 조건이 바뀌었어요. '여행 코스 만들기'를 다시 누르면 반영돼요.")
        show_result(st.session_state.result, st.session_state.result_opt, places, restaurants)
    else:
        show_intro(places, info, filtered)

    st.divider()
    st.caption("※ 이동시간은 직선거리로 추정한 값이에요. 운영시간과 휴무일은 방문 전에 확인하세요.")


if __name__ == "__main__":
    main()
