// 두 화자 8컷 테스트 (2026-11-10) — 사이드바 메뉴 · /api/duo
// 원본의 세 사람 = A·B·C. 컷마다 화면의 두 사람(쌍)을 고르고 대사 여러 줄(줄마다 화자, 위가 먼저). 배경은 1~3 / 4~6 / 7~8컷 단위.
const DUO_LABELS = ["A", "B", "C"];
const DUO_PAIRS = [["A", "B"], ["A", "C"], ["B", "C"]];
const DUO_MAX_LINES = 6;
const DUO_VIEW_KEY = "aivp.view";
const DUO_ID_KEY = "aivp.duoId";
const dEsc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const dStore = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, String(v)); } catch {} };
const dLoad = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
const dErr = (e) => { let m = e.message || String(e); try { m = JSON.parse(m).detail || m; } catch {} return typeof m === "string" ? m : JSON.stringify(m); };

let duo = null;            // the open test (server detail)
let duoLib = { characters: [], voices: [], backgrounds: [] };
let duoPoll = null;
let duoDirty = false;      // typed but not saved
const BLOCK_NAMES = ["1~3컷", "4~6컷", "7~8컷"];

// ---------------------------------------------------------------- 화면 전환 (사이드바)
window.duoShown = () => !$("duo").hidden || !$("duo10").hidden || !$("trio").hidden;
function duoShowView(view) {
  const isDuo = view === "duo";
  const isTen = view === "duo10";
  const isTrio = view === "trio";
  dStore(DUO_VIEW_KEY, view);
  const url = new URL(location.href);
  if (isTen || isTrio) url.searchParams.set("view", view);
  else url.searchParams.delete("view");
  history.replaceState(null, "", url);
  $("duo").hidden = !isDuo;
  $("duo10").hidden = !isTen;
  $("trio").hidden = !isTrio;
  if (isDuo || isTen || isTrio) { $("follow").hidden = true; $("wiz").hidden = true; $("stepper").hidden = true; }
  else {
    $("follow").hidden = false;
    if (typeof fRenderAll === "function") fRenderAll();  // 따라하기로 돌아오면 열려 있던 체험 화면을 다시 띄움
  }
  document.querySelectorAll("#sidenav .sidenav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  document.querySelector(".brand-name").textContent = isTrio ? "세 사람 한 번에 뽑기" : isTen ? "두 화자 10초 테스트" : isDuo ? "두 화자 8컷 테스트" : "유튜브 따라하기";
  if (isTen) duo10Open();
  else duo10Leave();
  if (isTrio && window.trioOpen) window.trioOpen();
  else if (window.trioLeave) window.trioLeave();
  if (isDuo) duoOpenList();
  else if (duoPoll) { clearInterval(duoPoll); duoPoll = null; }
}

// ---------------------------------------------------------------- 자료 목록
async function duoLoadLib() {
  const [characters, voices, backgrounds] = await Promise.all([
    getJSON("/api/characters"), getJSON("/api/voices"), getJSON("/api/backgrounds")]);
  duoLib = { characters, voices, backgrounds };
}

async function duoOpenList(selectId) {
  try { await duoLoadLib(); } catch (e) { toast("자료 목록을 못 불러왔어요: " + dEsc(dErr(e)), "bad"); }
  const list = await getJSON("/api/duo");
  const want = selectId ?? (parseInt(dLoad(DUO_ID_KEY) || "", 10) || (list[0] && list[0].id));
  $("duo-list").innerHTML = list.length
    ? list.map((t) => `<option value="${t.id}">${dEsc(t.title)}${t.final_url ? " ✅" : ""}</option>`).join("")
    : `<option value="">(아직 없음 — 새 테스트를 만드세요)</option>`;
  const found = list.find((t) => t.id === want);
  if (found) { $("duo-list").value = String(found.id); await duoOpen(found.id); }
  else { duo = null; $("duo-body").hidden = true; $("duo-title").value = ""; }
}

async function duoOpen(id) {
  duo = await getJSON(`/api/duo/${id}`);
  dStore(DUO_ID_KEY, id);
  duoDirty = false;
  duoRenderAll();
  duoWatch();
}

// ---------------------------------------------------------------- 그리기
function duoRenderAll() {
  $("duo-body").hidden = !duo;
  if (!duo) return;
  $("duo-title").value = duo.title;
  $("duo-fast").checked = !!duo.fast;
  DUO_LABELS.forEach(duoRenderPerson);
  duoRenderOriginal();
  duoRenderBlocks();
  duoRenderCuts();
  duoRenderProgress();
  duoRenderResults();
  duoLock(duo.running);
}

function duoRenderOriginal() {
  const o = duo.original;
  const box = $("duo-original");
  if (!o) { box.innerHTML = `<span class="mini-note">원본 영상을 찾지 못했어요</span>`; return; }
  box.innerHTML = `<div class="duo-orig-grid">
    <video id="duo-orig-video" src="${o.video_url}" controls playsinline preload="metadata"></video>
    <ol class="duo-orig-lines">${o.cuts.map((c) => `<li><button type="button" class="linklike duo-orig-play" data-s="${c.start}" data-e="${c.end}">${c.n}컷</button>
      <span class="duo-badge duo-${c.speaker}">${c.speaker}</span> ${dEsc(c.line)} <span class="mini-note">· 대화 ${c.pair.join("·")}</span></li>`).join("")}</ol></div>`;
  box.querySelectorAll(".duo-orig-play").forEach((b) => b.addEventListener("click", () => duoPlayOriginal(+b.dataset.s, +b.dataset.e)));
}

let duoOrigStop = null;
function duoPlayOriginal(start, end) {
  const v = $("duo-orig-video");
  if (!v) return;
  if (duoOrigStop) v.removeEventListener("timeupdate", duoOrigStop);
  duoOrigStop = () => { if (v.currentTime >= end) { v.pause(); v.removeEventListener("timeupdate", duoOrigStop); duoOrigStop = null; } };
  v.addEventListener("timeupdate", duoOrigStop);
  v.currentTime = start;
  v.play().catch(() => {});
  v.scrollIntoView({ behavior: "smooth", block: "center" });
}

function duoPersonName(label) {
  const p = duo && duo.people[label];
  return p && p.character ? `${label} · ${p.character.name}` : label;
}

function duoRenderPerson(label) {
  const box = document.querySelector(`.duo-person[data-label="${label}"]`);
  const p = duo.people[label];
  const chOpts = duoLib.characters.map((c) => `<option value="${c.id}" ${p.character_id === c.id ? "selected" : ""}>${dEsc(c.name)}</option>`).join("");
  const vOpts = duoLib.voices.map((v) => `<option value="${v.id}" ${p.voice_id === v.id ? "selected" : ""}>${dEsc(v.name)}</option>`).join("");
  box.innerHTML = `
    <div class="duo-person-head"><span class="duo-badge duo-${label}">${label}</span><b>화자 ${label}</b></div>
    <div class="duo-person-grid">
      <div class="duo-face">${p.character ? `<img src="${p.character.image_url}" alt="${dEsc(p.character.name)}" />` : `<span class="mini-note">사진 없음</span>`}</div>
      <div class="duo-person-fields">
        <label class="f-label">인물 사진<select class="duo-ch"><option value="">— 고르기 —</option>${chOpts}</select></label>
        <details class="duo-up"><summary>새 인물 사진 올리기</summary>
          <div class="duo-up-row">
            <input type="file" class="duo-ch-file" accept="image/*" />
            <input type="text" class="duo-ch-name" placeholder="이름" />
            <select class="duo-ch-gender"><option value="female">여자</option><option value="male">남자</option><option value="unspecified">모름</option></select>
            <button type="button" class="btn btn-sm duo-ch-up">올리기</button>
          </div>
        </details>
        <label class="f-label">목소리<select class="duo-v"><option value="">— 고르기 —</option>${vOpts}</select></label>
        ${p.voice ? `<audio controls preload="none" src="${p.voice.audio_url}"></audio>` : ""}
        <details class="duo-up"><summary>새 목소리 올리기 (5초 안팎 녹음)</summary>
          <div class="duo-up-row">
            <input type="file" class="duo-v-file" accept="audio/*" />
            <input type="text" class="duo-v-name" placeholder="이름" />
            <select class="duo-v-gender"><option value="female">여자</option><option value="male">남자</option><option value="unspecified">모름</option></select>
            <button type="button" class="btn btn-sm duo-v-up">올리기</button>
          </div>
        </details>
        <label class="f-label">옷차림·머리 (선택, 영어 권장)<input type="text" class="duo-costume" value="${dEsc(p.costume)}" placeholder="예: black hoodie, short black hair" /></label>
      </div>
    </div>`;
  box.querySelector(".duo-ch").addEventListener("change", (e) => duoSetPerson(label, { character_id: +e.target.value || null }));
  box.querySelector(".duo-v").addEventListener("change", (e) => duoSetPerson(label, { voice_id: +e.target.value || null }));
  box.querySelector(".duo-costume").addEventListener("change", (e) => duoSetPerson(label, { costume: e.target.value.trim() }));
  box.querySelector(".duo-ch-up").addEventListener("click", () => duoUpload(box, label, "character"));
  box.querySelector(".duo-v-up").addEventListener("click", () => duoUpload(box, label, "voice"));
}

async function duoSetPerson(label, fields) {
  const clean = Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== null));
  if (!Object.keys(clean).length) return;
  try {
    if (duoDirty) await duoSave(true);
    duo = await patchJSON(`/api/duo/${duo.id}/people/${label}`, clean);
    duoRenderAll();
  } catch (e) { toast(dEsc(dErr(e)), "bad"); duoRenderPerson(label); }
}

async function duoUpload(box, label, kind) {
  const isCh = kind === "character";
  const file = box.querySelector(isCh ? ".duo-ch-file" : ".duo-v-file").files[0];
  const name = box.querySelector(isCh ? ".duo-ch-name" : ".duo-v-name").value.trim();
  const gender = box.querySelector(isCh ? ".duo-ch-gender" : ".duo-v-gender").value;
  if (!file || !name) { toast("파일과 이름을 넣어 주세요", "bad"); return; }
  const fd = new FormData();
  fd.append("name", name);
  fd.append("gender", gender);
  if (isCh) { fd.append("description", name); fd.append("image", file); } else { fd.append("audio", file); }
  try {
    const r = await fetch(isCh ? "/api/characters" : "/api/voices", { method: "POST", body: fd });
    if (!r.ok) throw new Error(await r.text());
    const row = await r.json();
    await duoLoadLib();
    try { state.characters = duoLib.characters; state.voices = duoLib.voices; } catch {}
    toast(`${isCh ? "인물 사진" : "목소리"} '${dEsc(name)}' 올렸어요 → ${label}에 넣었어요`);
    await duoSetPerson(label, isCh ? { character_id: row.id } : { voice_id: row.id });
  } catch (e) { toast("올리기 실패: " + dEsc(dErr(e)), "bad"); }
}

function duoBgOptions(sel) {
  return `<option value="">— 배경 고르기 —</option>` + duoLib.backgrounds.map((b) =>
    `<option value="${b.id}" ${sel === b.id ? "selected" : ""}>${dEsc(b.name)}</option>`).join("");
}

function duoRenderBlocks() {
  duoSyncKeep();
  const b0 = duo.blocks[0];
  const bg0 = duoLib.backgrounds.find((x) => x.id === b0.bg_id);
  $("duo-blocks").innerHTML = `<div class="duo-block" data-i="0">
      <div class="duo-block-head"><b>1~8컷 배경</b></div>
      <select class="duo-bg">${duoBgOptions(b0.bg_id)}</select>
      <div class="duo-bg-thumb">${bg0 ? `<img src="/media/${dEsc(bg0.image_path)}" alt="" />` : `<span class="mini-note">배경을 고르세요</span>`}</div>
    </div>`;
  $("duo-blocks").querySelector(".duo-bg").addEventListener("change", (e) => {
    duo.blocks[0].bg_id = +e.target.value || null; duoDirty = true; duoSyncKeep(); duoRenderBlocks(); duoRenderCuts();
  });
}

function duoRenderBlocksOld() {
  $("duo-blocks").innerHTML = duo.blocks.map((b, i) => {
    const bg = duoLib.backgrounds.find((x) => x.id === b.bg_id);
    const keepable = i > 0;
    return `<div class="duo-block" data-i="${i}">
      <div class="duo-block-head"><b>${BLOCK_NAMES[i]}</b></div>
      ${keepable ? `<div class="chip-row duo-keep">
        <button type="button" class="chip ${b.keep ? "active" : ""}" data-keep="1">앞 배경 유지</button>
        <button type="button" class="chip ${b.keep ? "" : "active"}" data-keep="0">새 배경</button></div>` : ""}
      <select class="duo-bg" ${b.keep ? "disabled" : ""}>${duoBgOptions(b.bg_id)}</select>
      <div class="duo-bg-thumb">${bg ? `<img src="/media/${dEsc(bg.image_path)}" alt="" />` : `<span class="mini-note">${b.keep ? "앞 구간과 같은 배경" : "배경을 고르세요"}</span>`}</div>
    </div>`;
  }).join("");
  $("duo-blocks").querySelectorAll(".duo-block").forEach((el) => {
    const i = +el.dataset.i;
    el.querySelector(".duo-bg").addEventListener("change", (e) => {
      duo.blocks[i].bg_id = +e.target.value || null; duo.blocks[i].keep = false; duoDirty = true; duoSyncKeep(); duoRenderBlocks();
    });
    el.querySelectorAll("[data-keep]").forEach((b) => b.addEventListener("click", () => {
      duo.blocks[i].keep = b.dataset.keep === "1"; duoDirty = true; duoSyncKeep(); duoRenderBlocks();
    }));
  });
}

function duoSyncKeep() {  // one place for all 8 cuts: the later blocks always keep the first one
  for (let i = 1; i < duo.blocks.length; i++) { duo.blocks[i].keep = true; duo.blocks[i].bg_id = duo.blocks[0].bg_id; }
}

function duoRenderCuts() {
  $("duo-cuts").innerHTML = duo.cuts.map((c, ci) => {
    const block = ci < 3 ? 0 : ci < 6 ? 1 : 2;
    const bg = duoLib.backgrounds.find((x) => x.id === duo.blocks[block].bg_id);
    const pair = c.pair && c.pair.length === 2 ? c.pair : ["A", "B"];
    const lines = c.lines.length ? c.lines : [{ speaker: pair[0], text: "" }];
    const o = duo.original && duo.original.cuts[ci];
    return `<div class="duo-cut" data-ci="${ci}">
      <div class="duo-cut-head"><b>${c.n}컷</b><span class="mini-note">${bg ? dEsc(bg.name) : "배경 미정"}</span>
        <span class="duo-st duo-st-${c.status}">${duoStatusText(c)}</span></div>
      ${o ? `<div class="duo-orig-note mini-note">원본 ${o.n}컷: <b>${o.speaker}</b> “${dEsc(o.line)}” · 대화 ${o.pair.join("·")}
        <button type="button" class="linklike duo-orig-play" data-s="${o.start}" data-e="${o.end}">▶ 원본 보기</button></div>` : ""}
      <div class="duo-pair"><span class="f-label-inline">화면에 나올 두 사람</span>
        <div class="chip-row">${DUO_PAIRS.map((pp) => `<button type="button" class="chip duo-pair-chip ${pp.join("") === pair.join("") ? "active" : ""}" data-pair="${pp.join("")}">${pp.join(" · ")}</button>`).join("")}</div>
      </div>
      <label class="f-label">장면 설명<textarea class="duo-scene" rows="2" placeholder="예: 둘이 계산대 앞에서 마주 보고, A가 과자를 들어 보이며 장난스럽게 웃는다">${dEsc(c.scene)}</textarea></label>
      <div class="duo-lines">${lines.map((ln, li) => `
        <div class="duo-line" data-li="${li}">
          <span class="duo-order">${li + 1}</span>
          <select class="duo-spk">${pair.map((s) => `<option value="${s}" ${ln.speaker === s ? "selected" : ""}>${dEsc(duoPersonName(s))}</option>`).join("")}</select>
          <input type="text" class="duo-text" value="${dEsc(ln.text)}" placeholder="대사" />
          <button type="button" class="btn btn-sm duo-up-line" title="앞으로" ${li === 0 ? "disabled" : ""}>↑</button>
          <button type="button" class="btn btn-sm duo-down-line" title="뒤로" ${li === lines.length - 1 ? "disabled" : ""}>↓</button>
          ${lines.length > 1 ? `<button type="button" class="btn btn-sm duo-del" title="이 대사 빼기">✕</button>` : ""}
        </div>`).join("")}
      </div>
      <div class="btn-row duo-line-btns">
        ${lines.length < DUO_MAX_LINES ? `<button type="button" class="btn btn-sm duo-add">+ 대사 추가</button>` : ""}
        <span class="mini-note">말하는 순서: ${lines.filter((l) => l.text.trim()).map((l) => l.speaker).join(" → ") || "—"}</span>
      </div>
    </div>`;
  }).join("");
  $("duo-cuts").querySelectorAll(".duo-cut").forEach((el) => {
    const ci = +el.dataset.ci;
    el.querySelector(".duo-scene").addEventListener("input", () => { duoDirty = true; });
    el.querySelectorAll("input, select").forEach((x) => x.addEventListener("input", () => { duoDirty = true; }));
    const add = el.querySelector(".duo-add");
    if (add) add.addEventListener("click", () => {
      duoReadCuts();
      const c = duo.cuts[ci];
      const pair = c.pair || ["A", "B"];
      if (!c.lines.length) c.lines.push({ speaker: pair[0], text: "" });
      const last = c.lines[c.lines.length - 1].speaker;
      c.lines.push({ speaker: last === pair[0] ? pair[1] : pair[0], text: "" });  // the other one answers
      duoDirty = true; duoRenderCuts();
    });
    const move = (li, by) => {
      duoReadCuts();
      const L = duo.cuts[ci].lines;
      const j = li + by;
      if (j < 0 || j >= L.length) return;
      [L[li], L[j]] = [L[j], L[li]];
      duoDirty = true; duoRenderCuts();
    };
    el.querySelectorAll(".duo-up-line").forEach((b) => b.addEventListener("click", () => move(+b.closest(".duo-line").dataset.li, -1)));
    el.querySelectorAll(".duo-down-line").forEach((b) => b.addEventListener("click", () => move(+b.closest(".duo-line").dataset.li, 1)));
    el.querySelectorAll(".duo-del").forEach((b) => b.addEventListener("click", () => {
      duoReadCuts(); duo.cuts[ci].lines.splice(+b.closest(".duo-line").dataset.li, 1); duoDirty = true; duoRenderCuts();
    }));
    el.querySelectorAll(".duo-spk").forEach((s) => s.addEventListener("change", () => { duoReadCuts(); duoRenderCuts(); }));
    // the pair on screen: lines of someone no longer on screen go to the person who took that place
    el.querySelectorAll(".duo-pair-chip").forEach((b) => b.addEventListener("click", () => {
      duoReadCuts();
      const c = duo.cuts[ci];
      const old = c.pair || ["A", "B"];
      const pair = b.dataset.pair.split("");
      const stays = old.find((x) => pair.includes(x));
      const comes = pair.find((x) => !old.includes(x));
      c.lines.forEach((l) => {
        if (pair.includes(l.speaker)) return;
        l.speaker = comes && !pair.includes(l.speaker) ? comes : (stays || pair[0]);
      });
      c.pair = pair;
      duoDirty = true; duoRenderCuts();
    }));
    el.querySelectorAll(".duo-orig-play").forEach((b) => b.addEventListener("click", () => duoPlayOriginal(+b.dataset.s, +b.dataset.e)));
  });
}

function duoReadCuts() {
  $("duo-cuts").querySelectorAll(".duo-cut").forEach((el) => {
    const c = duo.cuts[+el.dataset.ci];
    c.scene = el.querySelector(".duo-scene").value;
    c.lines = [...el.querySelectorAll(".duo-line")].map((ln) => ({
      speaker: ln.querySelector(".duo-spk").value, text: ln.querySelector(".duo-text").value }));
  });
}

function duoStatusText(c) {
  return { pending: c.clip_url ? "완료" : "아직", queued: "대기", rendering: "만드는 중…", done: c.clip_url ? "완료" : "아직",
           error: "실패" }[c.status] || c.status;
}

function duoRenderProgress() {
  const box = $("duo-progress");
  if (!duo.running) {
    box.hidden = !duo.job_error;
    box.innerHTML = duo.job_error ? `<b class="bad-text">생성이 멈췄어요:</b> ${dEsc(duo.job_error)}` : "";
    return;
  }
  const done = duo.cuts.filter((c) => c.clip_url).length;
  box.hidden = false;
  box.innerHTML = `<span class="spinner"></span> <b>${done}/8컷 완료</b> · ${dEsc(duo.stage || "준비 중")}
    <div class="duo-bar-track"><div class="duo-bar-fill" style="width:${Math.round(done / 8 * 100)}%"></div></div>`;
}

function duoLock(on) {
  ["duo-generate", "duo-save", "duo-delete", "duo-new"].forEach((id) => { $(id).disabled = on; });
  $("duo-generate").textContent = on ? "만드는 중…" : "🎬 8컷 생성";
  $("duo-body").querySelectorAll(".duo-people select, .duo-people input, .duo-people button, .duo-blocks select, .duo-blocks button, .duo-cuts textarea, .duo-cuts input, .duo-cuts select, .duo-cuts button")
    .forEach((x) => { x.disabled = on || (x.classList.contains("duo-bg") && x.closest(".duo-block") && duo.blocks[+x.closest(".duo-block").dataset.i].keep); });
}

// ---------------------------------------------------------------- 결과: 컷마다 재생 + 지금 말하는 사람
function duoRenderResults() {
  $("duo-results").innerHTML = duo.cuts.map((c) => {
    const lines = c.lines.map((ln, i) => `<div class="duo-say" data-i="${i}"><span class="duo-badge duo-${ln.speaker}">${ln.speaker}</span>${dEsc(ln.text)}</div>`).join("");
    const time = c.render_sec ? `<span class="mini-note">${Math.round(c.render_sec)}초 걸림</span>` : "";
    return `<div class="duo-res" data-n="${c.n}">
      <div class="duo-cut-head"><b>${c.n}컷</b><span class="duo-st duo-st-${c.status}">${duoStatusText(c)}</span>${time}</div>
      ${c.clip_url ? `<div class="duo-vid"><video src="${c.clip_url}" controls playsinline preload="metadata"></video>
        <div class="duo-now" hidden></div></div>` : `<div class="duo-vid duo-empty">${c.status === "error" ? `⚠ ${dEsc(c.error || "실패")}` : "아직 안 만들었어요"}</div>`}
      <div class="duo-says">${lines || `<span class="mini-note">대사 없음</span>`}</div>
      ${c.clip_url && !duo.running ? `<button type="button" class="btn btn-sm duo-remake">이 컷 다시 만들기 (다음 8컷 생성 때)</button>` : ""}
    </div>`;
  }).join("");
  $("duo-results").querySelectorAll(".duo-res").forEach((el) => {
    const c = duo.cuts.find((x) => x.n === +el.dataset.n);
    const v = el.querySelector("video");
    if (v) {
      const now = el.querySelector(".duo-now");
      const says = el.querySelectorAll(".duo-say");
      const tick = () => {
        const t = v.currentTime;
        const k = (c.spans || []).findIndex((s) => t >= s.start && t <= s.end + 0.05);
        // one line only: the whole clip belongs to it
        const idx = c.spans ? k : (c.lines.length === 1 && t > 0 ? 0 : -1);
        says.forEach((s, i) => s.classList.toggle("on", i === idx));
        if (idx >= 0 && c.lines[idx]) {
          const ln = c.lines[idx];
          now.hidden = false;
          now.innerHTML = `<span class="duo-badge duo-${ln.speaker}">${ln.speaker}</span> ${dEsc(duoPersonName(ln.speaker))} 말하는 중 — ${dEsc(ln.text)}`;
        } else { now.hidden = true; }
      };
      v.addEventListener("timeupdate", tick);
      v.addEventListener("seeked", tick);
      v.addEventListener("ended", () => { now.hidden = true; says.forEach((s) => s.classList.remove("on")); });
    }
    const rb = el.querySelector(".duo-remake");
    if (rb) rb.addEventListener("click", async () => {
      try { duo = await postJSON(`/api/duo/${duo.id}/cuts/${c.n}/remake`, {}); duoRenderAll(); toast(`${c.n}컷을 다음 8컷 생성 때 새로 만들어요`); }
      catch (e) { toast(dEsc(dErr(e)), "bad"); }
    });
  });
  $("duo-final").innerHTML = duo.final_url
    ? `<video src="${duo.final_url}" controls playsinline preload="metadata"></video>
       <div class="btn-row"><a class="btn btn-primary" href="${duo.final_url}" download="${dEsc(duo.title)}.mp4">⬇ MP4 내려받기</a>
       <span class="mini-note">1~8컷을 순서대로 이어 붙인 음성 포함 영상</span></div>`
    : `<div class="summary muted">${duo.running ? "8컷을 다 만들면 여기에 이어 붙인 완성본이 나와요" : "8컷 생성을 누르면 만들어요"}</div>`;
}

// ---------------------------------------------------------------- 저장 · 생성
function duoPayload() {
  duoReadCuts();
  duoSyncKeep();
  return {
    title: $("duo-title").value.trim() || null,
    fast: $("duo-fast").checked,
    cuts: duo.cuts.map((c) => ({ scene: c.scene || "", pair: c.pair || ["A", "B"], lines: c.lines.filter((l) => l.text.trim()) })),
    blocks: duo.blocks.map((b, i) => ({ bg_id: duo.blocks[0].bg_id || null, keep: i > 0 })),
  };
}

async function duoSave(quiet = false) {
  if (!duo) return;
  try {
    duo = await req(`/api/duo/${duo.id}`, "PUT", duoPayload());
    duoDirty = false;
    duoRenderAll();
    if (!quiet) toast("저장했어요");
    const opt = $("duo-list").querySelector(`option[value="${duo.id}"]`);
    if (opt) opt.textContent = duo.title;
  } catch (e) { toast("저장 실패: " + dEsc(dErr(e)), "bad", 9000); throw e; }
}

async function duoGenerate() {
  if (!duo) return;
  try { await duoSave(true); } catch { return; }
  try {
    const r = await postJSON(`/api/duo/${duo.id}/generate`, {});
    toast(r.already_running ? "이미 만드는 중이에요" : `8컷 생성을 시작했어요 (새로 만들 컷 ${r.queued}개)`);
    duo = await getJSON(`/api/duo/${duo.id}`);
    duoRenderAll();
    duoWatch();
  } catch (e) { toast(dEsc(dErr(e)), "bad", 9000); }
}

function duoWatch() {
  if (duoPoll) { clearInterval(duoPoll); duoPoll = null; }
  if (!duo || !duo.running) return;
  $("duo-status").textContent = "";
  duoPoll = setInterval(async () => {
    if ($("duo").hidden || !duo) return;
    try {
      const was = duo.cuts.map((c) => c.clip_url + c.status).join();
      const fresh = await getJSON(`/api/duo/${duo.id}`);
      const changed = fresh.cuts.map((c) => c.clip_url + c.status).join() !== was || fresh.running !== duo.running
        || fresh.final_url !== duo.final_url;
      const playing = [...document.querySelectorAll("#duo-results video")].some((v) => !v.paused);
      duo = { ...fresh, cuts: duoDirty ? duo.cuts : fresh.cuts };
      duoRenderProgress();
      if (changed && !playing) { duoRenderCuts(); duoRenderResults(); duoLock(duo.running); }
      if (!fresh.running) {
        clearInterval(duoPoll); duoPoll = null;
        duo = fresh; duoRenderAll();
        if (fresh.final_url) toast("8컷 완성본이 나왔어요 🎬", "ok", 10000);
        else if (fresh.cuts.some((c) => c.status === "error")) toast("만들지 못한 컷이 있어요 — 결과에서 확인하세요", "bad", 10000);
      }
    } catch { /* keep polling */ }
  }, 3000);
}

// ---------------------------------------------------------------- 연결
function duoSetup() {
  document.querySelectorAll("#sidenav .sidenav-item").forEach((b) => b.addEventListener("click", () => duoShowView(b.dataset.view)));
  // 관리자 버튼 · 로고: 원래 따라하기 화면으로
  document.querySelectorAll("#mode-switch button").forEach((b) => b.addEventListener("click", () => {
    if (window.duoShown()) duoShowView("follow");
  }, true));
  $("brand-home").addEventListener("click", (e) => {
    if (!window.duoShown()) return;
    e.stopImmediatePropagation();
    duoShowView(!$("trio").hidden ? "trio" : $("duo10").hidden ? "duo" : "duo10");
  }, true);
  $("duo-list").addEventListener("change", async (e) => {
    if (duoDirty && !confirm("저장 안 한 내용이 있어요. 다른 테스트로 바꿀까요?")) { e.target.value = String(duo.id); return; }
    if (+e.target.value) await duoOpen(+e.target.value);
  });
  $("duo-new").addEventListener("click", async () => {
    try { const t = await postJSON("/api/duo", { title: "" }); await duoOpenList(t.id); toast("새 테스트를 만들었어요"); }
    catch (e) { toast(dEsc(dErr(e)), "bad"); }
  });
  $("duo-delete").addEventListener("click", async () => {
    if (!duo || !confirm(`'${duo.title}' 테스트를 지울까요? 만든 영상 목록에서도 빠져요.`)) return;
    try { await del(`/api/duo/${duo.id}`); dStore(DUO_ID_KEY, null); duo = null; await duoOpenList(); }
    catch (e) { toast(dEsc(dErr(e)), "bad"); }
  });
  $("duo-title").addEventListener("input", () => { duoDirty = true; });
  $("duo-fast").addEventListener("change", () => { duoDirty = true; });
  $("duo-save").addEventListener("click", () => duoSave().catch(() => {}));
  $("duo-generate").addEventListener("click", duoGenerate);
  $("duo-bg-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const fd = new FormData();
    fd.append("name", $("duo-bg-name").value.trim());
    fd.append("description", $("duo-bg-desc").value.trim());
    fd.append("image", $("duo-bg-file").files[0]);
    try {
      const r = await fetch("/api/backgrounds", { method: "POST", body: fd });
      if (!r.ok) throw new Error(await r.text());
      await duoLoadLib();
      ev.target.reset();
      if (duo) duoRenderBlocks();
      toast("배경을 올렸어요 — 위 구간에서 고르세요");
    } catch (e) { toast("배경 올리기 실패: " + dEsc(dErr(e)), "bad"); }
  });
  window.addEventListener("beforeunload", (e) => { if (duoDirty && !$("duo").hidden) { e.preventDefault(); e.returnValue = ""; } });
}

document.addEventListener("DOMContentLoaded", () => {
  duoSetup();
  // 메뉴는 관리자로 연 브라우저(?admin 을 한 번 붙여 연 곳)에서만 보임: 부스의 관객 화면에는 나오지 않음 (2026-12-02)
  const admin = new URLSearchParams(location.search).has("admin") || dLoad("aivp.admin") === "1";
  $("sidenav").hidden = !admin;
  document.body.classList.toggle("has-sidenav", admin);
  const saved = admin ? (new URLSearchParams(location.search).get("view") || dLoad(DUO_VIEW_KEY)) : null;
  // a menu hidden in index.html is not opened from a saved choice or a ?view= address either
  const shown = (v) => { const b = document.querySelector(`#sidenav .sidenav-item[data-view="${v}"]`); return !!b && !b.hidden; };
  const view = ["duo", "duo10", "trio"].includes(saved) && shown(saved) ? saved : "follow";
  document.querySelectorAll("#sidenav .sidenav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (view !== "follow") duoShowView(view);
});
