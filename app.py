"""
부산 여행 코스 추천 사이트 (Streamlit)
실행 방법:  streamlit run app.py

동작 순서
1) busan_data.json 파일에서 관광지·식당 데이터를 읽어온다 (파일 입출력)
2) 사용자가 고른 장소들을 '가까운 곳부터' 방문하도록 순서를 정한다 (최근접 이웃 + 2-opt 개선)
3) 전체 일정(일 수)에 맞게 하루 단위로 나눈다
4) 시간표를 만들면서 점심·카페·저녁 시간에 근처 식당을 넣고, 야경 명소는 저녁 식사 뒤로 보낸다
5) 표와 지도로 결과를 보여준다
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

# 부산 바다 느낌의 푸른색 팔레트 (R, G, B)
NAVY = [11, 61, 110]        # 관광지
SEA = [30, 136, 229]        # 이동 경로 선
SKY = [79, 195, 247]        # 식당·카페
START = [0, 96, 100]        # 출발점
NIGHT = [63, 45, 140]       # 야경 명소

# 부산 지리를 몰라도 고를 수 있도록 지역을 세 권역으로 묶음
AREA_GROUPS = {
    "해운대·기장": ["해운대", "기장"],
    "수영·서면·남구": ["수영", "서면", "남구", "금정"],
    "남포·영도·서부": ["남포", "부산역", "영도", "서구", "사하"],
}
GROUP_COLORS = {"해운대·기장": [11, 61, 110], "수영·서면·남구": [30, 136, 229], "남포·영도·서부": [0, 150, 160]}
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


# ──────────────────────────────────────────────
# 1. 데이터 불러오기
# ──────────────────────────────────────────────
@st.cache_data
def load_data(path=DATA_FILE):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def area_group(area):
    for group, areas in AREA_GROUPS.items():
        if area in areas:
            return group
    return "기타"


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


def split_into_days(start, route, days, mode):
    """방문 순서를 유지한 채, 하루 소요시간이 비슷하도록 일 수만큼 나눈다"""
    costs, cur = [], start
    for p in route:
        costs.append(p["stay"] + travel_minutes(cur, pos(p), mode)[0])
        cur = pos(p)
    target = sum(costs) / days
    result, chunk, acc = [], [], 0
    for p, c in zip(route, costs):
        remaining_days = days - len(result)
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
# 4. 식당 추천 + 시간표 만들기
# ──────────────────────────────────────────────
def pick_restaurant(cur, restaurants, prefs, used, cafe=False):
    """현재 위치에서 가깝고, 좋아하는 음식이면 가산점을 주어 식당 선택"""
    pool = [r for r in restaurants if r["name"] not in used and ((r["food"] == "카페") == cafe)]
    if not pool:
        return None

    def score(r):
        bonus = 3 if r["food"] in prefs else 0      # 선호 음식이면 3km 가까운 셈 쳐줌
        return distance_km(cur, pos(r)) - bonus

    return min(pool, key=score)


def build_day_schedule(day_start_pos, places, restaurants, prefs, used, settings, auto_names):
    """하루 시간표 만들기. rows(표), path(지도 선), 하루 종료 시각, 낮 일정 종료 시각, 경고 목록을 돌려준다"""
    mode = settings["mode"]
    t = datetime.combine(datetime.today(), settings["start_time"])
    cur = day_start_pos
    rows, path, warnings = [], [list(day_start_pos[::-1])], []
    state = {"lunch": False, "dinner": False, "cafe": False}
    daytime_end = None

    def add_row(kind, label, name, info, how, mins, stay, lat, lon):
        rows.append({"시작": t.strftime("%H:%M"), "종료": (t + timedelta(minutes=stay)).strftime("%H:%M"),
                     "구분": label, "장소": name, "이동": how if mins is None else f"{how} 약 {mins}분",
                     "정보": info, "kind": kind, "lat": lat, "lon": lon})

    def add_meal(kind, label, cafe=False):
        nonlocal t, cur
        r = pick_restaurant(cur, restaurants, prefs, used, cafe)
        if r is None:
            return
        mins, how = travel_minutes(cur, pos(r), mode)
        t += timedelta(minutes=mins)
        stay = 50 if cafe else 70
        add_row(kind, label, r["name"], f'{r["food"]} · {r["desc"]}', how, mins, stay, r["lat"], r["lon"])
        used.add(r["name"])
        t += timedelta(minutes=stay)
        cur = pos(r)
        path.append([r["lon"], r["lat"]])

    def wait_until(hh, mm):
        nonlocal t
        target = datetime.combine(t.date(), time(hh, mm))
        if t < target:                      # 시간이 남으면 자유시간
            rows.append({"시작": t.strftime("%H:%M"), "종료": target.strftime("%H:%M"), "구분": "🕐 자유",
                         "장소": "자유시간 / 숙소 휴식", "이동": "-", "정보": "주변 산책, 쇼핑, 휴식",
                         "kind": "free", "lat": cur[0], "lon": cur[1]})
            t = target

    for p in places:
        if p.get("night") and not state["dinner"]:
            # 야경 명소 앞에서는 저녁을 먼저 먹고 어두워진 뒤 방문
            daytime_end = t
            if not state["lunch"] and t.time() < time(15, 0):
                add_meal("meal", "🍚 점심"); state["lunch"] = True
            if settings["cafe"] and not state["cafe"] and time(14, 0) <= t.time() < time(17, 0):
                add_meal("cafe", "☕ 카페", cafe=True); state["cafe"] = True
            wait_until(17, 30)
            add_meal("meal", "🍽️ 저녁"); state["dinner"] = True
        # 다음 장소를 다 보고 나면 끼니가 너무 늦어지는 경우, 먼저 식사
        finish = (t + timedelta(minutes=travel_minutes(cur, pos(p), mode)[0] + p["stay"])).time()
        if not state["lunch"] and (t.time() >= time(11, 30) or (t.time() >= time(11, 0) and finish > time(13, 30))):
            add_meal("meal", "🍚 점심"); state["lunch"] = True
        if settings["cafe"] and state["lunch"] and not state["cafe"] and t.time() >= time(15, 0):
            add_meal("cafe", "☕ 카페", cafe=True); state["cafe"] = True
        if not state["dinner"] and (t.time() >= time(17, 30) or (t.time() >= time(17, 0) and finish > time(19, 0))):
            add_meal("meal", "🍽️ 저녁"); state["dinner"] = True

        mins, how = travel_minutes(cur, pos(p), mode)
        t += timedelta(minutes=mins)
        info = f'{p["category"]} · {p["desc"]}'
        close = p.get("close")
        if close and t.strftime("%H:%M") > close:
            info = f"⚠️ 입장 마감({close}) 이후 도착 · " + info
            warnings.append(f'{p["name"]}: 입장 마감 {close} 이후에 도착해요. 순서를 바꾸거나 다른 날로 옮겨 보세요.')
        if p.get("night"):
            label = "🌃 야경"
        elif p["name"] in auto_names:
            label = "📍 관광(추천)"
        else:
            label = "📍 관광"
        add_row("tour", label, p["name"], info, how, mins, p["stay"], p["lat"], p["lon"])
        t += timedelta(minutes=p["stay"])
        cur = pos(p)
        path.append([p["lon"], p["lat"]])

    if daytime_end is None:
        daytime_end = t

    # 관광이 일찍 끝났어도 식사는 챙기기
    if places and not state["lunch"] and t.time() < time(15, 0):
        add_meal("meal", "🍚 점심"); state["lunch"] = True
    if places and settings["cafe"] and not state["cafe"] and time(14, 0) <= t.time() < time(17, 0):
        add_meal("cafe", "☕ 카페", cafe=True)
    if places and not state["dinner"]:
        wait_until(17, 30)
        add_meal("meal", "🍽️ 저녁")

    return rows, path, t, daytime_end, warnings


def make_plan(places, restaurants, starts, opt):
    """선택한 장소로 여러 날의 코스를 만든다 (화면과 분리된 순수 계산 부분)"""
    selected = [p for p in places if p["name"] in opt["picked"]]
    mode = opt["mode"]
    hotel_pos, first_pos = tuple(starts[opt["hotel"]]), tuple(starts[opt["arrive"]])
    route = two_opt(first_pos, nearest_neighbor(first_pos, selected))
    day_plans = split_into_days(first_pos, route, opt["days"], mode)

    settings = {"mode": mode, "start_time": opt["start_time"], "cafe": opt["cafe"]}
    used, day_results, auto_added = set(), [], []
    in_plan = {p["name"] for p in selected}

    def can_add(c):                     # 자동 추가 후보 조건
        if c["name"] in in_plan or c.get("night"):
            return False
        if c.get("car_only") and mode == "대중교통":
            return False
        return (not opt["rain"]) or ("실내" in c["tags"])

    for i, day_places in enumerate(day_plans):
        start_pos = first_pos if i == 0 else hotel_pos
        def schedule(order):
            trial = set(used)
            return order, trial, build_day_schedule(start_pos, order, restaurants, opt["prefs"], trial,
                                                    settings, set(auto_added))

        while True:
            day_places, trial_used, built = schedule(order_day(start_pos, day_places))
            # 입장 마감에 늦는 곳이 있으면, 마감 있는 곳을 먼저 가는 순서도 시도해서 더 나은 쪽 선택
            closers = sorted([p for p in day_places if p.get("close") and not p.get("night")],
                             key=lambda p: p["close"])
            if built[4] and closers:
                others = [p for p in day_places if p not in closers]
                alt = schedule(closers + order_day(pos(closers[-1]), others))
                if len(alt[2][4]) < len(built[4]):
                    day_places, trial_used, built = alt
            rows, path, end_t, daytime_end, warns = built
            # 낮 관광이 16시 전에 끝나면 근처 명소를 하나씩 추가
            candidates = [c for c in places if can_add(c)
                          and min(distance_km(pos(c), pos(p)) for p in day_places) <= 6]   # 6km 이내만
            limit = datetime.combine(datetime.today().date(), time(16, 0))
            if not (opt["fill"] and day_places and candidates and daytime_end < limit):
                break
            extra = min(candidates, key=lambda c: min(distance_km(pos(c), pos(p)) for p in day_places))
            day_places.append(extra)
            in_plan.add(extra["name"])
            auto_added.append(extra["name"])
        used = trial_used
        back, _ = travel_minutes(path[-1][::-1], hotel_pos, mode)
        day_results.append({"rows": rows, "path": path, "end": end_t, "back": back, "warnings": warns,
                            "start": start_pos, "start_name": opt["arrive"] if i == 0 else opt["hotel"],
                            "km": route_length(start_pos, day_places)})
    return {"days": day_results, "total": len(in_plan), "auto": auto_added}


# ──────────────────────────────────────────────
# 5. 지도 그리기
# ──────────────────────────────────────────────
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
    lat, lon, zoom = fit_view(points, width=width_px, height=height - 80)
    labels = place_labels(points, zoom, font, skip_overlap)
    layers = []
    if path:
        layers.append(pdk.Layer("PathLayer", [{"path": path}], get_path="path", get_color=SEA,
                                width_min_pixels=4, opacity=0.8))
    layers += [
        pdk.Layer("ScatterplotLayer", points, get_position="[lon, lat]", get_fill_color="color",
                  get_radius="radius", radius_units="'pixels'", stroked=True,
                  get_line_color=[255, 255, 255], line_width_min_pixels=2, pickable=True),
        pdk.Layer("TextLayer", labels, get_position="[lon, lat]", get_text="label",
                  get_size=font, get_color=[13, 43, 69], get_text_anchor="anchor",
                  get_alignment_baseline="'center'", get_pixel_offset="offset",
                  # pydeck은 문자열 옵션을 함수로 바꾸므로, 글자 그대로 넘길 값은 따옴표로 한 번 더 감싼다
                  character_set="'auto'",                       # 한글 표시용
                  font_family="'Malgun Gothic, Apple SD Gothic Neo, Noto Sans KR, sans-serif'",
                  background=True, get_background_color=[255, 255, 255, 230],
                  background_padding=[5, 2], font_weight=700),
    ]
    view = pdk.ViewState(latitude=lat, longitude=lon, zoom=zoom)
    st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=view, height=height,
                             map_style=pdk.map_styles.CARTO_LIGHT, tooltip={"text": "{tip}"}), height=height)


def draw_day_map(day):
    """하루 동선을 선으로 잇고, 각 점에 순번과 장소명을 표시"""
    points = [{"lat": day["start"][0], "lon": day["start"][1], "label": "출발 " + day["start_name"],
               "tip": "출발 " + day["start_name"], "color": START, "radius": 9}]
    n = 0
    for r in day["rows"]:
        if r["kind"] == "free":
            continue
        n += 1
        color = (NIGHT if "야경" in r["구분"] else NAVY) if r["kind"] == "tour" else SKY
        points.append({"lat": r["lat"], "lon": r["lon"], "label": f'{n}. {r["장소"]}',
                       "tip": f'{n}. {r["장소"]} ({r["시작"]}~{r["종료"]})',
                       "color": color, "radius": 9 if r["kind"] == "tour" else 7})
    render_map(points, path=day["path"])


def draw_overview_map(places, picked):
    """초기 화면: 명소 위치 미리보기 (권역별 색, 담은 장소는 크게). 필터에 맞는 장소만 보여준다"""
    points = [{"lat": p["lat"], "lon": p["lon"],
               "label": ("★ " if p["name"] in picked else "") + p["name"].split("(")[0],
               "tip": f'{p["name"]} · {p["area"]} / {p["category"]}',
               "color": GROUP_COLORS.get(area_group(p["area"]), NAVY),
               "radius": 10 if p["name"] in picked else 6} for p in places]
    # 담은 장소의 라벨을 먼저 배치해서 항상 보이게
    points.sort(key=lambda q: q["radius"], reverse=True)
    render_map(points, font=12, height=520, width_px=800, skip_overlap=True)


# ──────────────────────────────────────────────
# 6. 화면 구성
# ──────────────────────────────────────────────
CSS = """
<style>
.hero {background: linear-gradient(120deg, #0B3D6E 0%, #1565C0 55%, #4FC3F7 100%);
       padding: 28px 32px; border-radius: 16px; color: white; margin-bottom: 18px;}
.hero h1 {color: white; margin: 0; font-size: 2.1rem;}
.hero p {color: #E3F2FD; margin: 6px 0 0 0;}
[data-testid="stSidebar"] {background: linear-gradient(180deg, #E3F2FD 0%, #F5FAFF 100%);}
[data-testid="stMetric"] {background: #E3F2FD; border-radius: 12px; padding: 10px 14px;}
.step {font-size: 2rem; font-weight: 800; color: #1565C0; line-height: 1;}
.legend span {display: inline-block; width: 12px; height: 12px; border-radius: 50%; margin: 0 4px 0 12px;
              vertical-align: middle;}
</style>
"""

DEFAULTS = {"picked": [], "days": 2, "mode": "대중교통", "rain": False, "result": None, "result_opt": None}


def apply_preset(name):
    """빠른 추천 코스 버튼: 장소와 조건을 한 번에 채운다 (위젯이 그려지기 전에 실행되는 콜백)"""
    p = PRESETS[name]
    st.session_state.picked = list(p["places"])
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


def tag_text(p):
    return " ".join(TAG_ICONS[t] + t for t in p.get("tags", []))


def show_intro(places, info, filtered):
    """코스를 만들기 전 초기 화면: 사용 방법 + 명소 지도 + 인기 핫플"""
    st.markdown("#### 🧭 이렇게 사용해요")
    steps = [("1", "조건 입력", "왼쪽에서 여행 일수·출발 지점·숙소·이동 수단·먹고 싶은 음식을 정해요."),
             ("2", "장소 고르기", "추천 코스 버튼을 누르거나, 지역·테마 필터와 검색으로 가고 싶은 곳을 담아요."),
             ("3", "코스 확인", "동선 지도, 식사가 포함된 시간표, 지도 앱 링크를 확인하고 CSV로 저장해요.")]
    for col, (num, title, body) in zip(st.columns(3), steps):
        with col.container(border=True):
            st.markdown(f'<div class="step">{num}</div>', unsafe_allow_html=True)
            st.markdown(f"**{title}**")
            st.caption(body)

    st.markdown("#### 🗺️ 부산 명소 한눈에 보기")
    legend = "".join(f'<span style="background: rgb{tuple(c)}"></span>{g}' for g, c in GROUP_COLORS.items())
    st.markdown(f'<div class="legend">{legend}</div>', unsafe_allow_html=True)
    st.caption("위의 지역·테마 필터에 맞춰 지도가 바뀌어요. ★ = 담은 장소 · 이름이 안 보이는 점은 마우스를 올리면 보여요.")
    shown = [info[n] for n in filtered] or places
    draw_overview_map(shown, st.session_state.picked)

    st.markdown("#### 🔥 요즘 뜨는 부산 핫플")
    for col, name in zip(st.columns(len(FEATURED)), FEATURED):
        p = info[name]
        with col.container(border=True):
            st.markdown(f"**{p['name']}**")
            st.caption(f"{p['area']} · {p['category']}  \n{tag_text(p)}")
            st.write(p["desc"])
            picked = name in st.session_state.picked
            st.button("✔ 담았어요" if picked else "➕ 코스에 담기", key=f"feat_{name}", disabled=picked,
                      on_click=add_place, args=(name,), width="stretch")


def show_result(result, opt, places):
    st.success(f"총 {result['total']}곳 · {opt['days']}일 코스를 만들었어요!")
    if result["auto"]:
        st.caption("➕ 시간이 남아 근처 명소를 추가했어요: " + ", ".join(result["auto"]))

    # 비 오는 날 모드: 실외 장소마다 가까운 실내 대안 제시
    if opt["rain"]:
        indoor = [p for p in places if "실내" in p["tags"]]
        outdoor = [p for p in places if p["name"] in opt["picked"] and "실내" not in p["tags"]]
        if outdoor:
            lines = []
            for p in outdoor:
                alt = min(indoor, key=lambda q: distance_km(pos(p), pos(q)))
                lines.append(f"- {p['name']} → 근처 실내 대안: **{alt['name']}** ({distance_km(pos(p), pos(alt)):.1f}km)")
            st.warning("☔ 비 오는 날 모드: 실외 장소가 포함되어 있어요.\n" + "\n".join(lines))
    if opt["mode"] == "대중교통" and "황령산 봉수대" in opt["picked"]:
        st.info("🚗 황령산 봉수대는 대중교통으로 가기 어려워요. 택시 이용을 추천해요.")

    tabs = st.tabs([f"{i + 1}일차" for i in range(opt["days"])])
    all_rows = []
    for i, (tab, d) in enumerate(zip(tabs, result["days"])):
        with tab:
            if not d["rows"]:
                st.write("이날은 자유 일정이에요. 장소를 더 고르면 채워 드려요.")
                continue
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("방문 장소", f'{sum(r["kind"] == "tour" for r in d["rows"])}곳')
            c2.metric("관광지 간 이동거리(직선)", f'{d["km"]:.1f} km')
            c3.metric("일정 종료", d["end"].strftime("%H:%M"))
            c4.metric("숙소까지", f'약 {d["back"]}분')
            for w in d["warnings"]:
                st.warning(w)
            if d["end"].time() > time(22, 0) or d["end"].date() > datetime.today().date():
                st.warning("이날 일정이 늦게 끝나요. 장소를 줄이거나 여행 일수를 늘려 보세요.")

            draw_day_map(d)
            st.caption("진한 파랑 = 관광지 · 보라 = 야경 · 하늘색 = 식당·카페 · 청록 = 출발점 / 숫자는 방문 순서")

            df = pd.DataFrame(d["rows"])[["시작", "종료", "구분", "장소", "이동", "정보"]]
            st.dataframe(df, hide_index=True, width="stretch")
            all_rows += [dict(r, 일차=f"{i + 1}일차") for r in d["rows"]]

            with st.expander("지도 앱에서 열기"):
                for r in d["rows"]:
                    if r["kind"] == "free":
                        continue
                    kakao, naver = map_links(r["장소"])
                    st.markdown(f'{r["구분"]} **{r["장소"]}** — [카카오맵]({kakao}) · [네이버지도]({naver})')

    if all_rows:
        csv = pd.DataFrame(all_rows)[["일차", "시작", "종료", "구분", "장소", "이동", "정보"]].to_csv(index=False)
        st.download_button("📥 전체 일정 CSV로 저장", csv.encode("utf-8-sig"), "busan_trip_plan.csv",
                           "text/csv", width="stretch")


def show_about():
    with st.expander("⚙️ 이 서비스는 코스를 이렇게 만들어요"):
        st.markdown("""
**만든 이유** — 부산은 명소가 해운대·광안리·원도심·기장으로 넓게 흩어져 있어, 처음 가는 사람은
"어디부터 가야 덜 헤매는지", "그 근처에서 뭘 먹어야 하는지" 정하기 어렵습니다.
가고 싶은 곳만 고르면 **동선·식사·쉬는 시간까지 포함된 시간표**를 만들어 주는 것이 목표입니다.

**코스 계산 방법**
1. **거리**: 위도·경도로 하버사인 공식을 써서 직선거리를 구하고, 도로 보정(×1.4)을 거쳐 이동시간을 추정합니다.
   가까우면 도보, 멀면 대중교통(시속 20km + 환승 10분) 또는 차량(시속 30km) 속도를 적용합니다.
2. **방문 순서**: 가장 가까운 곳부터 방문(최근접 이웃)한 뒤, 2-opt 방식으로 경로를 다듬어 이동거리를 줄입니다.
3. **일차 나누기**: 순서를 유지하면서 하루 소요시간이 비슷해지도록 나눕니다.
4. **시간표**: 11:30 이후 점심, 15:00 이후 카페, 17:30 이후 저녁을 넣습니다 (다음 장소 때문에 끼니가 너무 늦어지면 먼저 식사). 식당은 현재 위치에서 가까운 곳을 고르고 선호 음식에 가산점을 줍니다.
5. **야경 명소**(🌃)는 자동으로 저녁 식사 뒤로 보내고, **입장 마감 시간**이 있는 곳은 늦게 도착하면 경고합니다.
6. **빈 시간 채우기**: 낮 관광이 16시 전에 끝나면 6km 이내의 근처 명소를 추가합니다. 비 오는 날 모드에서는 실내 명소만 추가합니다.

**한계** — 이동시간은 직선거리로 추정한 값이며, 좌표와 영업 정보는 직접 정리한 데이터라 실제와 다를 수 있습니다.
""")


def main():
    st.set_page_config(page_title="부산 여행 코스 추천", page_icon="🌊", layout="wide")
    for k, v in DEFAULTS.items():
        st.session_state.setdefault(k, v)

    data = load_data()
    places, restaurants, starts = data["places"], data["restaurants"], data["start_points"]
    info = {p["name"]: p for p in places}

    st.markdown(CSS, unsafe_allow_html=True)
    st.markdown('<div class="hero"><h1>🌊 부산 여행 코스 추천</h1>'
                '<p>가고 싶은 곳만 고르면 동선을 짜고, 중간중간 근처 맛집·카페와 쉬는 시간까지 넣어 드려요.</p></div>',
                unsafe_allow_html=True)

    # ---- 사이드바: 여행 조건 입력 ----
    with st.sidebar:
        st.header("① 여행 기본 정보")
        days = st.number_input("여행 일수", 1, 5, key="days")
        arrive = st.selectbox("첫날 출발 지점", [k for k in starts if "숙소" not in k] + [k for k in starts if "숙소" in k])
        hotel = st.selectbox("숙소 위치 (2일차부터 출발점)", [k for k in starts if "숙소" in k] + ["부산역"])
        time_options = [time(h, m) for h in range(7, 14) for m in (0, 30)]
        start_time = st.selectbox("하루 일정 시작 시각", time_options, index=time_options.index(time(10, 0)),
                                  format_func=lambda t: ("오전 " if t.hour < 12 else "오후 ") + t.strftime("%I:%M"))
        mode = st.radio("이동 수단", ["대중교통", "자가용·택시"], horizontal=True, key="mode")

        st.header("② 취향")
        foods = sorted({r["food"] for r in restaurants if r["food"] != "카페"})
        prefs = st.multiselect("먹고 싶은 음식", foods, default=["돼지국밥", "밀면", "해산물"])
        cafe = st.checkbox("오후에 카페 들르기", True)
        fill = st.checkbox("시간이 남으면 근처 명소 자동 추가", True)
        rain = st.toggle("☔ 비 오는 날 모드 (실내 위주 추천)", key="rain")

    # ---- 본문: 장소 고르기 ----
    st.subheader("③ 가고 싶은 장소를 골라 주세요")

    st.markdown("**⚡ 빠른 추천 코스** — 누르면 장소와 일정이 자동으로 채워져요")
    for col, (name, p) in zip(st.columns(len(PRESETS)), PRESETS.items()):
        col.button(name, key=f"preset_{name}", on_click=apply_preset, args=(name,), width="stretch", help=p["desc"])
        col.caption(p["desc"])

    f1, f2 = st.columns([3, 2])
    region = f1.segmented_control("지역으로 좁히기", ["전체"] + list(AREA_GROUPS), default="전체", key="region")
    themes = f2.pills("테마", [f"{TAG_ICONS[t]} {t}" for t in TAG_ICONS], selection_mode="multi", key="themes")
    themes = [t.split(" ")[1] for t in themes]

    def visible(p):
        if region and region != "전체" and area_group(p["area"]) != region:
            return False
        return all(t in p["tags"] for t in themes)

    filtered = [p["name"] for p in sorted(places, key=lambda p: (list(AREA_GROUPS).index(area_group(p["area"]))
                                                                  if area_group(p["area"]) in AREA_GROUPS else 9,
                                                                  p["area"], p["name"])) if visible(p)]
    options = filtered + [n for n in st.session_state.picked if n not in filtered]   # 이미 고른 곳은 유지
    picked = st.multiselect(
        f"장소 검색 (현재 조건에 맞는 장소 {len(filtered)}곳)", options, key="picked",
        format_func=lambda n: f'{n} · {info[n]["area"]} ' + "".join(TAG_ICONS[t] for t in info[n]["tags"]),
        placeholder="장소 이름이나 지역으로 검색 (예: 해운대, 시장, 영도)",
        help="☔ 실내(우천 시 추천) · 🔥 핫플 · 🌃 야경")

    s1, s2 = st.columns([5, 1])
    s1.caption(f"선택한 장소 {len(picked)}곳" + (" · " + ", ".join(picked) if picked else ""))
    s2.button("선택 초기화", on_click=clear_places, width="stretch", disabled=not picked)

    with st.expander("📋 현재 조건에 맞는 장소 설명 보기"):
        table = pd.DataFrame([{"권역": area_group(info[n]["area"]), "지역": info[n]["area"], "장소": n,
                               "종류": info[n]["category"], "테마": tag_text(info[n]),
                               "체류(분)": info[n]["stay"], "설명": info[n]["desc"]} for n in filtered])
        if table.empty:
            st.write("조건에 맞는 장소가 없어요.")
        else:
            st.dataframe(table, hide_index=True, width="stretch")

    opt = {"picked": list(picked), "days": int(days), "arrive": arrive, "hotel": hotel, "start_time": start_time,
           "mode": mode, "prefs": list(prefs), "cafe": cafe, "fill": fill, "rain": rain}

    if st.button("🗺️ 여행 코스 만들기", type="primary", width="stretch"):
        if not picked:
            st.warning("장소를 한 곳 이상 골라 주세요. 위의 빠른 추천 코스를 눌러 시작해도 좋아요.")
            st.session_state.result = None
        else:
            with st.spinner("동선을 계산하고 있어요..."):
                st.session_state.result = make_plan(places, restaurants, starts, opt)
                st.session_state.result_opt = opt

    if st.session_state.result:
        if st.session_state.result_opt != opt:
            st.info("🔄 조건이 바뀌었어요. '여행 코스 만들기'를 다시 누르면 반영돼요. (아래는 이전 결과)")
        show_result(st.session_state.result, st.session_state.result_opt, places)
    else:
        show_intro(places, info, filtered)

    st.divider()
    show_about()
    st.caption("※ 이동시간은 직선거리로 추정한 값이에요. 장소·식당 운영시간과 휴무일은 방문 전에 꼭 확인하세요.")


if __name__ == "__main__":
    main()
