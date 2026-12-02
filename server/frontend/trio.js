// 세 사람 한 번에 뽑기 (2026-11-10) — 사이드바 메뉴 · /api/trio
// ① 세 사람 ② 목소리 ③ 배경 ④ 합성 ⑤ 대사·동작 ⑥ 프롬프트 ⑦ 한 번에 생성 (영상 한 개)
const TRIO_ID_KEY = "aivp.trioId";
const TRIO_LABELS = ["A", "B", "C"];
const TRIO_SIDE = { A: "왼쪽", B: "가운데", C: "오른쪽" };
const tEsc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const tErr = (e) => { let m = e.message || String(e); try { m = JSON.parse(m).detail || m; } catch {} return typeof m === "string" ? m : JSON.stringify(m); };
const tStore = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, String(v)); } catch {} };
const tLoad = (k) => { try { return localStorage.getItem(k); } catch { return null; } };

let trio = null;
let trioLib = { characters: [], voices: [], backgrounds: [] };
let trioPoll = null;
let trioDirty = false;

async function trioLoadLib() {
  const [characters, voices, backgrounds] = await Promise.all([getJSON("/api/characters"), getJSON("/api/voices"), getJSON("/api/backgrounds")]);
  trioLib = { characters, voices, backgrounds };
}

window.trioOpen = async (selectId) => {
  try { await trioLoadLib(); } catch (e) { toast("자료 목록을 못 불러왔어요: " + tEsc(tErr(e)), "bad"); }
  const list = await getJSON("/api/trio");
  const want = selectId ?? (parseInt(tLoad(TRIO_ID_KEY) || "", 10) || (list[0] && list[0].id));
  $("trio-list").innerHTML = list.length
    ? list.map((t) => `<option value="${t.id}">${tEsc(t.title)}${t.videos ? ` · 영상 ${t.videos}개` : ""}${t.final_url ? " ✅" : ""}</option>`).join("")
    : `<option value="">(아직 없음 — 새로 만들기를 누르세요)</option>`;
  const found = list.find((t) => t.id === want);
  if (found) { $("trio-list").value = String(found.id); await trioLoad(found.id); }
  else { trio = null; $("trio-body").hidden = true; $("trio-title").value = ""; }
};
window.trioLeave = () => { if (trioPoll) { clearInterval(trioPoll); trioPoll = null; } };

async function trioLoad(id) {
  trio = await getJSON(`/api/trio/${id}`);
  tStore(TRIO_ID_KEY, id);
  trioDirty = false;
  trioRender();
  trioWatch();
}

function trioName(label) {
  const p = trio && trio.people[label];
  return p && p.character ? `${label} · ${p.character.name}` : label;
}

// ---------------------------------------------------------------- 그리기
function trioRender() {
  $("trio-body").hidden = !trio;
  if (!trio) return;
  $("trio-title").value = trio.title;
  $("trio-fast").checked = !!trio.fast;
  $("trio-scene").value = trio.scene;
  $("trio-prompt").value = trio.prompt || "";
  trioRenderOriginal();
  TRIO_LABELS.forEach((lb) => { trioRenderFace(lb); trioRenderVoice(lb); });
  trioRenderBg();
  trioRenderStill();
  trioRenderLines();
  trioRenderProgress();
  trioRenderFinal();
  trioLock(trio.running);
}

function trioRenderOriginal() {
  const o = trio.original;
  if (!o) { $("trio-original").innerHTML = `<span class="mini-note">원본 영상을 찾지 못했어요</span>`; return; }
  $("trio-original").innerHTML = `<div class="duo-orig-grid">
    <video id="trio-orig-video" src="${o.video_url}" controls playsinline preload="metadata"></video>
    <ol class="duo-orig-lines">${o.lines.map((c) => `<li><button type="button" class="linklike trio-orig-play" data-s="${c.start}" data-e="${c.end}">▶ ${c.n}</button>
      <span class="duo-badge duo-${c.speaker}">${c.speaker}</span> ${tEsc(c.text)} <span class="mini-note">→ ${c.to || ""}</span></li>`).join("")}</ol></div>`;
  $("trio-original").querySelectorAll(".trio-orig-play").forEach((b) => b.addEventListener("click", () => {
    const v = $("trio-orig-video"); const end = +b.dataset.e;
    const stop = () => { if (v.currentTime >= end) { v.pause(); v.removeEventListener("timeupdate", stop); } };
    v.addEventListener("timeupdate", stop); v.currentTime = +b.dataset.s; v.play().catch(() => {});
  }));
}

function trioUploadRow(kind) {
  const isCh = kind === "character";
  return `<details class="duo-up"><summary>${isCh ? "새 인물 사진 올리기" : "새 목소리 올리기 (5초 안팎 녹음)"}</summary>
    <div class="duo-up-row">
      <input type="file" class="t-file" accept="${isCh ? "image/*" : "audio/*"}" />
      <input type="text" class="t-name" placeholder="이름" />
      <select class="t-gender"><option value="female">여자</option><option value="male">남자</option><option value="unspecified">모름</option></select>
      <button type="button" class="btn btn-sm t-up">올리기</button>
    </div></details>`;
}

function trioRenderFace(label) {
  const box = document.querySelector(`.trio-face[data-label="${label}"]`);
  const p = trio.people[label];
  box.innerHTML = `<div class="duo-person-head"><span class="duo-badge duo-${label}">${label}</span><b>${TRIO_SIDE[label]}</b></div>
    ${p.character ? `<img src="${p.character.image_url}" alt="${tEsc(p.character.name)}" />` : `<span class="mini-note">사진 없음</span>`}
    <select class="t-ch"><option value="">— 인물 고르기 —</option>${trioLib.characters.map((c) => `<option value="${c.id}" ${p.character_id === c.id ? "selected" : ""}>${tEsc(c.name)}</option>`).join("")}</select>
    ${trioUploadRow("character")}
    <label class="f-label">옷차림·머리 (선택, 영어 권장)<input type="text" class="t-costume" value="${tEsc(p.costume)}" placeholder="예: black hoodie, short black hair" /></label>`;
  box.querySelector(".t-ch").addEventListener("change", (e) => trioSetPerson(label, { character_id: +e.target.value || null }));
  box.querySelector(".t-costume").addEventListener("change", (e) => trioSetPerson(label, { costume: e.target.value.trim() }));
  box.querySelector(".t-up").addEventListener("click", () => trioUpload(box, label, "character"));
}

function trioRenderVoice(label) {
  const box = document.querySelector(`.trio-voice[data-label="${label}"]`);
  const p = trio.people[label];
  box.innerHTML = `<div class="duo-person-head"><span class="duo-badge duo-${label}">${label}</span><b>${tEsc(trioName(label))}</b></div>
    <select class="t-v"><option value="">— 목소리 고르기 —</option>${trioLib.voices.map((v) => `<option value="${v.id}" ${p.voice_id === v.id ? "selected" : ""}>${tEsc(v.name)}${v.gender ? ` (${v.gender === "male" ? "남" : "여"})` : ""}</option>`).join("")}</select>
    ${p.voice ? `<audio controls preload="none" src="${p.voice.audio_url}"></audio>` : ""}
    ${p.character && TRIO_LABELS.some((o) => o !== label && trio.people[o].character && trio.people[o].character.id === p.character.id)
      ? `<div class="bad-text mini-note">⚠ ${TRIO_LABELS.filter((o) => trio.people[o].character && trio.people[o].character.id === p.character.id).join("·")}가 같은 인물(${tEsc(p.character.name)})이에요 — 누가 말하는지 모델이 헷갈려요</div>` : ""}
    ${p.voice && p.character && p.voice.gender && p.character.gender && p.voice.gender !== p.character.gender
      ? `<div class="bad-text mini-note">⚠ ${tEsc(p.character.name)}은(는) ${p.character.gender === "male" ? "남자" : "여자"}인데 ${p.voice.gender === "male" ? "남자" : "여자"} 목소리(${tEsc(p.voice.name)})예요 — 영상에서 다른 사람 목소리처럼 들려요</div>` : ""}
    ${trioUploadRow("voice")}`;
  box.querySelector(".t-v").addEventListener("change", (e) => trioSetPerson(label, { voice_id: +e.target.value || null }));
  box.querySelector(".t-up").addEventListener("click", () => trioUpload(box, label, "voice"));
}

async function trioSetPerson(label, fields) {
  const clean = Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== null));
  if (!Object.keys(clean).length) return;
  try {
    if (trioDirty) await trioSave(true);
    trio = await patchJSON(`/api/trio/${trio.id}/people/${label}`, clean);
    trioRender();
  } catch (e) { toast(tEsc(tErr(e)), "bad"); }
}

async function trioUpload(box, label, kind) {
  const isCh = kind === "character";
  const file = box.querySelector(".t-file").files[0];
  const name = box.querySelector(".t-name").value.trim();
  const gender = box.querySelector(".t-gender").value;
  if (!file || !name) { toast("파일과 이름을 넣어 주세요", "bad"); return; }
  const fd = new FormData();
  fd.append("name", name); fd.append("gender", gender);
  if (isCh) { fd.append("description", name); fd.append("image", file); } else { fd.append("audio", file); }
  try {
    const r = await fetch(isCh ? "/api/characters" : "/api/voices", { method: "POST", body: fd });
    if (!r.ok) throw new Error(await r.text());
    const row = await r.json();
    await trioLoadLib();
    toast(`${isCh ? "인물 사진" : "목소리"} '${tEsc(name)}' 올렸어요 → ${label}`);
    await trioSetPerson(label, isCh ? { character_id: row.id } : { voice_id: row.id });
  } catch (e) { toast("올리기 실패: " + tEsc(tErr(e)), "bad"); }
}

function trioRenderBg() {
  $("trio-bg").innerHTML = `<option value="">— 배경 고르기 —</option>` + trioLib.backgrounds.map((b) =>
    `<option value="${b.id}" ${trio.background_id === b.id ? "selected" : ""}>${tEsc(b.name)}</option>`).join("");
  const bg = trioLib.backgrounds.find((b) => b.id === trio.background_id);
  $("trio-bg-thumb").innerHTML = bg ? `<img src="/media/${tEsc(bg.image_path)}" alt="" /><div class="mini-note">${tEsc(bg.description || "")}</div>` : `<span class="mini-note">배경을 고르세요</span>`;
  // 4~6번 · 7~8번 대사 배경 (비우면 앞 구간과 같은 배경)
  const kb = trio.block_bgs || [null, null];
  document.querySelectorAll(".trio-bgk").forEach((sel) => {
    const k = +sel.dataset.k, cur = kb[k] || null;
    sel.innerHTML = `<option value="">↑ 앞 구간과 같은 배경</option>` + trioLib.backgrounds.map((b) =>
      `<option value="${b.id}" ${cur === b.id ? "selected" : ""}>${tEsc(b.name)}</option>`).join("");
    let eff = trio.background_id;
    for (let j = 0; j <= k; j++) if (kb[j]) eff = kb[j];
    const b = trioLib.backgrounds.find((x) => x.id === eff);
    const th = document.querySelector(`.trio-bgk-thumb[data-k="${k}"]`);
    th.innerHTML = b ? `<img src="/media/${tEsc(b.image_path)}" alt="" style="${cur ? "" : "opacity:.45"}" /><div class="mini-note">${cur ? tEsc(b.name) : `앞과 같음 · ${tEsc(b.name)}`}</div>` : `<span class="mini-note">앞과 같음</span>`;
  });
}

function trioRenderStill() {
  const segs = trio.segments || [];
  $("trio-still").innerHTML = trio.still_url && segs.length > 1
    ? `<div class="trio-stills">${segs.map((s) => `<figure><figcaption><b>${tEsc(s.label)}번 대사</b> · ${tEsc(s.bg_name || "배경 없음")}</figcaption>${s.still_url ? `<img src="${s.still_url}" alt="" />` : `<div class="summary muted">합성 사진 없음</div>`}</figure>`).join("")}</div>`
    : trio.still_url
    ? `<img src="${trio.still_url}" alt="세 사람 합성" />`
    : `<div class="summary muted">${trio.running && trio.stage && trio.stage.includes("합성") ? "합성 중…" : "①~③을 고른 뒤 합성을 누르세요"}</div>`;
  $("trio-recompose").hidden = !trio.still_url;
  trioRenderPre();
}

// 미리 만들어 둔 합성 사진 (2026-11-11): 인물 x 배경 전부를 GPU가 쉴 때 만들어 둠 -> 있으면 ④는 기다림 없이 바로 뜸
function trioRenderPre() {
  const box = $("trio-pre"); if (!box) return;
  const pc = trio.precompose; if (!pc) { box.innerHTML = ""; return; }
  const n = (x) => Number(x || 0).toLocaleString("ko-KR");
  const pct = pc.total ? (pc.done / pc.total * 100).toFixed(1) : "0";
  const mine = trio.still_url && (trio.still_source || "").startsWith("미리")
    ? `✅ 지금 사진은 <b>${tEsc(trio.still_source)}</b>이에요 (기다림 없음)`
    : !pc.in_set ? "이 조합은 미리 만드는 대상이 아니에요 (실제 사람 사진·같은 사람 두 번 → 합성을 눌러 바로 만들어요)"
    : pc.ready === "all" ? "✅ 이 조합은 미리 만들어져 있어요 — 합성을 누르면 바로 떠요"
    : pc.ready === "part" ? "🟡 이 조합은 사람 사진까지 만들어져 있어요 — 없는 배경만 바로 합성해요"
    : "⏳ 이 조합은 아직이에요 — 먼저 만들도록 맨 앞에 넣어 뒀어요 (합성을 누르면 바로 만들어요)";
  const now = !pc.enabled ? "멈춤" : pc.current ? "지금 만드는 중" : `쉬는 중 — ${tEsc(pc.waiting || "")}`;
  box.innerHTML = `<div>${mine}</div>
    <div>📦 미리 만들기: <b>${n(pc.done)} / ${n(pc.total)}장</b> (${pct}%) · AI 인물 ${pc.n_characters}명 순서 조합 ${n(pc.triples)}가지 × (사람 사진 1 + 배경 ${pc.n_backgrounds}장) · ${now}${pc.avg_sec ? ` · 한 장 약 ${pc.avg_sec}초, 남은 시간 약 ${pc.left_hours}시간 (GPU가 쉴 때만)` : ""}${pc.failed ? ` · 실패 ${pc.failed}` : ""}
    <button id="trio-pre-toggle" class="btn btn-small">${pc.enabled ? "⏸ 미리 만들기 멈춤" : "▶ 미리 만들기 계속"}</button></div>`;
  $("trio-pre-toggle").addEventListener("click", async () => {
    try {
      await postJSON("/api/trio/precompose/enable", { enabled: !pc.enabled });
      trio = await getJSON(`/api/trio/${trio.id}`); trioRender();
    } catch (e) { toast(tEsc(tErr(e)), "bad", 9000); }
  });
}

// 대사는 원본 그대로 (화자 · 말 · 순서 고정, 2026-11-10 사용자 요청) — 바꾸는 건 누구를 보며 말하는지와 동작뿐
function trioRenderLines() {
  const L = trio.lines;
  $("trio-lines").innerHTML = L.map((ln, i) => `<div class="trio-line" data-i="${i}">
      <span class="duo-order">${i + 1}</span>
      <span class="trio-spk-fixed"><span class="duo-badge duo-${ln.speaker}">${ln.speaker}</span> ${tEsc(trioName(ln.speaker).replace(/^[ABC] · /, ""))}</span>
      <select class="trio-to"><option value="">누구를 보며 —</option>${TRIO_LABELS.filter((s) => s !== ln.speaker).map((s) => `<option value="${s}" ${ln.to === s ? "selected" : ""}>→ ${tEsc(trioName(s))}</option>`).join("")}</select>
      <span class="trio-text-fixed">“${tEsc(ln.text)}”</span>
      <span></span>
      <div class="trio-who-row"><span class="trio-who"><span class="duo-badge duo-${ln.speaker}">${ln.speaker}</span> 말하면서</span>
        <div>${trioChips("say", i, ln.speaker, ln.action || "")}
        <input type="text" class="trio-act" value="${tEsc(ln.action || "")}" placeholder="직접 쓰기 — 예: 고개를 B 쪽으로 돌리며 손으로 선반을 가리킨다" ${trioCustom("say", i, ln.action) ? "" : "hidden"} /></div></div>
      ${TRIO_LABELS.filter((s) => s !== ln.speaker).map((s) => `<div class="trio-who-row"><span class="trio-who"><span class="duo-badge duo-${s}">${s}</span> 듣는 동안</span>
        <div>${trioChips("listen", i, s, (ln.react || {})[s] || "")}
        <input type="text" class="trio-react" data-who="${s}" value="${tEsc((ln.react || {})[s] || "")}" placeholder="직접 쓰기 — 예: 고개를 끄덕인다 (입은 늘 다문 채로 들어가요)" ${trioCustom("listen", i, (ln.react || {})[s]) ? "" : "hidden"} /></div></div>`).join("")}
    </div>`).join("");
  $("trio-order").textContent = "말하는 순서 (원본 그대로): " + L.map((l) => l.speaker).join(" → ");
  $("trio-lines").querySelectorAll("input, select").forEach((x) => x.addEventListener("input", () => { trioDirty = true; }));
  $("trio-lines").querySelectorAll("[data-tchip]").forEach((b) => b.addEventListener("click", () => {
    trioRead();
    const i = +b.dataset.i, o = trioOpts(b.dataset.tchip, i)[+b.dataset.k];
    if (b.dataset.tchip === "say") trio.lines[i].action = o.en;
    else trio.lines[i].react = { ...(trio.lines[i].react || {}), [b.dataset.who]: o.en };
    trioDirty = true; trioRenderLines();
  }));
  $("trio-lines").querySelectorAll("[data-tcustom]").forEach((b) => b.addEventListener("click", () => {
    const inp = b.closest(".trio-who-row").querySelector("input");
    inp.hidden = false; inp.focus();
  }));
  if (!trioMotionsAsked) trioLoadMotions();
}

// 동작 고르기 — 유튜브 따라하기와 같은 동작 목록 (/api/follow/motions, ✅ = 테스트 렌더에서 잘 보인 동작), 누르면 바로 들어감
let trioMotions = [], trioMotionsAsked = false;
async function trioLoadMotions() {
  trioMotionsAsked = true;
  try {
    trioMotions = (await getJSON("/api/follow/motions"))  // every motion (user: "동작 바꿀 수 있는 거 다"), weak ones marked ⚠
      .sort((a, b) => (b.verified - a.verified) || (a.sort - b.sort));
  } catch { trioMotions = []; }
  if (trio && trioMotions.length) { trioRead(); trioRenderLines(); }
}
const TRIO_MOUTH_OPEN = new Set(["clap", "laugh", "smirk"]);  // they open the mouth: shown with ⚠ for a listener
const trioMLabel = (m, listener) => (m.result === "bad" ? "⚠ " : m.verified ? "✅ " : "") + m.label + (listener && TRIO_MOUTH_OPEN.has(m.key) ? " (입 열림 ⚠)" : "");
const trioMTitle = (m, listener) => (m.result === "bad" ? "유튜브 따라하기 테스트에서 잘 안 보였던 동작 · " : "") + (listener && TRIO_MOUTH_OPEN.has(m.key) ? "듣는 사람 입이 열릴 수 있어요 · " : "") + m.action_en;
function trioOpts(kind, i) {
  if (kind === "say") {
    const orig = ((trio.original && trio.original.lines && trio.original.lines[i]) || {}).action || "";
    return [{ label: "말만 하기", en: "" }, ...(orig ? [{ label: "🎬 원본 동작", en: orig }] : []),
      ...trioMotions.map((m) => ({ label: trioMLabel(m, false), en: m.action_en, title: trioMTitle(m, false) }))];
  }
  return [{ label: "가만히 듣기", en: "" }, { label: "말하는 사람 쳐다보기", en: "turns the head toward the speaker and watches them quietly" },
    ...trioMotions.map((m) => ({ label: trioMLabel(m, true), en: m.action_en, title: trioMTitle(m, true) }))];
}
function trioCustom(kind, i, val) {
  return !!(val && val.trim()) && !trioOpts(kind, i).some((o) => o.en === val);
}
function trioChips(kind, i, who, val) {
  const custom = trioCustom(kind, i, val);
  return `<div class="chip-row trio-chips">${trioOpts(kind, i).map((o, k) => `<button type="button" class="chip ${!custom && (val || "") === o.en ? "active" : ""}" data-tchip="${kind}" data-i="${i}" data-who="${who}" data-k="${k}" title="${tEsc(o.title || o.en)}">${tEsc(o.label)}</button>`).join("")}<button type="button" class="chip ${custom ? "active" : ""}" data-tcustom="1">✏️ 직접 쓰기</button></div>`;
}

// 📏 립싱크 측정 결과 (지금 영상 기준) — 줄마다 누구 입이 움직였는지
const TRIO_CODE = { F1: "말하는 사람 입이 안 움직였어요", F2: "말하는 사람 대신 다른 사람 입이 움직였어요",
  F3: "듣는 사람 입도 같이 움직였어요", F5: "얼굴을 못 찾았어요" };
function trioJudgeLine(ln, i) {
  const r = trio.judge && trio.judge.lines[i];
  if (!r) return "";
  const who = TRIO_LABELS.map((s) => `<span class="duo-badge duo-${s}">${s}</span>${r.moved[s] === 1 ? "움직임" : r.moved[s] === 0 ? "가만히" : "판독 불가"}`).join(" ");
  const code = (r.code || "").slice(0, 2);
  const lis = ((r.code || "").match(/\(([^)]*)\)/) || [])[1];
  const msg = r.verdict === "성공" ? "말하는 사람만 움직였어요" : (TRIO_CODE[code] || r.code) + (lis ? ` (${lis})` : "");
  return `<div class="trio-judge ${r.verdict === "성공" ? "ok" : "bad"}">📏 지난 영상: <b>${r.verdict === "성공" ? "✅ 성공" : "❌ " + tEsc(r.verdict)}</b> — ${tEsc(msg)} <span class="mini-note">${who}</span></div>`;
}

async function trioJudge(auto) {
  const b = $("trio-judge-btn");
  if (b) { b.disabled = true; b.textContent = "📏 측정 중… (30초~1분)"; }
  try {
    const fresh = await postJSON(`/api/trio/${trio.id}/judge`, {});
    trio.judge = fresh.judge; trioRenderLines(); trioRenderFinal();
    if (trio.judge) toast(`립싱크 측정: ${trio.judge.total}줄 중 ${trio.judge.ok}줄 성공 — ⑤에 줄마다 표시했어요`, trio.judge.ok === trio.judge.total ? "ok" : "", 9000);
  } catch (e) { if (!auto) toast(tEsc(tErr(e)), "bad", 9000); trioRenderFinal(); }
}

function trioRead() {
  const els = [...$("trio-lines").querySelectorAll(".trio-line")];
  trio.lines = trio.lines.map((ln, i) => els[i] ? { ...ln, to: els[i].querySelector(".trio-to").value || null,
    action: els[i].querySelector(".trio-act").value,
    react: Object.fromEntries([...els[i].querySelectorAll(".trio-react")].map((x) => [x.dataset.who, x.value])) } : ln);
}

function trioRenderProgress() {
  const box = $("trio-progress");
  if (!trio.running) {
    box.hidden = !trio.job_error;
    box.innerHTML = trio.job_error ? `<b class="bad-text">멈췄어요:</b> ${tEsc(trio.job_error)}` : "";
    return;
  }
  box.hidden = false;
  box.innerHTML = `<span class="spinner"></span> ${tEsc(trio.stage || "준비 중")}`;
}

function trioRenderFinal() {
  if (!trio.final_url) {
    $("trio-final").innerHTML = `<div class="summary muted">${trio.running ? "만드는 중이에요" : "한 번에 생성을 누르면 여기에 영상이 나와요"}</div>`;
    return;
  }
  $("trio-final").innerHTML = `<video id="trio-video" src="${trio.final_url}" controls playsinline preload="metadata"></video>
    <div id="trio-now" class="trio-now mini-note"></div>
    <div class="btn-row"><a class="btn btn-primary" href="${trio.final_url}" download="${tEsc(trio.title)}.mp4">⬇ MP4 내려받기</a>
      <span class="mini-note">${trio.clip_sec ? trio.clip_sec + "초" : ""}${trio.render_sec ? ` · ${Math.round(trio.render_sec)}초 걸림` : ""}</span></div>
    ${trioCountHtml()}
    ${trioTimesHtml()}
    ${trioCheckHtml()}
    ${trio.used_prompt ? `<details><summary>이 영상에 쓴 프롬프트</summary><pre class="trio-prompt">${tEsc(trio.used_prompt)}</pre></details>` : ""}`;
  const v = $("trio-video");
  const tick = () => {
    const s = (trio.spans || []).find((x) => v.currentTime >= x.start && v.currentTime <= x.end + 0.05);
    $("trio-now").innerHTML = s ? `<span class="duo-badge duo-${s.who}">${s.who}</span> ${tEsc(trioName(s.who))} 말하는 중 — ${tEsc(s.line)}` : "";
  };
  v.addEventListener("timeupdate", tick); v.addEventListener("seeked", tick);
  trioCheckWire(v);
}

// ⏱ 이 영상 생성 시간 — 시작부터 최종 파일 저장까지, 단계별 · 시도별 (재실험 기록표와 같은 항목)
// 🎞 몇 개 만들었는지 — 이 테스트 / 세 사람 메뉴 전체 (완성 영상 수 · LTX 생성 횟수, 장면 끊김 재생성 포함)
function trioCountHtml() {
  const c = trio.count, m = trio.menu_count;
  if (!c) return "";
  const name = (trio.final_url || "").split("/").pop();
  const k = c.order ? c.order.indexOf(name) + 1 : 0;
  return `<div class="trio-count">🎞 ${c.since ? `<span class="mini-note">(${tEsc(c.since)}부터 다시 센 개수)</span> ` : ""}${k ? `<b>이 영상은 ${k}번째</b> · ` : ""}이 테스트에서 만든 영상 <b>${c.videos}개</b> (생성 ${c.tries}번)${m ? ` · 세 사람 메뉴 전체 <b>${m.videos}개</b> (생성 ${m.tries}번, 테스트 ${m.tests}개)` : ""}</div>`;
}

function trioTimesHtml() {
  const r = trio.run;
  if (!r) return trio.render_sec ? `<div class="trio-times"><b>⏱ 생성 시간 ${Math.round(trio.render_sec * 10) / 10}초</b></div>` : "";
  const f = (x) => (x == null ? "?" : `${x}초`);
  const rows = [];
  if (r.voice_sec != null) rows.push(`목소리 만들기 ${f(r.voice_sec)}`, `음성 트랙 ${f(r.tracks_sec)}`);
  else if (r.voice_and_tracks_sec != null) rows.push(`목소리 + 음성 트랙 ${f(r.voice_and_tracks_sec)}`);
  (r.tries || []).forEach((t) => {
    let x = (t.part_label && !r.one_shot ? `<b>${tEsc(t.part_label)}번 대사</b> 영상 ${t.try}차` : `영상 ${t.try}차 (한 번에 생성)`) + ` — ComfyUI 실행 ${f(t.run_sec)}`;
    if (t.wait_sec) x += ` · 앞 작업 기다림 ${f(t.wait_sec)}${t.wait_note ? ` (${tEsc(t.wait_note)})` : ""}`;
    if (t.sec != null) x += ` · 이 시도 전체 ${f(t.sec)}`;
    if (t.retry_reason) x += ` → <b>${tEsc(t.retry_reason)}</b>`;
    if (t.file && t.try < (r.tries || []).length) x += ` · <a href="/media/${tEsc(t.file)}" target="_blank">${t.try}차 영상 보기</a>`;
    rows.push(x);
  });
  if (r.voice_match) {
    const bad = Object.entries(r.voice_match).filter(([, m]) => m.ok === false);
    rows.push(`목소리–인물: ${Object.entries(r.voice_match).map(([lb, m]) => `${lb} ${tEsc(m.character || "")}(${m.character_gender}) ← ${tEsc(m.voice || "")}(${m.voice_gender})${m.ok === false ? " ⚠" : ""}`).join(" · ")}${bad.length ? ` <b class="bad-text">— ${bad.map(([lb]) => lb).join("·")} 목소리가 그 사람 성별과 달라요</b>` : ""}`);
  }
  rows.push(`최대 GPU 메모리(peak VRAM): 영상 생성 <b>${r.peak_vram_mb ? r.peak_vram_mb + " MB" : "기록 없음 (기능 전 영상)"}</b>${(r.tries || []).some((t) => t.peak_vram_mb) ? ` (${(r.tries || []).map((t) => `${t.part_label && !r.one_shot ? tEsc(t.part_label) + "번 " : ""}${t.try}차 ${t.peak_vram_mb || "?"}`).join(" · ")})` : ""} · 합성 ${r.compose_peak_vram_mb ? r.compose_peak_vram_mb + " MB" : "기록 없음"} / 16376 MB`);
  if (r.still_source) rows.push(`합성 사진: <b>${tEsc(r.still_source)}</b> · 기다린 시간 ${r.compose_wait_sec != null ? r.compose_wait_sec + "초" : "기록 없음"} · 만드는 데 걸린 시간 ${r.compose_sec != null ? r.compose_sec + "초" : "기록 없음"}`);
  if (r.post_sec != null) rows.push(`마무리 (소리 붙이기 · ${r.parts && r.parts.length > 1 ? "배경별 부분 이어 붙이기 · " : ""}저장) ${f(r.post_sec)}`);
  if (r.parts && r.parts.length > 1) rows.unshift(`배경이 ${r.parts.length}곳이라 ${r.parts.length}번 나눠 만들어 이어 붙임: ${r.parts.map((p) => `${tEsc(p.label)}번 대사 ${p.clip_sec}초`).join(" + ")}`);
  return `<div class="trio-times"><b>⏱ 생성 시간 ${f(r.total_sec)}</b> <span class="mini-note">생성 시작 → 최종 파일 저장 · 재생성 ${r.retries || 0}회 · seed ${r.seed} · ${r.made_at || ""}</span>
    <ul>${rows.map((x) => `<li>${x}</li>`).join("")}</ul>${r.backfilled ? `<div class="mini-note">※ ${tEsc(r.backfilled)}</div>` : ""}</div>`;
}

// ✅ 직접 체크 — 판정은 사람이 해요 (앱은 판단하지 않음). PPT 재실험 기록표 형식: 대사 구간마다 A·B·C 입 1/0, 실패 코드 F1~F6
const TRIO_F = [["F1", "말하는 사람 입이 안 움직임"], ["F2", "말하는 사람 대신 다른 사람 입이 움직임"], ["F3", "두 사람 이상 입이 동시에 움직임"],
  ["F4", "말이 끝난 뒤에도 입이 움직이거나 열려 있음"], ["F5", "얼굴이 가려지거나 돌아서 입을 볼 수 없음"], ["F6", "기타 (비고에 적기)"]];
const TRIO_LINE_FLAGS = ["립싱크 타이밍이 안 맞음", "고른 동작을 안 함", "다른 사람이 갑자기 나옴", "등을 돌림·얼굴 가림",
  "목소리가 그 사람 목소리가 아님", "밀림 (입이 소리보다 늦게 움직임)"];
const TRIO_WHOLE_FLAGS = ["다른 사람이 갑자기 나옴", "장면이 끊김·바뀜", "얼굴이 바뀜", "사람이 사라지거나 화면 밖으로 나감",
  "배경이 바뀜", "화면이 깨지거나 일그러짐", "목소리와 사람이 안 맞음", "소리와 영상 길이가 안 맞음",
  "동작이 부자연스러움 (손·몸이 이상함)", "사람들이 너무 몰림·카메라 쪽으로 다가옴", "같은 얼굴이 두 사람으로 나옴",
  "옷·화면에 이상한 글자/무늬가 생김", "처음만 립싱크가 맞고 그 뒤로는 안 맞음 (음성은 계속 나옴)", "정확히 맞는 대사가 하나도 없음 (대충만 맞음)"];
let trioChk = null;
function trioCheckState() {
  const n = (trio.spans || trio.lines || []).length;
  const c = trio.check || {};
  return { lines: Array.from({ length: n }, (_, i) => ({ mouth: {}, codes: [], flags: [], note: "", ...((c.lines || [])[i] || {}) })),
    flags: [...(c.flags || [])], verdict: c.verdict || "", note: c.note || "" };
}
function trioCheckHtml() {
  trioChk = trioCheckState();
  const spans = trio.spans || [];
  const tog = (on, attrs, label, title) => `<button type="button" class="chip ${on ? "active" : ""}" ${attrs} ${title ? `title="${tEsc(title)}"` : ""}>${label}</button>`;
  const rows = trioChk.lines.map((lc, i) => {
    const sp = spans[i] || {}, ln = trio.lines[i] || {};
    const who = sp.who || ln.speaker;
    return `<div class="trio-chk-line" data-i="${i}">
      <div class="trio-chk-head"><span class="duo-order">${i + 1}</span><span class="duo-badge duo-${who}">${who}</span>
        <b>“${tEsc(sp.line || ln.text || "")}”</b> <span class="mini-note">${sp.start != null ? `${sp.start}–${sp.end}초` : ""}</span>
        <button type="button" class="btn btn-sm" data-cplay="${i}">▶ 이 대사 보기</button></div>
      <div class="trio-chk-mouths">${TRIO_LABELS.map((lb) => `<span class="trio-chk-m ${lb === who ? "spk" : ""}"><span class="duo-badge duo-${lb}">${lb}</span> 입${lb === who ? " (말하는 사람)" : ""}
        ${[["1", "움직임 1"], ["0", "안 움직임 0"], ["판독 불가", "판독 불가"]].map(([v, l]) => tog(lc.mouth[lb] === v, `data-cm="${lb}" data-v="${v}"`, l)).join("")}</span>`).join("")}</div>
      <div class="chip-row trio-chk-row"><span class="mini-note">실패 코드</span>${TRIO_F.map(([k, l]) => tog(lc.codes.includes(k), `data-cc="${k}"`, k, l)).join("")}
        <span class="mini-note">체크</span>${TRIO_LINE_FLAGS.map((x) => tog(lc.flags.includes(x), `data-cf="${tEsc(x)}"`, tEsc(x))).join("")}</div>
      <input type="text" class="trio-chk-note" value="${tEsc(lc.note)}" placeholder="이 대사 비고 (F6 기타 등)" />
    </div>`;
  }).join("");
  return `<div class="trio-check" id="trio-check">
    <div class="section-label">✅ 직접 체크 <span class="mini-note">PPT 기록표 형식 · 앱은 판정하지 않아요 — 보고 직접 눌러 주세요 · 실패 코드에 마우스를 올리면 뜻이 나와요</span></div>
    ${rows}
    <div class="chip-row trio-chk-row"><span class="mini-note">영상 전체</span>${TRIO_WHOLE_FLAGS.map((x) => tog(trioChk.flags.includes(x), `data-wf="${tEsc(x)}"`, tEsc(x))).join("")}</div>
    <div class="chip-row trio-chk-row"><span class="mini-note">전체 판정 (직접)</span>${["성공", "실패", "평가불가"].map((x) => tog(trioChk.verdict === x, `data-vd="${x}"`, x)).join("")}</div>
    <textarea id="trio-chk-note" rows="2" placeholder="비고">${tEsc(trioChk.note)}</textarea>
    <div class="btn-row"><button type="button" class="btn btn-primary" id="trio-chk-save">💾 체크 저장</button>
      <button type="button" class="btn btn-sm" id="trio-reset2">🔄 처음부터 다시 쓰기</button>
      <a class="btn btn-sm" href="/api/trio/export/records.csv">⬇ 기록표 CSV (지금까지 만든 영상 전부)</a>
      <button type="button" class="btn btn-sm" id="trio-export">📁 PPT 형식 폴더에 전부 저장</button>
      <span class="mini-note">${trio.check && trio.check.saved_at ? `저장됨 ${tEsc(trio.check.saved_at)}` : "아직 저장 안 함"}</span></div>
  </div>`;
}
function trioCheckWire(v) {
  const box = $("trio-check");
  if (!box) return;
  const flip = (arr, x) => { const k = arr.indexOf(x); if (k < 0) arr.push(x); else arr.splice(k, 1); };
  box.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const row = b.closest(".trio-chk-line"), lc = row ? trioChk.lines[+row.dataset.i] : null;
    if (b.dataset.cplay != null) {
      const sp = (trio.spans || [])[+b.dataset.cplay];
      if (sp) { v.currentTime = Math.max(0, sp.start - 0.3); v.play(); const stop = () => { if (v.currentTime >= sp.end + 0.4) { v.pause(); v.removeEventListener("timeupdate", stop); } }; v.addEventListener("timeupdate", stop); }
      return;
    }
    if (b.dataset.cm) { lc.mouth[b.dataset.cm] = lc.mouth[b.dataset.cm] === b.dataset.v ? "" : b.dataset.v; row.querySelectorAll(`[data-cm="${b.dataset.cm}"]`).forEach((x) => x.classList.toggle("active", lc.mouth[b.dataset.cm] === x.dataset.v)); }
    else if (b.dataset.cc) { flip(lc.codes, b.dataset.cc); b.classList.toggle("active"); }
    else if (b.dataset.cf) { flip(lc.flags, b.dataset.cf); b.classList.toggle("active"); }
    else if (b.dataset.wf) { flip(trioChk.flags, b.dataset.wf); b.classList.toggle("active"); }
    else if (b.dataset.vd) { trioChk.verdict = trioChk.verdict === b.dataset.vd ? "" : b.dataset.vd; box.querySelectorAll("[data-vd]").forEach((x) => x.classList.toggle("active", trioChk.verdict === x.dataset.vd)); }
    else if (b.id === "trio-chk-save") { trioCheckSave(); }
    else if (b.id === "trio-reset2") { trioReset(); }
    else if (b.id === "trio-export") {
      b.disabled = true;
      fetch("/api/trio/export", { method: "POST" }).then((r) => r.json()).then((d) => toast(`저장했어요 — ${tEsc(d.folder)} (파일 ${d.files.length}개 · 영상을 만들거나 체크를 저장할 때마다 자동으로도 저장돼요)`, "ok", 10000))
        .catch(() => toast("저장 실패", "bad")).finally(() => { b.disabled = false; });
    }
  });
}
// 🔄 처음부터 다시 쓰기 — 동작 · 보는 사람 · 프롬프트를 처음(원본 동작, 가만히 듣기, 자동 프롬프트)으로. 인물·목소리·배경·합성은 그대로,
// 지금까지 만든 영상과 기록은 그대로 남아요 (기록표 CSV)
async function trioReset() {
  const unsaved = trio.final_url && !(trio.check && trio.check.saved_at);
  if (!confirm((unsaved ? "지금 영상 체크를 아직 저장 안 했어요 — 저장 안 한 체크는 사라져요.\n\n" : "") +
    "대사마다 고른 동작 · 보는 사람 · 프롬프트를 처음 상태로 되돌릴까요?\n(인물 · 목소리 · 배경 · 합성 사진은 그대로, 만든 영상과 기록도 그대로 남아요)")) return;
  try {
    const r = await fetch(`/api/trio/${trio.id}/reset`, { method: "POST" });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "되돌리기 실패");
    trio = d; trioDirty = false; trioRender();
    toast("처음 상태로 되돌렸어요 — 동작을 고르고 다시 생성하세요", "ok");
  } catch (e) { toast(tEsc(e.message), "bad", 8000); }
}

async function trioCheckSave() {
  $("trio-check").querySelectorAll(".trio-chk-line").forEach((row) => { trioChk.lines[+row.dataset.i].note = row.querySelector(".trio-chk-note").value; });
  trioChk.note = $("trio-chk-note").value;
  try {
    const r = await fetch(`/api/trio/${trio.id}/check`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(trioChk) });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "저장 실패");
    trio.check = d.check; trioRenderFinal();
    toast("체크를 저장했어요 — 기록표 CSV에 들어가요", "ok");
  } catch (e) { toast(tEsc(e.message), "bad", 8000); }
}

function trioLock(on) {
  $("trio-body").querySelectorAll("select, input, textarea, button").forEach((x) => { if (!x.closest("#trio-original") && !x.closest("#trio-final")) x.disabled = on; });
  ["trio-new", "trio-delete"].forEach((id) => { $(id).disabled = on; });
  $("trio-generate").textContent = on ? "만드는 중…" : "🎬 한 번에 생성";
  if (!on) trioRenderLines();
}

// ---------------------------------------------------------------- 저장 · 합성 · 생성
function trioPayload(withPrompt = true) {
  trioRead();
  const out = {
    title: $("trio-title").value.trim() || null, fast: $("trio-fast").checked,
    background_id: +$("trio-bg").value || 0, scene: $("trio-scene").value,
    block_bgs: [...document.querySelectorAll(".trio-bgk")].sort((a, b) => a.dataset.k - b.dataset.k).map((x) => +x.value || null),
    lines: trio.lines,
  };
  if (withPrompt) out.prompt = $("trio-prompt").value;
  return out;
}

async function trioSave(quiet = false) {
  if (!trio) return;
  try {
    // a changed line / scene clears the prompt on the server; the text box is only sent when it was edited by hand
    trio = await req(`/api/trio/${trio.id}`, "PUT", trioPayload(false));
    if ($("trio-prompt").value !== (trio.prompt || "") && $("trio-prompt").dataset.edited === "1") {
      trio = await req(`/api/trio/${trio.id}`, "PUT", { prompt: $("trio-prompt").value });
    }
    $("trio-prompt").dataset.edited = "";
    trioDirty = false;
    trioRender();
    if (!quiet) toast("저장했어요");
  } catch (e) { toast("저장 실패: " + tEsc(tErr(e)), "bad", 9000); throw e; }
}

async function trioCompose(isNew) {
  try { await trioSave(true); } catch { return; }
  try {
    await postJSON(`/api/trio/${trio.id}/compose`, { new: !!isNew });
    const pre = !isNew && trio.precompose && trio.precompose.in_set ? trio.precompose.ready : "none";
    toast(pre === "all" ? "미리 만들어 둔 사진을 가져와요" : pre === "part" ? "없는 배경만 합성해요 (배경 한 장에 30초쯤)" : "세 사람 합성을 시작했어요 (1~2분)");
    trio = await getJSON(`/api/trio/${trio.id}`); trioRender(); trioWatch();
  } catch (e) { toast(tEsc(tErr(e)), "bad", 9000); }
}

async function trioMakePrompt() {
  try { await trioSave(true); } catch { return; }
  const b = $("trio-prompt-make"); b.disabled = true; b.textContent = "만드는 중…";
  try { trio = await postJSON(`/api/trio/${trio.id}/prompt`, {}); trioRender(); toast("프롬프트를 만들었어요 — 고쳐도 돼요"); }
  catch (e) { toast(tEsc(tErr(e)), "bad", 9000); }
  finally { b.disabled = false; b.textContent = "📝 프롬프트 만들기"; }
}

async function trioGenerate() {
  try { await trioSave(true); } catch { return; }
  try {
    await postJSON(`/api/trio/${trio.id}/generate`, {});
    toast("한 번에 생성을 시작했어요");
    trio = await getJSON(`/api/trio/${trio.id}`); trioRender(); trioWatch();
  } catch (e) { toast(tEsc(tErr(e)), "bad", 9000); }
}

function trioWatch() {
  if (trioPoll) { clearInterval(trioPoll); trioPoll = null; }
  if (!trio || !trio.running) return;
  trioPoll = setInterval(async () => {
    if ($("trio").hidden || !trio) return;
    try {
      const fresh = await getJSON(`/api/trio/${trio.id}`);
      trio.stage = fresh.stage; trio.running = fresh.running;
      trioRenderProgress();
      if (!fresh.running) {
        clearInterval(trioPoll); trioPoll = null;
        trio = fresh; trioRender();
        if (fresh.job_error) toast("멈췄어요: " + tEsc(fresh.job_error), "bad", 10000);
        else if (fresh.final_url) toast("영상이 나왔어요 🎬 — 아래 ✅ 직접 체크에서 대사마다 확인해 주세요", "ok", 10000);
        else if (fresh.still_url) toast("합성이 끝났어요 — ④에서 확인하세요");
      }
    } catch { /* keep polling */ }
  }, 3000);
}

document.addEventListener("DOMContentLoaded", () => {
  $("trio-reset").addEventListener("click", () => trioReset());
  $("trio-list").addEventListener("change", async (e) => {
    if (trioDirty && !confirm("저장 안 한 내용이 있어요. 바꿀까요?")) { e.target.value = String(trio.id); return; }
    if (+e.target.value) await trioLoad(+e.target.value);
  });
  $("trio-new").addEventListener("click", async () => {
    try { const t = await postJSON("/api/trio", { title: "" }); await window.trioOpen(t.id); toast("새로 만들었어요 — 원본 대사로 채워 뒀어요"); }
    catch (e) { toast(tEsc(tErr(e)), "bad"); }
  });
  $("trio-delete").addEventListener("click", async () => {
    if (!trio || !confirm(`'${trio.title}'을 지울까요?`)) return;
    try { await del(`/api/trio/${trio.id}`); tStore(TRIO_ID_KEY, null); trio = null; await window.trioOpen(); }
    catch (e) { toast(tEsc(tErr(e)), "bad"); }
  });
  ["trio-title", "trio-scene"].forEach((id) => $(id).addEventListener("input", () => { trioDirty = true; }));
  $("trio-prompt").addEventListener("input", () => { trioDirty = true; $("trio-prompt").dataset.edited = "1"; });
  $("trio-fast").addEventListener("change", () => { trioDirty = true; });
  $("trio-bg").addEventListener("change", async () => {
    try { await trioSave(true); } catch {}
  });
  document.querySelectorAll(".trio-bgk").forEach((sel) => sel.addEventListener("change", async () => {
    try { await trioSave(true); } catch {}
  }));
  $("trio-compose").addEventListener("click", () => trioCompose(false));
  $("trio-recompose").addEventListener("click", () => trioCompose(true));
  $("trio-prompt-make").addEventListener("click", trioMakePrompt);
  $("trio-save").addEventListener("click", () => trioSave().catch(() => {}));
  $("trio-generate").addEventListener("click", trioGenerate);
  $("trio-bg-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const fd = new FormData();
    fd.append("name", $("trio-bg-name").value.trim());
    fd.append("description", $("trio-bg-desc").value.trim());
    fd.append("image", $("trio-bg-file").files[0]);
    try {
      const r = await fetch("/api/backgrounds", { method: "POST", body: fd });
      if (!r.ok) throw new Error(await r.text());
      const row = await r.json();
      await trioLoadLib();
      ev.target.reset();
      if (trio) { $("trio-bg").innerHTML = ""; trio.background_id = row.id; trioRenderBg(); $("trio-bg").value = String(row.id); await trioSave(true); }
      toast("배경을 올리고 골랐어요");
    } catch (e) { toast("배경 올리기 실패: " + tEsc(tErr(e)), "bad"); }
  });
  window.addEventListener("beforeunload", (e) => { if (trioDirty && !$("trio").hidden) { e.preventDefault(); e.returnValue = ""; } });
});
