from pathlib import Path
import shutil
D=Path(__file__).resolve().parent;R=D.parents[1];M=R/'server/media/follow/1677/walking_sync_revision';M.mkdir(exist_ok=True)
shutil.copy2(D/'delivery/B23_v2_h0_trial.mp4',M/'B_trial.mp4')
(M/'trial.html').write_text('<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>B 보행 대사 시험</title><style>body{font:16px/1.6 system-ui;background:#142132;color:white;margin:16px}video{width:100%}button{padding:12px}</style><h1>B · 보행 발화 시험</h1><p>영상 시작점 4프레임 보정 · 24fps · 기존 음성</p><video id="v" controls playsinline preload="auto" src="B_trial.mp4"></video><button onclick="v.currentTime=0;v.play()">처음부터 재생</button></html>',encoding='utf8')
