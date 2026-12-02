"""세 사람 한 번에 -- everything saved in the 재실험 PPT's format (재실험 방향_20261109_to학진.pptx), 2026-11-10.

Folder: Downloads\\세사람_한번에_기록 (written again after every video and every saved check):
- 영상\\영상NN_<방식>_seed<seed>.mp4        the finished video (NN = order made, across the whole menu)
  영상\\영상NN_..._part<k>_<대사>.mp4        each place's part when the video was made in parts
  영상\\영상NN_..._try01.mp4                 a first try kept after an automatic retry (PPT: 최초 결과 보관)
  프롬프트\\영상NN_prompt.txt                 the prompt sent
- 기록표.csv      one row per line (= the app's ⬇ 기록표 CSV)
- 시도별시간.csv  one row per LTX run: video, part, try, seed, sec, ComfyUI wait / run, hard cut, reason, file
- 요약.csv        counts, mean / SD / median of the times (all, one-shot, in parts), retries, peak VRAM, and from
                  the checks: speaker-mouth rate, non-speaker mouth rate (판독 불가 left out), F-code counts, verdicts
"""
from pathlib import Path
import csv
import io
import shutil
import statistics as st

from app import db, trio_render as tr
from app.config import MEDIA_DIR

OUT = Path.home() / "Downloads" / "세사람_한번에_기록"
SINCE_FILE = MEDIA_DIR.parent / "data" / "trio_count_since.json"
OLD_DIR = "이전기록_카운트리셋전"


def get_since() -> str:
    """Videos made at or after this time are counted from 1 (empty = count everything)."""
    try:
        import json
        return json.loads(SINCE_FILE.read_text(encoding="utf-8")).get("since") or ""
    except (OSError, ValueError):
        return ""


def set_since(made_at: str) -> None:
    import json
    SINCE_FILE.write_text(json.dumps({"since": made_at, "set_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S")},
                                     ensure_ascii=False), encoding="utf-8")


VERSION_FILE = MEDIA_DIR.parent / "data" / "trio_version.json"
_LIPPY = MEDIA_DIR.parent / "tools" / "lipenv" / "Scripts" / "python.exe"


def get_version() -> str:
    """The pipeline version new videos are recorded under (논문: 초기 v1 → 고친 뒤 v2 …)."""
    try:
        import json
        return json.loads(VERSION_FILE.read_text(encoding="utf-8")).get("version") or "v1 (초기)"
    except (OSError, ValueError):
        return "v1 (초기)"


def measure(pid: int, name: str) -> dict | None:
    """Objective lip measurement of one video (scripts/trio_judge.py: YuNet mouth-area motion, the fixed rule of the
    Case 01-32 experiment, T=0.102 · 3 frames · face 60 %), stored in runs[name]['measure']. Data only -- the page
    shows no verdict from it."""
    import json
    import os
    import subprocess
    run = (tr.load_meta(pid).get("runs") or {}).get(name)
    if not run:
        return None
    r = subprocess.run([str(_LIPPY), str(MEDIA_DIR.parent / "scripts" / "trio_judge.py"), str(pid), run["video"]],
                       cwd=str(MEDIA_DIR.parent), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=900, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    f = MEDIA_DIR / "follow" / str(pid) / f"measure_{Path(name).stem}.json"
    if r.returncode != 0 or not f.exists():
        return None
    data = json.loads(f.read_text(encoding="utf-8"))
    meta = tr.load_meta(pid)
    meta["runs"][name]["measure"] = data
    tr.save_meta(pid, meta)
    return data


def in_count(run: dict) -> bool:
    return (run.get("made_at") or "") >= get_since()


def _videos(scope: str = "current") -> list[tuple[dict, str, dict, dict]]:
    """(test, video name, run, check) of the menu, oldest first: 'current' = counted since the reset, 'old' = before."""
    rows = []
    for t in db.list_follow_projects():
        if t.get("duo") != 2:
            continue
        meta = tr.load_meta(t["id"])
        for name, run in (meta.get("runs") or {}).items():
            if (scope == "current") == in_count(run):
                rows.append((t, name, run, (meta.get("checks") or {}).get(name) or {}))
    rows.sort(key=lambda r: r[2].get("made_at") or "")
    return rows


def _method(run: dict) -> str:
    n = len(run.get("parts") or [])
    return f"배경{n}분할" if n > 1 else "한번에"


def _stats(xs: list[float]) -> list:
    xs = [x for x in xs if isinstance(x, (int, float))]
    if not xs:
        return [0, "", "", ""]
    return [len(xs), round(st.mean(xs), 1), round(st.stdev(xs), 1) if len(xs) > 1 else "", round(st.median(xs), 1)]


def _copy(src: Path, dest: Path) -> None:
    if src.exists() and (not dest.exists() or dest.stat().st_size != src.stat().st_size):
        shutil.copy2(src, dest)


def export_all() -> Path:
    if get_since():
        _export(OUT / OLD_DIR, "old")
    _export(OUT, "current")
    return OUT


def _export(out: Path, scope: str) -> Path:
    from app.routes import trio as trio_routes  # the same CSV as the page's ⬇ 기록표 CSV
    for sub in ("영상", "프롬프트"):  # copies only (the originals stay in media\follow); rebuilt each time
        if (out / sub).exists():
            shutil.rmtree(out / sub)
        (out / sub).mkdir(parents=True, exist_ok=True)
    OUT = out  # noqa: N806 -- the writes below go to this series' folder
    vids = _videos(scope)
    tries_rows = [["영상 번호", "영상 파일(저장 이름)", "원래 파일", "테스트 ID", "생성 방식", "부분", "대사", "시도", "seed",
                   "시도 전체(s)", "ComfyUI 대기(s)", "ComfyUI 실행(s)", "장면 끊김 감지", "재생성 사유", "자동/수동", "시도 파일",
                   "peak VRAM(MB)"]]
    for no, (t, name, run, chk) in enumerate(vids, 1):
        base = f"영상{no:02d}_{_method(run)}_seed{run.get('seed')}"
        _copy(MEDIA_DIR / run["video"], OUT / "영상" / f"{base}.mp4")
        parts = run.get("parts") or []
        if len(parts) > 1:
            for p in parts:
                _copy(MEDIA_DIR / p["file"], OUT / "영상" / f"{base}_part{p['part']}_{p['label']}번대사.mp4")
        for x in run.get("tries") or []:
            f = x.get("file")
            if f and f != run["video"] and "_try" in f:
                part = f"_part{x.get('part')}" if len(parts) > 1 else ""
                _copy(MEDIA_DIR / f, OUT / "영상" / f"{base}{part}_try{x['try']:02d}.mp4")
            tries_rows.append([no, f"{base}.mp4", name, t["id"], _method(run), x.get("part", 1), x.get("part_label", "전체"),
                               x["try"], x.get("seed"), x.get("sec"), x.get("wait_sec"), x.get("run_sec"),
                               "예" if x.get("hard_cut") else "아니오", x.get("retry_reason", ""),
                               "자동" if x.get("retry_reason") else "", Path(f).name if f else "",
                               x.get("peak_vram_mb") or "기록 없음 (기능 전)"])
        pf = MEDIA_DIR / (run.get("prompt_file") or "")
        if run.get("prompt_file") and pf.exists():
            _copy(pf, OUT / "프롬프트" / f"영상{no:02d}_prompt.txt")

    (OUT / "기록표.csv").write_bytes(trio_routes.records_csv(scope).body)
    _write(OUT / "시도별시간.csv", tries_rows)

    # 요약
    runs = [r for _, _, r, _ in vids]
    one = [r for r in runs if len(r.get("parts") or []) <= 1]
    split = [r for r in runs if len(r.get("parts") or []) > 1]
    summ = [["항목", "개수", "평균", "표준편차", "중앙값", "비고"],
            ["완성 영상 수", len(runs), "", "", "", f"한번에 {len(one)}개 · 배경 분할 {len(split)}개"],
            ["LTX 생성 횟수 (재생성·부분 포함)", sum(len(r.get("tries") or []) for r in runs), "", "", "", ""],
            ["생성 시간(s) 전체", *_stats([r.get("total_sec") for r in runs]), "생성 시작 → 최종 파일 저장"],
            ["생성 시간(s) 한번에", *_stats([r.get("total_sec") for r in one]), ""],
            ["생성 시간(s) 배경 분할", *_stats([r.get("total_sec") for r in split]), ""],
            ["영상 길이(s)", *_stats([r.get("clip_sec") for r in runs]), ""],
            ["재생성 횟수 (최초 제외)", *_stats([r.get("retries", 0) for r in runs]),
             f"합계 {sum(r.get('retries', 0) or 0 for r in runs)}회"],
            ["peak VRAM(MB) 영상 생성", *_stats([r.get("peak_vram_mb") for r in runs]),
             f"nvidia-smi 1초 간격 · 기록 없음 {sum(1 for r in runs if not r.get('peak_vram_mb'))}개 (기능 전 영상)"],
            ["peak VRAM(MB) 합성", *_stats([r.get("compose_peak_vram_mb") for r in runs]), "세 사람 합성(Qwen) 동안"],
            ["GPU 전체 메모리(MB)", 16376, "", "", "", "RTX 4070 Ti SUPER (ComfyUI 로그: Total VRAM 16376 MB)"]]
    spk_n = spk_1 = non_n = non_1 = unread = 0
    codes: dict[str, int] = {}
    verdicts: dict[str, int] = {}
    checked = 0
    for _, _, run, chk in vids:
        if not chk:
            continue
        checked += 1
        verdicts[chk.get("verdict") or "(판정 안 함)"] = verdicts.get(chk.get("verdict") or "(판정 안 함)", 0) + 1
        for ln, lc in zip(run.get("lines") or [], chk.get("lines") or []):
            for lb, v in (lc.get("mouth") or {}).items():
                if v not in ("0", "1"):
                    unread += v == "판독 불가"
                    continue
                if lb == ln["speaker"]:
                    spk_n += 1; spk_1 += v == "1"
                else:
                    non_n += 1; non_1 += v == "1"
            for c in lc.get("codes") or []:
                codes[c] = codes.get(c, 0) + 1
    summ += [["체크한 영상 수", checked, "", "", "", "체크 저장한 영상만 아래 비율에 들어감"],
             ["발화자 입 움직임 (말하는 사람 입 = 1)", spk_n, f"{spk_1 / spk_n:.3f}" if spk_n else "", "", "",
              f"{spk_1}/{spk_n} 구간"],
             ["비화자 입 움직임 (듣는 사람 입 = 1, 오류율)", non_n, f"{non_1 / non_n:.3f}" if non_n else "", "", "",
              f"{non_1}/{non_n} · 판독 불가 {unread}칸은 분모에서 제외"]]
    # 측정 (자동, 같은 기준) -- 버전별
    by_ver: dict[str, list] = {}
    for _, _, run, _ in vids:
        by_ver.setdefault(run.get("version") or "(버전 없음)", []).append(run)
    for ver, rs in sorted(by_ver.items()):
        sp_n = sp_1 = ns_n = ns_1 = ok = lines_n = unread_m = 0
        for run in rs:
            for r in (run.get("measure") or {}).get("lines") or []:
                lines_n += 1
                ok += r.get("판정") == "성공"
                for lb in tr.LABELS:
                    v = r.get(f"{lb} 입")
                    if v not in (0, 1):
                        unread_m += 1
                        continue
                    if lb == r.get("화자"):
                        sp_n += 1; sp_1 += v
                    else:
                        ns_n += 1; ns_1 += v
        measured = sum(1 for run in rs if run.get("measure"))
        summ += [[f"[측정 {ver}] 측정한 영상", measured, "", "", "", f"영상 {len(rs)}개 중"],
                 [f"[측정 {ver}] 말하는 사람만 입이 움직인 대사", lines_n, f"{ok / lines_n:.3f}" if lines_n else "", "", "",
                  f"{ok}/{lines_n}줄"],
                 [f"[측정 {ver}] 발화자 입 움직임", sp_n, f"{sp_1 / sp_n:.3f}" if sp_n else "", "", "", f"{sp_1}/{sp_n}"],
                 [f"[측정 {ver}] 비화자 입 움직임 (오류율)", ns_n, f"{ns_1 / ns_n:.3f}" if ns_n else "", "", "",
                  f"{ns_1}/{ns_n} · 판독 불가 {unread_m}칸 제외"]]
    # 대사 위치별 (눈 체크): 영상 첫 대사 / 구간 첫 대사 / 그 뒤 대사 -- '말하는 사람만 입이 움직인' 대사 비율
    pos: dict[str, list[int]] = {}
    for _, _, run, chk in vids:
        for i, lc in enumerate((chk or {}).get("lines") or []):
            k = tr.line_position(run, i)["kind"]
            vmk = run.get("voice_match") or (tr.voice_match(run["people"]) if run.get("people") else {})
            spk = (run.get("lines") or [{}] * 8)[i].get("speaker")
            ok_voice = (vmk.get(spk) or {}).get("ok")
            for key in (k, f"{k} · 목소리 {'맞음' if ok_voice else '다름' if ok_voice is False else '?'}"):
                s = pos.setdefault(key, [0, 0])
                # 맞은 대사 = 실패 코드도 없고 "립싱크 타이밍이 안 맞음"도 아님 (입은 열려도 말과 안 맞으면 안 맞은 것)
                s[0] += not (lc.get("codes") or []) and "립싱크 타이밍이 안 맞음" not in (lc.get("flags") or [])
                s[1] += 1
    for k in sorted(pos):
        ok_n, n = pos[k]
        summ.append([f"[눈 체크] {k} — 문제없이 맞은 대사", n, f"{ok_n / n:.3f}" if n else "", "", "", f"{ok_n}/{n}줄"])
    # 처음 말한 사람 vs 다른 사람 (user, 2026-11-11: '처음 말하는 사람 말고 하나도 안 맞는 경우')
    f_n = f_1 = o_n = o_1 = pat = flagged = n_chk = 0
    for _, _, run, chk in vids:
        fs = tr.first_speaker_only(run, chk)
        if not fs:
            continue
        n_chk += 1
        f_n += fs["first_n"]; f_1 += fs["first_ok"]; o_n += fs["other_n"]; o_1 += fs["other_ok"]
        pat += fs["pattern"]
        flagged += "처음만 립싱크가 맞고 그 뒤로는 안 맞음 (음성은 계속 나옴)" in (chk.get("flags") or [])
    summ += [["[눈 체크] 영상에서 처음 말한 사람의 대사 — 말하는 사람 입 = 1", f_n, f"{f_1 / f_n:.3f}" if f_n else "",
              "", "", f"{f_1}/{f_n}줄 (판독 불가 제외)"],
             ["[눈 체크] 다른 두 사람의 대사 — 말하는 사람 입 = 1", o_n, f"{o_1 / o_n:.3f}" if o_n else "", "", "",
              f"{o_1}/{o_n}줄 (판독 불가 제외)"],
             ["처음 말한 사람만 맞고 다른 사람 대사는 하나도 안 맞은 영상 (자동)", n_chk,
              f"{pat / n_chk:.3f}" if n_chk else "", "", "", f"{pat}/{n_chk}개 · 눈으로 이 항목에 체크한 영상 {flagged}개"]]
    vm_bad = vm_all = 0
    for _, _, run, _ in vids:
        vm = run.get("voice_match") or (tr.voice_match(run["people"]) if run.get("people") else {})
        for ln in run.get("lines") or []:
            m = vm.get(ln["speaker"])
            if m and m.get("ok") is not None:
                vm_all += 1
                vm_bad += m["ok"] is False
    summ += [["목소리 성별이 인물과 안 맞는 대사", vm_all, f"{vm_bad / vm_all:.3f}" if vm_all else "", "", "",
              f"{vm_bad}/{vm_all}줄 (지정한 목소리 성별 ≠ 인물 사진 성별, 기록에서 자동 계산)"]]
    summ += [[f"실패 코드 {k}", v, "", "", "", ""] for k, v in sorted(codes.items())]
    summ += [[f"전체 판정: {k}", v, "", "", "", ""] for k, v in sorted(verdicts.items())]
    _write(OUT / "요약.csv", summ)
    _compilation(OUT, vids)
    (OUT / "읽어보기.txt").write_text(
        "세 사람 한 번에 뽑기 — 재실험 PPT 형식 기록 (영상을 만들거나 체크를 저장할 때마다 자동으로 새로 써요)\n"
        "영상\\영상NN_<한번에|배경N분할>_seed<seed>.mp4 : 완성 영상 (NN = 만든 순서)\n"
        "  _partK_대사.mp4 : 배경별로 나눠 만든 부분, _tryNN.mp4 : 자동 재생성 전 최초 결과\n"
        "기록표.csv : 대사 한 줄에 한 행 (입력 · 구간 · A/B/C 입 1/0 · 실패 코드 · 판정 · 시간)\n"
        "시도별시간.csv : LTX 생성 한 번에 한 행\n요약.csv : 개수 · 평균 · 표준편차 · 중앙값 · 비율\n"
        + (f"※ 카운트를 1로 다시 시작함 ({get_since()} 이후 영상부터 1번). 그 전 영상은 {OLD_DIR} 폴더에 따로 있음\n"
           if scope == "current" and get_since() else
           "※ 카운트 리셋 전 영상들 (1·2번째 영상은 기록 기능 전에 만들어져 일부 값을 나중에 채움, GPU 메모리 기록 없음)\n"
           if scope == "old" else ""), encoding="utf-8")
    return OUT


_FONT = r"C\:/Windows/Fonts/malgun.ttf"  # ffmpeg filter syntax: the drive colon escaped


def _compilation(out: Path, vids: list) -> None:
    """모음 영상: every video of this series joined into ONE file (user, 2026-11-10), each with a label in the corner
    (번호 · 방식 · seed · 생성 시간 · 만든 시각). Rebuilt only when the list of videos changed."""
    import json
    import subprocess
    import tempfile
    from app.config import FFMPEG_PATH
    dest = out / "모음영상_전체.mp4"
    srcs = []
    for no, (_, name, run, _) in enumerate(vids, 1):
        f = MEDIA_DIR / run["video"]
        if f.exists():
            srcs.append((no, f, run))
    if not srcs:
        return
    key = json.dumps([[n, str(f), f.stat().st_size] for n, f, _ in srcs])
    stamp = out / ".모음영상_목록.json"
    if dest.exists() and stamp.exists() and stamp.read_text(encoding="utf-8") == key:
        return
    with tempfile.TemporaryDirectory() as td:
        args, chains = [], []
        for i, (no, f, run) in enumerate(srcs):
            parts = run.get("parts") or []
            label = (f"영상{no:02d} · {'배경 ' + str(len(parts)) + '곳 나눠 생성' if len(parts) > 1 else '한 번에 생성'}"
                     f" · seed {run.get('seed')} · 생성 {run.get('total_sec')}초 · {run.get('made_at', '')}")
            (Path(td) / f"t{i}.txt").write_text(label, encoding="utf-8")
            args += ["-i", str(f)]
            chains.append(
                f"[{i}:v]scale=1280:704:force_original_aspect_ratio=decrease,pad=1280:704:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                f"fps=24,drawtext=fontfile='{_FONT}':textfile=t{i}.txt:x=16:y=14:fontsize=24:"
                f"fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=8[v{i}];"
                f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo[a{i}]")
        graph = ";".join(chains) + ";" + "".join(f"[v{i}][a{i}]" for i in range(len(srcs))) +             f"concat=n={len(srcs)}:v=1:a=1[v][a]"
        tmp = Path(td) / "all.mp4"
        subprocess.run([FFMPEG_PATH, "-y", "-hide_banner", *args, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-ar", "48000",
                        "-movflags", "+faststart", str(tmp)], check=True, capture_output=True, cwd=td)
        shutil.move(str(tmp), dest)
    stamp.write_text(key, encoding="utf-8")


def _write(path: Path, rows: list[list]) -> None:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    path.write_bytes(("﻿" + buf.getvalue()).encode("utf-8"))  # BOM for Excel; csv already ends rows with CRLF


def export_quiet() -> None:
    try:
        export_all()
    except Exception:  # noqa: BLE001 -- saving the copy must never break a render or a save
        pass
