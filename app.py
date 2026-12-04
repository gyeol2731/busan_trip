"""
부산 여행 코스 추천 사이트 (Streamlit)
실행 방법:  streamlit run app.py

동작 순서
1) busan_data.json 파일에서 관광지·식당 데이터를 읽어온다 (파일 입출력)
2) 사용자가 고른 장소들을 '가까운 곳부터' 방문하도록 순서를 정한다 (최근접 이웃 + 2-opt 개선)
3) 전체 일정(일 수)에 맞게 하루 단위로 나눈다
4) 시간표를 만들면서 점심·저녁·카페 시간에 근처 식당을 끼워 넣는다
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


# ──────────────────────────────────────────────
# 1. 데이터 불러오기
# ──────────────────────────────────────────────
@st.cache_data
def load_data(path=DATA_FILE):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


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
        d = distance_km(cur, pos(r))
        bonus = 3 if (r["food"] in prefs) else 0      # 선호 음식이면 3km 가까운 셈 쳐줌
        return d - bonus

    return min(pool, key=score)


def build_day_schedule(day_start_pos, places, restaurants, prefs, used, settings):
    mode = settings["mode"]
    t = datetime.combine(datetime.today(), settings["start_time"])
    cur = day_start_pos
    rows, path = [], [list(day_start_pos[::-1])]
    had_lunch = had_dinner = had_cafe = False

    def add_meal(kind, cafe=False):
        nonlocal t, cur
        r = pick_restaurant(cur, restaurants, prefs, used, cafe)
        if r is None:
            return
        mins, how = travel_minutes(cur, pos(r), mode)
        t += timedelta(minutes=mins)
        stay = 50 if cafe else 70
        rows.append({"시작": t.strftime("%H:%M"), "종료": (t + timedelta(minutes=stay)).strftime("%H:%M"),
                     "구분": kind, "장소": r["name"], "정보": f'{r["food"]} · {r["desc"]}',
                     "이동": f"{how} 약 {mins}분", "lat": r["lat"], "lon": r["lon"]})
        used.add(r["name"])
        t += timedelta(minutes=stay)
        cur = pos(r)
        path.append([r["lon"], r["lat"]])

    for p in places:
        if not had_lunch and t.time() >= time(11, 30):
            add_meal("🍚 점심"); had_lunch = True
        if settings["cafe"] and had_lunch and not had_cafe and t.time() >= time(15, 0):
            add_meal("☕카페", cafe=True); had_cafe = True
        if not had_dinner and t.time() >= time(17, 30):
            add_meal("🍽️ 저녁"); had_dinner = True

        mins, how = travel_minutes(cur, pos(p), mode)
        t += timedelta(minutes=mins)
        rows.append({"시작": t.strftime("%H:%M"), "종료": (t + timedelta(minutes=p["stay"])).strftime("%H:%M"),
                     "구분": "📍 관광", "장소": p["name"], "정보": f'{p["category"]} · {p["desc"]}',
                     "이동": f"{how} 약 {mins}분", "lat": p["lat"], "lon": p["lon"]})
        t += timedelta(minutes=p["stay"])
        cur = pos(p)
        path.append([p["lon"], p["lat"]])

    tour_end = t

    # 관광이 일찍 끝났어도 식사는 챙기기
    if places and not had_lunch and t.time() < time(15, 0):
        add_meal("🍚 점심"); had_lunch = True
    if places and settings["cafe"] and not had_cafe and time(14, 0) <= t.time() < time(17, 0):
        add_meal("☕카페", cafe=True)
    if places and not had_dinner:
        dinner_at = datetime.combine(t.date(), time(17, 30))
        if t < dinner_at:                      # 저녁까지 시간이 남으면 자유시간
            rows.append({"시작": t.strftime("%H:%M"), "종료": dinner_at.strftime("%H:%M"),
                         "구분": "🕐 자유", "장소": "자유시간 / 숙소 휴식", "정보": "주변 산책, 쇼핑, 휴식",
                         "이동": "-", "lat": cur[0], "lon": cur[1]})
            t = dinner_at
        add_meal("🍽️ 저녁")

    return rows, path, t, tour_end


# ──────────────────────────────────────────────
# 5. 화면 구성
# ──────────────────────────────────────────────
def map_links(name):
    q = quote("부산 " + name)
    return f"https://map.kakao.com/link/search/{q}", f"https://map.naver.com/p/search/{q}"


def draw_map(day):
    """하루 동선을 선으로 잇고, 각 점에 순번과 장소명을 표시"""
    points = [{"lat": day["start"][0], "lon": day["start"][1], "label": "출발 " + day["start_name"],
               "color": START, "radius": 9}]
    n = 0
    for r in day["rows"]:
        if r["구분"] == "🕐 자유":
            continue
        n += 1
        is_tour = "관광" in r["구분"]
        points.append({"lat": r["lat"], "lon": r["lon"], "label": f'{n}. {r["장소"]}',
                       "color": NAVY if is_tour else SKY, "radius": 9 if is_tour else 7})

    # 모든 점이 지도(약 650x380px)에 들어오는 확대 수준 계산
    # (deck.gl은 줌 0에서 세계 폭이 512px, 위도는 메르카토르 보정 x1.25, 라벨 공간을 위해 오른쪽 여유)
    lats = [p["lat"] for p in points]
    lons = [p["lon"] for p in points]
    lat_span = max(max(lats) - min(lats), 0.004) * 1.25
    lon_span = max(max(lons) - min(lons), 0.004)
    zoom = min(math.log2(650 * 360 / 512 / lon_span), math.log2(380 * 360 / 512 / lat_span))
    zoom = max(9, min(15, zoom - 0.2))
    center_lon = (max(lons) + min(lons)) / 2 + 110 * 360 / 512 / 2 ** zoom   # 라벨 폭만큼 오른쪽으로

    # ---- 라벨 위치 정하기: 겹치지 않는 방향(오른쪽·왼쪽·위·아래)을 차례로 시도 ----
    scale = 512 * 2 ** zoom / 360

    def to_px(p):
        y = math.degrees(math.log(math.tan(math.pi / 4 + math.radians(p["lat"]) / 2)))
        return p["lon"] * scale, -y * scale

    # 거의 같은 자리(14px 이내)에 있는 장소는 한 라벨로 묶기
    labels = []
    for p in points:
        x, y = to_px(p)
        for g in labels:
            if abs(g["x"] - x) < 14 and abs(g["y"] - y) < 14:
                g["label"] += "\n" + p["label"]
                break
        else:
            labels.append(dict(p, x=x, y=y))

    def text_width(text):
        return max(sum(14 if ord(ch) > 0x3000 else 8 for ch in line) for line in text.split("\n")) + 14

    def overlap(b1, b2):
        return max(0, min(b1[2], b2[2]) - max(b1[0], b2[0])) * max(0, min(b1[3], b2[3]) - max(b1[1], b2[1]))

    obstacles = [(q["x"] - 10, q["y"] - 10, q["x"] + 10, q["y"] + 10) for q in labels]   # 점 자리
    tries = [(14, 0, "start"), (-14, 0, "end"), (10, -22, "start"), (10, 22, "start"),
             (-10, -22, "end"), (-10, 22, "end"), (10, -40, "start"), (10, 40, "start")]
    for g in labels:
        w, h = text_width(g["label"]), 20 * (g["label"].count("\n") + 1)
        best = None
        for dx, dy, anchor in tries:
            left = g["x"] + dx if anchor == "start" else g["x"] + dx - w
            box = (left, g["y"] + dy - h / 2, left + w, g["y"] + dy + h / 2)
            cost = sum(overlap(box, o) for o in obstacles)
            if best is None or cost < best[0]:
                best = (cost, box, dx, dy, anchor)
            if cost == 0:
                break
        _, box, dx, dy, anchor = best
        g.update(offset=[dx, dy], anchor=anchor)
        obstacles.append(box)
        del g["x"], g["y"]

    layers = [
        pdk.Layer("PathLayer", [{"path": day["path"]}], get_path="path", get_color=SEA,
                  width_min_pixels=4, opacity=0.8),
        pdk.Layer("ScatterplotLayer", points, get_position="[lon, lat]", get_fill_color="color",
                  get_radius="radius", radius_units="'pixels'", stroked=True,
                  get_line_color=[255, 255, 255], line_width_min_pixels=2, pickable=True),
        pdk.Layer("TextLayer", labels, get_position="[lon, lat]", get_text="label",
                  get_size=14, get_color=[13, 43, 69], get_text_anchor="anchor", get_alignment_baseline="'center'",
                  get_pixel_offset="offset",
                  # pydeck은 문자열 옵션을 함수로 바꾸므로, 글자 그대로 넘길 값은 따옴표로 한 번 더 감싼다
                  character_set="'auto'",                       # 한글 표시용
                  font_family="'Malgun Gothic, Apple SD Gothic Neo, Noto Sans KR, sans-serif'",
                  background=True, get_background_color=[255, 255, 255, 230],
                  background_padding=[6, 3], font_weight=700),
    ]
    view = pdk.ViewState(latitude=(max(lats) + min(lats)) / 2, longitude=center_lon, zoom=zoom)
    st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=view, height=460, map_style=pdk.map_styles.CARTO_LIGHT,
                             tooltip={"text": "{label}"}), height=460)


CSS = """
<style>
.hero {background: linear-gradient(120deg, #0B3D6E 0%, #1565C0 55%, #4FC3F7 100%);
       padding: 28px 32px; border-radius: 16px; color: white; margin-bottom: 18px;}
.hero h1 {color: white; margin: 0; font-size: 2.1rem;}
.hero p {color: #E3F2FD; margin: 6px 0 0 0;}
[data-testid="stSidebar"] {background: linear-gradient(180deg, #E3F2FD 0%, #F5FAFF 100%);}
[data-testid="stMetric"] {background: #E3F2FD; border-radius: 12px; padding: 10px 14px;}
</style>
"""


def main():
    st.set_page_config(page_title="부산 여행 코스 추천", page_icon="🌊", layout="wide")
    data = load_data()
    places, restaurants, starts = data["places"], data["restaurants"], data["start_points"]

    st.markdown(CSS, unsafe_allow_html=True)
    st.markdown('<div class="hero"><h1>🌊 부산 여행 코스 추천</h1>'
                '<p>가고 싶은 곳을 고르면 동선을 짜고, 중간중간 근처 맛집과 카페를 넣어 드려요.</p></div>',
                unsafe_allow_html=True)

    # ---- 사이드바: 여행 조건 입력 ----
    with st.sidebar:
        st.header("① 여행 기본 정보")
        days = st.number_input("여행 일수", 1, 5, 2)
        arrive = st.selectbox("첫날 출발 지점", [k for k in starts if "숙소" not in k] + [k for k in starts if "숙소" in k])
        hotel = st.selectbox("숙소 위치 (2일차부터 출발점)", [k for k in starts if "숙소" in k] + ["부산역"])
        time_options = [time(h, m) for h in range(7, 14) for m in (0, 30)]
        start_time = st.selectbox("하루 일정 시작 시각", time_options, index=time_options.index(time(10, 0)),
                                  format_func=lambda t: ("오전 " if t.hour < 12 else "오후 ") + t.strftime("%I:%M"))
        mode = st.radio("이동 수단", ["대중교통", "자가용·택시"], horizontal=True)

        st.header("② 취향")
        foods = sorted({r["food"] for r in restaurants if r["food"] != "카페"})
        prefs = st.multiselect("먹고 싶은 음식", foods, default=["돼지국밥", "밀면", "해산물"])
        cafe = st.checkbox("오후에 카페 들르기", True)
        fill = st.checkbox("시간이 남으면 근처 명소 자동 추가", True)

    # ---- 본문: 장소 고르기 ----
    st.subheader("③ 가고 싶은 장소를 골라 주세요")
    info = {p["name"]: p for p in places}
    picked_names = st.multiselect(
        "장소 검색", sorted(info, key=lambda n: (info[n]["area"], n)),
        format_func=lambda n: f'{n}  ·  {info[n]["area"]} / {info[n]["category"]}',
        placeholder="장소 이름, 지역, 종류로 검색 (예: 해운대, 시장, 전망대)")
    if picked_names:
        st.caption(f"선택한 장소 {len(picked_names)}곳")

    with st.expander("장소 설명 보기"):
        st.dataframe(pd.DataFrame(places)[["area", "name", "category", "stay", "desc"]]
                     .rename(columns={"area": "지역", "name": "장소", "category": "종류", "stay": "체류(분)", "desc": "설명"}),
                     hide_index=True, width="stretch")

    if not st.button("🗺️ 여행 코스 만들기", type="primary", width="stretch"):
        st.info("왼쪽에서 일정을 입력하고, 위에서 장소를 고른 뒤 버튼을 눌러 주세요.")
        return
    if not picked_names:
        st.warning("장소를 한 곳 이상 골라 주세요.")
        return

    selected = [p for p in places if p["name"] in picked_names]

    # 경로 계산
    hotel_pos = tuple(starts[hotel])
    first_pos = tuple(starts[arrive])
    route = two_opt(first_pos, nearest_neighbor(first_pos, selected))
    day_plans = split_into_days(first_pos, route, days, mode)

    settings = {"mode": mode, "start_time": start_time, "cafe": cafe}
    used, day_results, auto_added = set(), [], []
    in_plan = {p["name"] for p in selected}
    for i, day_places in enumerate(day_plans):
        start_pos = first_pos if i == 0 else hotel_pos
        while True:
            # 하루 안의 순서를 그날 출발점 기준으로 다듬기
            day_places = two_opt(start_pos, nearest_neighbor(start_pos, day_places))
            trial_used = set(used)
            rows, path, end_t, tour_end = build_day_schedule(start_pos, day_places, restaurants, prefs,
                                                             trial_used, settings)
            # 관광이 16시 전에 끝나면 근처 명소를 하나씩 추가
            candidates = [p for p in places if p["name"] not in in_plan]
            if not (fill and day_places and candidates and tour_end < datetime.combine(datetime.today().date(), time(16, 0))):
                break
            extra = min(candidates, key=lambda c: min(distance_km(pos(c), pos(p)) for p in day_places))
            day_places.append(extra)
            in_plan.add(extra["name"])
            auto_added.append(extra["name"])
        used = trial_used
        back, _ = travel_minutes(path[-1][::-1], hotel_pos, mode)
        day_results.append({"rows": rows, "path": path, "end": end_t, "back": back,
                            "start": start_pos, "start_name": arrive if i == 0 else hotel,
                            "km": route_length(start_pos, day_places)})
    total_places = len(in_plan)

    # ---- 결과 출력 ----
    st.success(f"총 {total_places}곳 · {days}일 코스를 만들었어요!")
    if auto_added:
        st.caption("➕ 시간이 남아 근처 명소를 추가했어요: " + ", ".join(auto_added))

    tabs = st.tabs([f"{i + 1}일차" for i in range(days)])
    for i, (tab, d) in enumerate(zip(tabs, day_results)):
        with tab:
            if not d["rows"]:
                st.write("이날은 자유 일정이에요. 장소를 더 고르면 채워 드려요.")
                continue
            c1, c2, c3 = st.columns(3)
            c1.metric("방문 장소", f'{sum("관광" in r["구분"] for r in d["rows"])}곳')
            c2.metric("관광지 간 이동거리(직선)", f'{d["km"]:.1f} km')
            c3.metric("일정 종료", d["end"].strftime("%H:%M"), f'숙소까지 약 {d["back"]}분', delta_color="off", delta_arrow="off")
            if d["end"].time() > time(21, 30) or d["end"].date() > datetime.today().date():
                st.warning("이날 일정이 늦게 끝나요. 장소를 줄이거나 여행 일수를 늘려 보세요.")

            draw_map(d)
            st.caption("진한 파랑 = 관광지 · 하늘색 = 식당·카페 · 청록 = 출발점 / 숫자는 방문 순서")

            df = pd.DataFrame(d["rows"])[["시작", "종료", "구분", "장소", "이동", "정보"]]
            st.dataframe(df, hide_index=True, width="stretch")

            with st.expander("지도 앱에서 열기"):
                for r in d["rows"]:
                    kakao, naver = map_links(r["장소"])
                    st.markdown(f'{r["구분"]} **{r["장소"]}** — [카카오맵]({kakao}) · [네이버지도]({naver})')

    st.caption("※ 이동시간은 직선거리로 추정한 값이에요. 식당 영업시간·휴무일은 방문 전에 꼭 확인하세요.")


if __name__ == "__main__":
    main()
