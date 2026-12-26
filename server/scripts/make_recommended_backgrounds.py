"""⭐ recommended places for the 배경 panel: drawn once on this PC with Z-Image-Turbo (free) from prompts
written for it -- a place, 3-5 visible things, light/time, no people, no text. Run while nothing renders:
.venv/Scripts/python.exe scripts/make_recommended_backgrounds.py

2026-11-04 (user: "배경부터 싹다 진짜 자연스럽게"): each place now names a few used, everyday things (cans and a ramen
cup on the PC bang desks, bags on the classroom desks) and openai_images.background_prompt draws it as an ordinary
phone snapshot. Two wordings were needed after looking: "at lunchtime" put customers in the snack bar ("every table
free"), "an office pantry" came out as a stockroom ("an office break room"), and the park path needed "empty".
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import db, follow_render as fr, local_images  # noqa: E402

PLACES = [
    ("편의점", "비 오는 저녁 편의점 안. 계산대와 컵라면 진열대, 음료 냉장고, 창밖에 젖은 거리 불빛, 하얀 형광등",
     "inside a small Korean convenience store on a rainy evening: the checkout counter with a card reader and small "
     "items by the till, crowded shelves of cup noodles and snacks, glass-door drink fridges, wet street lights in the "
     "front window, white fluorescent lighting"),
    ("한강 공원", "해 질 녘 한강 공원 잔디밭. 멀리 다리와 강, 돗자리와 편의점 봉지, 따뜻한 노을빛",
     "a grassy lawn in a riverside city park in Seoul at sunset, the lawn and the riverside path empty: a long bridge "
     "and the wide river in the distance, a picnic mat with convenience-store bags and a few cans on it, city towers on "
     "the far bank, low warm sunset light"),
    ("대학교 강의실", "오후의 대학교 강의실. 계단식 책상, 앞쪽 칠판과 큰 스크린, 창으로 들어오는 햇빛",
     "a university lecture hall in the afternoon: rows of tiered wooden desks with a few left-behind notebooks and a "
     "water bottle, a wiped blackboard and a projector screen at the front, tall windows letting in afternoon sunlight"),
    ("코인노래방", "좁은 코인노래방 방 안. 작은 소파, 벽의 큰 모니터, 탬버린과 마이크, 보라·파랑 네온 조명",
     "inside a small coin karaoke booth: a short, worn leather sofa, a big karaoke screen on the wall, a tambourine, "
     "two microphones and a remote control on a little table, purple and blue neon lighting on patterned wallpaper"),
    ("PC방", "밤의 PC방. 줄지어 놓인 게이밍 의자와 모니터, 키보드 불빛, 어두운 실내와 파란 조명",
     "a Korean PC bang (internet cafe) at night: rows of gaming PCs with glowing monitors and worn black gaming chairs, "
     "energy-drink cans, a cup of instant ramen and snack wrappers left on some desks, tangled cables, a plain grey "
     "floor, a counter with a snack fridge at the back"),
    ("분식집", "오후의 한산한 분식집 안. 떡볶이와 김밥이 있는 스테인리스 조리대, 작은 테이블과 둥근 의자, 따뜻한 조명",
     "inside a small Korean snack restaurant in the quiet mid-afternoon, every table free: a stainless-steel counter "
     "with a big pan of tteokbokki and rolls of gimbap, small tables with round stools, metal spoons and paper cups left "
     "on the tables, warm lighting"),
    ("학교 교실", "방과 후 고등학교 교실. 책상과 의자, 책상에 걸린 가방, 초록 칠판, 창밖 노을빛",
     "a Korean high-school classroom after school: rows of desks and chairs a little out of line, a few bags hanging on "
     "the desks, a green chalkboard, a wall clock, orange late-afternoon sunlight through the windows"),
    ("회사 탕비실", "회사 탕비실. 커피머신과 정수기, 종이컵, 작은 둥근 테이블과 간식 바구니, 냉장고, 블라인드 창",
     "an office break room in a Korean company: a counter along the wall with a coffee machine, a water dispenser, a "
     "stack of paper cups and a box of tea bags, a small round table with two chairs and a basket of snacks on it, a "
     "fridge in the corner, a window with office blinds, bright fluorescent lighting"),
    ("영화관", "저녁의 영화관 로비. 팝콘 기계가 있는 매점, 벽의 빛나는 영화 포스터, 무인 발권기, 붉은 카펫, 따뜻한 조명",
     "inside a movie theater lobby in the evening: a popcorn and drinks concession counter with a big popcorn machine, "
     "glowing light boxes with colourful film posters on the walls, self-service ticket kiosks, a dark red patterned "
     "carpet, warm spotlights"),
]


def main():
    db.init_db()
    have = {b["name"] for b in db.list_backgrounds() if b.get("recommended")}
    for name, ko, en in PLACES:
        if name in have:
            print("skip", name); continue
        path = local_images.generate_background(en)
        b = db.create_background(name, en, fr.rel(path), ko, "local")
        with db.get_conn() as conn:
            conn.execute("UPDATE backgrounds SET is_example = 1, recommended = 1 WHERE id = ?", (b["id"],))
        print("made", name, path.name, flush=True)


if __name__ == "__main__":
    main()
