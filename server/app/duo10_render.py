"""A continuous two-shot for each conversation pair, timed against preset 5's 24 fps reference."""
import json
import subprocess
import tempfile
import wave
from itertools import groupby
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app import caption_check, comfy_client, db, follow_render as fr
from app.config import FFPROBE_PATH, MEDIA_DIR
from app.routes.voice_lines import generate_voice_line

REFERENCE_ID = 5
FPS = 24
FRAMES = 10 * FPS
RATE = 24000
Role = Literal["A", "B", "C"]


class Turn(BaseModel):
    start: int = Field(ge=0, lt=FRAMES)  # absolute reference frame
    speaker: Role
    listener: Role
    text: str = Field(min_length=1, max_length=200)


class Person(BaseModel):
    character_id: int
    voice_id: int


class Plan(BaseModel):
    cast: dict[Role, Person]
    turns: list[Turn] = Field(min_length=1, max_length=FRAMES)


def reference():
    p = db.get_follow_project(REFERENCE_ID)
    if not p or not p.get("ref_video_path") or not (MEDIA_DIR / p["ref_video_path"]).is_file():
        raise ValueError("기존 보드게임 원본을 찾을 수 없어요.")
    path = fr.ref_for_length(p, 10)
    if not (MEDIA_DIR / path).is_file():
        raise ValueError("기존 10초 원본 파일이 없어요.")
    return p, path


def initial_plan() -> Plan:
    roles = {m["id"]: m["label"] for m in db.list_follow_cast(REFERENCE_ID)}
    turns = []
    pair = {"A", "B"}
    for c in db.list_follow_cuts(REFERENCE_ID):
        if c["start_sec"] >= 10:
            break
        speaker = roles[c["cast_id"]]
        listener = roles.get(c["cast_id2"])
        if listener not in {"A", "B", "C"} or listener == speaker:
            # The preset labels the speaking face in single-person shots. C's entrance and
            # A's return have no listener annotation; these are editable editorial defaults.
            listener = next(iter(pair - {speaker})) if speaker in pair else "B"
        pair = {speaker, listener}
        turns.append(Turn(start=round(c["start_sec"] * FPS), speaker=speaker, listener=listener, text=c["line"]))
    # Library portraits and designed voices used in previous local tests.
    return Plan(cast={k: Person(character_id=c, voice_id=v)
                      for k, c, v in [("A", 22, 17), ("B", 25, 13), ("C", 26, 14)]}, turns=turns)


def validate(plan: Plan) -> None:
    if set(plan.cast) != set("ABC") or len({m.character_id for m in plan.cast.values()}) != 3:
        raise ValueError("A·B·C에 서로 다른 인물 사진을 골라 주세요.")
    for label, member in plan.cast.items():
        ch = db.get_character(member.character_id)
        voice = db.get_voice(member.voice_id)
        if not ch or not (MEDIA_DIR / ch["image_path"]).is_file():
            raise ValueError(f"{label}의 인물 사진을 확인해 주세요.")
        if not voice or not (MEDIA_DIR / voice["reference_audio_path"]).is_file():
            raise ValueError(f"{label}의 목소리 자료를 확인해 주세요.")
    if plan.turns[0].start != 0:
        raise ValueError("첫 대화 구간은 0초에서 시작해야 해요.")
    previous = -1
    for i, turn in enumerate(plan.turns, 1):
        if turn.start <= previous:
            raise ValueError(f"{i}번째 시작 시각은 앞 대사보다 늦어야 해요.")
        if turn.listener == turn.speaker or not turn.text.strip():
            raise ValueError(f"{i}번째 대사와 서로 다른 화자·상대를 확인해 주세요.")
        previous = turn.start


def scenes(turns: list[Turn]):
    """A returning pair gets a new scene; alternating speakers within a pair do not."""
    bounds = [t.start for t in turns[1:]] + [FRAMES]
    for pair, group in groupby(zip(turns, bounds), key=lambda item: tuple(sorted((item[0].speaker, item[0].listener)))):
        yield pair, list(group)


def _write_wave(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        out.writeframes(pcm)


def _voice_take(turn: Turn, voice_id: int, frames: int, tmp: Path, unload: bool) -> bytes:
    take = generate_voice_line(turn.text.strip(), voice_id, unload_after=unload)
    src = fr._tighten(MEDIA_DIR / take["audio_path"])
    duration = comfy_client.audio_duration_seconds(src)
    # Preserve short takes and the remaining pause. Fit a long take into its own slot only.
    room = frames / FPS
    speed = max(1.0, duration / max(room * 0.97, room - 0.02))
    filters = [f"volume={fr._level_gain(src):.2f}dB"]
    while speed > 2.0:
        filters.append("atempo=2")
        speed /= 2
    filters.extend([f"atempo={speed:.6f}", "apad"])
    count = frames * RATE // FPS
    fr._ff(["-i", str(src), "-af", ",".join([f"aresample={RATE}", *filters, f"atrim=end_sample={count}"]),
            "-ac", "1", "-f", "s16le", str(tmp)])
    audio = tmp.read_bytes()
    if len(audio) != count * 2:
        raise ValueError("대사 음성 길이가 원본 구간과 일치하지 않아요.")
    return audio


def _prompt(pair, entries, cast) -> str:
    sides = dict(zip(pair, ("left", "right")))
    offset = entries[0][0].start
    people = [f"On screen {sides[k]} is {fr._who(db.get_character(cast[k]['character_id']))}, "
              f"wearing {cast[k]['costume']}." for k in pair]
    timing = []
    for t, end in entries:
        start_sec = fr._HEAD_SEC + (t.start - offset) / FPS
        end_sec = fr._HEAD_SEC + (end - offset) / FPS
        # 2026-12-02 (main PC, first test here): the line was quoted in the prompt ('in sync with the Korean line
        # "빨리빨리"') and all 3 scenes came back with it drawn as a subtitle. As in follow_render.join_prompt, the
        # words of the line, "Korean" and even "no subtitles" stay out: the supplied voice shapes the mouth.
        timing.append(f"{start_sec:.3f}-{end_sec:.3f}s: only the person on the {sides[t.speaker]} speaks, lips and "
                      f"jaw moving in time with the supplied voice. The person on the {sides[t.listener]} listens "
                      f"with the mouth closed.")
    return " ".join(["One uninterrupted, locked medium two-shot. Exactly two people. Both faces and both mouths "
                     "stay clearly visible throughout. Keep their screen positions fixed.", *people, *timing,
                     "Mouths rest during silence. The camera stays locked on the same two people for the whole shot."])


def _assemble(clips, voice: Path, dest: Path) -> None:
    inputs, filters = [], []
    head = round(fr._HEAD_SEC * FPS)
    for i, (clip, frames) in enumerate(clips):
        inputs.extend(["-i", str(clip)])
        filters.append(f"[{i}:v]fps={FPS},trim=start_frame={head}:end_frame={head + frames},"
                       f"setpts=PTS-STARTPTS,setsar=1[v{i}]")
    filters.append("".join(f"[v{i}]" for i in range(len(clips))) +
                   f"concat=n={len(clips)}:v=1:a=0,settb=1/{FPS},setpts=N[v]")
    fr._ff([*inputs, "-i", str(voice), "-filter_complex", ";".join(filters), "-map", "[v]",
            "-map", f"{len(clips)}:a:0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-preset", "veryfast",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dest)])
    info = json.loads(subprocess.check_output([FFPROBE_PATH, "-v", "error", "-show_entries",
                      "stream=codec_type,nb_frames,duration", "-of", "json", str(dest)]))
    streams = {s["codec_type"]: s for s in info["streams"]}
    if (int(streams["video"]["nb_frames"]) != FRAMES or
            any(abs(float(streams[k]["duration"]) - 10) > .001 for k in ("video", "audio"))):
        raise ValueError("최종 영상 또는 음성이 10초와 일치하지 않아요.")


def _run_ltx(job: dict) -> None:
    """One LTX run; a clip that cut to another shot is made once more with another seed. (This is what
    follow_render.run_ltx_checked did where this menu was written. On this app that function belongs to the 따라하기
    cuts -- it needs a cut row -- so the same two steps are done here.) A clip with a subtitle drawn into it
    (app/caption_check.py) gets the same one more try; what the second take shows is kept."""
    fr.run_ltx_batch([job], fast=False)
    if not job["dest"].exists():
        return
    why = "recut" if fr._has_hard_cut(job["dest"]) else ""
    if not why:
        try:
            why = "caption" if caption_check.burned_caption(job["dest"]) else ""
        except Exception:  # noqa: BLE001 - the check is only a safety net
            why = ""
    if why:
        job["seed"] = (int(job["seed"] or 0) + 7919) % 2 ** 48
        job["stage"][why] = True
        comfy_client.trace(f"{why}-retry", 0, f"duo10 {job['dest'].name} seed -> {job['seed']}")
        fr.run_ltx_batch([job], fast=False)


def render(plan: Plan, progress) -> str:
    project, _ = reference()
    project = {**project, "setting": project["setting"].split(", other customers")[0]}
    cast = {m["label"]: {**m, **plan.cast[m["label"]].model_dump()}
            for m in db.list_follow_cast(REFERENCE_ID) if m["label"] in plan.cast}
    root = MEDIA_DIR / "duo10"
    root.mkdir(exist_ok=True)
    output = root / f"{uuid4().hex}.mp4"
    sequence = list(scenes(plan.turns))
    with tempfile.TemporaryDirectory(dir=root) as folder, comfy_client.foreground():
        work = Path(folder)
        audio = bytearray()
        ends = [t.start for t in plan.turns[1:]] + [FRAMES]
        for i, (t, end) in enumerate(zip(plan.turns, ends), 1):
            progress(f"대사 음성 준비 {i}/{len(ends)} · {t.speaker}")
            audio.extend(_voice_take(t, cast[t.speaker]["voice_id"], end - t.start, work / "take.pcm", i == len(ends)))
        voice = work / "dialogue.wav"
        _write_wave(voice, audio)
        clips = []
        for i, (pair, entries) in enumerate(sequence, 1):
            start, end = entries[0][0].start, entries[-1][1]
            label = f"{i}/{len(sequence)} · {'·'.join(pair)}"
            progress(f"두 사람 장면 사진 준비 {label}")
            still = fr.ensure_pair_still(project, cast[pair[0]], cast[pair[1]], fixed_sides_dir=work)
            progress(f"대화 영상 생성 {label}")
            lead = round((fr._HEAD_SEC + fr._AUDIO_ADVANCE) * RATE)
            length = fr._render_len((end - start) / FPS + fr._HEAD_SEC + fr._AUDIO_ADVANCE)
            bytes_per_frame = RATE // FPS * 2
            pcm = bytes(2 * lead) + audio[start * bytes_per_frame:end * bytes_per_frame]
            track = work / f"track{i}.wav"
            _write_wave(track, pcm.ljust(round(length * RATE) * 2, b"\0"))
            raw = work / f"scene{i}.mp4"
            _run_ltx(dict(source_image=still, track=track, prompt=_prompt(pair, entries, cast),
                          duration_sec=length, seed=51700 + start, dest=raw, pin_end=False, stage={}))
            clips.append((raw, end - start))
        progress("장면 연결 및 10초 음성·영상 확인")
        finished = work / "final.mp4"
        _assemble(clips, voice, finished)
        finished.replace(output)
    return fr.rel(output)
