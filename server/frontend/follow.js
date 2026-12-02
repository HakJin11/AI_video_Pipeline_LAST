// =====================================================================
// 유튜브 따라하기 — 원본을 1~2초 컷으로 나누고 컷마다 AI 영상 + 프롬프트 해설
// (app.js 의 $, getJSON, postJSON, patchJSON, del, toast, state 를 같이 씀)
// =====================================================================
const F_MODE_KEY = "aivp.mode";
const F_PROJECT_KEY = "aivp.followId";
let fp = null;          // 현재 프로젝트 detail
let fCutIdx = 0;
let fPoll = null;
let fAutoAssemble = null; // project id: assemble as soon as its last cut is done
let fAutoAssembleStart = null, fAutoTick = null;
let fSampleCutId = null;
let fJustFinishedCutId = null;
let fBgQueue = [];
let fBgActiveJob = null;
let fBgTick = null;

const fEsc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

// 도움말 "?" (2026-10-20): 마우스는 올리면, 터치 화면은 누르면 짧은 설명이 뜬다 (시연 기기가 터치라 호버만으로는 안 됨)
const fHelp = (text) => `<button type="button" class="f-help" data-help="${fEsc(text)}" aria-label="도움말">?</button>`;
(() => {
  let tip = null, owner = null, pinned = false;
  const hide = () => { if (tip) tip.hidden = true; if (owner) owner.classList.remove("open"); owner = null; pinned = false; };
  const show = (btn) => {
    if (!tip) { tip = document.createElement("div"); tip.className = "f-help-tip"; tip.hidden = true; document.body.appendChild(tip); }
    if (owner && owner !== btn) owner.classList.remove("open");
    owner = btn; btn.classList.add("open");
    tip.textContent = btn.dataset.help || "";
    tip.hidden = false;
    const r = btn.getBoundingClientRect();
    const w = Math.min(320, window.innerWidth - 24);
    tip.style.maxWidth = `${w}px`;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    const left = Math.max(12, Math.min(window.innerWidth - tw - 12, r.left + r.width / 2 - tw / 2));
    const below = r.bottom + 8 + th < window.innerHeight;
    tip.style.left = `${left}px`;
    tip.style.top = `${below ? r.bottom + 8 : r.top - th - 8}px`;
  };
  document.addEventListener("mouseover", (e) => {
    const b = e.target.closest && e.target.closest(".f-help");
    if (b && !pinned) show(b);
  });
  document.addEventListener("mouseout", (e) => {
    const b = e.target.closest && e.target.closest(".f-help");
    if (b && !pinned && !(e.relatedTarget && b.contains(e.relatedTarget))) hide();
  });
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".f-help");
    if (b) {
      e.preventDefault(); e.stopPropagation();  // 접는 칸(고급 설정) 제목 안에 있어도 칸이 열리고 닫히지 않게
      if (pinned && owner === b) { hide(); return; }
      show(b); pinned = true;
      return;
    }
    if (pinned) hide();
  }, true);
  window.addEventListener("scroll", () => { if (owner) hide(); }, { passive: true });
})();
// stored times are UTC ("2026-09-22T00:35:43+00:00"); show them in the viewer's own time
function fLocalTime(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return String(iso).slice(5, 16).replace("T", " ");
  const two = (n) => String(n).padStart(2, "0");
  return `${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`;
}
const fStore = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, String(v)); } catch {} };
const fLoad = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
const fActive = (c) => c.status === "queued" || c.status === "rendering";
const fCutDone = (c) => c.status === "done" && !!c.clip_url;
const fFinalReady = (p) => !!p?.final_video_url && !p.final_stale && p.cuts.every(fCutDone) && !["queued", "running"].includes(p.assembly?.status);
const fExpired = (p) => !fFinalReady(p) && !!p?.render_error;
const fFailureText = (p) => p.render_error || p.cuts.filter((c) => c.status === "error").map((c) => `${c.position + 1}번: ${c.error_message || "장면 제작 실패"}`).join(" · ");
const fNeedsPoll = (p) => !!p && (p.cuts.some(fActive) || ["queued", "running"].includes(p.assembly?.status) ||
  (!fFinalReady(p) && (p.render_error || p.cuts.some((c) => c.status === "error"))) ||
  (p.cuts.length > 0 && p.cuts.every(fCutDone) && !fFinalReady(p) && p.assembly?.status !== "error"));
const fSec = (s) => `${Number(s).toFixed(1)}초`;
let fAdmin = false;     // 관리자 화면: 가져오기 · 프롬프트 다듬기 · 공개

function setMode(mode) {
  if (mode !== "admin" || $("mode-admin").hidden) mode = "follow";  // 스토리 빌더는 2026-10-07에 뺐음
  fStore(F_MODE_KEY, mode);
  const follow = mode === "follow" || mode === "admin";
  const wasAdmin = fAdmin;
  fAdmin = mode === "admin";
  // 관리자 프리셋과 사용자 실행본은 서로의 화면에서 열지 않음
  if (fp && wasAdmin !== fAdmin) { fp = null; fStore(F_PROJECT_KEY, null); }
  $("follow").hidden = !follow || !!(window.duoShown && window.duoShown());  // 두 화자 8컷 화면이 열려 있으면 그대로
  $("wiz").hidden = true;
  $("stepper").hidden = true;
  document.querySelectorAll("#mode-switch button").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));
  if (!(window.duoShown && window.duoShown())) document.querySelector(".brand-name").textContent = fAdmin ? "따라하기 관리자" : "유튜브 따라하기";
  if (follow) fRenderAll();
}

// ---------------------------------------------------------------- 시작 화면
async function fLoadList() {
  $("f-admin-start").hidden = !fAdmin;
  $("f-viewer-start").hidden = fAdmin;
  if (fAdmin) {
    getJSON("/api/follow/survey/summary").then((s) => {
      $("f-visit-count").textContent = `체험 시작 ${s.runs}회 · 처음 참여 응답 ${s.first_visits ?? 0}명 · 재참여 응답 ${s.return_visits ?? 0}회 · 설문 완료 ${s.answered}회`;
    }).catch(() => { $("f-visit-count").textContent = "체험 집계를 불러오지 못했어요"; });
    const list = await getJSON("/api/follow?kind=template");
    $("f-list").innerHTML = list.length
      ? list.map((p) => `<button class="import-item" data-id="${p.id}">${p.published ? "" : ""} ${fEsc(p.title)} <span class="mini-note">${fSec(p.length_sec)}</span></button>`).join("")
      : `<span class="mini-note">아직 없습니다</span>`;
    $("f-list").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => fOpen(+b.dataset.id)));
    return;
  }
  const [cat, runs] = await Promise.all([getJSON("/api/follow/catalog"), getJSON("/api/follow?kind=run")]);
  $("f-catalog").innerHTML = cat.length ? cat.map((t) => `
    <div class="f-cat-card" data-id="${t.id}">
      <div class="f-cat-thumb">${t.ref_video_url
        ? `<video src="${t.ref_video_url}#t=0,10" ${t.thumb_url ? `poster="${t.thumb_url}"` : ""} muted autoplay playsinline controls preload="auto"></video>`
        : t.thumb_url ? `<img src="${t.thumb_url}" />` : ""}<span>원본 · 처음 10초</span></div>
      <div class="f-cat-body"><span class="studio-kicker">이번에 다시 찍을 원본</span><b>${fEsc(t.title)}</b>
        <!-- 2026-10-22 사용자: 관리자 설명 줄 대신 이 시스템을 한 줄로 + 키워드 -->
        <div class="f-cat-intro">한 장소에서 가상의 배우들과 이 장면을 다시 찍어 보세요.</div>
        <div class="studio-cast"><div class="studio-portraits" aria-hidden="true">${(t.portraits || []).map((src) => `<img src="${fEsc(src)}" alt="">`).join("")}</div><span>촬영할 수 있는 AI 배우</span></div>
        <button class="btn btn-primary f-cat-len" data-len="10">10초 장면 촬영 시작</button>
      </div>
    </div>`).join("") : `<div class="summary muted">아직 선택할 수 있는 영상이 없습니다. 관리자가 영상을 준비하면 여기에 나타납니다.</div>`;
  // 원본은 만들 부분(처음 10초)만 계속 다시 보여 준다
  $("f-catalog").querySelectorAll(".f-cat-thumb video").forEach((v) => v.addEventListener("timeupdate", () => {
    if (v.currentTime >= 10) { v.currentTime = 0; v.play().catch(() => {}); }
  }));
  $("f-catalog").querySelectorAll(".f-cat-len").forEach((b) => b.addEventListener("click", async () => {
    const card = b.closest(".f-cat-card");
    // 2026-11-04 사용자: 시작 전에는 이게 뭔지 소개 한 장, 학교 → 학년은 마지막 설문으로 (follow_flow.js)
    if (!(await fIntro())) return;
    card.querySelectorAll(".f-cat-len").forEach((x) => { x.disabled = true; });
    try {
      fp = await postJSON(`/api/follow/catalog/${card.dataset.id}/start`, { length_sec: +b.dataset.len });
      fStore(F_PROJECT_KEY, fp.id);
      const url = new URL(location.href);
      if (url.searchParams.has("studio")) {
        url.searchParams.delete("studio");
        history.replaceState(null, "", url);
      }
      fCutIdx = 0;
      fCurrentStep = 1;
      fRenderAll();
    } catch (e) { toast(fEsc(e.message), "bad"); card.querySelectorAll(".f-cat-len").forEach((x) => { x.disabled = false; }); }
  }));
  $("f-runs-sum").textContent = `내가 만든 따라하기 보기 (${runs.length}개)`;
  $("f-runs").innerHTML = runs.length
    ? runs.map((p) => `<button class="import-item" data-id="${p.id}">${fEsc(p.title)} · ${Math.round(p.length_sec)}초 <span class="mini-note">${fLocalTime(p.created_at)}</span> ${fTotalBadge(p.total_sec)}</button>`).join("")
    : `<span class="mini-note">아직 없습니다</span>`;
  $("f-runs").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => fOpen(+b.dataset.id)));
}

async function fCreateFromUrl(ev) {
  ev.preventDefault();
  $("f-new-progress").hidden = false;
  try {
    fp = await postJSON("/api/follow/from-url", {
      url: $("f-url-input").value.trim(), title: $("f-url-title").value.trim(),
      start_sec: parseFloat($("f-url-start").value || "0"), length_sec: parseFloat($("f-url-length").value || "10"),
      cast_count: parseInt($("f-url-cast").value || "3", 10),
    });
    fCutIdx = 0;
    fCurrentStep = 1;
    fStore(F_PROJECT_KEY, fp.id);
    toast(`컷 ${fp.cuts.length}개로 나눴습니다`);
    fRenderAll();
  } catch (e) {
    let msg = e.message; try { msg = JSON.parse(msg).detail || msg; } catch {}
    toast("가져오기 실패: " + fEsc(msg), "bad", 12000);
  } finally { $("f-new-progress").hidden = true; }
}

async function fCreate(ev) {
  ev.preventDefault();
  const file = $("f-video").files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("video", file);
  fd.append("title", $("f-title").value.trim());
  fd.append("source_url", $("f-url").value.trim());
  fd.append("start_sec", $("f-start-sec").value || "0");
  fd.append("length_sec", $("f-length").value || "10");
  fd.append("cast_count", $("f-cast-count").value || "3");
  $("f-new-progress").hidden = false;
  try {
    const r = await fetch("/api/follow", { method: "POST", body: fd });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    fp = await r.json();
    fCutIdx = 0;
    fCurrentStep = 1;
    fStore(F_PROJECT_KEY, fp.id);
    toast(`컷 ${fp.cuts.length}개로 나눴습니다`);
    fRenderAll();
  } catch (e) {
    toast("영상 처리 실패: " + fEsc(e.message), "bad");
  } finally {
    $("f-new-progress").hidden = true;
  }
}

let fRenderStartedAt = null;

function fClearAllPolls() {
  if (fPoll) { clearInterval(fPoll); fPoll = null; }
  if (fPfPoll) { clearInterval(fPfPoll); fPfPoll = null; }
  if (fProgTick) { clearInterval(fProgTick); fProgTick = null; }
  if (fTick) { clearInterval(fTick); fTick = null; }
  if (fAutoTick) { clearInterval(fAutoTick); fAutoTick = null; fAutoAssembleStart = null; }
  if (fAssembleTick) { clearInterval(fAssembleTick); fAssembleTick = null; }
  if (fBgTick) { clearInterval(fBgTick); fBgTick = null; }
  fAutoAssemble = null;
  fBgQueue = [];
  fBgActiveJob = null;
  fJustFinishedCutId = null;
  fRenderStartedAt = null;
}

let fTimeoutTriggered = false;

// The open run was deleted (another tab, 내 영상 보기): the 3 s / 5 s polls asked for it forever (404 every few seconds
// in the server log, 2026-10-31, run 812) and the page said "서버 연결이 끊겼어요". Go back to the start instead.
function fGone(err, myId) {
  if (!err || err.status !== 404 || !fp || fp.id !== myId) return false;
  toast("이 영상은 지워졌어요 — 처음 화면으로 돌아갑니다", "info", 6000);
  fRestart();
  return true;
}

function fRestart(mode) {
  fClearAllPolls();
  if (typeof fStudioClose === "function") fStudioClose();  // 대시보드 (follow_flow.js)
  fTimeoutTriggered = false;
  const timeoutModal = $("f-timeout-modal");
  if (timeoutModal) {
    timeoutModal.classList.remove("active");
    timeoutModal.style.display = "none";
  }
  fp = null;
  fCutIdx = 0;
  fCurrentStep = 1;
  fStore(F_PROJECT_KEY, null);
  if ($("tr-panel")) $("tr-panel").hidden = true;
  if ($("f-progress")) $("f-progress").hidden = true;
  if ($("f-estimate")) $("f-estimate").hidden = true;
  if ($("f-prefetch")) $("f-prefetch").hidden = true;
  if ($("f-builder")) $("f-builder").hidden = true;
  if ($("f-lesson-panel")) $("f-lesson-panel").hidden = true;
  for (let i = 1; i <= 4; i++) {
    const el = $(`f-step-${i}`);
    if (el) el.hidden = (i !== 1);
  }
  setMode(mode || (fAdmin ? "admin" : "follow"));
  window.scrollTo({ top: 0, behavior: "smooth" });
}


async function fOpen(id) {
  try {
    // the voice list may have changed since the page was opened (new voices, old ones taken out)
    try { state.voices = await getJSON("/api/voices"); } catch {}
    fp = await getJSON(`/api/follow/${id}`);
    fStore(F_PROJECT_KEY, id);
    fCutIdx = 0;
    if (fp.final_video_url) {
      fCurrentStep = 4;
    } else {
      if (fp.cuts && fp.cuts.length) {
        const firstUnmade = fp.cuts.findIndex((c) => !c.clip_url);
        fCutIdx = firstUnmade >= 0 ? firstUnmade : 0;
      }
      fCurrentStep = 1;
    }
    if (fp.locked) postJSON(`/api/follow/${id}/prefetch`, {}).then((r) => { if (fp && fp.id === id) { fp.prefetch = r.prefetch; fRenderPrefetch(); fEnsurePrefetchPoll(); } }).catch(() => {});
  } catch { fp = null; fStore(F_PROJECT_KEY, null); }
  fRenderAll();
  // 컷은 다 만들었는데 합친 영상이 없으면 (창을 닫았다 다시 연 경우 등) 바로 합친다
  if (fp && fp.locked && !fFinalReady(fp) && !fExpired(fp) && fp.assembly?.status !== "error" && fp.cuts.length && fp.cuts.every(fCutDone)) fAssemble();
}

// ---------------------------------------------------------------- 파이프라인 단계 네비게이션 (1~4단계)
let fCurrentStep = 1;

function fCanEnterStep4() {
  if (!fp || !fp.cuts || !fp.cuts.length) return false;
  if (fp.final_video_url) return true;
  if (fAutoAssemble === fp.id) return true;
  const done = fp.cuts.filter(fCutDone).length;
  const active = fp.cuts.filter(fActive).length;
  // 마지막 컷(8번 챕터)이거나, 거의 모든 컷이 제작/렌더 중인 경우 4단계(최종 합성 대기) 진입 허용
  if (fCutIdx === fp.cuts.length - 1 || (done + active >= fp.cuts.length && done >= fp.cuts.length - 1)) return true;
  return fp.cuts.every((c) => !!c.clip_url);
}

function fUpdateStepperUI() {
  const canFinal = fCanEnterStep4();
  document.querySelectorAll(".f-step-tab").forEach((tab) => {
    const s = +tab.dataset.step;
    tab.classList.toggle("active", s === fCurrentStep);
    if (s === 4) {
      tab.classList.toggle("f-step-tab-locked", !canFinal);
      const numSpan = tab.querySelector(".f-step-num");
      if (numSpan) numSpan.textContent = "4";
      const subSpan = tab.querySelector(".f-step-sub");
      if (subSpan) subSpan.textContent = canFinal ? "영상 합치기·결과 확인" : "마지막 컷 완료 시 확인";
    }
    if (s === 1 && fp && fp.background_id) tab.classList.add("done");
    else if (s === 2 && fp && fp.cast && fp.cast.every((m) => m.character_id && m.voice_id)) tab.classList.add("done");
    else if (s === 3 && fp && fp.cuts && fp.cuts.length && fp.cuts.every((c) => c.clip_url)) tab.classList.add("done");
    else if (s === 4 && fp && fp.final_video_url) tab.classList.add("done");
    else tab.classList.remove("done");
  });

  if (fp && fp.cuts && fp.cuts.length) {
    const total = fp.cuts.length;
    // "영상 컷" 줄 (2026-10-20 시안): 1 / 8 과 단계별 안내
    if ($("f-cuts-pos")) $("f-cuts-pos").textContent = `${fCutIdx + 1} / ${total}`;
    if ($("f-cut-prev")) $("f-cut-prev").disabled = fCutIdx <= 0;
    if ($("f-cut-next")) $("f-cut-next").disabled = fCutIdx >= total - 1;
    if ($("f-cuts-desc")) $("f-cuts-desc").textContent = fCurrentStep === 1
      ? `총 ${total}개의 컷이 준비되어 있어요. 배경을 설정하면 ${(fp.bg_group || 3)}컷씩 함께 적용됩니다.`
      : fCurrentStep === 2 ? `총 ${total}개의 컷 · 역할마다 나올 사람과 목소리를 골라요.`
      : `총 ${total}개의 컷 · 컷을 눌러 하나씩 고치고 만들어요.`;
    const prefix = `[챕터 ${fCutIdx + 1} / ${total}] `;
    if ($("f-step-1-title-prefix")) $("f-step-1-title-prefix").textContent = prefix;
    if ($("f-step-2-title-prefix")) $("f-step-2-title-prefix").textContent = prefix;
    if ($("f-step-3-title-prefix")) $("f-step-3-title-prefix").textContent = prefix;
    if ($("f-chapter-cur-badge")) $("f-chapter-cur-badge").textContent = `챕터 ${fCutIdx + 1} / ${total}`;
    if ($("f-chapter-cur-desc")) {
      const curCut = fp.cuts[fCutIdx];
      const statusText = curCut && fCutDone(curCut) ? "✓ 완성됨" : (curCut && fActive(curCut) ? "렌더 중" : "제작 대기");
      $("f-chapter-cur-desc").textContent = `${fCutIdx + 1}번 컷 (${curCut ? fSec(curCut.duration) : ""} · ${statusText})`;
    }
    if ($("f-chapter-stat")) {
      const doneCuts = fp.cuts.filter(fCutDone).length;
      $("f-chapter-stat").innerHTML = `완성된 컷: <b>${doneCuts} / ${total}</b> ${canFinal ? "합성 준비 완료" : "합성 잠김"}`;
    }
  }
  if (typeof fUpdateRightHistoryButton === "function") fUpdateRightHistoryButton();
}

function fSetStep(step) {
  let target = Math.max(1, Math.min(4, +step || 1));
  if (target === 4 && !fCanEnterStep4()) {
    fCurrentStep = 3;
    for (let i = 1; i <= 4; i++) {
      const el = $(`f-step-${i}`);
      if (el) el.hidden = (i !== 3);
    }
    fUpdateStepperUI();
    const total = (fp && fp.cuts) ? fp.cuts.length : 8;
    const done = (fp && fp.cuts) ? fp.cuts.filter(fCutDone).length : 0;
    toast(`마지막 컷(${total}번 챕터)까지 제작을 진행해야 최종 합성을 진행할 수 있습니다. (현재 ${done} / ${total}컷 완성)`, "bad", 4500);
    return;
  }
  fCurrentStep = target;
  for (let i = 1; i <= 4; i++) {
    const el = $(`f-step-${i}`);
    if (el) el.hidden = (i !== fCurrentStep);
  }
  fUpdateStepperUI();
  if (target === 1) fRenderBgPanel();
  if (target === 4) fRenderFinal();
  if (typeof fUpdateRightHistoryButton === "function") fUpdateRightHistoryButton();
  if ($("f-stepper")) {
    const rect = $("f-stepper").getBoundingClientRect();
    if (rect.top < 0) $("f-stepper").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function fInitStepper() {
  document.querySelectorAll(".f-step-tab").forEach((tab) => {
    tab.addEventListener("click", () => fSetStep(+tab.dataset.step));
  });
  document.querySelectorAll(".f-step-next, .f-step-prev").forEach((btn) => {
    btn.addEventListener("click", () => fSetStep(+btn.dataset.goto));
  });
}

// ---------------------------------------------------------------- 작업 화면
function fRenderAll() {
  $("f-start").hidden = !!fp;
  $("f-work").hidden = !fp;
  if (!fp) { fLoadList(); return; }
  fSetStep(fCurrentStep);
  const ref = $("f-ref-video");
  if (ref.dataset.src !== fp.ref_video_url) { ref.src = fp.ref_video_url; ref.dataset.src = fp.ref_video_url; }
  $("f-ref-meta").textContent = `원본 ${fSec(fp.length_sec)} · 시작 ${fp.source_start_sec}초 · 컷 ${fp.cuts.length}개` + (fp.source_url ? ` · ${fp.source_url}` : "");
  if (fp.match_reference) $("f-ref-meta").textContent += " · 원본 프레임의 구도 유지 · 프롬프트/시드 저장됨";
  if (document.activeElement !== $("f-setting")) $("f-setting").value = fp.setting;
  $("f-bg").innerHTML = `<option value="">(사진 없이 글로만)</option>` +
    // the first, rejected set of 다른 구도 pictures (bg_angles.retire_old) stays out of the list
    state.backgrounds.filter((b) => b.source !== "angle_old" || b.id === fp.background_id)
      .map((b) => `<option value="${b.id}" ${b.id === fp.background_id ? "selected" : ""}>${fEsc(b.name)}</option>`).join("");
  $("f-fast").checked = !!fp.fast_preview;
  const lock = !!fp.locked;
  ["f-setting", "f-bg"].forEach((id) => { $(id).disabled = lock; });
  // viewers change the place with the 배경 panel; the raw text box / photo list stay for the admin preset
  document.querySelectorAll(".f-admin-only").forEach((el) => { el.hidden = lock; });
  fLoadBgInfo(false);
  $("f-fast").disabled = false;  // 화질은 만드는 사람이 고름 (빠르게 vs 고화질)
  $("f-usestill").checked = !fp.use_still;
  $("f-admin-publish").hidden = lock;
  $("f-published").checked = !!fp.published;
  if (document.activeElement !== $("f-description")) $("f-description").value = fp.description || "";
  $("f-delete").textContent = lock ? "이 기록 삭제" : "프리셋 삭제";
  $("f-cast-hint").textContent = lock
    ? "역할마다 원하는 인물과 목소리를 고를 수 있어요. 내 사진을 올려서 넣을 수도 있어요 (본인 또는 동의받은 사람만). 헤어·의상·배경은 관리자가 맞춘 대로 유지됩니다."
    : "의상은 원본 영상과 똑같이 영어로 적으면 가장 잘 맞습니다. \"스틸 만들기\"로 얼굴·의상을 먼저 확인하세요.";
  fRenderCast();
  fRenderStrip();
  fRenderEditor();
  fRenderFinal();
  fRenderProgress();
  fRenderPrefetch();
  fEnsurePoll();
  fEnsurePrefetchPoll();
  // 따라하는 사람은 단계 화면 대신 화면 가득 뜨는 대시보드로 (2026-11-02, follow_flow.js)
  if (lock && typeof fStudioEnsure === "function") fStudioEnsure();
}

// saves used to fail silently (the click just did nothing); say what went wrong and redraw the saved state
function fSaveError(e) {
  const msg = /Failed to fetch|NetworkError/.test(e.message) ? "서버에 연결되지 않아 저장하지 못했어요 — 잠시 후 다시 눌러 주세요" : e.message;
  toast("저장 실패: " + fEsc(msg), "bad", 8000);
}

async function fPatchProject(body) {
  try { fp = await patchJSON(`/api/follow/${fp.id}`, body); } catch (e) { fSaveError(e); }
  fRenderAll();
}

function fRenderCast() {
  const charOpts = (sel, rec) => `<option value="">인물 고르기</option>` +
    state.characters.map((c) => `<option value="${c.id}" ${c.id === sel ? "selected" : ""}>${fEsc(c.name)}${c.id === rec ? " ⭐" : ""}</option>`).join("");
  // voices made from a recording (no VoiceDesign description) cannot change 말투 much -- measured 2026-10-01
  const voiceLabel = (v) => `${v.name} · ${v.gender === "male" ? "남성" : v.gender === "female" ? "여성" : "미지정"}${v.design_instruct ? " · 말투 조절 가능" : " · 녹음 목소리(말투 약함)"}`;
  // a voice taken out of the list (hidden) still shows, marked, so nobody keeps using it by accident
  const voiceOpts = (sel, rec) => `<option value="">목소리 고르기</option>` +
    (sel && !state.voices.some((v) => v.id === sel) ? `<option value="${sel}" selected disabled>목록에서 뺀 목소리 — 새 목소리로 바꿔 주세요</option>` : "") +
    state.voices.map((v) => `<option value="${v.id}" ${v.id === sel ? "selected" : ""}>${fEsc(voiceLabel(v))}${v.id === rec ? " ⭐" : ""}</option>`).join("");
  const voicePlayer = (m) => {
    const v = voiceById(m.voice_id);
    return v && v.reference_audio_path
      ? `<audio class="f-voice-audio" controls preload="none" src="${mediaUrl(v.reference_audio_path)}"></audio>`
      : `<span class="mini-note">목소리를 고르면 들어볼 수 있어요</span>`;
  };
  if (fp.locked) {
    // 원본 속 누구 → 내가 고른 누구: 역할마다 원본 얼굴을 보여 주고 거기에 사람을 맞춰 넣는다 (2026-10-20)
    const cutsNote = (m) => m.cut_positions && m.cut_positions.length
      ? `${m.cut_positions.join("·")}번 컷 (${m.cut_positions.length}컷)`
      : "이번 영상에는 안 나와요";
    $("f-cast").innerHTML = fp.cast.map((m) => `
      <div class="f-cast-card ${m.cut_positions && m.cut_positions.length ? "" : "f-cast-absent"}" data-id="${m.id}">
        <div class="f-cast-head"><span class="f-cast-label">${fEsc(m.label)}역</span>
          <span class="mini-note">${cutsNote(m)}</span></div>
        <div class="f-match">
          <figure class="f-match-face">
            ${m.ref_face_url || m.ref_frame_url ? `<img src="${m.ref_face_url || m.ref_frame_url}" alt="원본 속 ${fEsc(m.label)}역" />` : `<div class="f-noimg">원본</div>`}
            <figcaption>원본 속 ${fEsc(m.label)}역</figcaption>
          </figure>
          <span class="f-match-arrow">→</span>
          <figure class="f-match-face f-match-pick" title="눌러서 다른 사람으로 바꾸기">
            ${m.character_image_url ? `<img src="${m.character_image_url}" alt="${fEsc(m.character_name || "")}" />` : `<div class="f-noimg">고르기</div>`}
            <figcaption><b>${fEsc(m.character_name || "사람 고르기")}</b></figcaption>
          </figure>
          <figure class="f-match-face">
            ${m.still_url ? `<img src="${m.still_url}" alt="헤어·의상 적용" />` : `<div class="f-noimg">${fp.prefetch && fp.prefetch.state === "stills" ? "합성 중…" : "자동으로<br />합성해요"}</div>`}
            <figcaption>헤어·의상 적용</figcaption>
          </figure>
        </div>
        <button type="button" class="btn btn-primary f-match-pick">${fEsc(m.label)}역에 넣을 사람 고르기</button>
        <select class="f-run-char" hidden>${charOpts(m.character_id, m.recommended && m.recommended.character_id)}</select>
        <select class="f-run-voice" hidden>${voiceOpts(m.voice_id, m.recommended && m.recommended.voice_id)}</select>
        ${fVoiceRow(m)}
      </div>`).join("");
    // 2026-10-20: "내 사진으로 이 역할 하기"(자기 얼굴 올리기)는 뺐다 -- 고른 인물만 쓴다
    $("f-cast").querySelectorAll(".f-cast-card").forEach((card) => {
      const id = +card.dataset.id;
      const recast = async (body, msg) => {
        try {
          fp = await patchJSON(`/api/follow/${fp.id}/cast/${id}`, body);
          toast(msg || "바꿨습니다 — 이 역할이 나오는 컷을 다시 만들어 주세요", "info");
          fRenderAll();
        } catch (e) { toast(fEsc(e.message), "bad"); }
      };
      card.querySelector(".f-run-char").addEventListener("change", (e) => {
        const cid = +e.target.value; if (!cid) return;
        const ch = state.characters.find((c) => c.id === cid);
        recast(ch && ch.voice_id ? { character_id: cid, voice_id: ch.voice_id } : { character_id: cid });
      });
      card.querySelectorAll(".f-match-pick").forEach((b) => b.addEventListener("click", () => fOpenRolePicker(id)));
      card.querySelectorAll(".f-voice-pick").forEach((b) => b.addEventListener("click", () => fOpenVoicePicker(id)));
      card.querySelector(".f-run-voice").addEventListener("change", (e) => { if (+e.target.value) recast({ voice_id: +e.target.value }); });
      if (card.querySelector(".f-up-go")) card.querySelector(".f-up-go").addEventListener("click", async (e) => {
        const file = card.querySelector(".f-up-img").files[0];
        const name = card.querySelector(".f-up-name").value.trim();
        if (!file || !name) { toast("사진과 이름을 넣어 주세요", "bad"); return; }
        if (!card.querySelector(".f-up-consent").checked) { toast("본인 또는 동의받은 사람의 사진만 올릴 수 있어요", "bad"); return; }
        const gender = card.querySelector(".f-up-gender").value;
        const fd = new FormData();
        fd.append("image", file);
        fd.append("name", name);
        fd.append("gender", gender);
        fd.append("description", card.querySelector(".f-up-desc").value.trim()
          || (gender === "male" ? "a young man" : gender === "female" ? "a young woman" : "a young person"));
        e.target.disabled = true;
        try {
          const r = await fetch("/api/characters", { method: "POST", body: fd });
          if (!r.ok) throw new Error(await r.text());
          const ch = await r.json();
          state.characters = await getJSON("/api/characters");
          await recast({ character_id: ch.id }, `${fEsc(name)} 님으로 바꿨습니다 — 이 역할이 나오는 컷을 다시 만들어 주세요`);
        } catch (err) { toast("올리기 실패: " + fEsc(err.message), "bad"); e.target.disabled = false; }
      });
    });
    return;
  }
  $("f-cast").innerHTML = fp.cast.map((m) => `
    <div class="f-cast-card" data-id="${m.id}">
      <div class="f-cast-head"><span class="f-cast-label">${fEsc(m.label)}</span>
        <button class="btn btn-sm btn-danger f-cast-del" title="삭제">✕</button></div>
      <div class="f-cast-imgs">
        ${m.character_image_url ? `<img src="${m.character_image_url}" title="얼굴 사진" />` : `<div class="f-noimg">얼굴</div>`}
        ${m.still_url ? `<img src="${m.still_url}?t=${Date.now() % 100000}" title="스틸 (배경·의상 적용)" />` : `<div class="f-noimg">스틸</div>`}
      </div>
      <select class="f-cast-char">${charOpts(m.character_id)}</select>
      <select class="f-cast-voice">${voiceOpts(m.voice_id)}</select>
      ${voicePlayer(m)}
      <textarea class="f-cast-costume" rows="3" placeholder="의상 (영어) 예: a sheer grey track jacket with white side stripes over a white-collared shirt, thin gold necklace">${fEsc(m.costume)}</textarea>
      <button class="btn btn-sm f-cast-still" ${m.character_id ? "" : "disabled"}>${m.still_url ? "스틸 다시 만들기" : "스틸 만들기"}</button>
    </div>`).join("") + `<button id="f-cast-add" class="f-cast-add">+ 인물 추가</button>`;

  $("f-cast").querySelectorAll(".f-cast-card").forEach((card) => {
    const id = +card.dataset.id;
    const patch = async (body) => {
      try { fp = await patchJSON(`/api/follow/${fp.id}/cast/${id}`, body); } catch (e) { fSaveError(e); }
      fRenderAll();
    };
    card.querySelector(".f-cast-char").addEventListener("change", (e) => {
      const cid = +e.target.value || null;
      const ch = state.characters.find((c) => c.id === cid);
      const body = { character_id: cid };
      const m = fp.cast.find((x) => x.id === id);
      if (ch && ch.voice_id && !m.voice_id) body.voice_id = ch.voice_id;
      if (cid) patch(body);
    });
    card.querySelector(".f-cast-voice").addEventListener("change", (e) => { if (e.target.value) patch({ voice_id: +e.target.value }); });
    card.querySelector(".f-cast-costume").addEventListener("change", (e) => patch({ costume: e.target.value.trim() }));
    card.querySelector(".f-cast-del").addEventListener("click", async () => {
      if (!confirm("이 인물을 뺄까요? 이 인물이 정해진 컷은 인물이 비워집니다.")) return;
      fp = await del(`/api/follow/${fp.id}/cast/${id}`); fRenderAll();
    });
    card.querySelector(".f-cast-still").addEventListener("click", async (e) => {
      e.target.disabled = true; e.target.textContent = "스틸 만드는 중… (~1분)";
      try {
        const { job_id } = await postJSON(`/api/follow/${fp.id}/cast/${id}/still`, {});
        for (;;) {
          await new Promise((r) => setTimeout(r, 2500));
          const j = await getJSON(`/api/follow/jobs/${job_id}`);
          if (j.status === "done") break;
          if (j.status === "error") throw new Error(j.error);
        }
        fp = await getJSON(`/api/follow/${fp.id}`);
        toast("스틸 완성");
      } catch (err) { toast("스틸 실패: " + fEsc(err.message), "bad"); }
      fRenderAll();
    });
  });
  $("f-cast-add").addEventListener("click", async () => { fp = await postJSON(`/api/follow/${fp.id}/cast`, {}); fRenderAll(); });
}

// ---------------------------------------------------------------- 목소리 고르기 (2026-10-20 사용자: 인물 고르기처럼, 들어보고 고르게)
const F_PLAY_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor" aria-hidden="true"><path d="M7 4.5v15l13-7.5z"/></svg>`;
const F_STOP_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="1.5"/></svg>`;
const fGender = (g) => (g === "male" ? "남성" : g === "female" ? "여성" : "");
let fVoiceAudio = null, fVoiceBtn = null;

function fStopVoice() {
  if (fVoiceAudio) { fVoiceAudio.pause(); fVoiceAudio.currentTime = 0; }
  if (fVoiceBtn) { fVoiceBtn.classList.remove("playing"); fVoiceBtn.innerHTML = `${F_PLAY_ICON} 듣기`; }
  fVoiceBtn = null;
}

// 한 번에 한 목소리만: 다시 누르면 멈춤, 다른 것을 누르면 그것으로 바뀜
function fPlayVoice(btn) {
  const same = fVoiceBtn === btn;
  fStopVoice();
  if (same || !btn.dataset.src) return;
  if (!fVoiceAudio) { fVoiceAudio = new Audio(); fVoiceAudio.addEventListener("ended", fStopVoice); }
  fVoiceAudio.src = btn.dataset.src;
  fVoiceAudio.play().catch(() => { toast("소리를 재생하지 못했어요", "bad"); fStopVoice(); });
  fVoiceBtn = btn;
  btn.classList.add("playing");
  btn.innerHTML = `${F_STOP_ICON} 멈춤`;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest(".f-voice-play");
  if (b) { e.preventDefault(); fPlayVoice(b); }
});

// 역할 카드의 목소리 줄: 지금 목소리 + 듣기 + 고르기
function fVoiceRow(m) {
  const v = voiceById(m.voice_id);
  return `<div class="f-voice-row">
      <div class="f-voice-cur"><span class="f-voice-label">목소리${fHelp("이 역할이 대사를 읽을 목소리예요. 듣기로 들어보고, 목소리 고르기에서 다른 목소리로 바꿀 수 있어요.")}</span>
        <b>${v ? fEsc(v.name) : "아직 안 골랐어요"}</b>${v ? `<span class="f-voice-g">${fGender(v.gender)}</span>` : ""}</div>
      ${v && v.reference_audio_path ? `<button type="button" class="f-voice-play" data-src="${mediaUrl(v.reference_audio_path)}">${F_PLAY_ICON} 듣기</button>` : ""}
      <button type="button" class="btn f-voice-pick">목소리 고르기</button>
    </div>`;
}

function fOpenVoicePicker(roleId) {
  const me = fp.cast.find((m) => m.id === roleId);
  if (!me) return;
  let modal = $("f-voice-modal");
  if (!modal) {
    modal = document.createElement("div");
    modal.id = "f-voice-modal";
    modal.className = "f-pick-modal";
    modal.addEventListener("click", (e) => { if (e.target === modal || e.target.closest(".f-pick-close")) { fStopVoice(); modal.hidden = true; } });
    document.body.appendChild(modal);
  }
  const ch = state.characters.find((c) => c.id === me.character_id);
  const rec = me.recommended && me.recommended.voice_id;
  const usedBy = (vid) => fp.cast.find((m) => m.id !== me.id && m.voice_id === vid);
  let filter = (ch && (ch.gender === "male" || ch.gender === "female")) ? ch.gender : "all";
  const draw = () => {
    const list = state.voices.filter((v) => filter === "all" || v.gender === filter)
      .sort((a, b) => (b.id === me.voice_id) - (a.id === me.voice_id) || (b.id === rec) - (a.id === rec));
    modal.innerHTML = `
      <div class="f-pick-box">
        <div class="f-pick-head">
          ${me.character_image_url ? `<img src="${me.character_image_url}" alt="" />` : ""}
          <div><b>${fEsc(me.label)}역${me.character_name ? ` · ${fEsc(me.character_name)}` : ""}의 목소리</b>
            <div class="mini-note">듣기로 들어보고 마음에 드는 목소리를 고르세요. 다른 역할이 쓰는 목소리를 고르면 서로 바꿔요.</div></div>
          <button type="button" class="btn f-pick-close">닫기</button>
        </div>
        <div class="f-voice-filter">
          ${[["all", "전체"], ["female", "여성"], ["male", "남성"]].map(([k, l]) => `<button type="button" class="${filter === k ? "active" : ""}" data-vf="${k}">${l}</button>`).join("")}
        </div>
        <div class="f-voice-grid">
          ${list.map((v) => {
            const other = usedBy(v.id);
            const now = v.id === me.voice_id;
            return `<div class="f-voice-tile ${now ? "now" : ""}">
              <div class="f-voice-tile-top"><b>${fEsc(v.name)}</b><span>${fGender(v.gender)}</span>
                ${now ? `<span class="f-pick-tag now">지금 ${fEsc(me.label)}역</span>` : other ? `<span class="f-pick-tag">${fEsc(other.label)}역</span>` : v.id === rec ? `<span class="f-pick-tag rec">⭐ 추천</span>` : ""}</div>
              <div class="f-voice-tile-btns">
                ${v.reference_audio_path ? `<button type="button" class="f-voice-play" data-src="${mediaUrl(v.reference_audio_path)}">${F_PLAY_ICON} 듣기</button>` : ""}
                <button type="button" class="btn ${now ? "" : "btn-primary"} f-voice-choose" data-vid="${v.id}" ${now ? "disabled" : ""}>${now ? "고른 목소리" : other ? `${fEsc(other.label)}역과 바꾸기` : "이 목소리로"}</button>
              </div>
            </div>`;
          }).join("") || `<div class="mini-note">이 목록에는 목소리가 없어요</div>`}
        </div>
      </div>`;
    modal.querySelectorAll("[data-vf]").forEach((b) => b.addEventListener("click", () => { fStopVoice(); filter = b.dataset.vf; draw(); }));
    modal.querySelectorAll(".f-voice-choose").forEach((b) => b.addEventListener("click", async () => {
      const vid = +b.dataset.vid;
      const v = state.voices.find((x) => x.id === vid);
      const other = usedBy(vid);
      fStopVoice();
      modal.querySelectorAll(".f-voice-choose").forEach((x) => { x.disabled = true; });
      try {
        fp = await patchJSON(`/api/follow/${fp.id}/cast/${me.id}`, { voice_id: vid });
        if (other && me.voice_id) fp = await patchJSON(`/api/follow/${fp.id}/cast/${other.id}`, { voice_id: me.voice_id });
        toast(other ? `${fEsc(me.label)}역과 ${fEsc(other.label)}역의 목소리를 서로 바꿨어요` : `${fEsc(me.label)}역 목소리 = ${fEsc(v ? v.name : "")}`, "info");
      } catch (e) { toast(fEsc(e.message), "bad"); }
      modal.hidden = true;
      fRenderAll();
    }));
  };
  draw();
  modal.hidden = false;
}

// 역할에 넣을 사람 고르기: 얼굴을 보고 누른다. 다른 역할에 이미 있는 사람을 고르면 두 역할의 사람(과 목소리)을 서로 바꾼다.
function fOpenRolePicker(roleId) {
  const me = fp.cast.find((m) => m.id === roleId);
  if (!me) return;
  let modal = $("f-pick-modal");
  if (!modal) {
    modal = document.createElement("div");
    modal.id = "f-pick-modal";
    modal.className = "f-pick-modal";
    modal.addEventListener("click", (e) => { if (e.target === modal || e.target.closest(".f-pick-close")) modal.hidden = true; });
    document.body.appendChild(modal);
  }
  const rec = me.recommended && me.recommended.character_id;
  const usedBy = (cid) => fp.cast.find((m) => m.id !== me.id && m.character_id === cid);
  const gender = (g) => (g === "male" ? "남성" : g === "female" ? "여성" : "");
  modal.innerHTML = `
    <div class="f-pick-box">
      <div class="f-pick-head">
        ${me.ref_face_url || me.ref_frame_url ? `<img src="${me.ref_face_url || me.ref_frame_url}" alt="" />` : ""}
        <div><b>원본 속 ${fEsc(me.label)}역에 넣을 사람</b>
          <div class="mini-note">다른 역할에 있는 사람을 고르면 두 역할의 사람과 목소리를 서로 바꿔요</div></div>
        <button type="button" class="btn f-pick-close">닫기</button>
      </div>
      <div class="f-pick-grid">
        ${state.characters.map((c) => {
          const other = usedBy(c.id);
          const now = c.id === me.character_id;
          return `<button type="button" class="f-pick-tile ${now ? "now" : ""}" data-cid="${c.id}">
            <img src="${mediaUrl(c.image_path)}" alt="" loading="lazy" />
            <span class="f-pick-name">${fEsc(c.name)} <span class="mini-note">${gender(c.gender)}</span></span>
            ${now ? `<span class="f-pick-tag now">지금 ${fEsc(me.label)}역</span>`
              : other ? `<span class="f-pick-tag">${fEsc(other.label)}역 ↔ 바꾸기</span>`
              : c.id === rec ? `<span class="f-pick-tag rec">⭐ 추천</span>` : ""}
          </button>`;
        }).join("")}
      </div>
    </div>`;
  modal.querySelectorAll(".f-pick-tile").forEach((t) => t.addEventListener("click", async () => {
    const cid = +t.dataset.cid;
    if (cid === me.character_id) { modal.hidden = true; return; }
    modal.querySelectorAll(".f-pick-tile").forEach((x) => { x.disabled = true; });
    const ch = state.characters.find((c) => c.id === cid);
    const other = usedBy(cid);
    try {
      if (other) {
        const mine = { character_id: me.character_id, voice_id: me.voice_id };
        fp = await patchJSON(`/api/follow/${fp.id}/cast/${me.id}`, { character_id: cid, voice_id: other.voice_id || (ch && ch.voice_id) || undefined });
        if (mine.character_id) fp = await patchJSON(`/api/follow/${fp.id}/cast/${other.id}`, mine);
        toast(`${fEsc(me.label)}역과 ${fEsc(other.label)}역의 사람을 서로 바꿨어요`, "info");
      } else {
        fp = await patchJSON(`/api/follow/${fp.id}/cast/${me.id}`, ch && ch.voice_id ? { character_id: cid, voice_id: ch.voice_id } : { character_id: cid });
        toast(`${fEsc(me.label)}역 = ${fEsc(ch ? ch.name : "")}`, "info");
      }
    } catch (e) { toast(fEsc(e.message), "bad"); }
    modal.hidden = true;
    fRenderAll();
  }));
  modal.hidden = false;
}

function fStatusBadge(c) {
  // 마지막 확인: 다 만든 컷을 살펴보거나 한 번 더 다듬는 중 (영상은 이미 있음)
  if (c.clip_url && fActive(c)) return `<span class="badge warn">새 영상 만드는 중</span>`;
  if (c.status === "rendering") return `<span class="badge warn">만드는 중</span>`;
  if (c.status === "queued") return `<span class="badge queued">${c.queue_pos ? `대기 ${c.queue_pos}` : "대기 중"}</span>`;
  if (c.status === "error") return `<span class="badge bad">실패</span>`;
  if (c.clip_url) return `<span class="badge ok">완성</span>`;
  if (fReady(c)) return `<span class="badge ready">미리 만들어 둠</span>`;
  return `<span class="badge idle">아직</span>`;
}

// ---------------------------------------------------------------- 미리 만들기 (2026-10-02)
// 사람·배경·연기를 고르는 동안 서버가 인물 사진 → 목소리 → 영상을 미리 만들어 둔다. 설정이 같은 컷은 만들기를
// 누르면 바로 끝난다. 지금 기다리는 작업(컷 만들기, 배경 그리기, AI 정리)이 있으면 그게 먼저.
function fReady(c) { return !!(fp && fp.prefetch && !c.clip_url && (fp.prefetch.ready_cuts || []).includes(c.id)); }

// 예상 시간: 고를 때마다 바로 바뀐다 — 새 배경·새 인물이면 늘고, 미리 만들기가 진행되면 줄어든다
let fEstLast = null, fEstDelta = null;
function fRenderEstimate() {
  const box = $("f-estimate");
  if (!box) return;
  // 2026-10-20: 따라하는 사람 화면에서는 예상 시간 칸을 뺐다 (남은 컷 수는 "한번에 만들기" 버튼에 나옴)
  if (fp && fp.locked) { box.hidden = true; return; }
  const e = fp && fp.estimate;
  if (!e || !e.todo || fp.cuts.some(fActive)) { box.hidden = true; return; }
  const key = `${fp.id}`;
  if (fEstLast && fEstLast.key === key && Math.abs(e.sec - fEstLast.sec) >= 20) {
    const why = e.stills > fEstLast.stills ? ` — 인물 사진 ${e.stills - fEstLast.stills}장을 새로 그려야 해요`
      : e.clips > fEstLast.clips ? ` — 다시 만들 영상이 ${e.clips - fEstLast.clips}컷 늘었어요`
      : e.ready > fEstLast.ready ? ` — 미리 만들어 둔 컷 ${e.ready - fEstLast.ready}개 덕분이에요`
      : e.stills < fEstLast.stills ? ` — 인물 사진이 준비됐어요` : "";
    fEstDelta = { up: e.sec > fEstLast.sec, sec: Math.abs(e.sec - fEstLast.sec), why, at: Date.now() };
  }
  fEstLast = { key, ...e };
  const d = fEstDelta && Date.now() - fEstDelta.at < 15000 ? fEstDelta : null;
  const parts = [];
  if (e.stills) parts.push(`인물 사진 ${e.stills}장 (장당 약 45초)`);
  if (e.clips) parts.push(`영상 ${e.clips}컷 (${e.fast ? "빠른 렌더 컷당 약 35초" : "고화질 컷당 약 45초"})`);
  if (e.check) parts.push(`마지막 확인·다듬기 약 ${fTime(e.check)}`);
  if (e.ready) parts.push(`${e.ready}컷은 미리 준비됨 (즉시 완료)`);
  box.className = `f-estimate ${d ? (d.up ? "up" : "down") : ""}`;
  box.innerHTML = `<b>지금 "전부 만들기" 누르면 총 약 ${fTime(e.sec)} 소요 예상</b>
    ${d ? `<span class="f-est-delta">${d.up ? "▲" : "▼"} ${fTime(d.sec)} ${d.up ? "늘었어요" : "줄었어요"}${fEsc(d.why)}</span>` : ""}
    <span class="f-est-parts">${parts.join(" · ")}</span>
    <span class="mini-note">배경·인물을 바꾸면 늘고, 고르는 동안 미리 만들기가 진행되면 줄어요</span>
    ${(fp.speed_warn || []).map((w) => `<div class="warn-note" style="width:100%">${fEsc(w)}</div>`).join("")}`;
  box.hidden = false;
}

let fPfPoll = null;
function fRenderPrefetch() {
  fRenderEstimate();
  const box = $("f-prefetch");
  if (!box) return;
  const pf = fp && fp.prefetch;
  const btn = $("f-render-all");
  const ready = fp ? fp.cuts.filter(fReady).length : 0;
  if (btn && !btn.disabled) btn.textContent = ready ? `남은 컷 전부 만들기 (${ready}컷은 바로)` : "남은 컷 전부 만들기";
  if ($("f-make-all") && !$("f-make-all").disabled) {
    const n = $("f-make-all").querySelector(".f-make-all-n");
    const left = fp ? fp.cuts.filter((k) => k.cast_id && !k.clip_url && !fActive(k)).length : 0;
    if (n) n.textContent = ready ? `남은 ${left}컷 · ${ready}컷은 바로` : `남은 ${left}컷`;
  }
  const left = fp ? fp.cuts.filter((c) => !c.clip_url).length : 0;
  if (!pf || fp.cuts.some(fActive) || (!left && pf.enabled)) { box.hidden = true; return; }  // 다 만든 영상엔 안 보여 줌
  if (fp.locked) { box.hidden = true; return; }  // 2026-10-20: 미리 만들기 상태 칸도 따라하는 사람 화면에서는 뺐다 (미리 만들기는 그대로 돈다)
  const step = (name, v, cur) => {
    if (!v) return "";
    const [i, n] = v; const done = i >= n;
    return `<span class="f-pf-step ${done ? "done" : ""}">${done ? "" : "…"} ${name} ${Math.min(i, n)}/${n}${cur && !done ? ` (${cur}번 컷)` : ""}</span>`;
  };
  let head;
  if (!pf.enabled) head = "미리 만들기 꺼짐";
  else if (pf.state === "waiting") head = "곧 미리 만들기 시작 (고르는 중이면 잠깐 기다려요)";
  else if (pf.state === "paused") head = "지금 하시는 작업이 먼저예요 — 끝나면 이어서 미리 만들어요";  else if (pf.state === "done") head = left ? `미리 준비 끝 — ${ready}/${left}컷은 만들기를 누르면 바로 나와요` : "미리 준비 끝";
  else if (pf.state === "error") head = "미리 만들기를 하다 멈췄어요 (만들기를 누르면 그때 만들어요)";
  else head = `<span class="spinner"></span> 고르는 동안 미리 만드는 중`;
  box.className = `f-prefetch ${pf.state === "paused" ? "paused" : ""}`;
  box.innerHTML = `<b>${head}</b>
    <span class="f-pf-steps">${step("인물 사진", pf.stills)}${step("목소리", pf.voices)}${step("영상", pf.clips, pf.current)}</span>
    <span class="f-pf-note">바꾸면 그 부분만 다시 만들어요 · 컴퓨터가 쉬는 동안만 써요</span>
    <button type="button" class="btn btn-sm" id="f-pf-toggle">${pf.enabled ? "미리 만들기 끄기" : "미리 만들기 켜기"}</button>`;
  box.hidden = false;
  $("f-pf-toggle").addEventListener("click", async () => {
    try { const r = await postJSON(`/api/follow/${fp.id}/prefetch`, { on: !pf.enabled }); fp.prefetch = r.prefetch; } catch (e) { toast(fEsc(e.message), "bad"); }
    fRenderPrefetch(); fEnsurePrefetchPoll();
  });
}

// 로 정리하는 칸에 쓰기 시작하면 잠깐 미리 만들기가 새 영상을 시작하지 않게 한다: 그래픽카드가 비어 있어야
// AI 정리가 몇 초에 끝난다 (영상 만드는 중이면 CPU로 50초쯤). 쓰는 동안 20초마다 다시 알림.
let fHoldSent = 0;
function fHoldPrefetch() {
  if (!fp || Date.now() - fHoldSent < 15000) return;
  fHoldSent = Date.now();
  postJSON(`/api/follow/${fp.id}/prefetch/hold`, {}).catch(() => {});
}
document.addEventListener("focusin", (e) => { if (["f-bg-text", "f-action", "f-prompt-ko-in", "f-prompt"].includes(e.target.id)) fHoldPrefetch(); });
document.addEventListener("input", (e) => { if (["f-bg-text", "f-action", "f-prompt-ko-in", "f-prompt"].includes(e.target.id)) fHoldPrefetch(); });

// 화면은 끌지 않고 ▲ ▼ 를 눌러서 넘긴다 (2026-10-16 사용자 요청). 사진도 끌려가지 않게 막는다.
(function fPageNav() {
  const up = $("f-page-up"), down = $("f-page-down");
  if (!up || !down) return;
  const step = () => Math.max(window.innerHeight * 0.75, 200);
  up.addEventListener("click", () => window.scrollBy({ top: -step(), behavior: "smooth" }));
  down.addEventListener("click", () => window.scrollBy({ top: step(), behavior: "smooth" }));
  const sync = () => {
    const se = document.scrollingElement || document.documentElement;
    up.disabled = window.scrollY <= 2;
    down.disabled = window.scrollY + window.innerHeight >= se.scrollHeight - 2;
  };
  window.addEventListener("scroll", sync, { passive: true });
  window.addEventListener("resize", sync);
  new ResizeObserver(sync).observe(document.body);
  sync();
  // 사진·링크·글자를 끌어 옮기는 것도 막는다 (입력칸 안은 그대로)
  $("follow").addEventListener("dragstart", (e) => { if (!e.target.closest || !e.target.closest("input, textarea")) e.preventDefault(); });
})();

// 터치 화면 시연: 누른 채로 끌어 올리고 내리면 화면이 손을 따라 움직인다. 손가락은 브라우저가 원래 해 주지만,
// 마우스와 손가락을 마우스로 보내는 터치 모니터는 끌어도 그대로였다. 조금이라도 끌었으면 그 클릭은 버튼을 누르지 않는다.
(() => {
  let drag = null;
  const scroller = (el) => {
    for (; el && el !== document.body; el = el.parentElement) {
      const oy = getComputedStyle(el).overflowY;
      if ((oy === "auto" || oy === "scroll") && el.scrollHeight > el.clientHeight + 2) return el;
    }
    return document.scrollingElement || document.documentElement;
  };
  document.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "touch" || e.button !== 0 || !e.target.closest) return;
    if (!e.target.closest("#follow, [id^='f-']")) return;
    if (e.target.closest("input, textarea, select, [contenteditable], video, audio")) return;
    const box = scroller(e.target);
    drag = { id: e.pointerId, y: e.clientY, box, top: box.scrollTop, moved: false };
  });
  window.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dy = e.clientY - drag.y;
    if (!drag.moved && Math.abs(dy) < 8) return;
    drag.moved = true;
    drag.box.scrollTop = drag.top - dy;
  });
  window.addEventListener("pointerup", () => {
    if (drag && drag.moved) {
      const swallow = (ev) => { ev.preventDefault(); ev.stopPropagation(); };
      window.addEventListener("click", swallow, { capture: true, once: true });
      setTimeout(() => window.removeEventListener("click", swallow, true), 0);
    }
    drag = null;
  });
  window.addEventListener("pointercancel", () => { drag = null; });
})();

// 미리 만드는 동안 5초마다 상태만 새로 받아 온다 (입력 중인 칸은 건드리지 않음)
function fEnsurePrefetchPoll() {
  const going = fp && fp.prefetch && fp.prefetch.enabled && !["done", "error", "off", undefined].includes(fp.prefetch.state);
  if (going && !fPfPoll) {
    fPfPoll = setInterval(async () => {
      if (!fp || $("follow").hidden || fPoll) return;
      const myId = fp.id;
      let nf; try { nf = await getJSON(`/api/follow/${myId}`); } catch (e) { fGone(e, myId); return; }
      if (!fp || fp.id !== myId || nf.id !== myId) return;
      // 다른 곳에서(다른 탭, 서버 재시작 후 이어 만들기) 만들기가 시작됐으면 이 화면도 진행 막대로 따라간다
      if (nf.cuts.some(fActive) && !fp.cuts.some(fActive)) { fp = nf; fRenderAll(); fEnsurePoll(); return; }
      const was = (fp.prefetch && fp.prefetch.ready_cuts || []).length;
      const stillsKey = (x) => x.cast.map((m) => m.still_url || "").join("|") + (x.prefetch && x.prefetch.state === "stills");
      const castChanged = stillsKey(nf) !== stillsKey(fp);
      fp.prefetch = nf.prefetch; fp.estimate = nf.estimate; fp.speed_warn = nf.speed_warn;
      // 인물 사진이 다 그려지면 등장인물 카드에 바로 보여 준다 (고르는 중인 칸이 있으면 건드리지 않음)
      if (castChanged && !$("f-cast").contains(document.activeElement)) { fp.cast = nf.cast; fRenderCast(); }
      fp.cuts.forEach((c) => { const n = nf.cuts.find((x) => x.id === c.id); if (n) { c.spoken_line = n.spoken_line; } });
      fRenderStrip(); fRenderPrefetch();
      if ($("f-cut-badge") && fp.cuts[fCutIdx]) $("f-cut-badge").innerHTML = fStatusBadge(fp.cuts[fCutIdx]);
      if ((nf.prefetch && nf.prefetch.ready_cuts || []).length > was && nf.prefetch.state === "done") toast("미리 준비 끝 — 만들기를 누르면 바로 나와요", "info", 6000);
      if (!nf.prefetch || ["done", "error", "off"].includes(nf.prefetch.state) || !nf.prefetch.enabled) { clearInterval(fPfPoll); fPfPoll = null; }
    }, 5000);
  }
}

// 가로 한 줄 목록(챕터 줄, 저장된 배경)은 끌지 않고 ◀ ▶ 를 눌러 넘긴다 (2026-10-16).
// 고른 항목(activeSel)이 바뀌었을 때만 화면 밖이면 보이게 맞춘다 (5초마다 다시 그려도 넘겨 둔 자리는 그대로).
function fArrowScroll(row, left, right, activeSel) {
  if (!row || !left || !right) return;
  const arrows = () => {
    const max = row.scrollWidth - row.clientWidth;
    left.disabled = row.scrollLeft <= 2;
    right.disabled = row.scrollLeft >= max - 2;
  };
  const page = (dir) => row.scrollBy({ left: dir * Math.max(row.clientWidth * 0.8, 200), behavior: "smooth" });
  left.onclick = () => page(-1);
  right.onclick = () => page(1);
  row.onscroll = arrows;
  if (!row.clientWidth) return;  // 안 보이는 단계: 보일 때 다시 그리면서 맞춘다
  const act = activeSel && row.querySelector(activeSel);
  const key =act ? (act.dataset.i || act.dataset.id || "") : "";
  const changed = row.dataset.lastActive !== key;
  row.dataset.lastActive = key;
  if (act && changed && (act.offsetLeft < row.scrollLeft || act.offsetLeft + act.offsetWidth > row.scrollLeft + row.clientWidth)) {
    row.scrollLeft = act.offsetLeft - (row.clientWidth - act.offsetWidth) / 2;
  }
  requestAnimationFrame(arrows);
}

function fRenderStrip() {
  if (!fp || !fp.cuts) return;
  const canFinal = fCanEnterStep4();
  const castLabel = (id) => (fp.cast.find((m) => m.id === id) || {}).label || "?";
  const doneCuts = fp.cuts.filter(fCutDone).length;

  if ($("f-chapter-cur-badge")) $("f-chapter-cur-badge").textContent = `챕터 ${fCutIdx + 1} / ${fp.cuts.length}`;
  if ($("f-chapter-cur-desc")) {
    const curCut = fp.cuts[fCutIdx];
    const statusText = curCut && fCutDone(curCut) ? "✓ 완성됨" : (curCut && fActive(curCut) ? "렌더 중" : "제작 대기");
    $("f-chapter-cur-desc").textContent = `${fCutIdx + 1}번 컷 (${curCut ? fSec(curCut.duration) : ""} · ${statusText})`;
  }
  if ($("f-chapter-stat")) {
    $("f-chapter-stat").innerHTML = `완성된 컷: <b>${doneCuts} / ${fp.cuts.length}</b> ${canFinal ? "합성 준비 완료" : "합성 잠김"}`;
  }

  // 2026-10-20 시안: "컷 N" 배지 · 준비된 컷은 초록 · 만든 컷은 ✓ · 시간 (역할 글자와 맨 끝 "합성 대기" 칸은 뺌)
  void castLabel;
  $("f-strip").innerHTML = fp.cuts.map((c, i) => `
    <button class="f-thumb ${i === fCutIdx ? "active" : ""} s-${c.clip_url ? "done" : c.status}" data-i="${i}" title="${i + 1}번 컷 (${c.start_sec.toFixed(1)}–${c.end_sec.toFixed(1)}초)">
      <img src="${c.ref_thumb_url}" draggable="false" />
      <span class="f-thumb-num">컷 ${i + 1}</span>
      <span class="f-thumb-time">${c.start_sec.toFixed(1)} – ${c.end_sec.toFixed(1)}s</span>
      ${c.clip_url ? `<span class="f-thumb-state done" title="만든 컷">✓</span>` : ""}
    </button>`).join("");

  const pick = (i) => {
    if (i < 0 || i >= fp.cuts.length) return;
    fCutIdx = i;
    if (fCurrentStep === 4) {
      fSetStep(1);
    } else {
      fUpdateStepperUI();
      if (fCurrentStep === 1) fRenderBgPanel();  // 미리보기·추천 배경이 고른 컷을 따라가게
    }
    fRenderStrip();
    fRenderEditor();
  };
  $("f-strip").querySelectorAll(".f-thumb[data-i]").forEach((b) => b.addEventListener("click", () => pick(+b.dataset.i)));
  if ($("f-cut-prev")) $("f-cut-prev").onclick = () => pick(fCutIdx - 1);
  if ($("f-cut-next")) $("f-cut-next").onclick = () => pick(fCutIdx + 1);

  fArrowScroll($("f-strip"), $("f-strip-left"), $("f-strip-right"), ".f-thumb.active");

  if ($("f-strip-final-btn")) {
    $("f-strip-final-btn").addEventListener("click", () => {
      if (!fCanEnterStep4()) {
        const remaining = fp.cuts.length - doneCuts;
        toast(`마지막 컷(${fp.cuts.length}번 챕터)까지 모두 제작해야 최종 합성을 진행할 수 있습니다. (남은 컷: ${remaining}개)`, "bad", 4500);
        return;
      }
      fSetStep(4);
    });
  }
  if (typeof fUpdateRightHistoryButton === "function") fUpdateRightHistoryButton();
}

// ---------------------------------------------------------------- 3단계 (따라하는 사람 화면, 2026-10-20 사용자 시안)
// 가운데: 큰 영상(원본 컷 / AI 영상) + 대사 + 누구를 보고 말하나요 · 오른쪽: 설정 탭(동작·구도·카메라·인원) + 추가 옵션 +
// 적용하고 만들기 · 아래: 이전 컷 / 한번에 만들기 / 다음 컷. 관리자 화면은 예전 편집기 그대로.
const fPlayerView = new Map();   // cut id -> "ref" | "ai"
let fSideTab = "motion";
let fMoreOpen = false;           // 추가 옵션 창: 고르는 동안 화면이 다시 그려져도 열린 채로

async function fMakeCut(c, advance) {
  const cutUrl = `/api/follow/${fp.id}/cuts/${c.id}`;
  const btn = $("f-render");
  if (btn) btn.disabled = true;
  const idx = fp.cuts.findIndex((x) => x.id === c.id);
  try {
    if (fPending.length) {
      toast("고른 내용을 먼저 저장하고 바로 만들어요", "info", 3000);
      await Promise.allSettled([...fPending]);
    }
    const health = await getJSON("/api/follow/progress").catch(() => ({ comfyui: true }));
    if (!health.comfyui) throw new Error("영상 프로그램(ComfyUI)이 꺼져 있습니다. ComfyUI를 켜고 다시 눌러 주세요.");
    await postJSON(`${cutUrl}/render`, {});
    toast(`컷 ${idx + 1} 만들기 시작`, "info", 3000);
    fp = await getJSON(`/api/follow/${fp.id}`);
    const last = advance && idx === fp.cuts.length - 1;
    if (advance && !last) {
      fCutIdx = idx + 1;
      fGoToCutStep(`컷 ${idx + 1} 만드는 중 — `);
    }
    fRenderStrip(); fRenderEditor(); fEnsurePoll();
    if (last) {
      fAutoAssemble = fp.id;
      fSetStep(4);
      fRenderFinal();
      toast("마지막 컷 제작을 시작했습니다. 다 되면 자동으로 최종 영상을 합쳐요.", "ok", 6000);
      // 따라하는 사람: 설문 → "AI가 다 자동으로 해주는 중입니다" (follow_flow.js) / 관리자: 이전 영상 보기 창
      if (fp.locked) fFlowAiAuto(); else fShowPreviousVideosPrompt();
    }
  } catch (e) { toast(fEsc(e.message), "bad"); fRenderEditor(); }
}

function fRenderViewerEditor(c) {
  const member = fp.cast.find((m) => m.id === c.cast_id);
  const rec = (kind, key) => (c.recommended && (c.recommended[kind] || "") === key ? " ⭐" : "");
  const lineLen = (c.line || "").length;
  const origLine = c.recommended && "line" in c.recommended ? (c.recommended.line || "") : null;
  const busy = fActive(c);
  const makeAllLeft = fp.cuts.filter((k) => k.cast_id && !k.clip_url && !fActive(k)).length;
  const hasAi = !!(c.clip_url || busy || c.ready_clip_url || c.status === "error");
  if (!fPlayerView.has(c.id)) fPlayerView.set(c.id, hasAi ? "ai" : "ref");
  const view = fPlayerView.get(c.id);
  const chips = (opts, field, cur) => opts.map((t) => `<button type="button" class="f-opt-btn ${cur === t.key ? "active" : ""}" data-${field}="${t.key}">${fEsc(t.label)}${rec(field, t.key)}</button>`).join("");

  // 2026-11-02 사용자: 오른쪽 설정 탭(동작·구도·카메라·인원) 대신 질문 카드 -- 하나씩 묻고, 고르면 다음 질문 (follow_flow.js).
  // 왼쪽은 예시 영상 (이 컷의 원본 장면, 고른 동작의 예시), 시선은 질문 카드의 마지막 질문으로 옮김
  $("f-editor").innerHTML = `
    <div class="f-ed3">
      <div class="f-ed3-main f-card">
        <div class="f-ed3-player-head">
          <div class="f-seg">
            <button type="button" class="${view === "ref" ? "active" : ""}" data-view="ref">예시 영상</button>
            <button type="button" class="${view === "ai" ? "active" : ""}" data-view="ai">AI 영상</button>
          </div>
          <span id="f-cut-badge">${fStatusBadge(c)}</span>
          <span class="f-ed3-meta">원본 ${c.start_sec.toFixed(1)}–${c.end_sec.toFixed(1)}초 · ${fSec(c.duration)}${member ? ` · ${fEsc(member.label)}역 ${fEsc(member.character_name || "")}` : ""}</span>
        </div>
        <div class="f-ed3-player f-ed3-player-tall" id="f-ai-slot">
          ${view === "ref" ? fQuizExampleHtml(c) : `${fAiSlot(c)}<span class="f-ed3-badge">컷 ${fCutIdx + 1}</span>`}
        </div>
        ${c.error_message ? `<div class="warn-note">실패 이유: ${fEsc(c.error_message)}</div>` : ""}
        ${member ? "" : `<div class="warn-note">이 컷에 나오는 사람을 2단계에서 먼저 골라 주세요.</div>`}
        <div class="f-ed3-line">
          <div class="f-ed3-line-head"><span class="f-label">대사${fHelp("이 컷에서 말할 대사예요. 원본 컷 길이에 맞는 글자 수까지 쓸 수 있고, 비우면 말 없는 리액션 컷이 돼요.")}</span>
            ${origLine != null && origLine !== (c.line || "") ? `<button type="button" class="btn btn-sm" id="f-line-orig">⭐ 추천 대사로 되돌리기</button>` : ""}
            <span class="f-ed3-count ${lineLen > c.line_limit ? "over" : ""}">${lineLen}/${c.line_limit}자</span></div>
          <input type="text" id="f-line" value="${fEsc(c.line)}" placeholder="이 컷에서 할 말을 적어 주세요 (비우면 말 없는 컷)" />
          ${c.spoken_line && c.spoken_line !== c.line ? `<div class="f-spoken">실제로 말할 때: <q>${fEsc(c.spoken_line)}</q></div>` : ""}
        </div>
      </div>

      <div class="f-ed3-side f-card f-quiz">
        ${fQuizHtml(c, member, busy)}
        <div class="f-more-modal" id="f-more-modal" ${fMoreOpen ? "" : "hidden"}>
          <div class="f-more-box" role="dialog" aria-label="말투 · 속도">
            <div class="f-more-head"><b>말투 · 속도</b><span>컷 ${fCutIdx + 1}</span>
              <button type="button" class="btn f-more-close" id="f-more-close">닫기</button></div>
            <div class="f-side-label">말투 (목소리 + 표정)${fHelp("고르면 목소리 느낌과 얼굴 표정이 함께 바뀌어요.")}</div>
            <div class="f-opt-grid">${chips(fp.tone_options || [], "tone", c.tone || "")}</div>
            <div class="f-side-label">만드는 속도</div>
            <label class="f-more-check"><input type="checkbox" id="f-fast-side" ${fp.fast_preview ? "checked" : ""} /> 빠른 렌더 (컷당 약 35초)</label>
          </div>
        </div>
      </div>
    </div>
    <div class="f-ed3-nav">
      <button type="button" class="btn f-ed3-navbtn" id="f-prev" ${fCutIdx === 0 ? "disabled" : ""}>← 이전 컷</button>
      <div class="f-ed3-nav-mid">
        ${fHelp("남은 질문은 AI가 알아서 정하고 남은 컷을 전부 만들어요. 기다리는 동안 짧은 설문에 답하고, 이전에 만든 영상을 보면서 기다려요.")}
        <button type="button" class="btn f-make-all" id="f-ai-auto">AI한테 알아서 맡기기 <span class="f-make-all-n">${makeAllLeft ? `남은 ${makeAllLeft}컷 자동으로` : "완성 영상 기다리기"}</span></button>
      </div>
      <button type="button" class="btn f-ed3-navbtn" id="f-next" ${fCutIdx >= fp.cuts.length - 1 ? "disabled" : ""}>다음 컷 →</button>
    </div>`;

  const cutUrl = `/api/follow/${fp.id}/cuts/${c.id}`;
  const patch = async (body) => {
    try { fp = await patchJSON(cutUrl, body); } catch (e) { fSaveError(e); }
    fRenderStrip(); fRenderEditor(); fRenderPrefetch(); fEnsurePrefetchPoll();
  };
  const ed = $("f-editor");
  ed.querySelectorAll("[data-view]").forEach((b) => b.addEventListener("click", () => { fPlayerView.set(c.id, b.dataset.view); fRenderEditor(); }));
  ed.querySelectorAll("[data-tone]").forEach((b) => b.addEventListener("click", () => patch({ tone: b.dataset.tone })));
  ed.querySelectorAll("[data-sample-cut]").forEach((b) => b.addEventListener("click", () => { fSampleCutId = +b.dataset.sampleCut; fRenderEditor(); }));
  $("f-line").addEventListener("change", (e) => fTrack(patch({ line: e.target.value.trim() })));
  if ($("f-line-orig")) $("f-line-orig").addEventListener("click", () => patch({ line: origLine }));
  if ($("f-fast-side")) $("f-fast-side").addEventListener("change", (e) => fPatchProject({ fast_preview: e.target.checked }));
  $("f-more-open").addEventListener("click", () => { fMoreOpen = true; $("f-more-modal").hidden = false; });
  const closeMore = () => { fMoreOpen = false; $("f-more-modal").hidden = true; };
  $("f-more-close").addEventListener("click", closeMore);
  $("f-more-modal").addEventListener("click", (e) => { if (e.target === e.currentTarget) closeMore(); });
  const go = (i) => { if (i >= 0 && i < fp.cuts.length) { fCutIdx = i; fUpdateStepperUI(); fRenderStrip(); fRenderEditor(); } };
  $("f-prev").addEventListener("click", () => go(fCutIdx - 1));
  $("f-next").addEventListener("click", () => go(fCutIdx + 1));
  if ($("f-adopt-ready")) $("f-adopt-ready").addEventListener("click", () => fAdoptReady(c.id));
  if ($("f-slot-adopt-btn")) $("f-slot-adopt-btn").addEventListener("click", () => fAdoptReady(c.id));
  $("f-ai-auto").addEventListener("click", (e) => { e.currentTarget.disabled = true; fFlowAiAuto(); });
  fQuizBind(c);
  if (busy && view === "ai") fStartTick(c);
  // 추가 옵션 창은 body 바로 아래로 옮긴다: 움직이는(애니메이션) 부모 안에서는 화면 가운데에 안 떴다
  document.querySelectorAll("body > .f-more-modal").forEach((m) => m.remove());
  document.body.appendChild($("f-more-modal"));
}

function fRenderEditor() {
  const c = fp.cuts[fCutIdx];
  if (!c) { $("f-editor").innerHTML = ""; return; }
  if (typeof fUpdateRightHistoryButton === "function") fUpdateRightHistoryButton();
  if ($("f-step-3")) $("f-step-3").classList.toggle("f-viewer", !!fp.locked);
  if (fp.locked) { fRenderViewerEditor(c); return; }
  const member = fp.cast.find((m) => m.id === c.cast_id);
  // ⭐ marks the setting this video came tuned with (the admin's choice for this cut)
  const rec = (kind, key) => (c.recommended && (c.recommended[kind] || "") === key ? " ⭐" : "");
  const lineLen = (c.line || "").length;
  const origLine = c.recommended && "line" in c.recommended ? (c.recommended.line || "") : null;
  const partner = fPartner(fCutIdx);
  const isLast = (fCutIdx >= fp.cuts.length - 1);
  const curBg = (c && c.background) ? c.background : (fp.background || {});
  // 한번에 만들기: 사람이 정해졌고 아직 영상이 없고 만들고 있지도 않은 컷 수 (0이면 버튼을 안 보여 줌)
  const makeAllLeft = fp.cuts.filter((k) => k.cast_id && !k.clip_url && !fActive(k)).length;

  $("f-editor").innerHTML = `
    <div class="f-ed-head">
      <b>[챕터 ${fCutIdx + 1} / ${fp.cuts.length}] 컷 ${fCutIdx + 1}</b>
      <span class="mini-note">원본 ${c.start_sec.toFixed(2)}–${c.end_sec.toFixed(2)}초 (${fSec(c.duration)})</span>
      <span id="f-cut-badge">${fStatusBadge(c)}</span>
      <span class="f-ed-nav">
        <button class="btn btn-sm" id="f-prev" ${fCutIdx === 0 ? "disabled" : ""}>← 이전 컷</button>
        <button class="btn btn-sm" id="f-next" ${fCutIdx >= fp.cuts.length - 1 ? "disabled" : ""}>다음 컷 →</button>
      </span>
    </div>
    <div class="f-editor-grid">
      <!-- 왼쪽 컬럼: 영상 비교 + 렌더/네비게이션 + 대사/시선 + 인물/말투 -->
      <div class="f-editor-left">
        <div class="f-compare">
          <figure><figcaption>원본 컷</figcaption>
            <video src="${c.ref_clip_url}" controls loop playsinline></video></figure>
          <figure><figcaption>AI 컷 ${c.render_sec ? `<span class="mini-note">(${fTime(c.render_sec)} 소요${c.timing ? ` · 인물 ${c.timing.still}s + 음성 ${c.timing.voice}s + 영상 ${c.timing.video}s` : ""})</span>` : ""}</figcaption>
            <div id="f-ai-slot">${fAiSlot(c)}</div></figure>
        </div>

        <!-- 만들기 버튼은 화면 오른쪽 아래에 떠 있다 (2026-10-16): 스크롤하지 않아도 언제나 보임.
             아직 안 만든 컷은 "만들기" 하나 — 누르면 만들기 시작 + 바로 다음 컷 1단계로 (2026-10-18) -->
        <div class="f-make-fab">
          ${fHelp("만들기: 이 컷만 만들고 다음 컷으로 넘어가요. 한번에 만들기: 남은 컷을 전부 만들고, 다 되면 합쳐서 원본과 나란히 보는 비교 영상까지 보여 줘요. 10초 영상은 보통 13~15분 걸려요.")}
          <button class="btn ${isLast ? "btn-primary" : ""}" id="f-render-next" ${c.clip_url ? "" : "hidden"} ${member && !fActive(c) ? "" : "disabled"}>
            ${isLast ? "마지막 컷 만들고 최종 합성 →" : "만들고 다음 컷 →"}
          </button>
          <button class="btn ${isLast && c.clip_url ? "" : "btn-primary"} f-make-main" id="f-render" ${member && !fActive(c) ? "" : "disabled"}>
            ${c.clip_url ? "다시 만들기" : isLast ? "만들고 최종 합성 →" : "만들기 → 다음 컷"}
          </button>
          ${makeAllLeft ? `<button class="btn f-make-all" id="f-make-all" title="남은 컷을 전부 한 번에 만들고, 다 되면 합쳐서 원본 비교 영상까지 보여 줘요">
            한번에 만들기 <span class="f-make-all-n">남은 ${makeAllLeft}컷</span></button>` : ""}
        </div>
        ${(c.ready_clip_url && !c.clip_url) || (!isLast && c.clip_url) ? `<div class="btn-row f-editor-render-row">` : ""}
          ${c.ready_clip_url && !c.clip_url ? `
            <button type="button" class="btn btn-sm btn-info" id="f-view-ready" title="백그라운드에서 미리 완성된 영상을 확인합니다">
              미리 만들어 둔 거 보기
            </button>
            <button type="button" class="btn btn-sm btn-primary" id="f-adopt-ready" title="미리 만들어 둔 영상을 0초 만에 바로 채택합니다">
              ✓ 미리 만든 영상 바로 쓰기
            </button>
          ` : ""}
          ${!isLast && c.clip_url ? `<button class="btn btn-sm" id="f-jump-next-cut">다음 컷 1단계(배경)로 →</button>` : ""}
        ${(c.ready_clip_url && !c.clip_url) || (!isLast && c.clip_url) ? `</div>` : ""}

        ${c.error_message ? `<div class="warn-note">실패 이유: ${fEsc(c.error_message)}</div>` : ""}
        ${member ? "" : `<div class="warn-note">이 컷에 나오는 사람을 먼저 고르세요.</div>`}

        <div class="f-lineblock">
          <div class="f-field"><span class="f-label">대사${fHelp("이 컷에서 말할 대사예요. 원본 컷 길이에 맞는 글자 수까지 쓸 수 있고, 비우면 말 없는 리액션 컷이 돼요.")} <span class="mini-note ${lineLen > c.line_limit ? "over" : ""}">${lineLen}/${c.line_limit}자 · 원본 컷 길이</span></span>
            ${origLine != null ? `<div class="f-orig-line">⭐ 추천 대사: <q>${fEsc(origLine) || "(말 없음)"}</q>
              ${origLine !== (c.line || "") ? `<button class="btn btn-sm" id="f-line-orig">추천 대사로 되돌리기</button>` : ""}</div>` : ""}
            <input type="text" id="f-line" value="${fEsc(c.line)}" placeholder="바꾸고 싶은 대사를 적으세요 (비우면 말 없는 리액션 컷)" />
            ${c.spoken_line && c.spoken_line !== c.line ? `<div class="f-spoken">실제로 말할 때: <q>${fEsc(c.spoken_line)}</q></div>` : ""}
          </div>
        </div>

        <!-- 2026-10-20: 대사 카드 안에 같이 있어서 잘 안 보였다 -- 따로, 크고 굵게 -->
        <div class="f-look-block">
          <div class="f-look-title">누구를 보고 말하나요?${fHelp("말하는 사람이 바라볼 방향이에요. 대화 상대가 화면 어느 쪽에 있는지에 맞추면 자연스러워요.")}</div>
          <div class="f-look-row">
            <button class="chip f-look-chip ${c.look === "left" ? "active" : ""}" data-look="left">← 화면 왼쪽</button>
            <button class="chip f-look-chip ${c.look === "right" ? "active" : ""}" data-look="right">화면 오른쪽 →</button>
          </div>
          <div class="f-look-note">
            ${partner ? `상대: <b>${fEsc(partner)}</b>` : ""}
            ${c.recommended && c.recommended.look ? `<span>⭐ 추천: <b>${c.recommended.look === "left" ? "왼쪽" : "오른쪽"}</b></span>` : ""}
          </div>
        </div>

        <div class="f-cast-tone-block">
          <div class="f-field"><span class="f-label">이 컷에 나오는 사람${fHelp("2단계에서 이 역할에 넣은 사람이에요. 바꾸려면 2단계로 가세요.")}</span>
            ${fp.locked
              ? `<div>${member ? fEsc(member.label + (member.character_name ? " · " + member.character_name : "")) : "-"}</div>`
              : `<div class="chip-row">${fp.cast.map((m) => `<button class="chip ${m.id === c.cast_id ? "active" : ""}" data-cast="${m.id}">${fEsc(m.label)}${m.character_name ? " · " + fEsc(m.character_name) : ""}</button>`).join("")}</div>`}
          </div>
          <div class="f-field" style="margin-top:6px">
            <span class="f-label">말투 (목소리 + 표정)${fHelp("고르면 목소리 느낌과 얼굴 표정이 함께 바뀌어요.")}</span>
            <div class="chip-row">${(fp.tone_options || []).map((t) => `<button class="chip ${(c.tone || "") === t.key ? "active" : ""}" data-tone="${t.key}">${fEsc(t.label)}${rec("tone", t.key)}</button>`).join("")}</div>
          </div>
        </div>

        ${fTalkHtml()}
      </div>

      <!-- 오른쪽 컬럼: 프롬프트 정하기(행동/표정 + 검증된 동작 + 예시 + 상세옵션 + 프롬프트). 배경은 1단계에서만 정한다 (2026-10-18) -->
      <div class="f-editor-right">
        <!-- 2026-10-20: 따라하는 사람은 아래 동작 버튼만 누른다 (영어 행동 칸 · AI 정리 · AI 행동 추천 · 예시는 관리자만) -->
        <div class="f-action-block">
          <span class="f-label">행동 고르기${fHelp("버튼을 누르면 이 컷에서 할 몸짓이 정해져요. 검증된 동작은 테스트에서 잘 나온 것이에요. 클로즈업에서는 손이 안 보여서 손동작은 눌리지 않아요.")}</span>
          ${fp.locked ? "" : `<div class="f-action-row">
            <input type="text" id="f-action" value="${fEsc(c.action)}" placeholder="예: 놀라서 친구 쳐다봄 (한국어로 짧게 써도 OK)" />
            <button type="button" class="btn btn-sm btn-primary" id="f-action-refine">AI 정리</button>
            <button type="button" class="btn btn-sm" id="f-action-suggest" title="대사·말투·앞뒤 대사를 보고 AI가 이 컷의 몸짓·표정·시선을 정해서 넣어요">AI 행동 추천</button>
          </div>`}
          <div id="f-action-note" class="mini-note"></div>
        </div>

        <div class="f-motion-chips-wrap">
          <div class="mini-note" style="font-weight:700;margin-bottom:3px">검증된 동작 (누르면 바로 들어감):</div>
          <div class="f-motion-chips-grid">
            ${fMotionChips(c)}
          </div>
        </div>

        ${fp.locked ? "" : `<div class="f-ex-row" style="margin-top:4px">
          <span class="mini-note">예시:</span>
          ${["놀라서 친구 쳐다봄", "팔짱 끼고 한숨", "손으로 가리키며 웃음", "고개 갸웃하며 의심", "박수 치며 신남", "어깨 으쓱", "위를 올려다보며 감탄"].map((x) => `<button type="button" class="chip f-ex" data-act-ex="${x}">${x}</button>`).join("")}
        </div>`}

        <details class="f-opt-details">
          <summary class="mini-note" style="cursor:pointer;font-weight:700;margin:4px 0">구도 · 카메라 · 움직임 상세 옵션</summary>
          <div class="f-opt-grid">
            <div class="f-field"><span class="f-label">샷 크기</span>
              <div class="chip-row">${(fp.framing_options || []).map((t) => `<button class="chip ${(c.framing || "medium") === t.key ? "active" : ""}" data-framing="${t.key}">${fEsc(t.label)}${rec("framing", t.key)}</button>`).join("")}</div>
            </div>
            <div class="f-field"><span class="f-label">카메라 움직임</span>
              <div class="chip-row">${(fp.camera_options || []).map((t) => `<button class="chip ${(c.camera || "locked") === t.key ? "active" : ""}" data-camera="${t.key}">${fEsc(t.label)}${rec("camera", t.key)}</button>`).join("")}</div>
            </div>
            <div class="f-field"><span class="f-label">인물 움직임</span>
              <div class="chip-row">${(fp.motion_options || []).map((t) => `<button class="chip ${(c.motion || "") === t.key ? "active" : ""}" data-motion="${t.key}">${fEsc(t.label)}${rec("motion", t.key)}</button>`).join("")}</div>
            </div>
          </div>
        </details>

        <!-- 프롬프트는 관리자 화면에서만 보여 준다 (2026-10-20: 따라하는 사람에게는 필요 없음) -->
        ${fp.locked ? "" : `<div class="f-lesson">
          <div class="f-lesson-head">프롬프트 <button class="btn btn-sm" id="f-lesson-here">해설 보기</button></div>
          ${c.prompt_ko ? `<details class="f-prompt-ko-details"><summary>이 컷 프롬프트 한국어 뜻 보기 (클릭)</summary><div class="f-trans">${fEsc(c.prompt_ko)}</div></details>` : ""}
          <details class="prompt-box">
            <summary>프롬프트 자세히 쓰기 · 실제로 보내는 프롬프트 ${c.prompt_edited ? '<span class="badge warn">직접 수정함</span>' : '<span class="badge idle">자동</span>'}</summary>
            <div class="f-detail">
              <div class="f-detail-tip"><b>자세히 쓸수록 영상이 좋아져요.</b> AI는 적힌 것만 따라 해요.</div>
              <div class="f-detail-grid">
                ${[["face", "표정", "예: 눈이 커지며 놀랐다가 입꼬리가 올라가며 웃음"],
                   ["hands", "손·팔 몸짓", "예: 두 손을 번쩍 들었다 내림"],
                   ["gaze", "시선", "예: 선반을 올려다봤다가 오른쪽 친구를 봄"],
                   ["body", "몸 움직임", "예: 몸을 앞으로 살짝 기울임"],
                   ["camera", "카메라", "예: 천천히 얼굴 쪽으로 다가감 / 고정"],
                   ["mood", "분위기·빛", "예: 노을빛, 바람에 머리카락 날림"],
                   ["etc", "기타", "예: 뒤쪽에 사람들이 지나감"]].map(([k, l, ph]) =>
                  `<label class="f-detail-f"><span>${l}</span><input type="text" data-detail="${k}" placeholder="${ph}" /></label>`).join("")}
              </div>
              <button type="button" class="btn btn-primary" id="f-detail-make">이 내용으로 프롬프트 자세히 만들기</button>
            </div>
            <label class="f-label" style="margin:0 12px">또는 바라는 점만 조금 적으세요 <span class="f-ai-hint">AI(gemma)가 프롬프트를 고쳐 줘요</span>
              <textarea id="f-prompt-ko-in" rows="2" placeholder="예: 더 신나게, 손짓 크게 / 카메라 천천히 다가가기"></textarea></label>
            <div class="f-ex-row" style="margin:0 12px"><span class="mini-note">눌러 보기:</span>${["더 신나게, 손짓 크게", "카메라 천천히 다가가기", "슬프게 고개 숙였다가 친구 봄", "웃으면서 어깨 들썩", "놀라서 뒤로 살짝 물러남", "차분하게, 움직임 적게"].map((x) => `<button type="button" class="chip f-ex" data-pr-ex="${x}">${x}</button>`).join("")}</div>
            <div class="scene-foot" style="padding-top:0">
              <button class="btn btn-primary" id="f-prompt-refine">AI로 프롬프트 정리하기</button>
              <button class="btn btn-sm" id="f-prompt-ko2en">↓ 번역만 해서 아래에 넣기</button>
            </div>
            <div id="f-prompt-refined" class="f-refined" hidden></div>
            <textarea id="f-prompt">${fEsc(c.prompt)}</textarea>
            <div class="scene-foot">
              <button class="btn btn-sm" id="f-prompt-en">한국어로 쓴 부분 → 영어로 바꾸기</button>
              <button class="btn btn-sm" id="f-prompt-ko">이 프롬프트 한국어로 보기</button>
              <button class="btn btn-sm" id="f-prompt-save">수정한 프롬프트 저장</button>
              ${c.prompt_edited ? `<button class="btn btn-sm" id="f-prompt-reset">자동 프롬프트로 되돌리기</button>` : ""}
            </div>
            <details class="f-hist" id="f-hist"><summary>이 컷에 예전에 쓴 프롬프트</summary>
              <div id="f-hist-list" class="mini-note">불러오는 중…</div></details>
          </details>
        </div>`}
      </div>
    </div>`;

  const cutUrl = `/api/follow/${fp.id}/cuts/${c.id}`;
  const patch = async (body) => {
    try { fp = await patchJSON(cutUrl, body); } catch (e) { fSaveError(e); }
    fRenderStrip(); fRenderEditor(); fRenderPrefetch(); fEnsurePrefetchPoll();
  };
  const goPrev = () => { if (fCutIdx > 0) { fCutIdx--; fRenderStrip(); fRenderEditor(); } };
  const goNext = () => { if (fCutIdx < fp.cuts.length - 1) { fCutIdx++; fRenderStrip(); fRenderEditor(); } };
  if ($("f-prev")) $("f-prev").addEventListener("click", goPrev);
  if ($("f-next")) $("f-next").addEventListener("click", goNext);
  if ($("f-prev-btn")) $("f-prev-btn").addEventListener("click", goPrev);
  if ($("f-next-btn")) $("f-next-btn").addEventListener("click", goNext);
  if ($("f-jump-next-cut")) $("f-jump-next-cut").addEventListener("click", () => {
    if (fCutIdx < fp.cuts.length - 1) {
      fCutIdx++;
      // 배경은 3컷 묶음마다 한 번만 정한다: 묶음의 첫 컷일 때만 배경 단계(1)로, 나머지는 바로 컷 편집(3)으로
      fGoToCutStep();
      fRenderStrip();
      fRenderEditor();
    }
  });
  if ($("f-view-ready")) $("f-view-ready").addEventListener("click", () => {
    const v = $("f-ai-slot") ? $("f-ai-slot").querySelector("video") : null;
    if (v) {
      v.scrollIntoView({ behavior: "smooth", block: "nearest" });
      v.play();
      toast("미리 완성된 영상을 재생 중입니다. 마음에 들면 '바로 쓰기'를 눌러 확정하세요!", "info", 4000);
    }
  });
  if ($("f-adopt-ready")) $("f-adopt-ready").addEventListener("click", () => fAdoptReady(c.id));
  if ($("f-make-all")) $("f-make-all").addEventListener("click", (e) => {
    const b = $("f-render-all");
    if (!b || b.disabled) return;
    e.currentTarget.disabled = true;
    b.click();
    setTimeout(() => { if ($("f-progress") && !$("f-progress").hidden) $("f-progress").scrollIntoView({ block: "center" }); }, 1200);
  });
  if ($("f-slot-adopt-btn")) $("f-slot-adopt-btn").addEventListener("click", () => fAdoptReady(c.id));
  $("f-editor").querySelectorAll("[data-sample-cut]").forEach((b) => b.addEventListener("click", () => {
    fSampleCutId = +b.dataset.sampleCut;
    fRenderEditor();
  }));
  // 인물 배정만 관리자용, 나머지 연출 선택은 누구나
  $("f-editor").querySelectorAll("[data-cast]").forEach((b) => b.addEventListener("click", () => {
    const castId = +b.dataset.cast;
    const idx = fp.cast.findIndex((m) => m.id === castId);
    // 기본 시선: 첫 번째 인물은 오른쪽, 나머지는 왼쪽 상대를 봄 (컷을 이으면 서로 마주 보는 느낌)
    patch(c.cast_id ? { cast_id: castId } : { cast_id: castId, look: idx === 0 ? "right" : "left" });
  }));
  $("f-editor").querySelectorAll("[data-look]").forEach((b) => b.addEventListener("click", () => patch({ look: b.dataset.look })));
  $("f-line").addEventListener("change", (e) => fTrack(patch({ line: e.target.value.trim() })));
  if ($("f-line-orig")) $("f-line-orig").addEventListener("click", () => patch({ line: origLine }));
  $("f-editor").querySelectorAll("[data-talk]").forEach((b) => b.addEventListener("click", () => {
    fCutIdx = +b.dataset.talk; fRenderStrip(); fRenderEditor();
  }));
  $("f-editor").querySelectorAll("[data-tone]").forEach((b) => b.addEventListener("click", () => patch({ tone: b.dataset.tone })));
  $("f-editor").querySelectorAll("[data-motion]").forEach((b) => b.addEventListener("click", () => patch({ motion: b.dataset.motion })));
  $("f-editor").querySelectorAll("[data-framing]").forEach((b) => b.addEventListener("click", () => patch({ framing: b.dataset.framing })));
  $("f-editor").querySelectorAll("[data-camera]").forEach((b) => b.addEventListener("click", () => patch({ camera: b.dataset.camera })));
  if ($("f-lesson-here")) $("f-lesson-here").addEventListener("click", () => fShowLesson(c));
  // 행동: 대충 쓴 메모(한국어 그대로도 됨)를 영상용 영어 한 줄로 정리해서 저장
  const refineAction = async (text) => {
    const btn = $("f-action-refine"); const inp = $("f-action");
    // 영문으로 이미 작성된 경우: 20초 넘게 걸리는 AI 모델 호출/GPU 락 대기 없이 즉시 정리 적용
    if (!/[가-힣]/.test(text)) {
      let clean = text.trim().replace(/\.$/, "").replace(/^(she|he|they|the (man|woman|person))\s+/i, "");
      await patch({ action: clean });
      if ($("f-action-note")) $("f-action-note").innerHTML = `영문 동작 바로 적용: <b>${fEsc(clean)}</b>`;
      toast(`영문 동작 즉시 적용됨: ${fEsc(clean)}`, "ok", 3000);
      if (btn) btn.disabled = false;
      if (inp) inp.disabled = false;
      return;
    }
    if (btn) btn.disabled = true;
    if (inp) inp.disabled = true;
    const t0 = Date.now();
    const tick = setInterval(() => { $("f-action-note").innerHTML = `<span class="spinner"></span> AI가 정리하는 중… ${fTime((Date.now() - t0) / 1000)}`; }, 500);
    try {
      const r = await postJSON(`/api/follow/${fp.id}/refine`, { kind: "action", text, cut_id: c.id });
      clearInterval(tick);
      toast(`정리했어요 (${fTime((Date.now() - t0) / 1000)}): ${fEsc(r.en)}<br><span class="mini-note">뜻: ${fEsc(r.ko)}</span>` +
        (r.warn ? `<br>${fEsc(r.warn)}` : ""), r.warn ? "bad" : "info", r.warn ? 12000 : 8000);
      await patch({ action: r.en });
      if ($("f-action-note")) $("f-action-note").innerHTML = `뜻: ${fEsc(r.ko)}` + (r.warn ? ` <span class="warn-note">${fEsc(r.warn)}</span>` : "");
      if (btn) btn.disabled = false;
      if (inp) inp.disabled = false;
    } catch (e) {
      clearInterval(tick);
      if (/[가-힣]/.test(text)) {
        toast(`${fEsc(e.message)} — 빠른 번역으로 넣을게요`, "bad", 6000);
        try {
          const tr = await postJSON("/api/translate", { text, target: "en" });
          await patch({ action: tr.text.trim() });
          if ($("f-action-note")) $("f-action-note").innerHTML = `뜻 그대로 번역: <b>${fEsc(tr.text.trim())}</b>`;
        } catch (e2) { fSaveError(e2); }
      } else {
        toast(fEsc(e.message), "bad");
      }
      if (btn) btn.disabled = false;
      if (inp) inp.disabled = false;
    }
  };
  // 한국어로 쓴 행동은 "뜻 그대로 번역"만 한다 (2026-10-07 사용자: 쓴 내용이 AI 정리로 딴 문장이 됐음).
  // 다시 쓰기(AI로 정리)는 그 버튼을 눌렀을 때만.
  const translateAction = async (text) => {
    const inp = $("f-action");
    if (inp) inp.disabled = true;
    const t0 = Date.now();
    const tick = setInterval(() => { if ($("f-action-note")) $("f-action-note").innerHTML = `<span class="spinner"></span> 쓴 그대로 영어로 옮기는 중… ${fTime((Date.now() - t0) / 1000)}`; }, 500);
    try {
      const r = await postJSON("/api/translate", { text, target: "en" });
      clearInterval(tick);
      await patch({ action: r.text.trim() });
      if ($("f-action-note")) $("f-action-note").innerHTML = `쓴 내용: ${fEsc(text)} → <b>${fEsc(r.text.trim())}</b> <span class="mini-note">(뜻 그대로 번역, ${fTime((Date.now() - t0) / 1000)})</span>`;
    } catch (e) { clearInterval(tick); fSaveError(e); if (inp) inp.disabled = false; }
  };
  if ($("f-action")) $("f-action").addEventListener("change", (e) => {
    const text = e.target.value.trim();
    fTrack(/[가-힣]/.test(text) ? translateAction(text) : patch({ action: text }));
  });
  $("f-editor").querySelectorAll("[data-mlib]").forEach((b) => b.addEventListener("click", async () => {
    const m = fMotions.find((x) => x.key === b.dataset.mlib);
    if (!m) return;
    if ($("f-action")) $("f-action").value = m.action_en;
    await patch({ action: m.action_en });
    if ($("f-action-note")) $("f-action-note").innerHTML = `${m.verified ? "" : ""} '${fEsc(m.label)}' 넣었어요 — 매번 같은 문장이라 결과가 일정해요${m.verified ? " (테스트에서 움직임이 잘 나온 문장)" : ""}`;
    toast(`${m.verified ? "" : ""} '${fEsc(m.label)}' 동작 적용`, "ok", 3000);
  }));
  if ($("f-hist")) $("f-hist").addEventListener("toggle", () => { if ($("f-hist").open) fLoadPromptHistory(c); });
  $("f-editor").querySelectorAll("[data-act-ex]").forEach((b) => b.addEventListener("click", () => {
    $("f-action").value = b.dataset.actEx; refineAction(b.dataset.actEx);
  }));
  if ($("f-detail-make")) $("f-detail-make").addEventListener("click", () => {
    const parts = [...$("f-editor").querySelectorAll("[data-detail]")]
      .map((i) => [i.closest("label").querySelector("span").textContent, i.value.trim()]).filter(([, v]) => v);
    if (!parts.length) { toast("칸 하나라도 적어 주세요 — 예시처럼 짧게 써도 돼요", "bad", 4000); return; }
    $("f-prompt-ko-in").value = parts.map(([l, v]) => `${l}: ${v}`).join(" / ");
    $("f-prompt-refine").click();
  });
  $("f-editor").querySelectorAll("[data-pr-ex]").forEach((b) => b.addEventListener("click", () => {
    $("f-prompt-ko-in").value = b.dataset.prEx; $("f-prompt-refine").click();
  }));
  if ($("f-action-suggest")) $("f-action-suggest").addEventListener("click", async (e) => {
    const btn = e.target; btn.disabled = true;
    const t0 = Date.now();
    const tick = setInterval(() => { $("f-action-note").innerHTML = `<span class="spinner"></span> AI가 대사·말투를 보고 행동을 정하는 중… ${fTime((Date.now() - t0) / 1000)}`; }, 500);
    try {
      const r = await postJSON(`/api/follow/${fp.id}/refine`, { kind: "suggest", text: "", cut_id: c.id });
      clearInterval(tick);
      await patch({ action: r.en });
      if ($("f-action-note")) $("f-action-note").innerHTML = `AI가 정했어요: ${fEsc(r.ko)} <span class="mini-note">(프롬프트 action 줄에 들어갔어요)</span>`;
      toast(`AI가 행동을 정했어요: ${fEsc(r.ko)}`, "ok", 3500);
    } catch (err) { clearInterval(tick); toast(fEsc(err.message), "bad"); btn.disabled = false; $("f-action-note").textContent = ""; }
  });
  if ($("f-action-refine")) $("f-action-refine").addEventListener("click", () => {
    const text = $("f-action").value.trim();
    if (!text) { toast("어떤 행동인지 먼저 대충 적어 주세요 (예: 놀라서 친구 쳐다봄)", "bad", 4000); return; }
    refineAction(text);
  });
  if ($("f-prompt-save")) $("f-prompt-save").addEventListener("click", () => patch({ ltx_prompt: $("f-prompt").value }));
  if ($("f-prompt-en")) $("f-prompt-en").addEventListener("click", async (e) => {
    const box = $("f-prompt");
    e.target.disabled = true; e.target.textContent = "영어로 바꾸는 중…";
    try {
      const r = await postJSON("/api/translate", { text: box.value, target: "en" });
      box.value = r.text;
      toast("영어로 바꿨습니다 — 확인 후 '수정한 프롬프트 저장'을 누르세요", "info");
    } catch (err) { toast(fEsc(err.message), "bad"); }
    e.target.disabled = false; e.target.textContent = "한국어로 쓴 부분 → 영어로 바꾸기";
  });
  if ($("f-prompt-ko")) $("f-prompt-ko").addEventListener("click", () => trOpen($("f-prompt").value, "ko", true));
  if ($("f-prompt-refine")) $("f-prompt-refine").addEventListener("click", async (e) => {
    const note = $("f-prompt-ko-in").value.trim();
    if (!note) { toast("바라는 점을 위 칸에 대충 적어 주세요 (예: 카메라 천천히 다가가고 더 신나게)", "bad", 5000); return; }
    const btn = e.target; btn.disabled = true;
    const t0 = Date.now();
    const tick = setInterval(() => { btn.textContent = `AI가 정리하는 중… ${fTime((Date.now() - t0) / 1000)}`; }, 500);
    try {
      const r = await postJSON(`/api/follow/${fp.id}/refine`, { kind: "prompt", text: note, cut_id: c.id });
      $("f-prompt").value = r.prompt;
      const box = $("f-prompt-refined");
      box.innerHTML = `<b>정리했어요 (${fTime((Date.now() - t0) / 1000)})</b> — ${fEsc(r.ko || "")}` +
        (r.warn ? `<div class="warn-note">${fEsc(r.warn)}</div>` : "") +
        `<br><span class="mini-note">아래 프롬프트를 확인하고 "수정한 프롬프트 저장"을 누르면 이 컷에 들어가요</span>`;
      box.hidden = false;
    } catch (err) { toast(fEsc(err.message), "bad", 8000); }
    clearInterval(tick); btn.disabled = false; btn.textContent = "AI로 프롬프트 정리하기";
  });
  if ($("f-prompt-ko2en")) $("f-prompt-ko2en").addEventListener("click", async (e) => {
    const ko = $("f-prompt-ko-in").value.trim();
    if (!ko) { toast("한국어로 먼저 적어 주세요", "bad", 3000); return; }
    e.target.disabled = true; e.target.textContent = "바꾸는 중…";
    try {
      const r = await postJSON("/api/translate", { text: ko, target: "en" });
      $("f-prompt").value = r.text;
      toast("영어로 바꿨어요 — '수정한 프롬프트 저장'을 누르면 적용됩니다", "info", 7000);
    } catch (err) { toast(fEsc(err.message), "bad"); }
    e.target.disabled = false; e.target.textContent = "↓ 영어로 바꿔서 아래에 넣기";
  });
  if ($("f-prompt-reset")) $("f-prompt-reset").addEventListener("click", () => patch({ ltx_prompt: "" }));
  if (fActive(c)) fStartTick(c);
  const render = async (advance) => {
    // lock both buttons at once: a second click used to re-send this cut and skip the next one
    $("f-render").disabled = true; $("f-render-next").disabled = true;
    const idx = fp.cuts.findIndex((x) => x.id === c.id);
    try {
      // 2026-10-07 (#209 cut 1, 9 min): the render went out with the OLD action while the typed one was still being
      // converted; when it landed, the half-made clip was thrown away and made again. Finish every save first, and
      // a prompt typed into the box but not saved is saved now (it used to be ignored).
      const typed = $("f-prompt") ? $("f-prompt").value.trim() : "";
      if (typed && typed !== (c.prompt || "").trim()) fTrack(patch({ ltx_prompt: typed }));
      if (fPending.length) {
        toast("쓰신 내용을 먼저 저장하고 바로 만들어요", "info", 3000);
        await Promise.allSettled([...fPending]);
      }
      const health = await getJSON("/api/follow/progress").catch(() => ({ comfyui: true }));
      if (!health.comfyui) throw new Error("영상 프로그램(ComfyUI)이 꺼져 있습니다. ComfyUI를 켜고 다시 눌러 주세요.");
      await postJSON(`${cutUrl}/render`, {});
      toast(`컷 ${idx + 1} 만들기 시작`, "info", 3000);
      fp = await getJSON(`/api/follow/${fp.id}`);
      const last = advance && idx === fp.cuts.length - 1;
      if (advance && !last) {
        fCutIdx = idx + 1;
        // 만들기를 누르면 바로 다음 컷으로 (2026-10-18). 새 배경 묶음의 첫 컷이면 1단계(배경), 같은 묶음이면 배경을 다시
        // 고를 일이 없으니 바로 3단계(컷 편집)로 (2026-10-19 사용자: "3컷마다 배경인데 왜 컷마다 배경을 만들 수 있냐")
        fGoToCutStep(`컷 ${idx + 1} 만드는 중 — `);
      }
      fRenderStrip(); fRenderEditor(); fEnsurePoll();
      if (last) {
        // the last cut: unlock and join cuts!
        fAutoAssemble = fp.id;
        fSetStep(4);
        fRenderFinal();
        toast("마지막 8번 컷 제작을 시작했습니다! 완료 시 자동으로 최종 영상이 합성됩니다.", "ok", 6000);
        fShowPreviousVideosPrompt();
      }
    } catch (e) { toast(fEsc(e.message), "bad"); fRenderEditor(); }
  };
  // 처음 만들 때는 누르면 바로 다음 컷으로 넘어간다; 이미 만든 컷의 "다시 만들기"만 이 컷에 머문다
  $("f-render").addEventListener("click", () => render(!c.clip_url));
  $("f-render-next").addEventListener("click", () => render(true));
}

function fWho(castId) {
  const m = fp.cast.find((x) => x.id === castId);
  return m ? m.label + (m.character_name ? " · " + m.character_name : "") : "?";
}

// the person this cut's speaker is talking to: the one beside them, else the nearest cut spoken by someone else
function fPartner(i) {
  const c = fp.cuts[i];
  if (!c || !c.cast_id) return "";
  if ((c.people || 1) >= 2 && c.cast_id2) return fWho(c.cast_id2);
  for (let d = 1; d < fp.cuts.length; d++) {
    for (const j of [i - d, i + d]) {
      const o = fp.cuts[j];
      if (o && o.cast_id && o.cast_id !== c.cast_id) return fWho(o.cast_id) + " (앞뒤 컷 기준)";
    }
  }
  return "";
}

// 지금까지 나눈 대화: 앞 컷들의 누가 · 어디를 보며 · 무슨 말 (다음 컷 하나는 흐리게 미리보기)
function fTalkHtml() {
  if (!fp || !fp.cuts.length) return "";
  const toneLabel = (k) => ((fp.tone_options || []).find((t) => t.key === (k || "")) || {}).label || "";
  const upto = Math.min(fCutIdx + 1, fp.cuts.length - 1);
  const rows = fp.cuts.slice(0, upto + 1).map((c, i) => {
    const orig = c.recommended && "line" in c.recommended ? (c.recommended.line || "") : null;
    const said = c.line ? `"${fEsc(c.line)}"` : `<span class="mini-note">(말 없이 반응)</span>`;
    const changed = orig != null && orig !== (c.line || "") ? `<span class="f-talk-orig">추천: "${fEsc(orig)}"</span>` : "";
    const look = c.look === "left" ? "← 왼쪽을 보며" : "오른쪽을 보며 →";
    const tone = toneLabel(c.tone);
    return `<button class="f-talk-row ${i === fCutIdx ? "now" : i > fCutIdx ? "later" : ""}" data-talk="${i}">
      <span class="f-talk-num">${i + 1}번${i === fCutIdx ? " ◀" : ""}</span>
      <span class="f-talk-who">${fEsc(c.cast_id ? fWho(c.cast_id) : "-")}</span>
      <span class="f-talk-look">${look}</span>
      <span class="f-talk-line">${said}${tone && tone !== "평범하게" ? ` <span class="mini-note">(${fEsc(tone)})</span>` : ""}${changed}</span>
    </button>`;
  }).join("");
  return `<details class="f-talk-details"><summary class="f-talk-title" style="cursor:pointer;list-style:none">지금까지 나눈 대화 목록 (클릭하여 열기 · 누르면 컷 이동)</summary><div class="f-talk">${rows}</div></details>`;
}

// 만드는 중 막대: 몇 개 완성됐는지, 지금 무엇을 만드는지, 얼마나 걸렸고 얼마나 남았는지
let fProgTick = null;
let fProgLocalStart = null;
// 서버가 응답을 안 하기 시작한 시각. 2026-09-23 서버가 20분 넘게 꺼져 있는 동안에도 경과 시간만 늘어서
// 느린 줄 알았다 -- 끊긴 건 끊겼다고 보여 준다.
let fOffline = null;
let fEtaSeen = null;  // 서버가 준 남은 시간과 받은 시각: 다음 응답까지 1초씩 줄인다
function fEtaSeconds(p) {
  if (!p?.eta) return null;
  if (fEtaSeen?.sample !== p.eta || fEtaSeen.pid !== p.id) {
    fEtaSeen = {sample: p.eta, at: Date.now(), pid: p.id};
  }
  return Math.max(0, p.eta.sec - (Date.now() - fEtaSeen.at) / 1000);
}
function fRemainingText(p) {
  if (fOffline) return "서버 연결 확인 중";
  const seconds = fEtaSeconds(p);
  if (p.eta?.phase === "assemble") return "완성 영상과 비교 영상 저장 중";
  if (p.eta?.phase === "render_overrun") return "남은 컷 생성 중";
  if (seconds === null) return "";
  if (seconds <= 5) {
    if (p.eta.phase === "save") return "생성된 컷 저장 중";
    return "제작 상태 갱신 중";
  }
  return `남은 시간 약 ${fTime(5 * Math.round(seconds / 5))}`;
}
function fRenderProgress() {
  const box = $("f-progress");
  if (!box) return;
  const active = fp && (fp.cuts.some(fActive) || fp.eta?.phase === "assemble");
  if (!active) {
    box.hidden = true; clearInterval(fProgTick); fProgTick = null; fProgLocalStart = null; return;
  }
  const total = fp.cuts.length;
  // 제작 또는 확인 중인 장면은 완료로 세지 않는다.
  const done = fp.cuts.filter(fCutDone).length;
  const rendering = fp.cuts.map((c, i) => (c.status === "rendering" ? i + 1 : null)).filter(Boolean);
  const eta = fp.eta;
  let stage = fStageText(fp.render_stage && fp.render_stage.text) ||
    (rendering.length ? `${rendering.join(", ")}번 컷 만드는 중` : "차례를 기다리는 중");
  if (eta?.phase === "assemble") stage = "영상 합치는 중";
  if (eta && eta.remaking && eta.remaking.length) stage = `${eta.remaking.join(", ")}번 컷 다시 만드는 중 · ${stage}`;
  if (!fProgLocalStart) fProgLocalStart = Date.now();
  // 경과는 이 실행의 첫 "만들기"부터 이어서 센다 (+ 그 전에 새 배경을 그린 시간 bg_sec): 컷마다 누르면 대기열이 비는
  // 사이 0부터 다시 세어서 실제보다 짧게 보였다. 배경을 고른 뒤 둘러보는 시간은 세지 않는다 (2026-10-20, 303번 45분)
  const started = fp.work_started_at ? (fp.work_started_at - (fp.bg_sec || 0)) * 1000
    : (fp.render_stage && fp.render_stage.started ? fp.render_stage.started * 1000 : fProgLocalStart);
  // 남은 시간: 서버가 인물 사진·목소리·영상·마지막 확인까지 더해서 계산한 값을 받은 뒤 1초씩 줄여 보여 준다.
  // 예전엔 "대기 컷 수 × 90초"만 세서 사진 그리는 동안엔 멈춰 있다가 마지막 확인 때 갑자기 늘었다.
  // 컷을 더 눌러서 할 일이 늘면 늘어난 시간을 그대로 보여 준다 (그건 갑자기 늘어난 게 아니라 일이 늘어난 것)
  const draw = () => {
    const el = (Date.now() - started) / 1000;
    const left = fEtaSeconds(fp);
    const isTimeout = fExpired(fp);
    if (!fp.locked && isTimeout && !fTimeoutTriggered) {
      fTimeoutTriggered = true;
      clearInterval(fProgTick);
      fProgTick = null;
      fShowTimeoutModal(el, fp.render_stage?.normal);
    }
    box.innerHTML = `
      <div class="f-progress-top"><span class="spinner"></span>
        <b>만드는 중… ${done}/${total}컷 완성</b>
        <span class="f-progress-stage">지금: ${fEsc(stage)}</span>
        <span class="mini-note">${fp.work_started_at ? "만들기부터 " : ""}경과 <b>${fTime(el)}</b> · ${fRemainingText(fp) || "제작 준비 중"}${left > 5 && fp.eta.phase !== "render_overrun" && !fOffline ? ` · 총 예상 시간 <b>${fTime(el + left)}</b>` : ""}</span></div>
      ${isTimeout ? `<div class="f-progress-off" style="background:#fee2e2;border-color:#ef4444;color:#991b1b;display:flex;align-items:center;justify-content:space-between;gap:8px"><span>예상 시간보다 훨씬 오래 걸려 비정상 상태(타임아웃)로 감지되어 작업을 안전하게 종료했습니다.</span><button type="button" class="btn btn-sm btn-danger f-restart-trigger">처음부터 다시 하기</button></div>` : ""}
      ${fOffline ? `<div class="f-progress-off">서버 연결을 다시 확인하고 있어요. 연결되면 최신 제작 상태를 표시해요.</div>` : ""}
      <div class="f-progress-bar"><span style="width:${Math.max(3, Math.round((done / total) * 100))}%"></span></div>`;
  };
  box.hidden = false;
  draw();
  clearInterval(fProgTick);
  fProgTick = setInterval(() => { if (!$("follow").hidden) draw(); }, 1000);
}

function fShowTimeoutModal(el, normalSec) {
  const modal = $("f-timeout-modal");
  if (!modal) return;
  const desc = $("f-timeout-modal-desc");
  if (desc) {
    const normal = normalSec ? `보통 <b>약 ${fTime(normalSec)}</b>이면 끝나는 작업이지만` : "예상 시간을 크게 넘겨";
    desc.innerHTML = `${normal}, 현재 <b>${fTime(el)}</b> 동안 완료되지 않아 비정상 지연 오류로 감지되었습니다.<br><br>
      시스템 보호를 위해 진행 중이던 렌더링 작업을 안전하게 중단하고 껐습니다.<br>
      아래 버튼을 눌러 처음부터 깨끗하게 다시 시작해 주세요.`;
  }
  modal.style.display = "flex";
}



function fAiSlot(c) {
  if (c.clip_url) {
    if (fJustFinishedCutId === c.id) {
      return `
        <div class="f-newly-finished-wrap">
          <div class="f-newly-finished-banner">방금 완성된 영상이에요! 바로 재생 중</div>
          <video src="${c.clip_url}" autoplay controls loop playsinline></video>
        </div>`;
    }
    return `<video src="${c.clip_url}" controls loop playsinline></video>`;
  }
  if (c.status === "rendering" || c.status === "queued") {
    const doneCuts = (fp && fp.cuts) ? fp.cuts.filter((x) => x.clip_url && !fActive(x)) : [];
    let sampleCut = null;
    if (fSampleCutId) sampleCut = doneCuts.find((x) => x.id === fSampleCutId);
    if (!sampleCut && doneCuts.length) sampleCut = doneCuts[doneCuts.length - 1];

    let sampleUrl = "";
    let sampleTitle = "";
    if (sampleCut) {
      sampleUrl = sampleCut.clip_url;
      sampleTitle = `[챕터 ${sampleCut.position + 1}] 완성 영상 (참고 예시)`;
    } else if (c.ref_clip_url) {
      sampleUrl = c.ref_clip_url;
      sampleTitle = `[챕터 ${c.position + 1}] 원본 연출 예시`;
    } else if (fp && fp.ref_video_url) {
      sampleUrl = fp.ref_video_url;
      sampleTitle = "원본 영상 예시";
    }

    return `
      <div class="f-waiting-preview-wrap">
        <div class="f-waiting-badge">
          <span class="badge">이런 영상으로 보통 나와요</span>
          <span class="f-waiting-desc">${fEsc(sampleTitle)}</span>
        </div>
        ${sampleUrl ? `<video src="${sampleUrl}" autoplay muted loop playsinline></video>` : `<div class="f-placeholder">영상 준비 중</div>`}
        <div class="f-waiting-hud">
          <div class="f-waiting-hud-row">
            <span class="spinner"></span>
            <b>${c.status === "rendering" ? `현재 [챕터 ${c.position + 1}] 영상 제작 중…` : `현재 [챕터 ${c.position + 1}] 제작 대기 중…`}</b>
            <span class="f-waiting-elapsed" id="f-elapsed">${fCutWaitStart.has(c.id) ? `경과 ${fTime((Date.now() - fCutWaitStart.get(c.id)) / 1000)}` : "0초"}</span>
          </div>
          <div class="f-waiting-hud-sub" id="f-stage">
            ${fEsc(fStageText(fp.render_stage && fp.render_stage.text) || "인물 합성 → 목소리 → 영상 순서로 제작 중")}
          </div>
          <div class="f-waiting-hud-tip">
            제작 완료 시 새 영상으로 전환되어 즉시 자동 재생됩니다!
          </div>
        </div>
      </div>
      ${doneCuts.length > 1 ? `
        <div class="f-sample-chips-row">
          <span class="mini-note">지금까지 만든 영상 보기:</span>
          ${doneCuts.map((d) => `
            <button type="button" class="chip ${(sampleCut && sampleCut.id === d.id) ? "active" : ""}" data-sample-cut="${d.id}">
              챕터 ${d.position + 1}
            </button>
          `).join("")}
        </div>
      ` : ""}`;
  }
  if (c.status === "error") return `<div class="f-placeholder f-bad">만들지 못했어요<br /><span class="mini-note">${fEsc(c.error_message || "")}</span></div>`;
  if (c.ready_clip_url) {
    return `
      <div class="f-ready-slot-wrap">
        <video src="${c.ready_clip_url}" controls loop playsinline poster="${c.ref_thumb_url || ""}"></video>
        <div class="f-ready-slot-bar">
          <span class="badge ready">미리 완성된 영상 (미리보기)</span>
          <button type="button" class="btn btn-sm btn-primary" id="f-slot-adopt-btn">✓ 이 영상으로 확정</button>
        </div>
      </div>`;
  }
  if (fReady(c)) return `<div class="f-placeholder">미리 만들어 뒀어요<br /><span class="mini-note">"이 컷 만들기"를 누르면 바로 나와요</span></div>`;
  return `<div class="f-placeholder">아직 안 만들었어요</div>`;
}

async function fAdoptReady(cutId) {
  try {
    toast("미리 만들어 둔 영상을 적용하는 중…", "info", 2000);
    fp = await postJSON(`/api/follow/${fp.id}/cuts/${cutId}/adopt-ready`, {});
    fRenderAll();
    toast("미리 만들어 둔 영상이 성공적으로 적용되었습니다!", "info", 4000);
  } catch (e) {
    toast(fEsc(fErrText(e)), "bad", 4000);
  }
}

// ---------------------------------------------------------------- 검증된 동작 · 프롬프트 기록 (2026-10-07)
// 같은 칩은 매번 같은 영어 문장이 들어간다 (gemma가 다시 쓰지 않음). 테스트 렌더에서 움직임이 잘 보이고 입이 가려지지 않은
// 문장에 . 얼굴 클로즈업에서는 손이 화면 밖이라 얼굴·고개 동작만 고를 수 있다.
let fMotions = [];
// saves / translations still on their way: a render waits for them (see render() in fRenderEditor)
let fPending = [];
function fTrack(p) {
  const q = Promise.resolve(p);
  fPending.push(q);
  q.finally(() => { fPending = fPending.filter((x) => x !== q); });
  return q;
}
async function fLoadMotions() {
  try { fMotions = await getJSON("/api/follow/motions"); } catch { fMotions = []; }
  if (fp && fp.cuts && fp.cuts.length && $("f-editor") && document.activeElement?.id !== "f-action") fRenderEditor();
}
function fMotionChips(c) {
  if (!fMotions.length) return "";
  const close = (c.framing || "medium") === "closeup";
  const list = [...fMotions].sort((a, b) => (b.verified - a.verified) || (a.sort - b.sort)).filter((m) => m.result !== "bad");
  return `<div class="f-ex-row"><span class="mini-note">${list.some((m) => m.verified) ? "검증된 동작" : "동작 고르기"} (누르면 바로 들어가요):</span>${list.map((m) => {
    const off = close && !m.closeup_ok;
    return `<button type="button" class="chip f-ex ${(c.action || "") === m.action_en ? "active" : ""}" data-mlib="${m.key}" ${off ? "disabled" : ""}
      title="${off ? "얼굴 클로즈업에서는 손이 화면 밖이라 안 보여요" : fEsc(m.action_en)}">${m.verified ? "" : ""}${fEsc(m.label)}</button>`;
  }).join("")}</div>`;
}
async function fLoadPromptHistory(c) {
  const box = $("f-hist-list");
  if (!box) return;
  let rows;
  try { rows = await getJSON(`/api/follow/${fp.id}/cuts/${c.id}/prompts`); } catch (e) { box.textContent = "불러오지 못했어요"; return; }
  if (!rows.length) { box.textContent = "아직 없어요 — 이 컷을 만들면 그때 쓴 프롬프트가 여기 쌓여요"; return; }
  box.innerHTML = rows.map((r) => `
    <div class="f-hist-row">
      <div class="f-hist-meta">${r.starred ? "⭐ " : ""}${fLocalTime(r.created_at)} · ${r.project_id === fp.id ? "이 영상" : `#${r.project_id}`}${r.from_cache ? " · 같은 설정 재사용" : ""}${r.current ? ' · <b>지금 쓰는 중</b>' : ""}</div>
      ${r.action ? `<div class="f-hist-act">행동: ${fEsc(r.action)}</div>` : ""}
      ${r.clip_url ? `<video src="${r.clip_url}" controls preload="none" playsinline></video>` : ""}
      <details><summary>프롬프트 전체 보기</summary><pre>${fEsc(r.prompt)}</pre></details>
      <div class="btn-row">
        <button type="button" class="btn btn-sm" data-hstar="${r.id}" data-on="${r.starred ? 0 : 1}">${r.starred ? "⭐ 빼기" : "⭐ 좋았어요"}</button>
        <button type="button" class="btn btn-sm btn-primary" data-huse="${r.id}">이 프롬프트로 다시 쓰기</button>
      </div>
    </div>`).join("");
  box.querySelectorAll("[data-hstar]").forEach((b) => b.addEventListener("click", async () => {
    try { await postJSON(`/api/follow/prompts/${b.dataset.hstar}/star`, { starred: b.dataset.on === "1" }); fLoadPromptHistory(c); } catch (e) { toast(fEsc(e.message), "bad"); }
  }));
  box.querySelectorAll("[data-huse]").forEach((b) => b.addEventListener("click", async () => {
    try {
      fp = await postJSON(`/api/follow/${fp.id}/cuts/${c.id}/use-prompt`, { history_id: +b.dataset.huse });
      toast("그 프롬프트와 시드로 바꿨어요 — '이 컷 만들기'를 누르면 같은 느낌으로 나와요", "info", 6000);
      fRenderAll();
    } catch (e) { toast(fEsc(e.message), "bad"); }
  }));
}

let fTick = null;
// 컷마다 기다리기 시작한 시각: 화면을 다시 그려도 0초로 돌아가지 않게
const fCutWaitStart = new Map();
// 2026-10-19 (사용자: "멈췄는데 시간이 안 늘어남"): '대기 중'인 컷은 시계가 안 돌고 0초에 멈춰 있었고, 컷 상태가 바뀔 때마다
// 0초부터 다시 셌다. 대기 중에도 돌고, 남은 시간은 서버가 계산한 이 실행 전체의 남은 시간을 쓴다.
function fStartTick(c) {
  clearInterval(fTick);
  if (c && !fCutWaitStart.has(c.id)) fCutWaitStart.set(c.id, Date.now());
  const started = (c && fCutWaitStart.get(c.id)) || Date.now();
  fTick = setInterval(() => {
    const el = $("f-elapsed");
    if (!el) { clearInterval(fTick); fTick = null; return; }
    const elapsed = Math.round((Date.now() - started) / 1000);
    el.innerHTML = `경과 <b>${fTime(elapsed)}</b> <span style="font-weight:normal;font-size:12px;color:#666">· ${fp ? fRemainingText(fp) || "제작 준비 중" : ""}</span>`;
  }, 1000);
}

function fTime(sec) {
  const s = Math.round(sec || 0);
  return s >= 60 ? `${Math.floor(s / 60)}분 ${s % 60}초` : `${s}초`;
}

// 서버의 진행 문구를 보여 줄 때: 따라하는 사람에게는 "그린다"가 아니라 "합성한다"로 (2026-10-22 사용자). 서버 문구는
// 남은 시간 계산(follow_render._stage_left)이 읽으니 그대로 두고 화면에서만 바꾼다.
function fStageText(t) {
  return t ? t.replace(/인물 사진/g, "인물 합성").replace(/그리는 중/g, "만드는 중").replace(/ \(배경을 고를 때 시작한 그림\)/, "") : t;
}

// 한 실행이 첫 작업(배경 만들기·고르기 또는 첫 만들기)부터 완성 영상까지 걸린 시간. 목표는 15분 안 (2026-10-19)
const F_TARGET_SEC = 15 * 60;
function fTotalBadge(sec) {
  if (!sec) return "";
  const ok = sec <= F_TARGET_SEC;
  return `<span class="f-total-badge ${ok ? "ok" : "over"}">총 ${fTime(sec)} ${ok ? "15분 안" : "15분 넘음"}</span>`;
}

function fRenderFinal() {
  const done = fp.cuts.filter(fCutDone).length;
  if (fAssembleTick) return;  // 합치는 중: 1초씩 세는 표시를 덮어쓰지 않는다
  $("f-assemble").disabled = done < fp.cuts.length;
  const missing = fp.cuts.map((c, i) => (!c.clip_url || fActive(c)) ? i + 1 : null).filter(Boolean);
  const waiting = fp.cuts.some(fActive);
  $("f-assemble-status").innerHTML = missing.length
    ? `${done}/${fp.cuts.length} 컷 완성 · <b>${waiting ? "만드는 중/대기" : "아직 안 만든 컷"}: ${missing.join(", ")}번</b>` +
      (waiting ? "" : ` — "남은 컷 전부 만들기"를 누르면 합치기가 열립니다`)
    : `${done}/${fp.cuts.length} 컷 완성 — 합칠 수 있어요`;
  if (fAutoAssemble === fp.id && waiting) {
    // 마지막 컷을 "만들고 합치기"로 눌렀을 때: 기다리는 동안에도 초가 올라간다
    if (!fAutoAssembleStart) fAutoAssembleStart = Date.now();
    const draw = () => { if (!fAssembleTick && $("f-assemble-auto")) $("f-assemble-auto").textContent = fTime((Date.now() - fAutoAssembleStart) / 1000); };
    $("f-assemble-status").innerHTML += ` · <span class="spinner"></span> 마지막 컷이 끝나면 자동으로 합쳐요 — 경과 <b id="f-assemble-auto"></b>`;
    draw();
    if (!fAutoTick) fAutoTick = setInterval(() => { if (fAutoAssemble !== fp.id) { clearInterval(fAutoTick); fAutoTick = null; fAutoAssembleStart = null; return; } draw(); }, 1000);
  } else if (!missing.length && !fFinalReady(fp) && !fExpired(fp) && !fAssembleRun && !waiting && fp.assembly?.status !== "error") {
    fAssemble();
  }
  const made = fp.cuts.filter((c) => c.render_sec);
  const totalSec = made.reduce((a, c) => a + c.render_sec, 0);
  const sum = (k) => made.reduce((a, c) => a + ((c.timing && c.timing[k]) || 0), 0);
  // 따라하는 사람의 완성 화면 (2026-11-02): 걸린 시간 한 줄과 영상 두 개만 -- 시간 상세표, 합치기 버튼 줄, 두 번째 "처음부터
  // 다시 하기"까지 있으면 1633×947에서 1132px로 넘쳤다
  const viewerDone = !!(fp.locked && fp.final_video_url);
  $("f-step-4").classList.toggle("f-viewer-done", viewerDone);
  if (viewerDone) {
    $("f-time").innerHTML = fp.total_sec ? `${fTotalBadge(fp.total_sec)} <span class="mini-note">처음 만들기를 누른 때부터 완성 영상까지</span>` : "";
  } else $("f-time").innerHTML = made.length ? `
    ${fp.total_sec ? `<div style="margin-bottom:6px">${fTotalBadge(fp.total_sec)} <span class="mini-note">처음 만들기를 누른 때부터 완성 영상까지</span></div>` : ""}
    ${fp.last_render_sec ? `<b>"전부 만들기" 실제 걸린 시간 ${fTime(fp.last_render_sec)}</b><br />` : ""}
    <b>컷별 시간 합계 ${fTime(totalSec)}</b> <span class="mini-note">(만든 컷 ${made.length}개 · 컷당 평균 ${fTime(totalSec / made.length)} · 목소리를 한꺼번에 먼저 만드는 시간은 컷별 합계에 안 들어가요)</span>
    <div class="f-time-bar">
      ${[["인물 합성", sum("still"), "#a5b4fc"], ["목소리", sum("voice"), "#fbbf24"], ["영상 생성", sum("video"), "#34d399"], ["그 외", sum("other"), "#cbd5e1"]]
        .filter(([, v]) => v > 0)
        .map(([label, v, color]) => `<span style="flex:${v}; background:${color}" title="${label} ${fTime(v)}"></span>`).join("")}
    </div>
    <div class="mini-note">인물 합성 ${fTime(sum("still"))} · 목소리 ${fTime(sum("voice"))} · 영상 생성 ${fTime(sum("video"))} · 그 외 ${fTime(sum("other"))}
      ${fp.fast_preview ? "" : " — 빠른 렌더를 켜면 영상 생성 시간이 절반 이하로 줄어요"}</div>` : "";
  $("f-final").innerHTML = fp.final_video_url ? `
    <figure><figcaption>AI 따라하기 결과</figcaption><video src="${fp.final_video_url}" controls playsinline></video></figure>
    <figure><figcaption>원본 | AI 나란히 비교</figcaption><video src="${fp.compare_video_url}" controls playsinline></video></figure>
    ${viewerDone ? "" : `<div class="f-final-restart-row" style="grid-column:span 2;display:flex;justify-content:center;margin:18px 0 8px">
      <button type="button" class="btn btn-primary f-restart-trigger" style="font-size:15px;padding:12px 24px;font-weight:700">처음부터 다시 하기 (새 영상 만들기)</button>
    </div>`}` : `
    <div style="grid-column:span 2;background:#fafafa; border:1px solid #e4e4e7; border-radius:14px; padding:28px 20px; text-align:center; margin:14px 0 20px;">
      <span class="spinner" style="width:28px;height:28px;margin-bottom:10px"></span>
      <h3 style="margin:4px 0 8px; color:#312e81; font-size:18px; font-weight:800">마지막 컷 제작 &amp; 최종 영상 합성 진행 중</h3>
      <p style="margin:0 0 16px; color:#4338ca; font-size:14px;">모든 컷 영상이 생성되면 자동으로 하나의 완성 영상으로 조립(합성)됩니다.</p>
      <button type="button" class="btn btn-primary" id="f-final-view-prev" style="font-size:14.5px; padding:10px 22px; font-weight:700">
        기다리는 동안 이전에 만든 영상 구경하기
      </button>
    </div>`;
  if ($("f-final-view-prev")) {
    $("f-final-view-prev").addEventListener("click", () => fOpenPreviousVideosViewer());
  }
  if (typeof fUpdateRightHistoryButton === "function") fUpdateRightHistoryButton();
}

// ---------------------------------------------------------------- 이전에 만든 영상 보기 모달 & 플로팅 버튼
let fHistoryList = [];
let fSelectedHistory = null;

function fUpdateRightHistoryButton() {
  const btn = $("f-right-history-btn");
  if (!btn) return;
  if (!fp || !fp.cuts || !fp.cuts.length) {
    btn.style.display = "none";
    return;
  }
  const isLastCut = fCutIdx === fp.cuts.length - 1;
  const isStep4 = fCurrentStep === 4;
  if (isLastCut || isStep4) {
    btn.style.display = "flex";
  } else {
    btn.style.display = "none";
  }
}

function fShowPreviousVideosPrompt() {
  const modal = $("f-prev-prompt-modal");
  if (modal) modal.style.display = "flex";
  fUpdateRightHistoryButton();
}

function fDismissPreviousVideosPrompt() {
  const modal = $("f-prev-prompt-modal");
  if (modal) modal.style.display = "none";
  fUpdateRightHistoryButton();
  toast("오른쪽 상단에 '이전에 만든 영상 보기' 버튼이 준비되어 언제든 다시 보실 수 있습니다.", "info", 5000);
}

async function fOpenPreviousVideosViewer(selectId) {
  const promptModal = $("f-prev-prompt-modal");
  if (promptModal) promptModal.style.display = "none";
  const modal = $("f-prev-viewer-modal");
  if (modal) modal.style.display = "flex";

  try {
    fHistoryList = await getJSON("/api/follow/history");
  } catch (err) {
    console.error("Failed to load history:", err);
    fHistoryList = [];
  }

  if (!fHistoryList.length) {
    if ($("f-pv-list")) $("f-pv-list").innerHTML = `<div style="padding:20px;color:#94a3b8;text-align:center">아직 완성된 이전 영상이 없습니다.</div>`;
    return;
  }

  const target = selectId ? fHistoryList.find(x => x.id === selectId) : fHistoryList[0];
  fSelectHistoryItem(target || fHistoryList[0]);
}

function fClosePreviousVideosViewer() {
  const modal = $("f-prev-viewer-modal");
  if (modal) modal.style.display = "none";
  const player = $("f-pv-player");
  if (player) { player.pause(); player.src = ""; }
  fUpdateRightHistoryButton();
}

function fSelectHistoryItem(item) {
  if (!item) return;
  fSelectedHistory = item;
  const player = $("f-pv-player");
  if (player) {
    player.muted = true; // 필수: 브라우저 정책상 음소거여야 자동 재생이 차단되지 않고 부드럽게 시작됨
    player.src = item.final_video_url;
    player.load();
    const playPromise = player.play();
    if (playPromise !== undefined) {
      playPromise.catch((err) => {
        console.warn("Autoplay blocked or waiting for user interaction:", err);
      });
    }
  }
  const btnUnmute = $("f-pv-btn-unmute");
  if (btnUnmute) {
    btnUnmute.textContent = (player && player.muted) ? "소리 켜기" : "소리 끄기";
    btnUnmute.onclick = () => {
      if (!player) return;
      player.muted = !player.muted;
      btnUnmute.textContent = player.muted ? "소리 켜기" : "소리 끄기";
    };
  }

  if ($("f-pv-title")) {
    $("f-pv-title").innerHTML = `${fEsc(item.title || "완성 영상")} (${item.length_sec || 10}초 완성작) ${fTotalBadge(item.total_sec)}`;
  }
  const btnFinal = $("f-pv-btn-final");
  const btnCompare = $("f-pv-btn-compare");
  if (btnFinal) {
    btnFinal.classList.add("active");
    btnFinal.onclick = () => {
      btnFinal.classList.add("active");
      if (btnCompare) btnCompare.classList.remove("active");
      if (player) {
        player.src = item.final_video_url;
        player.load();
        player.play().catch(() => {});
      }
    };
  }
  if (btnCompare) {
    btnCompare.classList.remove("active");
    btnCompare.style.display = item.compare_video_url ? "inline-block" : "none";
    btnCompare.onclick = () => {
      btnCompare.classList.add("active");
      if (btnFinal) btnFinal.classList.remove("active");
      if (player) {
        player.src = item.compare_video_url;
        player.load();
        player.play().catch(() => {});
      }
    };
  }

  // 사용된 배경 렌더링 (학생들이 쉽게 이해할 수 있는 한글 요약)
  const bgEl = $("f-pv-bg-content");
  if (bgEl) {
    const bg = item.background || {};
    bgEl.innerHTML = `
      <div class="f-pv-bg-card">
        ${bg.image_url ? `<img src="${bg.image_url}" class="f-pv-bg-thumb" alt="배경 사진" />` : `<div class="f-pv-bg-thumb" style="display:flex;align-items:center;justify-content:center;font-size:24px"></div>`}
        <div class="f-pv-bg-meta">
          <div class="f-pv-bg-name">${fEsc(bg.name || "기본 배경")}</div>
          <div class="f-pv-bg-prompt">${fEsc(bg.prompt_ko || "설정된 배경 설명이 없습니다.")}</div>
        </div>
      </div>
    `;
  }

  // 사용된 인물 렌더링 (간단명료한 한글 복장 및 배역 정보)
  const castEl = $("f-pv-cast-content");
  if (castEl) {
    const cast = item.cast || [];
    if (!cast.length) {
      castEl.innerHTML = `<div class="mini-note">지정된 인물 정보가 없습니다.</div>`;
    } else {
      castEl.innerHTML = `
        <div class="f-pv-cast-list">
          ${cast.map(m => `
            <div class="f-pv-cast-item">
              ${(m.character_image_url || m.still_url) ? `<img src="${m.character_image_url || m.still_url}" class="f-pv-cast-avatar" alt="${fEsc(m.character_name)}" />` : `<div class="f-pv-cast-avatar" style="display:flex;align-items:center;justify-content:center;font-size:20px"></div>`}
              <div class="f-pv-cast-meta">
                <div class="f-pv-cast-name">[${fEsc(m.label)}] ${fEsc(m.character_name || "인물")}</div>
                <div class="f-pv-cast-costume">${fEsc(m.costume || "단정한 일상복")}</div>
              </div>
            </div>
          `).join("")}
        </div>
      `;
    }
  }

  fRenderHistoryList();
}

function fRenderHistoryList() {
  const listEl = $("f-pv-list");
  if (!listEl) return;
  if ($("f-pv-list-count")) $("f-pv-list-count").textContent = `총 ${fHistoryList.length}개`;
  listEl.innerHTML = fHistoryList.map(item => {
    const isSel = fSelectedHistory && fSelectedHistory.id === item.id;
    const castNames = (item.cast || []).map(m => m.character_name).filter(Boolean).join(", ");
    const bgName = (item.background && item.background.name) ? item.background.name.split(":")[0] : "기본 배경";
    return `
      <div class="f-pv-item-card ${isSel ? "active" : ""}" data-hid="${item.id}">
        <div class="f-pv-item-top">
          <span class="f-pv-item-title">${fEsc(item.title || `영상 #${item.id}`)}</span>
          <span class="f-pv-item-len">${item.length_sec || 10}초</span>
        </div>
        ${item.total_sec ? `<div>${fTotalBadge(item.total_sec)}</div>` : ""}
        <div class="f-pv-item-summary">
          <div><b>배경:</b> ${fEsc(bgName)}</div>
          <div><b>인물:</b> ${fEsc(castNames || "인물 지정됨")}</div>
        </div>
      </div>
    `;
  }).join("");

  listEl.querySelectorAll(".f-pv-item-card").forEach(card => {
    card.addEventListener("click", () => {
      const id = +card.dataset.hid;
      const it = fHistoryList.find(x => x.id === id);
      if (it) fSelectHistoryItem(it);
    });
  });
}


// ---------------------------------------------------------------- 진행 상황 폴링
function fEnsurePoll() {
  const busy = fNeedsPoll(fp);
  if (busy && !fPoll) {
    if (!fRenderStartedAt) fRenderStartedAt = Date.now();
    let reading = false;
    fPoll = setInterval(async () => {
      if (!fp || $("follow").hidden || reading) return;
      reading = true;
      const myId = fp.id;
      const before = new Map(fp.cuts.map((c) => [c.id, c.status]));
      const hadClip = new Map(fp.cuts.map((c) => [c.id, c.clip_url]));
      let fresh;
      try { fresh = await getJSON(`/api/follow/${myId}`); fOffline = null; }
      catch (e) { if (fGone(e, myId)) return; if (!fOffline) { fOffline = Date.now(); fRenderProgress(); } return; }
      finally { reading = false; }
      if (!fp || fp.id !== myId) return; // Prevent overwriting if user restarted while fetch was in progress!
      fp = fresh;
      fp.cuts.forEach((c, i) => {
        const was = before.get(c.id);
        if (was === "rendering" && c.status === "done" && hadClip.get(c.id) !== c.clip_url) {
          fJustFinishedCutId = c.id;
          toast(hadClip.get(c.id) ? `컷 ${i + 1} 다시 다듬기 완료 (자동 재생 시작)` : `컷 ${i + 1} 영상 완성! (자동 재생 시작)`, "ok", 6000);
        }
        if (was === "rendering" && c.status === "error") toast(`컷 ${i + 1} 실패: ${fEsc(c.error_message)}`, "bad", 10000);
        if (was === "rendering" && c.status === "pending" && c.error_message) toast(`컷 ${i + 1}: ${fEsc(c.error_message)}`, "bad", 10000);
      });
      fRenderStrip();
      const c = fp.cuts[fCutIdx];
      const slot = $("f-ai-slot");
      // 입력 중인 칸은 건드리지 않고 상태/영상만 갱신
      if (c && slot && before.get(c.id) !== c.status) fRenderEditor();
      else if (c && $("f-cut-badge")) $("f-cut-badge").innerHTML = fStatusBadge(c);
      fRenderFinal();
      fRenderProgress();
      if ($("f-stage") && fp.render_stage && fp.render_stage.text) $("f-stage").textContent = fStageText(fp.render_stage.text);
      if (!fp.cuts.some(fActive)) {
        if (fp.cuts.every(fCutDone) && !fFinalReady(fp) && !fExpired(fp) && fp.assembly?.status !== "error" && !fAssembleRun) {
          fAutoAssemble = null;
          fAssemble();
        }
        if (!fNeedsPoll(fp)) {
          clearInterval(fPoll); fPoll = null; fRenderStartedAt = null;
        }
      }
    }, 3000);
  }
}

// ---------------------------------------------------------------- 연결
function fSetup() {
  fInitStepper();
  fSetupBgPanel();
  // 스토리 빌더 로고처럼: 따라하기/관리자 버튼을 누르면 항상 처음 화면(영상 선택하기)부터
  document.querySelectorAll("#mode-switch button").forEach((b) => b.addEventListener("click", () => {
    fRestart(b.dataset.mode);
  }));
  // 따라하기 화면에서 로고를 누르면 스토리 빌더가 아니라 따라하기 처음 화면으로
  $("brand-home").addEventListener("click", (e) => {
    e.preventDefault();
    e.stopImmediatePropagation();
    fRestart(fAdmin ? "admin" : "follow");
  }, true);
  document.addEventListener("click", (e) => {
    if (e.target && e.target.closest(".f-restart-trigger")) {
      e.preventDefault();
      fRestart(fAdmin ? "admin" : "follow");
    }
  });

  // 이전에 만든 영상 보기 모달 및 플로팅 버튼 이벤트
  if ($("f-right-history-btn")) $("f-right-history-btn").addEventListener("click", () => fOpenPreviousVideosViewer());
  if ($("f-btn-prompt-view")) $("f-btn-prompt-view").addEventListener("click", () => fOpenPreviousVideosViewer());
  if ($("f-btn-prompt-dismiss")) $("f-btn-prompt-dismiss").addEventListener("click", () => fDismissPreviousVideosPrompt());
  if ($("f-btn-viewer-close")) $("f-btn-viewer-close").addEventListener("click", () => fClosePreviousVideosViewer());
  if ($("f-prev-viewer-modal")) $("f-prev-viewer-modal").addEventListener("click", (e) => {
    if (e.target && e.target.id === "f-prev-viewer-modal") fClosePreviousVideosViewer();
  });
  if ($("f-prev-prompt-modal")) $("f-prev-prompt-modal").addEventListener("click", (e) => {
    if (e.target && e.target.id === "f-prev-prompt-modal") fDismissPreviousVideosPrompt();
  });

  $("f-new").addEventListener("submit", fCreate);
  $("f-url-form").addEventListener("submit", fCreateFromUrl);
  $("f-published").addEventListener("change", (e) => fPatchProject({ published: e.target.checked }));
  $("f-description").addEventListener("change", (e) => fPatchProject({ description: e.target.value.trim() }));
  const adminJob = (btnId, path, label, done) => $(btnId).addEventListener("click", async () => {
    const btn = $(btnId); const was = btn.textContent;
    btn.disabled = true; btn.textContent = label;
    try {
      const { job_id } = await postJSON(`/api/follow/${fp.id}/${path}`, {});
      for (;;) {
        await new Promise((r) => setTimeout(r, 3000));
        const jb = await getJSON(`/api/follow/jobs/${job_id}`);
        if (jb.status === "done") { toast(done(jb.result)); break; }
        if (jb.status === "error") throw new Error(jb.error);
      }
      fp = await getJSON(`/api/follow/${fp.id}`); fRenderAll();
    } catch (e) { toast(fEsc(e.message), "bad"); }
    btn.disabled = false; btn.textContent = was;
  });
  adminJob("f-rescan", "rescan", "분석 중… (컷당 몇 초)", (r) => `${r.updated}개 컷의 인원·구도·카메라를 원본에 맞췄어요`);
  adminJob("f-mimic", "mimic", "원본 연기 읽는 중…", (r) => `${r.updated}개 컷의 표정·행동·시선을 원본에서 가져왔어요`);
  $("f-translate").addEventListener("click", async () => {
    const btn = $("f-translate");
    btn.disabled = true; btn.textContent = "번역 중… (gemma)";
    try {
      const { job_id } = await postJSON(`/api/follow/${fp.id}/translate`, {});
      for (;;) {
        await new Promise((r) => setTimeout(r, 2500));
        const j = await getJSON(`/api/follow/jobs/${job_id}`);
        if (j.status === "done") { toast(`번역 ${j.result.translated}개 채움`); break; }
        if (j.status === "error") throw new Error(j.error);
      }
      fp = await getJSON(`/api/follow/${fp.id}`);
      fRenderAll();
    } catch (e) { toast("번역 실패: " + fEsc(e.message), "bad"); }
    btn.disabled = false; btn.textContent = "대사 영어 · 프롬프트 한국어 번역 채우기";
  });
  $("f-close").addEventListener("click", () => fRestart(fAdmin ? "admin" : "follow"));
  $("f-delete").addEventListener("click", async () => {
    if (!confirm(fp.locked ? "내가 만든 이 따라하기 기록을 지울까요?" : "이 프리셋과 만든 컷을 모두 지울까요? (공개된 경우 영상 선택하기에서도 사라집니다)")) return;
    await del(`/api/follow/${fp.id}`);
    fRestart(fAdmin ? "admin" : "follow");
  });
  $("f-setting").addEventListener("change", (e) => fPatchProject({ setting: e.target.value.trim() }));
  $("f-bg").addEventListener("change", (e) => fPatchProject(e.target.value ? { background_id: +e.target.value } : { clear_background: true }));
  $("f-fast").addEventListener("change", (e) => fPatchProject({ fast_preview: e.target.checked }));
  $("f-usestill").addEventListener("change", (e) => fPatchProject({ use_still: !e.target.checked }));
  $("f-render-all").addEventListener("click", async () => {
    const btn = $("f-render-all");
    btn.disabled = true; btn.textContent = "목소리 먼저 만드는 중…";
    try {
      const r = await postJSON(`/api/follow/${fp.id}/render-all`, {});
      // 다 만들어지면 따로 누르지 않아도 합치고 원본 비교 영상으로 내려간다 (2026-10-07 사용자 편의)
      fAutoAssemble = fp.id;
      toast(`${r.queued.length}개 컷 시작 — 다 만들어지면 자동으로 합쳐서 원본 비교 영상을 보여 드려요`, "info", 8000);
      fp = await getJSON(`/api/follow/${fp.id}`); fRenderAll(); fEnsurePoll();
    } catch (e) { toast(fEsc(e.message), "bad"); }
    btn.disabled = false; btn.textContent = "남은 컷 전부 만들기";
  });
  $("f-assemble").addEventListener("click", fAssemble);
  // 모든 컷 행동 AI로 정하기: 컷마다 대사·말투·앞뒤 대사를 보고 몸짓·표정·시선을 정해서 행동 칸(=프롬프트 action 줄)에 넣는다
  if ($("f-suggest-all")) $("f-suggest-all").addEventListener("click", async (e) => {
    if (!fp) return;
    const todo = fp.cuts.filter((c) => c.cast_id && !fActive(c) && !c.prompt_edited);
    if (!todo.length) { toast("정할 컷이 없어요 (만드는 중이거나 프롬프트를 직접 고친 컷은 건너뛰어요)", "bad"); return; }
    if (!confirm(`${todo.length}개 컷의 행동을 AI가 새로 정해서 바꿀까요? (이미 만든 컷은 다시 만들어야 해요)`)) return;
    const btn = e.target; btn.disabled = true;
    const t0 = Date.now();
    let done = 0;
    const tick = setInterval(() => { $("f-suggest-status").innerHTML = `<span class="spinner"></span> AI가 ${todo.length}개 컷 행동을 한 번에 정하는 중… ${fTime((Date.now() - t0) / 1000)}`; }, 500);
    try {
      const r = await postJSON(`/api/follow/${fp.id}/suggest-all`, {});
      fp = r.project; done = r.updated;
    } catch (err) { toast(fEsc(err.message), "bad", 8000); }
    clearInterval(tick);
    $("f-suggest-status").textContent = `${done}개 컷 행동을 정했어요 (${fTime((Date.now() - t0) / 1000)}) — 컷을 눌러 확인하고, 마음에 안 들면 고쳐 쓰세요`;
    btn.disabled = false;
    fRenderAll();
  });
}

// 합치기: 1초, 2초… 세면서 기다리고, 끝나면 원본 비교 영상으로 내려간다
let fAssembleTick = null;
let fAssembleRun = null;
async function fAssemble() {
  if (!fp || fAssembleRun || !fp.cuts.length || !fp.cuts.every(fCutDone)) return;
  const pid = fp.id;
  fAssembleRun = pid;
  const started = Date.now();
  const show = () => { if (fp?.id === pid && $("f-assemble-status")) $("f-assemble-status").textContent = `컷 합치는 중… ${fTime((Date.now() - started) / 1000)}`; };
  if ($("f-assemble")) $("f-assemble").disabled = true;
  show();
  clearInterval(fAssembleTick);
  fAssembleTick = setInterval(show, 1000);
  try {
    const { job_id } = await postJSON(`/api/follow/${pid}/assemble`, {});
    if (!job_id) throw new Error("장면 상태를 확인한 뒤 다시 합쳐 주세요");
    while (fp?.id === pid) {
      await new Promise((r) => setTimeout(r, 1500));
      if (fp?.id !== pid) return;
      let fresh;
      try { fresh = await getJSON(`/api/follow/${pid}`); fOffline = null; }
      catch (e) {
        if (e.status === 404 || Date.now() - started > 390000) throw e;
        if (!fOffline) fOffline = Date.now();
        continue;
      }
      if (fp?.id !== pid) return;
      fp = fresh;
      if (fFinalReady(fp)) break;
      if (fp.assembly?.status === "error") throw new Error(fp.assembly.error);
      const job = await getJSON(`/api/follow/jobs/${job_id}`);
      if (job.status === "error" || fp.render_error) throw new Error(fp.render_error || job.error);
      if (Date.now() - started > 390000) throw new Error("합치기 응답이 늦어지고 있어요. 다시 합치기를 눌러 주세요");
    }
    if (fp?.id === pid && fFinalReady(fp)) toast("완성 영상과 비교 영상을 만들었습니다");
  } catch (e) {
    if (fp?.id === pid) {
      fp.assembly = { status: "error", error: e.message };
      toast("합치기 실패: " + fEsc(e.message), "bad");
    }
  } finally {
    clearInterval(fAssembleTick); fAssembleTick = null; fAssembleRun = null;
    if (fp?.id === pid) {
      if (fFinalReady(fp)) fSetStep(4);
      fRenderAll();
    }
  }
}

async function fInit() {
  fSetup();
  fLoadMotions();
  // app.js init 이 인물/배경/목소리를 불러올 때까지 잠깐 기다림
  for (let i = 0; i < 50 && !(state.characters.length && state.voices.length); i++) await new Promise((r) => setTimeout(r, 100));
  if (new URLSearchParams(location.search).has("admin")) fStore("aivp.admin", 1);
  $("mode-admin").hidden = fLoad("aivp.admin") !== "1";
  $("mode-switch").hidden = $("mode-admin").hidden;  // 따라하기 하나만 남아서 관리자일 때만 전환 버튼을 보여 줌
  const studioHome = new URLSearchParams(location.search).get("studio") === "1";
  const saved = !studioHome && parseInt(fLoad(F_PROJECT_KEY) || "", 10);
  if (saved) { try { fp = await getJSON(`/api/follow/${saved}`); } catch { fStore(F_PROJECT_KEY, null); } }
  let mode = studioHome ? "follow" : fLoad(F_MODE_KEY) || "follow";
  if (mode !== "admin" || $("mode-admin").hidden) mode = "follow";
  if (fp && !!fp.locked === (mode === "admin")) { fp = null; fStore(F_PROJECT_KEY, null); }
  fAdmin = mode === "admin";
  setMode(mode);
}
document.addEventListener("DOMContentLoaded", fInit);


// ---------------------------------------------------------------- 번역기
let trTarget = "en";
function trSetDir(target) {
  trTarget = target;
  document.querySelectorAll("[data-tr]").forEach((b) => b.classList.toggle("active", b.dataset.tr === target));
}
function trOpen(text, target, run) {
  $("tr-panel").hidden = false;
  if (text != null) $("tr-in").value = text;
  if (target) trSetDir(target);
  if (run) trGo();
}
async function trGo() {
  const text = $("tr-in").value.trim();
  if (!text) return;
  $("tr-go").disabled = true;
  $("tr-status").textContent = "번역 중… (영상 만드는 중이면 조금 더 걸려요)";
  try {
    const r = await postJSON("/api/translate", { text, target: trTarget });
    $("tr-out").value = r.text;
    $("tr-status").textContent = r.cached ? "완료 (저장된 번역)" : "완료";
  } catch (e) {
    let msg = e.message; try { msg = JSON.parse(msg).detail || msg; } catch {}
    $("tr-status").textContent = "실패: " + msg;
  }
  $("tr-go").disabled = false;
}
document.addEventListener("DOMContentLoaded", () => {
  $("f-save-preset").addEventListener("click", async (e) => {
    if (!fp) return;
    e.currentTarget.disabled = true;
    try {
      const saved = await postJSON(`/api/follow/${fp.id}/save-preset`, {});
      toast(`「${fEsc(saved.title)}」 저장 완료. 영상 선택 목록에서 같은 기준으로 다시 만들 수 있어요.`, "info", 6000);
    } catch (err) { toast(fEsc(err.message), "bad"); }
    finally { $("f-save-preset").disabled = false; }
  });
  $("tr-open").addEventListener("click", () => { $("tr-panel").hidden = !$("tr-panel").hidden; });
  $("tr-close").addEventListener("click", () => { $("tr-panel").hidden = true; });
  document.querySelectorAll("[data-tr]").forEach((b) => b.addEventListener("click", () => trSetDir(b.dataset.tr)));
  $("tr-go").addEventListener("click", trGo);
  $("tr-in").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) trGo(); });
  $("tr-swap").addEventListener("click", () => {
    if (!$("tr-out").value) return;
    $("tr-in").value = $("tr-out").value; $("tr-out").value = "";
    trSetDir(trTarget === "en" ? "ko" : "en");
  });
  $("tr-copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("tr-out").value); $("tr-status").textContent = "복사했습니다"; }
    catch { $("tr-out").select(); document.execCommand("copy"); }
  });
});


// ---------------------------------------------------------------- 오른쪽 해설 패널 + 프롬프트 만들기
let fLessonTimer = null;
function fShowLesson(cut) {
  const c = cut || fp.cuts[fCutIdx];
  if (!c) return;
  $("f-lesson-body").innerHTML = c.prompt_parts.map((p) => `
    <div class="f-part f-part-${p.key}">
      <div class="f-part-label">${fEsc(p.label)}</div>
      <div class="f-part-body"><div class="f-part-note">${fEsc(p.note)}</div><code>${fEsc(p.text)}</code>
        ${p.text_ko ? `<div class="f-trans">한국어 · ${fEsc(p.text_ko)}</div>` : ""}</div>
    </div>`).join("");
  $("f-lesson-panel").hidden = false;
  clearTimeout(fLessonTimer);
  fLessonTimer = setTimeout(() => { $("f-lesson-panel").hidden = true; }, 20000);
}

function fBuilderInit() {
  const opt = (arr) => arr.map((t) => `<option value="${t.key}">${fEsc(t.label)}</option>`).join("");
  $("fb-tone").innerHTML = opt((fp && fp.tone_options) || [{ key: "", label: "평범하게" }]);
  $("fb-motion").innerHTML = opt((fp && fp.motion_options) || [{ key: "", label: "고정" }]);
}

async function fBuilderMake() {
  const who = $("fb-who").value.trim() || "a young person";
  const place = $("fb-place").value.trim() || "a board-game cafe";
  const look = $("fb-look").value;
  const action = $("fb-action").value.trim();
  const toneLabel = $("fb-tone").selectedOptions[0] ? $("fb-tone").selectedOptions[0].textContent : "";
  const motionLabel = $("fb-motion").selectedOptions[0] ? $("fb-motion").selectedOptions[0].textContent : "";
  $("fb-make").disabled = true;
  try {
    // 한국어로 적어도 되게: 사람/장소/행동만 영어로 옮겨서 문장을 조립
    const [whoEn, placeEn, actionEn] = await Promise.all([
      postJSON("/api/translate", { text: who, target: "en" }).then((r) => r.text),
      postJSON("/api/translate", { text: place, target: "en" }).then((r) => r.text),
      action ? postJSON("/api/translate", { text: action, target: "en" }).then((r) => r.text) : Promise.resolve(""),
    ]);
    const gaze = look === "camera"
      ? "The person looks straight into the camera."
      : `The person is talking with a friend just off-screen to the ${look}; they keep looking off-camera to the ${look} and never look into the camera lens.`;
    $("fb-out").value = [
      `A 2-second medium close-up from a candid drama scene filmed on a cinema camera, one person in frame.`,
      `The person is ${whoEn}.`, `Location: ${placeEn}, softly out of focus.`, gaze,
      toneLabel && toneLabel !== "평범하게" ? `The line is delivered in a "${toneLabel}" mood and the face matches it.` : "",
      motionLabel && motionLabel !== "고정" ? `Movement: ${motionLabel}.` : "",
      actionEn ? `Action: ${actionEn}` : "",
      `Camera: handheld medium close-up with a very slight natural sway, shallow depth of field, no zoom, no pan, no cut.`,
    ].filter(Boolean).join(" ");
  } catch (e) { toast("만들기 실패: " + fEsc(e.message), "bad"); }
  $("fb-make").disabled = false;
}

document.addEventListener("DOMContentLoaded", () => {
  $("f-lesson-open").addEventListener("click", () => fShowLesson());
  $("f-lesson-close").addEventListener("click", () => { $("f-lesson-panel").hidden = true; });
  $("f-builder-open").addEventListener("click", () => {
    const b = $("f-builder");
    b.hidden = !b.hidden;
    if (!b.hidden) fBuilderInit();
  });
  $("fb-make").addEventListener("click", fBuilderMake);
  $("fb-copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("fb-out").value); toast("복사했습니다", "info", 2500); } catch {}
  });
  $("fb-ko").addEventListener("click", () => trOpen($("fb-out").value, "ko", true));
});

// ---------------------------------------------------------------- 배경: 예시 · 직접 쓰기 · ChatGPT로 만들기
let fBgInfo = null;       // {examples, tips, writing_examples, openai}
let fBgBusy = false;
let fBgSampleOffset = -1;
let fBgPickedSamples = [];

function fPickBgSamples(step = false) {
  if (!fBgInfo || !fBgInfo.writing_examples || !fBgInfo.writing_examples.length) return;
  const pool = fBgInfo.writing_examples;
  if (pool.length <= 3) {
    fBgPickedSamples = pool.map((item, idx) => ({ ...item, origIndex: idx }));
    return;
  }
  if (fBgSampleOffset < 0) {
    // 최초 접속/새로고침 시 매번 다른 3개 추천
    fBgSampleOffset = Math.floor(Math.random() * pool.length);
  } else if (step) {
    // '다른 추천 보기' 클릭 시 다음 3개로 순환
    fBgSampleOffset = (fBgSampleOffset + 3) % pool.length;
  }
  fBgPickedSamples = [];
  for (let i = 0; i < 3; i++) {
    const idx = (fBgSampleOffset + i) % pool.length;
    fBgPickedSamples.push({ ...pool[idx], origIndex: idx });
  }
}

function fRenderBgSamples() {
  if (!$("f-bg-samples") || !fBgPickedSamples.length) return;
  $("f-bg-samples").innerHTML = fBgPickedSamples.map((w, i) => `
    <button type="button" class="f-bg-sample" data-i="${i}">
      <span class="f-bg-sample-n">예시 ${i + 1}</span>${w.tag ? `<span class="f-bg-sample-tag">${fEsc(w.tag)}</span>` : ""}
      <span class="f-bg-ko">${fEsc(w.ko)}</span></button>`).join("");
  $("f-bg-samples").querySelectorAll(".f-bg-sample").forEach((btn) => btn.addEventListener("click", () => {
    const item = fBgPickedSamples[+btn.dataset.i];
    if (item) {
      $("f-bg-text").value = item.ko;
      $("f-bg-text").focus();
    }
  }));
}
const fErrText = (e) => { try { return JSON.parse(e.message).detail || e.message; } catch { return e.message; } };

// 배경은 컷마다가 아니라 3컷씩 묶어서 정한다 (서버 fr.BG_GROUP). 컷마다 배경을 바꾸면 배경 그림 + 인물 사진을 컷마다
// 새로 그려 10초 영상이 20~40분 걸렸다 (2026-10-16). "1~3번 컷"처럼 그 컷이 속한 묶음을 돌려준다.
function fBgGroupCuts(pos) {
  const g = (fp && fp.bg_group) || 3;
  const a = Math.floor(pos / g) * g;
  const n = fp && fp.cuts ? fp.cuts.length : a + g;
  return [a, Math.min(a + g, n) - 1];
}
function fBgGroup(pos) {
  const [a, b] = fBgGroupCuts(pos);
  return a === b ? `${a + 1}번 컷` : `${a + 1}~${b + 1}번 컷`;
}
// 배경은 묶음의 첫 컷(1·4·7번…)에서만 정한다
function fIsBgGroupStart(pos) {
  return fBgGroupCuts(pos)[0] === pos;
}
// 만들고 다음 컷으로 넘어갈 때: 새 묶음의 첫 컷이면 1단계(배경), 아니면 2단계(인물 & 목소리)
// (2026-10-20 사용자: "만들 때 다시 돌아가야지 인물로" -- 컷마다 배경 → 인물 → 컷 편집 순서로 돈다)
function fGoToCutStep(prefix = "") {
  const start = fIsBgGroupStart(fCutIdx);
  fSetStep(start ? 1 : 2);
  toast(start ? `${prefix}컷 ${fCutIdx + 1}로 넘어왔어요 — 새 배경 묶음(${fBgGroup(fCutIdx)})이라 배경부터 정해요`
    : `${prefix}컷 ${fCutIdx + 1}로 넘어왔어요 — 배경은 ${fBgGroup(fCutIdx)} 공통이라 인물 & 목소리부터 봐요`, "info", 4000);
}

async function fLoadBgInfo(force) {
  if (!fBgInfo || force) {
    try { fBgInfo = await getJSON("/api/follow/backgrounds/examples"); } catch { fBgInfo = null; }
  }
  fRenderBgPanel();
}

// 같은 장소 다른 구도 (서버 bg_angles): ⭐ 장소마다 카메라만 돌린 사진들이 examples[].angles 로 온다.
// id → { bg: 그 사진, root: 그 ⭐ 장소 }
function fBgFind(id) {
  if (!fBgInfo || !id) return null;
  for (const x of fBgInfo.examples) {
    if (x.id === id) return { bg: x, root: x };
    const a = (x.angles || []).find((v) => v.id === id);
    if (a) return { bg: a, root: x };
  }
  return null;
}

const F_BG_MAX = 8;  // 저장된 배경은 이만큼만 보여 준다 ("다른 배경 고르기" 창)
const F_BG_FRONT = 4;  // 1단계 화면에 바로 보이는 배경
let fBgShown = null;   // 지난번 그린 배경 목록 (창에서 쓴다)

// 다른 배경 고르기: 인물 고르기처럼 가운데 창에 사진 카드로 (2026-10-20 사용자)
function fOpenBgPicker() {
  const s = fBgShown;
  if (!s || s.locked) return;
  let modal = $("f-bgpick-modal");
  if (!modal) {
    modal = document.createElement("div");
    modal.id = "f-bgpick-modal";
    modal.className = "f-pick-modal";
    modal.addEventListener("click", (e) => { if (e.target === modal || e.target.closest(".f-pick-close")) modal.hidden = true; });
    document.body.appendChild(modal);
  }
  const cut = s.curCut;
  modal.innerHTML = `
    <div class="f-pick-box">
      <div class="f-pick-head">
        ${cut && cut.ref_thumb_url ? `<img class="f-bgpick-thumb" src="${cut.ref_thumb_url}" alt="" />` : ""}
        <div><b>${cut ? fEsc(fBgGroup(cut.position)) : "이 영상"} 배경 고르기</b>
          <div class="mini-note">누르면 이 묶음의 배경이 바로 바뀌어요.</div></div>
        <button type="button" class="btn f-pick-close">닫기</button>
      </div>
      <div class="f-pick-grid f-bgpick-grid">
        ${s.list.map((x) => `
          <button type="button" class="f-pick-tile f-bgpick-tile ${x.id === s.curCutBgId ? "now" : ""}" data-bg="${x.id}">
            <img src="${x.image_url}" alt="" draggable="false" />
            <span class="f-pick-name">${fEsc(x.name)}</span>
            ${x.id === s.curCutBgId ? `<span class="f-pick-tag now">지금 쓰는 배경</span>` : x.recommended && !s.allRec ? `<span class="f-pick-tag rec">⭐ 추천</span>` : ""}
          </button>`).join("")}
      </div>
    </div>`;
  modal.querySelectorAll("[data-bg]").forEach((t) => t.addEventListener("click", () => {
    const id = +t.dataset.bg;
    modal.hidden = true;
    if (id === s.curCutBgId) return;
    const x = s.list.find((b) => b.id === id);
    fBgUse(id, cut ? cut.id : null, x ? x.name : "");
  }));
  modal.hidden = false;
}

function fRenderBgPanel() {
  if (!fp || !$("f-bgpanel")) return;
  const curCut = (fp.cuts && fp.cuts[fCutIdx]) ? fp.cuts[fCutIdx] : null;
  const curCutBgId = curCut ? (curCut.background_id || fp.background_id) : fp.background_id;
  // 묶음의 첫 컷이 아니면 배경을 바꿀 수 없다 (그 묶음의 첫 컷에서만): 컷마다 배경을 바꾸면 묶음 전체가 매번 바뀌었다
  const locked = !!curCut && !fIsBgGroupStart(curCut.position);
  const groupStart = curCut ? fBgGroupCuts(curCut.position)[0] : 0;
  // 2026-10-20: "지금 배경" 칸(사진 + 긴 설명 글)은 뺐다 -- 지금 배경은 저장된 배경 줄의 첫 카드(테두리)로 보인다.
  // 묶음의 첫 컷이 아닐 때의 잠금 안내만 남긴다.
  $("f-bg-current").hidden = !locked;
  $("f-bg-current").innerHTML = locked ? `
      <div class="f-bg-locked">이 배경은 ${fBgGroup(curCut.position)} 공통이라 여기서는 바꿀 수 없어요. 배경은 ${groupStart + 1}번 컷에서 정해요.
        <button type="button" class="btn btn-sm btn-primary" id="f-bg-skip">인물 &amp; 목소리로 →</button>
        <button type="button" class="btn btn-sm" id="f-bg-goto-start">${groupStart + 1}번 컷 배경으로</button></div>` : "";
  if (locked) {
    $("f-bg-skip").addEventListener("click", () => fSetStep(2));
    $("f-bg-goto-start").addEventListener("click", () => { fCutIdx = groupStart; fSetStep(1); fRenderStrip(); fRenderEditor(); });
  }
  $("f-bgpanel").classList.toggle("f-bg-is-locked", locked);
  // 현재 컷 미리보기 (원본 장면) + 이 배경이 들어가는 컷 묶음
  if ($("f-bg-preview-img") && curCut) $("f-bg-preview-img").src = curCut.ref_thumb_url || "";
  if ($("f-bg-preview-badge")) $("f-bg-preview-badge").textContent = `컷 ${fCutIdx + 1}`;
  if ($("f-bg-group-note") && curCut) $("f-bg-group-note").textContent = fBgGroup(curCut.position);
  fRenderBgReady();
  if (!fBgInfo) { $("f-bg-examples").innerHTML = `<span class="mini-note">불러오는 중…</span>`; return; }
  // 2026-10-20 시안: 추천 배경 3개만 크게 (누르면 바로 적용, 고른 것은 ✓) · 나머지는 고급 설정 안 "저장된 배경 더 보기"
  // (모두 합쳐 8개까지): 이 컷 배경 → 이번 영상에 쓴 배경(직접 만든 것 포함) → ⭐ 추천 → 최근 것
  const usedBg = new Set(fp.cuts.map((k) => k.background_id).filter(Boolean));
  const shownBg = [];
  const addBg = (x) => { if (x && shownBg.length < F_BG_MAX && !shownBg.includes(x)) shownBg.push(x); };
  // 2026-10-22 사용자: 배경 만들기는 없애고 8개 배경만 -- 인물이 미리 합성돼 있는 것도 이 8개(⭐ 추천)다
  const choices = fp.locked ? fBgInfo.examples.filter((x) => x.recommended) : fBgInfo.examples;
  $("f-step-1").classList.toggle("f-viewer", !!fp.locked);
  addBg(choices.find((x) => x.id === curCutBgId));
  choices.filter((x) => usedBg.has(x.id)).forEach(addBg);
  choices.filter((x) => x.recommended).forEach(addBg);
  [...choices].sort((a, b) => b.id - a.id).forEach(addBg);
  const shortKo = (t) => { const s = (t || "").split(/[.,·]/)[0].trim(); return s.length > 34 ? s.slice(0, 33) + "…" : s; };
  // 2026-10-20 사용자: 앞에는 4개만 크게, 나머지는 오른쪽 아래 "다른 배경 고르기" 창 (인물 고르기처럼)
  void shortKo;
  const allRec = shownBg.every((x) => x.recommended);  // 다 추천이면 별표가 의미가 없다
  const bgCard = (x) => `
    <button type="button" class="f-bg-card ${curCutBgId === x.id ? "active" : ""}" data-id="${x.id}" ${locked ? "disabled" : ""} title="${fEsc(x.prompt_ko || x.name)}">
      <img src="${x.image_url}" alt="" draggable="false" />
      ${curCutBgId === x.id ? `<span class="f-bg-check">✓</span>` : ""}
      <b>${x.recommended && !allRec ? "⭐ " : ""}${fEsc(x.name)}</b>
    </button>`;
  // 2026-10-30 사용자: 앞 묶음에서 배경을 골랐으면 다음 묶음은 그 장소를 카메라 구도만 조금 바꾼 사진들을 싹 다
  // 보여 준다 (처음 구도 + 다른 구도 5 = 6장, 3 x 2). 다른 장소는 그대로 "다른 배경 고르기" 창에서.
  const prevCut = curCut && groupStart > 0 ? fp.cuts[groupStart - 1] : null;
  const prevRoot = prevCut ? (fBgFind(prevCut.background_id || fp.background_id) || {}).root : null;
  const family = prevRoot && (prevRoot.angles || []).length
    ? [{ id: prevRoot.id, name: prevRoot.name, label: "처음 구도", image_url: prevRoot.image_url }, ...prevRoot.angles] : null;
  const angleCard = (x) => `
    <button type="button" class="f-bg-card ${curCutBgId === x.id ? "active" : ""}" data-id="${x.id}" ${locked ? "disabled" : ""} title="${fEsc(x.name)}">
      <img src="${x.image_url}" alt="" draggable="false" />
      ${curCutBgId === x.id ? `<span class="f-bg-check">✓</span>` : ""}
      <b>${fEsc(x.label)}</b>
    </button>`;
  if ($("f-bg-rec-title")) $("f-bg-rec-title").textContent = family ? `${prevRoot.name} · 같은 장소 다른 구도` : "배경 고르기";
  // 배경 설명 카드가 빠진 따라하는 사람 화면은 자리가 남아서 6개 (3 x 2), 나머지는 "다른 배경 고르기"
  $("f-bg-examples").innerHTML = family ? family.map(angleCard).join("")
    : shownBg.slice(0, fp.locked ? 6 : F_BG_FRONT).map(bgCard).join("");
  $("f-bg-examples").classList.toggle("f-bg-angles", !!family);
  fBgShown = { list: shownBg, allRec, curCutBgId, locked, curCut };
  if ($("f-bg-more-open")) {
    $("f-bg-more-open").disabled = locked;
    $("f-bg-more-open").onclick = () => fOpenBgPicker();
  }
  fPickBgSamples(false);
  fRenderBgSamples();
  if ($("f-bg-sample-refresh")) {
    $("f-bg-sample-refresh").onclick = () => {
      fPickBgSamples(true);
      fRenderBgSamples();
      toast("새로운 배경 예시 3개를 추천했어요!", "info", 2000);
    };
  }
  $("f-bg-tips").innerHTML = `
    <ol class="f-bg-tiplist">${fBgInfo.tips.map((t) => `<li>${fEsc(t.ko)}</li>`).join("")}</ol>`;
  $("f-bg-gen").title = "AI가 문장을 정리해서 이 PC에서 그려요 (비용 없음, 보통 20~40초)";
  $("f-bgpanel").querySelectorAll(".f-bg-card[data-id]").forEach((card) => card.addEventListener("click", () => {
    const id = +card.dataset.id; const x = fBgFind(id);
    if (locked || id === curCutBgId) return;
    fBgUse(id, curCut ? curCut.id : null, x ? x.bg.name : "");
  }));

  const left = fBgLeft();
  const off = locked || left <= 0;
  if ($("f-bg-gen")) {
    $("f-bg-gen").disabled = off;
    $("f-bg-gen").innerHTML = fBgActiveJob ? `배경 만들기 <span class="badge" style="margin-left:4px">+ 대기열</span>` : "배경 만들기";
  }
  if ($("f-bg-direct")) $("f-bg-direct").disabled = off;
  if ($("f-bg-orig")) $("f-bg-orig").disabled = locked;
  fShowBgRefined();
}

// 배경 만들기 남은 횟수: 한 영상에 8번까지 (서버 BG_LIMIT, 2026-10-20). 대기열에 넣은 것도 미리 뺀다.
function fBgLeft() {
  const limit = (fp && fp.bg_limit) || 8;
  const made = (fp && fp.bg_made) || 0;
  return Math.max(0, limit - made - (fBgActiveJob ? 1 : 0) - fBgQueue.length);
}

// 배경 설정 카드 오른쪽 위 상태 + 아래 남은 횟수
function fRenderBgReady() {
  const h = window.appHealth || { comfyui: true };
  const box = $("f-bg-ready");
  if (box) {
    box.innerHTML = fBgActiveJob ? `<span class="spinner"></span> 배경 그리는 중…`
      : h.comfyui ? `<i class="dot dot-ok"></i> 합성 준비 완료`
      : `<i class="dot dot-bad"></i> 영상 프로그램(ComfyUI)이 꺼져 있어요`;
  }
  const q = $("f-bg-quota");
  if (q && fp) {
    const limit = fp.bg_limit || 8;
    const left = fBgLeft();
    q.innerHTML = `<i class="dot ${left > 0 ? "dot-ok" : "dot-bad"}"></i> 배경 만들기 남은 횟수 <b>${left}/${limit}</b> <span>(이 영상)</span>${fHelp("한 영상에서 새 배경은 8번까지 만들 수 있어요. 다 쓰면 추천 배경이나 저장된 배경을 골라 주세요.")}`;
  }
}

// ---------------------------------------------------------------- 배경 즉시 적용 (Non-blocking) & FIFO 대기열
// 1) "이 배경 쓰기": 이미 저장된 배경이므로 렌더나 다른 작업과 상관없이 '즉시' 현재 컷에 적용
async function fBgUse(bgId, cutId, bgName, isOriginal = false) {
  try {
    const curCut = (fp && fp.cuts && fp.cuts[fCutIdx]) ? fp.cuts[fCutIdx] : null;
    const targetCutId = cutId !== undefined ? cutId : (curCut ? curCut.id : null);
    const cutPos = curCut ? curCut.position : fCutIdx;

    // 즉시 UI 낙관적 반영 (같은 3컷 묶음 전체)
    if (curCut && targetCutId === curCut.id) {
      const [ga, gb] = fBgGroupCuts(curCut.position);
      const found = isOriginal ? null : fBgFind(bgId);
      const bObj = found ? { ...found.root, ...found.bg } : null;  // 다른 구도: 이름·사진은 그 사진, 설명은 장소 것
      for (const cut of fp.cuts.filter((x) => x.position >= ga && x.position <= gb)) {
        cut.background_id = isOriginal ? null : bgId;
        if (isOriginal) {
          cut.background = fp.background || {};
        } else if (bObj) {
          cut.background = {
            id: bObj.id,
            name: bObj.name,
            image_url: bObj.image_url,
            prompt_en: bObj.prompt_en,
            prompt_ko: bObj.prompt_ko || "",
          };
        }
      }
      fRenderBgPanel();
    }

    const payload = isOriginal ? { original: true, cut_id: targetCutId } : { background_id: bgId, cut_id: targetCutId };
    fp = await postJSON(`/api/follow/${fp.id}/background/use`, payload);
    fRenderAll();
    toast(`[${fBgGroup(cutPos)}] '${bgName || "선택한"}' 배경 바로 적용 완료`, "ok", 3000);
  } catch (e) {
    toast(`배경 적용 실패: ${fEsc(fErrText(e))}`, "bad", 5000);
  }
}

// 2) 배경 생성 FIFO 큐: 앞선 배경 생성이 진행 중이면 대기열에 등록되고 완료 후 순차 자동 실행
function fQueueBgGenerate(item) {
  if (!fBgActiveJob) {
    fRunBgJob(item);
  } else {
    fBgQueue.push(item);
    fRenderBgPanel();
    toast(`[${fBgGroup(item.cut_pos)}] 배경 생성 요청이 대기열에 등록되었습니다 (대기 ${fBgQueue.length}번째). 앞 작업 완료 후 자동으로 생성됩니다.`, "info", 5000);
  }
}

async function fRunBgJob(item) {
  fBgActiveJob = item;
  item.startedAt = Date.now();
  const estSec = item.en ? 25 : 35;
  const label = (item.en || item.refine === false ? "" : "AI 문장 정리 + ") + "배경 사진 그리는 중";

  fRenderBgPanel();

  clearInterval(fBgTick);
  fBgTick = setInterval(() => {
    if (!fBgActiveJob || $("follow").hidden) {
      clearInterval(fBgTick);
      fBgTick = null;
      return;
    }
    const elapsed = Math.round((Date.now() - item.startedAt) / 1000);
    const left = Math.max(0, estSec - elapsed);  // 이 줄이 빠져 있어 1초마다 오류가 나고 진행 표시가 멈춰 있었다
    const totalEst = Math.max(estSec, elapsed + left);
    if ($("f-bg-status")) {
      $("f-bg-status").innerHTML = `<span class="spinner"></span> <b>[${fBgGroup(item.cut_pos)}] ${label}</b> · 경과 <b>${fTime(elapsed)}</b> · ${left > 0 ? `남은 시간 약 <b>${left}초</b>` : "마무리 중…"} · 총 예상 약 <b>${fTime(totalEst)}</b>` +
        (fBgQueue.length ? `<div class="f-bg-queue-bar"><b>대기열 (${fBgQueue.length}개):</b> ${fBgQueue.map((q, idx) => `<span class="f-bg-queue-item">[${fBgGroup(q.cut_pos)}] ${fEsc(q.name || q.text.slice(0, 10))} (대기 ${idx + 1}번째)</span>`).join(" ")}</div>` : "");
    }
  }, 1000);

  if ($("f-bg-status")) {
    $("f-bg-status").innerHTML = `<span class="spinner"></span> <b>[${fBgGroup(item.cut_pos)}] ${label}</b> (예상 약 ${estSec}초 소요)…` +
      (fBgQueue.length ? `<div class="f-bg-queue-bar"><b>대기열 (${fBgQueue.length}개):</b> ${fBgQueue.map((q, idx) => `<span class="f-bg-queue-item">[${fBgGroup(q.cut_pos)}] ${fEsc(q.name || q.text.slice(0, 10))} (대기 ${idx + 1}번째)</span>`).join(" ")}</div>` : "");
  }

  try {
    const payload = {
      text: item.text,
      en: item.en || null,
      name: item.name || null,
      cut_id: item.cut_id,
      refine: item.refine !== false,  // 직접 입력: AI가 문장을 고치지 않고 쓴 그대로 그린다
    };
    const r = await postJSON(`/api/follow/${fp.id}/background/generate`, payload);
    if (r.job_id) {
      for (;;) {
        await new Promise((res) => setTimeout(res, 2000));
        const j = await getJSON(`/api/follow/jobs/${r.job_id}`);
        if (j.status === "done") break;
        if (j.status === "error") throw new Error(JSON.stringify({ detail: j.error }));
      }
    }
    fp = await getJSON(`/api/follow/${fp.id}`);
    await fLoadBgInfo(true);
    toast(`[${fBgGroup(item.cut_pos)}] '${item.name || item.text.slice(0, 12)}' 배경 사진 완성! (${fTime((Date.now() - item.startedAt) / 1000)})`, "ok", 6000);
  } catch (e) {
    toast(`[${fBgGroup(item.cut_pos)}] 배경 생성 실패: ${fEsc(fErrText(e))}`, "bad", 8000);
  } finally {
    clearInterval(fBgTick);
    fBgTick = null;
    fBgActiveJob = null;
    if ($("f-bg-status")) $("f-bg-status").textContent = "";
    fRenderAll();

    // FIFO 대기열: 다음 작업이 있으면 순차적으로 실행
    if (fBgQueue.length > 0) {
      const nextItem = fBgQueue.shift();
      toast(`대기 중이던 [${fBgGroup(nextItem.cut_pos)}] 배경 사진 생성을 시작합니다!`, "info", 4000);
      fRunBgJob(nextItem);
    }
  }
}

// 배경: 대충 쓴 장소를 gemma가 "빈 장소 사진"용 한국어·영어 프롬프트로 정리 (2026-10-02)
let fBgRefined = null;
function fShowBgRefined() {
  const box = $("f-bg-refined");
  const r = fBgRefined;
  if (!r || $("f-bg-text").value.trim() !== r.ko) { box.hidden = true; return; }
  box.innerHTML = `<b>AI가 정리했어요${r.sec ? ` (${fTime(r.sec)})` : ""}</b> · 이름: ${fEsc(r.name)}
    <span class="mini-note">마음에 들면 바로 "배경 만들기", 고쳐 써도 돼요</span>`;
  box.hidden = false;
}

async function fBgRefine() {
  const text = $("f-bg-text").value.trim();
  if (!text) { toast("배경을 대충이라도 먼저 적어 주세요 (예: 비오는 밤 편의점)", "bad", 4000); return; }
  const btn = $("f-bg-refine"); btn.disabled = true;
  const t0 = Date.now();
  const estRefine = 6;
  const tick = setInterval(() => {
    const elapsed = Math.round((Date.now() - t0) / 1000);
    const left = Math.max(0, estRefine - elapsed);
    const totalEst = Math.max(estRefine, elapsed + left);
    $("f-bg-status").innerHTML = `<span class="spinner"></span> AI가 배경 문장을 정리하는 중… 경과 <b>${fTime(elapsed)}</b> · ${left > 0 ? `남은 시간 약 <b>${left}초</b>` : "마무리 중…"} · 총 예상 약 <b>${fTime(totalEst)}</b>`;
  }, 1000);
  try {
    fBgRefined = await postJSON(`/api/follow/${fp.id}/refine`, { kind: "background", text });
    $("f-bg-text").value = fBgRefined.ko;
    fShowBgRefined();
    $("f-bg-status").textContent = "";
  } catch (e) { $("f-bg-status").textContent = ""; toast(fEsc(e.message), "bad", 8000); }
  clearInterval(tick);
  btn.disabled = false;
}

function fSetupBgPanel() {
  // 배경 만들기 = AI가 문장을 정리해서 그림 · 직접 입력 = 쓴 그대로(번역만) 그림 (2026-10-20 시안)
  const make = (refine) => {
    const text = $("f-bg-text").value.trim();
    if (!text) { toast("만들 배경을 먼저 적어 주세요 (고급 설정의 예시를 눌러도 돼요)", "bad"); return; }
    if (fBgLeft() <= 0) { toast(`이 영상에서는 배경을 ${(fp && fp.bg_limit) || 8}번까지 만들 수 있어요 — 추천 배경이나 저장된 배경을 골라 주세요`, "bad", 5000); return; }
    const r = refine && fBgRefined && text === fBgRefined.ko ? fBgRefined : null;
    const curCut = (fp && fp.cuts && fp.cuts[fCutIdx]) ? fp.cuts[fCutIdx] : null;
    fQueueBgGenerate({
      text,
      en: r ? r.en : null,
      name: r ? r.name : null,
      refine,
      cut_id: curCut ? curCut.id : null,
      cut_pos: curCut ? curCut.position : fCutIdx,
    });
    fRenderBgReady();
  };
  $("f-bg-gen").addEventListener("click", () => make(true));
  if ($("f-bg-direct")) $("f-bg-direct").addEventListener("click", () => make(false));
  if ($("f-bg-refine")) $("f-bg-refine").addEventListener("click", fBgRefine);
  $("f-bg-text").addEventListener("input", fShowBgRefined);
  $("f-bg-orig").addEventListener("click", () => {
    const curCut = (fp && fp.cuts && fp.cuts[fCutIdx]) ? fp.cuts[fCutIdx] : null;
    fBgUse(null, curCut ? curCut.id : null, "원본", true);
  });
}
