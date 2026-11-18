"""같은 장소, 다른 구도: every ⭐ recommended place also with the camera moved a little (2026-10-30, user:
"한 배경을 선택하고 그다음에 선택할 때는 그 배경에 같은 배경인 듯 약간 카메라 구도가 다른 걸 사용자한테 싹 다 보여주는 거").
After a viewer picks a place for cuts 1-3, the next group's picker shows that place's photo and these.

First set (45/90 degree turns + "another corner", Qwen-Image-Edit) was too far: in run 343 the 90 degree turn of the
snack bar was a bare wall with tables and read as another restaurant (user: "뭔가 다른데 같음"). Now kept close to
the photo: two 30 degree turns (Qwen, one reference, ~15 s, checked for people -- "walk into the place" once added a
man) and three reframings cut straight from the photo (pan left / right, closer), which cannot change the place.
"""
import hashlib
import traceback
from uuid import uuid4

from PIL import Image

from app import db
from app import follow_render as fr
from app.config import BACKGROUNDS_DIR, MEDIA_DIR

_KEEP = ("Rephotograph this exact location from the same camera height. Keep the landmarks, objects and their "
         "positions relative to each other, the time of day, weather, colours and light. Only the viewing angle "
         "changes. The place stays empty.")
# (key, label shown on the card, a Qwen edit or a crop box as fractions of the photo) -- the picker's order
ANGLES = (
    ("left30", "왼쪽으로 살짝", "将镜头向左旋转30度。"),
    ("right30", "오른쪽으로 살짝", "将镜头向右旋转30度。"),
    ("panleft", "왼쪽 부분", (0.0, 0.1, 0.8, 0.9)),
    ("panright", "오른쪽 부분", (0.2, 0.1, 1.0, 0.9)),
    ("closer", "가까이", (0.15, 0.15, 0.85, 0.85)),
)
LABELS = {key: label for key, label, _ in ANGLES}
TRIES = 3


def variants(parent_id: int, rows: list[dict] | None = None) -> list[dict]:
    rows = [b for b in (db.list_backgrounds() if rows is None else rows) if b.get("parent_id") == parent_id]
    order = [k for k, _, _ in ANGLES]
    return sorted(rows, key=lambda b: order.index(b["angle"]) if b["angle"] in order else len(order))


def retire_old() -> int:
    """Turns of an earlier set leave the picker (and the precompose pass); the rows stay, so runs that used them
    still find their place."""
    with db.get_conn() as conn:
        keys = [k for k, _, _ in ANGLES]
        return conn.execute(f"UPDATE backgrounds SET parent_id = NULL, source = 'angle_old' WHERE parent_id IS NOT NULL "
                            f"AND angle NOT IN ({','.join('?' * len(keys))})", keys).rowcount


def missing() -> list[tuple[dict, tuple]]:
    """(place, angle) still to make for the ⭐ places."""
    rows = db.list_backgrounds()
    have = {(b["parent_id"], b["angle"]) for b in rows if b.get("parent_id")}
    return [(b, a) for b in rows if b.get("recommended") and not b.get("parent_id")
            for a in ANGLES if (b["id"], a[0]) not in have]


def _save(place: dict, key: str, label: str, dest) -> dict:
    return db.create_background(f"{place['name']} · {label}", place["description"], fr.rel(dest),
                                place.get("prompt_ko") or "", "angle", parent_id=place["id"], angle=key)


def make(place: dict, angle: tuple, wait=lambda: None, first_try: int = 0) -> dict | None:
    """One variant of one place, saved as a background row (None when every turn showed people). first_try > 0
    draws a turn with other seeds (one that came out wrong in a way the check does not see, e.g. a seam)."""
    key, label, how = angle
    src = MEDIA_DIR / place["image_path"]
    BACKGROUNDS_DIR.mkdir(parents=True, exist_ok=True)
    if isinstance(how, tuple):  # the photo itself, reframed
        x0, y0, x1, y1 = how
        im = Image.open(src).convert("RGB")
        dest = BACKGROUNDS_DIR / f"angle_{place['id']}_{key}_{uuid4().hex[:8]}.png"
        im.crop((round(x0 * im.width), round(y0 * im.height), round(x1 * im.width), round(y1 * im.height))) \
            .resize(im.size, Image.LANCZOS).save(dest)
        return _save(place, key, label, dest)
    for i in range(first_try, first_try + TRIES):
        wait()
        dest = BACKGROUNDS_DIR / f"angle_{place['id']}_{key}_{uuid4().hex[:8]}.png"
        seed = int(hashlib.sha256(f"{place['id']}|{key}|{i}".encode()).hexdigest()[:12], 16)
        try:
            fr._qwen_edit1(src, f"{how} {_KEEP}", dest, seed)
            seen = fr._foreground_people(dest)
        except Exception:  # noqa: BLE001 - one picture failing must not stop the rest
            traceback.print_exc()
            continue
        if seen and seen.get("people"):
            dest.unlink(missing_ok=True)
            continue
        return _save(place, key, label, dest)
    return None


def ensure_all(wait=lambda: None, progress=lambda text: None) -> int:
    """Make every missing variant of the ⭐ places (done ones are skipped); how many were made."""
    retire_old()
    made = 0
    for place, angle in missing():
        progress(f"{place['name']} · {LABELS[angle[0]]}")
        if make(place, angle, wait):
            made += 1
    return made
