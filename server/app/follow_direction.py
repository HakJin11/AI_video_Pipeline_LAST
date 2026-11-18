"""Local shot direction for the follow studio. Only the written cues are cached."""
import base64
import hashlib
import io
import json
import re
import subprocess
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw

from app import comfy_client, ollama_client, follow_limits
from app.config import COMFYUI_PYTHON, DATA_DIR, FFMPEG_PATH, MEDIA_DIR, OLLAMA_MODEL, OLLAMA_URL


def frames(clip: Path, start: float, length: float, fractions=(.12, .5, .87)) -> list[str]:
    pictures = []
    for fraction in fractions:
        at = start + max(0, length - 0.05) * fraction
        result = subprocess.run(
            [FFMPEG_PATH, "-v", "error", "-ss", f"{at:.3f}", "-i", str(clip), "-frames:v", "1",
             "-vf", "scale=640:-2", "-c:v", "mjpeg", "-threads", "1", "-f", "image2pipe", "-"],
            capture_output=True, timeout=follow_limits.remaining(30), check=True)
        if result.stdout:
            pictures.append(base64.b64encode(result.stdout).decode("ascii"))
    return pictures


def _vision(prompt: str, images: list[str], limit: int, fields: dict) -> dict:
    response = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=150, json={
        "model": OLLAMA_MODEL, "stream": False, "think": False, "keep_alive": "2m",
        "format": {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False},
        "options": {"temperature": 0.15, "seed": 37, "num_predict": limit}, "prompt": prompt, "images": images})
    response.raise_for_status()
    return json.loads(response.json()["response"])


def _numbered_crops(images, width, height, header):
    sheet = Image.new('RGB', (width * len(images), height + header), 'white')
    draw = ImageDraw.Draw(sheet)
    for index, encoded in enumerate(images):
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as source:
            crop = source.convert('RGB')
            crop.thumbnail((width, height), Image.LANCZOS)
            sheet.paste(crop, (index * width, header))
            draw.text((index * width + 4, 3), str(index + 1), fill='black')
    with io.BytesIO() as buf:
        sheet.save(buf, format='JPEG', quality=94)
        return base64.b64encode(buf.getvalue()).decode('ascii')


def _mouth_changes(images: list[str]) -> dict:
    """Confirm an already measured near-static mouth; a resting lip gap is not speech."""
    comparison = _numbered_crops(images, 240, 240, 20)
    shapes = _vision(
        "This contact sheet shows numbered chronological mouth crops from left to right during an audible sentence. "
        "Classify the mouth in EACH numbered panel in order. Use closed for touching lips; narrow for only a thin "
        "slit or relaxed slightly parted lips; open for a clear vertical gap with visible mouth interior or teeth; "
        "rounded for a clearly rounded open vowel; unclear for motion blur or an obscured mouth. "
        "The dark line between touching lips is not an open mouth. Ignore head and camera movement.",
        [comparison], 100, {'shapes': {'type': 'array', 'minItems': len(images), 'maxItems': len(images),
                                    'items': {'type': 'string', 'enum': ['closed', 'narrow', 'open', 'rounded', 'unclear']}}})
    states = shapes.get('shapes') if isinstance(shapes, dict) else None
    if (not isinstance(states, list) or len(states) != len(images)
            or any(s not in ('closed', 'narrow', 'open', 'rounded', 'unclear') for s in states)):
        raise ValueError("입 움직임 검사 결과의 프레임 수 또는 입 모양 값이 잘못됐어요.")
    clear = [s for s in states if s in ('closed', 'narrow', 'open', 'rounded')]
    readable = len(clear) >= max(2, len(images) // 2 + 1)
    return {'readable': readable, 'articulation': bool(set(clear) & {'open', 'rounded'}) and len(set(clear)) > 1,
            'shapes': states}


def neighbours(cut: dict, sequence: list[dict]) -> tuple:
    return tuple((c["position"], c["cast_id"], c.get("line") or "") for c in sequence
                 if abs(c["position"] - cut["position"]) == 1)


def dialogue_continuity(cut: dict, sequence: list[dict]) -> tuple:
    """A single shot depends on the adjacent words and turn-taking, not the off-screen face.

    Choosing another actor for the following chapter used to discard an already rendered
    first chapter. Retain same-speaker vs. replying-speaker changes, which do affect acting.
    """
    return tuple((pos, actor == cut.get('cast_id'), line) for pos, actor, line in neighbours(cut, sequence))


def _photo(path: Path) -> str:
    with Image.open(path) as im:
        im.thumbnail((768, 480), Image.LANCZOS)
        with io.BytesIO() as buf:
            im.convert("RGB").save(buf, format="JPEG", quality=88)
            return base64.b64encode(buf.getvalue()).decode("ascii")


def clap_pose_ok(source: Path, edited: Path) -> bool:
    result = _vision("Compare the original frame (first) with the proposed starting pose (second). Set hands_ready "
                     "to true ONLY if both hands are clearly visible at chest level with a visible gap at least "
                     "half a face-width from palm to palm, and the mouth is unobstructed. Touching, overlapping "
                     "or clasped hands must score false. "
                     "Is the same single actor looking the same way, in the same room and framing?",
                     [_photo(source), _photo(edited)], 60,
                     {k: {"type": "boolean"} for k in ("hands_ready", "same_actor_and_scene")})
    return result.get("hands_ready") is True and result.get("same_actor_and_scene") is True


def wide_layout(reference: str, base: Path) -> str:
    answer = _vision(
        "Image 1 is the original master shot; image 2 is a remake with the chosen actors. Compare camera DISTANCE, "
        "visible floor and the space around the people. If image 1 is appreciably wider, write one short English "
        "instruction to step back and match that composition: describe eye height, foreground, middle distance, "
        "visible body extent and fixed architectural landmarks. Keep the two remake actors facing each other. "
        "Omit bystanders and captions. If the remake already shows as much of the room, return an empty instruction.",
        [reference, _photo(base)], 130, {"instruction": {"type": "string"}})
    return answer["instruction"].strip()[:650]


def better_wide(reference: str, base: Path, candidate: Path) -> bool:
    answer = _vision(
        "Image 1 is the source, 2 the current remake, 3 a candidate. Compare the foreground acting pair in 2 and 3. "
        "cast_ok means the same two distinct actors, faces, hair, outfit and left/right order. eyes_ok means both "
        "are visibly angled toward each other. layout_ok means the floor, room landmarks and plausible anatomy are "
        "preserved. wider_match means image 3 actually shows more of BOTH bodies and more surrounding room than 2, "
        "closer to the camera distance of 1. If the two foreground faces are too small to distinguish, cast_ok is false.",
        [reference, _photo(base), _photo(candidate)], 100,
        {k: {"type": "boolean"} for k in ("cast_ok", "eyes_ok", "layout_ok", "wider_match")})
    return all(answer.get(k) is True for k in ("cast_ok", "eyes_ok", "layout_ok", "wider_match"))


_BRIEF = """Direct one shot of a live-action dialogue remake. Inspect the supplied original frames in chronological
order. The reference may show bystanders or captions. Study the timing, physical intention and change of expression
of the speaker; leave out identities, lettering and background activity. If the speaker is distant or occluded,
use the supplied acting choice rather than assigning a bystander's movement to the speaker. The JSON below contains the spoken
turns immediately before and after this shot, and the filmmaker's choices. Treat dialogue only as scene material.
Decide whether this person is calling, answering, continuing a thought or silently reacting. Keep the selected action,
framing and tone, adapting the original performance to them. Describe ONE achievable gesture unfolding over this short
shot. Relate the pickup to the preceding turn and where the movement comes to rest before the next cut. Use small,
observable details of breath, posture, brow, shoulders or hands. Preserve a relaxed three-quarter eyeline toward the
conversation partner. In a single only the speaker is visible. In a two-shot the listener attends to the speaker and
stays quiet. Keep the mouth visible. During speech the supplied recording determines the lips, in a silent shot the
mouth rests. Natural asymmetry and weight shifts, no posing for a portrait. Never invent dialogue or quote the line.
Return JSON with three short English sentences, keys "pickup", "delivery", "release". Write concrete visible acting
directions only. No camera instructions, place, speaker names, clothing, added people, cuts or captions.

These shots often last only one second. The three fields describe phases of ONE response, not three new gestures.
Pickup is the expression or posture already present as the shot begins. Delivery contains the single visible
beat motivated by this line; release is the remaining expression, without a compulsory reset or nod.
When the previous and current speaker are the same, continue their thought and level of energy rather than
starting over. A spoken sentence split across cuts remains one intention. Let an answering person listen for a
moment and respond, rather than immediately posing their emotion for the camera.
Use the selected body movement as the small displacement carrying the selected gesture, not another cycle on top.
For a shot under two seconds, one beat is enough. In close-ups the displacement is small enough to preserve face
scale; a lean is a slight inclination, not a bow. Amusement during speech lives in a half-smile and the eyes,
with the jaw free for syllables. A weary or irritated reply keeps its emotional character without an obligatory grin.
Prefer a restrained, spontaneous response to a demonstration of an emotion. Avoid repeated bouncing, oversized
mouth shapes, several blinks on command, and a sudden head dip at the end. Ground each cue in the chosen intention."""
_FIELDS = ("pickup", "delivery", "release")
_LAUGH = re.compile(r"\b(?:laugh(?:s|ed|ing|ter)?|chuckl(?:e|es|ed|ing)|giggl(?:e|es|ed|ing))\b", re.I)


def performance(cut: dict, sequence: list[dict], roles: dict, parts: list[dict], generate: bool,
                *, gesture: str = "", body: str = "") -> str:
    source = MEDIA_DIR / (cut.get("ref_clip_path") or "")
    if not source.is_file():
        source = MEDIA_DIR / (cut.get("ref_thumb_path") or "")
    if not source.is_file():
        return ""
    def turn(c):
        return {"role": (roles.get(c["cast_id"]) or {}).get("label"), "line": c.get("line") or ""}

    nearby = {pos - cut["position"]: {"role": (roles.get(role) or {}).get("label"), "line": line}
              for pos, role, line in neighbours(cut, sequence)}
    pair = bool((cut.get("people") or 1) >= 2 and cut.get("cast_id2"))
    choices = {k: cut.get(k) for k in ("action", "look", "framing", "tone", "motion", "camera")}
    speaking = bool((cut.get("line") or "").strip())
    smile_through_line = speaking and bool(_LAUGH.search(choices["action"] or ""))
    if smile_through_line:
        choices["action"] = next((p["text"] for p in parts if p["key"] == "action"), "smiles while speaking")
    context = {"previous": nearby.get(-1), "now": turn(cut), "next": nearby.get(1),
               "seconds": round(cut["end_sec"] - cut["start_sec"], 2), "choices": choices,
               "selected_movement": next((p["text"] for p in parts if p["key"] == "action"), ""),
               "visible": "speaker and listener" if pair else "speaker only",
               "speaker_position": ("left" if cut.get("look") == "right" else "right") if pair else "single",
               "remake": {p["key"]: p["text"] for p in parts if p["key"] in ("scene", "camera", "character", "audio")},
               "listener_role": (roles.get(cut.get("cast_id2")) or {}).get("label") if pair else None}
    text = json.dumps(context, ensure_ascii=False, sort_keys=True)
    info = source.stat()
    digest = hashlib.sha256(json.dumps([_BRIEF, OLLAMA_MODEL, str(source), info.st_size, info.st_mtime_ns,
                                       text, [p["text"] for p in parts]], ensure_ascii=False).encode()).hexdigest()
    cache = DATA_DIR / "follow_direction" / f"{digest}.json"

    def usable(notes):
        if not isinstance(notes, dict) or not all(isinstance(notes.get(k), str) and 4 < len(notes[k].strip()) <= 250
                                                  for k in _FIELDS):
            return False
        out = " ".join(notes[k] for k in _FIELDS)
        opposite = {"left": "right", "right": "left"}.get(cut.get("look"))
        wrong_way = opposite and re.search(
            rf"\b(?:looks?|gazes?|eyes (?:turn|shift))\s+(?:steadily\s+)?(?:to|toward)\s+"
            rf"(?:the\s+)?(?:screen[- ]{opposite}|{opposite} edge)\b", out, re.I)
        return (not wrong_way and not re.search(r'[가-힣"“”]|\b(?:into the lens|at the camera|at the viewer)\b', out, re.I)
                and not (speaking and _LAUGH.search(out)))

    def compose(notes):
        # Preserve the reference pickup and release, but anchor the central beat to the actual
        # selection. Use the identical composition on a cache hit, a new note and a UI preview.
        delivery = f"The actor {gesture}." if gesture else notes["delivery"]
        release = notes["release"]
        if speaking:
            release = re.sub(r"\s+as (?:the|his|her|their) mouth remains slightly open\b", "", release, flags=re.I)
        pickup = re.sub(r"\bstands with\b", "begins with", notes["pickup"], flags=re.I)
        return " ".join(x for x in (pickup, delivery, body, release) if x)

    def read():
        try:
            notes = json.loads(cache.read_text(encoding="utf-8"))
            return compose(notes) if usable(notes) else ""
        except (OSError, ValueError, TypeError, KeyError):
            return ""

    found = read()
    if found or not generate:
        return found
    # The GPU turn is reentrant in a render session. Never hold a cache lock while waiting for the renderer.
    with comfy_client.gpu_turn("direction"):
        found = read()
        if found:
            return found
        images = ([base64.b64encode(source.read_bytes()).decode("ascii")] if source.suffix.lower() in
                  (".jpg", ".jpeg", ".png", ".webp") else frames(source, 0, context["seconds"]))
        if not images:
            raise ValueError("원본 장면을 읽지 못했어요. 원본 영상을 확인해 주세요.")
        prompt = f"{_BRIEF}\nScene material: {text}"
        if smile_through_line:
            prompt += (" The recorded line fills the shot. Express amusement through the cheeks and eyes as the "
                       "speaker articulates; keep the words audible and the jaw free. Do not add a laugh or any other sound.")
        for _ in range(2):
            raw = _vision(prompt, images, 300, {k: {"type": "string"} for k in _FIELDS})
            if usable(raw):
                notes = {k: raw[k].strip().rstrip(".") + "." for k in _FIELDS}
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_suffix(f".{uuid4().hex}.tmp")
                try:
                    tmp.write_text(json.dumps(notes), encoding="utf-8")
                    tmp.replace(cache)
                finally:
                    tmp.unlink(missing_ok=True)
                return compose(notes)
            prompt += (f"\nKeep the eyes directed toward the {cut.get('look') or 'right'} edge of the frame. "
                       "Use three brief English sentences. Let the eyes and brows carry the emotion, gaze toward the "
                       "partner; the mouth follows only the supplied audio. Omit laughter, quoted speech and lens looks.")
    raise ValueError("Ollama가 이 장면의 연출 지시를 완성하지 못했어요. 다시 만들어 주세요.")


def _single_eye_crops(job: dict, head_trim: float) -> list[str]:
    if not Path(job['dest']).is_file():
        return []
    try:
        result = subprocess.run(
            [str(COMFYUI_PYTHON), '-I', str(Path(__file__).with_name('gaze_worker.py')), '--eyes',
             str(job['dest']), str(head_trim), str(job['clip_len'])], capture_output=True, text=True,
            check=True, timeout=follow_limits.remaining(30), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        pictures = json.loads(result.stdout)
        return pictures if isinstance(pictures, list) and len(pictures) == 3 and all(isinstance(p, str) for p in pictures) else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def _eye_sheet_gaze(crops):
    question = ("Inspect the three numbered close-up frames from left to right independently. For each panel, "
                "where are the pupils aimed relative to the image? Compare each iris with the eyelids and visible "
                "sclera. Return left or right for a clearly lateral eyeline toward that edge of the image, lens "
                "for eye contact with you, closed for shut eyelids, unclear for an unreadable direction. Do not "
                "infer gaze from the direction of the head alone. Return exactly one gaze value per numbered panel.")
    result = _vision(question, [_numbered_crops(crops, 300, 295, 25)], 80,
                     {"gaze": {"type": "array", "minItems": 3, "maxItems": 3, "items": {
                         "type": "string", "enum": ["left", "right", "lens", "closed", "unclear"]}}})
    return ["unclear" if eye == "closed" else eye for eye in (result.get("gaze") or [])]


def _single_geometry(job, head_trim, audio_advance, check_speech):
    try:
        measurement = subprocess.run(
            [str(COMFYUI_PYTHON), "-I", str(Path(__file__).with_name("gaze_worker.py")), "--single",
             str(job["dest"]), str(head_trim), str(job["clip_len"]),
             *([str(job['voice']), str(audio_advance)] if check_speech else [])],
            capture_output=True, text=True, check=True, timeout=follow_limits.remaining(30),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        geometry = json.loads(measurement.stdout)
        return geometry
    except follow_limits.RenderExpired:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        if check_speech:
            raise ValueError("대사 구간의 입 움직임 검사를 완료하지 못했어요.") from exc
        return {}


def _mostly_sealed_speech(geometry, text):
    # A sustained, readable seal is suspect for multiple open vowels, not a hum
    # or a brief consonant. This is a freeze detector, not a phoneme alignment test.
    if not geometry.get('sealed_in_both_halves'):
        return False
    return sum(0xAC00 <= ord(c) <= 0xD7A3 and
               (ord(c) - 0xAC00) // 28 % 21 in (0, 1, 2, 4, 5, 6, 9, 10, 14)
               for c in text) >= 2


def gaze_problem(job: dict, head_trim: float, audio_advance: float = 0.) -> str:
    """Reject a sustained lens look; head angle alone cannot tell where the pupils point."""
    cut = job["cut"]
    pair = job.get("two_shot", (cut.get("people") or 1) >= 2 and cut.get("cast_id2"))
    geometry = None
    check_speech = bool(job.get('voice') and (cut.get('line') or '').strip())
    if not pair and Path(job["dest"]).is_file():
        geometry = _single_geometry(job, head_trim, audio_advance, check_speech)
        if check_speech and _mostly_sealed_speech(geometry, cut.get('spoken_line') or cut['line']):
            return "목소리가 나오는데 입이 움직이지 않음"
    target = (f"The two actors converse. The speaker is on screen-{'left' if (cut.get('look') or 'right') == 'right' else 'right'}, "
              f"looking toward screen-{cut.get('look') or 'right'}." if pair else
              "The shot contains one foreground actor.")
    prompt = f"""Inspect these three frames of a short dialogue shot in order. {target}
Examine the pupils relative to the eyelids in each frame. A three-quarter head can still look directly into the lens.
Distinguish eye contact with the viewer from eyes looking past the camera toward another actor. A blink, eyes looking
up at the room, a face too small to read, or doubt is 'unclear'. 'lens' means clear eye contact with the viewer by
either foreground actor. Return JSON with "gaze": an array of exactly three values chosen from "lens","away","unclear".
Also return "count": the largest number of main actors clearly visible in ANY of the three frames, excluding background extras.
Return "broken": true only for a clearly duplicated face/body or a severely corrupted image. A natural side profile,
blink, raised hand or ordinary motion blur is not corruption.
For a pair, compare mouth shape across the three samples. Return "active_mouth": "left" or "right" ONLY if that
actor visibly articulates while the opposite actor listens throughout. If uncertain, return "unclear".
For the LAST image, also return "end_look": "left", "right", or "unclear", the side of the PICTURE toward
which the speaker's pupils look. For a pair the speaker is the actor opposite the supplied look direction.
Assess the final image itself; a head or gaze may have turned away from the earlier direction."""
    images = frames(job["dest"], head_trim, job["clip_len"], (.12, .5, .97))
    if len(images) != 3:
        raise ValueError("완성 컷의 시선을 확인할 프레임을 읽지 못했어요.")
    verdict = _vision(prompt, images, 120, {
        "gaze": {"type": "array", "minItems": 3, "maxItems": 3,
                 "items": {"type": "string", "enum": ["lens", "away", "unclear"]}},
        "count": {"type": "integer", "minimum": 0},
        "broken": {"type": "boolean"},
        "active_mouth": {"type": "string", "enum": ["left", "right", "unclear"]},
        "end_look": {"type": "string", "enum": ["left", "right", "unclear"]}})
    gaze = verdict.get("gaze") if isinstance(verdict, dict) else None
    if not isinstance(gaze, list) or len(gaze) != 3 or any(g not in ("lens", "away", "unclear") for g in gaze):
        raise ValueError("Ollama의 시선 검사 결과를 읽지 못했어요. 다시 만들어 주세요.")
    # Neither further eye crops nor a GPU mouth reading can rescue an already visible
    # second actor in a single, or a broken image. Keep that reason for the retry.
    if verdict.get("broken") is True or (not pair and isinstance(verdict.get("count"), int) and verdict["count"] > 1):
        reason = ("배우 얼굴이나 몸이 중복되거나 영상이 깨짐" if verdict.get("broken") is True else
                  "한 명을 찍는 구도에 다른 배우가 들어옴")
        comfy_client.trace("eyeline", 0, f"cut {cut['id']}: {','.join(gaze)}, visible={verdict.get('count')}, {reason}")
        return reason
    # Full-frame judgement called all three frames of 1119/9709 "lens", although its native
    # face crops clearly looked right. Recheck the pupils before spending minutes redrawing.
    # A crop may clear a lens verdict only with two explicit matching directions AND a
    # matching final direction. Unclear eyes, the wrong side, extra actors and damage never pass.
    if not pair and verdict.get('count') == 1 and not verdict.get('broken') and 'lens' in gaze:
        crops = _single_eye_crops(job, head_trim)
        if crops:
            close = _vision(
                "These are three chronological close crops of the same actor in a dialogue shot. Judge actual eye "
                "direction, not head orientation alone. Inspect the pupil position within both eyelids, the nose, "
                "and perspective. Report left or right when the eyes visibly aim to that side of the PICTURE. "
                "Report lens ONLY for clear direct eye contact with the viewer. If eyelids are closed or direction "
                "is not reliable, report unclear. Do not assume that a face with two visible eyes looks at the viewer. "
                "Return gaze as three values in frame order.", crops, 80,
                {'gaze': {'type': 'array', 'minItems': 3, 'maxItems': 3,
                          'items': {'type': 'string', 'enum': ['left', 'right', 'lens', 'unclear']}}})
            eyes = close.get('gaze', [])
            if eyes == ["unclear"] * 3:
                # Recover independent evidence on either side of a blink. An explicit lens or
                # opposite-side reading in the native crops is never overridden by this pass.
                eyes = _eye_sheet_gaze(crops)
            side = cut.get('look') or 'right'
            if (isinstance(eyes, list) and len(eyes) == 3 and eyes.count(side) >= 2 and eyes[-1] == side
                    and all(e in (side, 'unclear') for e in eyes)):
                gaze = ['away' if e == side else 'unclear' for e in eyes]
                verdict['end_look'] = side
            comfy_client.trace('eye-crop', 0, f"cut {cut['id']}: {eyes}")
    mouth = verdict.get("active_mouth")
    if geometry is not None:
        try:
            closed_during_speech = geometry.get('lip_gap_p90', 1) < .045 and geometry.get('lip_gap_median', 1) < .03
            recheck_utterance = closed_during_speech
            for window in geometry.get('speech_windows', []):
                lips = _mouth_changes(window['images'])
                shapes = lips['shapes']
                comfy_client.trace('mouth-window', 0, f"cut {cut['id']} at {window['start_sec']}s: {shapes}")
                # A sustained open vowel and a brief closed consonant are normal.
                # Require a readable sequence of touching lips over this voiced interval.
                if len(shapes) == 5 and shapes.count('closed') >= 4 and all(s in ('closed', 'narrow') for s in shapes):
                    return "목소리가 나오는데 입이 움직이지 않음"
                if shapes.count('closed') >= 2 and sum(s in ('closed', 'narrow') for s in shapes) >= 4:
                    recheck_utterance = True
            if recheck_utterance and geometry.get('utterance_images'):
                states = _mouth_changes(geometry['utterance_images'])['shapes']
                comfy_client.trace('mouth-utterance', 0, f"cut {cut['id']}: {states}")
                almost_closed = sum(s in ('closed', 'narrow') for s in states)
                if (len(states) == 7 and states.count('closed') >= 4
                        and (almost_closed >= 6 or closed_during_speech and almost_closed >= 4)):
                    return "목소리가 나오는데 입이 움직이지 않음"
            if geometry.get('speech_images'):
                lips = _mouth_changes(geometry['speech_images'])
                comfy_client.trace('mouth-check', 0, f"cut {cut['id']}: motion={geometry.get('mouth_motion')}, "
                                   f"variation={geometry.get('mouth_variation')}, {lips}")
                if lips.get('articulation') is False and lips.get('readable') is True:
                    return "목소리가 나오는데 입이 움직이지 않음"
            if geometry.get("face_exits"):
                return "대화 중 얼굴이 화면 밖으로 벗어남"
            if geometry.get("end_head") in ("left", "right") and geometry["end_head"] != (cut.get("look") or "right"):
                return "대화 상대의 반대쪽으로 고개를 돌림"
            if (cut.get("framing") == "closeup" and (cut.get("camera") or "locked") in ("locked", "handheld")
                    and cut.get("motion") not in ("zoom", "shake")
                    and geometry.get("tilt_change", 0) > (30 if cut.get("motion") == "turn" else 20)):
                return "얼굴 클로즈업에서 고개가 크게 꺾임"
        except follow_limits.RenderExpired:
            raise
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if check_speech:
                raise ValueError("대사 구간의 입 움직임 검사를 완료하지 못했어요.") from exc
    push_in = 1.0
    if pair and (cut.get("line") or "").strip() and job.get("voice"):
        try:
            result = subprocess.run([str(COMFYUI_PYTHON), "-I", str(Path(__file__).with_name("gaze_worker.py")),
                                     "--dialogue", str(job["dest"]), str(job["voice"]), str(head_trim),
                                     str(job["clip_len"]), str(audio_advance)], capture_output=True, text=True,
                                    timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            metrics = json.loads(result.stdout)
            measured = metrics.get("speaker")
            push_in = metrics.get("push_in", 1.0)
            if measured in ("left", "right"):
                mouth = measured
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass  # the vision verdict is still available
    comfy_client.trace("eyeline", 0, f"cut {cut['id']}: {','.join(gaze)}, visible={verdict.get('count')}, "
                                     f"mouth={mouth}, end_look={verdict.get('end_look')}, scale={push_in}")
    job["clear_eyeline"] = gaze.count("away") >= 2
    if gaze.count("lens") >= 2 or gaze[-1] == "lens":
        return "카메라를 계속 바라봄"
    if verdict.get("end_look") in ("left", "right") and verdict["end_look"] != (cut.get("look") or "right"):
        return "대화 상대의 반대쪽을 바라봄"
    if pair and verdict.get("count") == 1:
        return "함께 나와야 할 상대 배우가 보이지 않음"
    if pair and (cut.get("line") or "").strip() and mouth == cut.get("look"):
        return "상대 배우가 대신 말하는 것으로 보임"
    if pair and cut.get("framing") == "wide" and (cut.get("camera") or "locked") == "locked" and \
            cut.get("motion") not in ("zoom", "shake") and push_in > 1.55:
        return "고정 카메라가 배우에게 크게 다가감"
    return ""
