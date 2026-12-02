let dtData, dtChars, dtVoices, dtTimer, dtBusy = false, dtDirty = false, dtOpening = false;
const dtRoles = ["A", "B", "C"];
const dtSec = (frame) => +(frame / dtData.source.fps).toFixed(3);
const dtPair = (turn) => [turn.speaker, turn.listener].sort().join("·");
const dtOption = (id, value, name) =>
  `<option value="${dEsc(id)}" ${id === value ? "selected" : ""}>${dEsc(name)}</option>`;

function dtMessage(msg) { $("dt-status").textContent = msg; }
function dtChanged() {
  dtDirty = true;
  dtMessage("수정한 내용이 있어요.");
  $("dt-result").hidden = true;
  $("dt-video").pause();
}
function dtLock() {
  for (const id of ["dt-cast", "dt-turns", "dt-save", "dt-generate"]) $(id).disabled = dtBusy || dtData.running;
}
function dtResult() {
  $("dt-result").hidden = !dtData.final_url || dtDirty;
  if (!$("dt-result").hidden && $("dt-video").getAttribute("src") !== dtData.final_url) {
    $("dt-video").src = $("dt-download").href = dtData.final_url;
  }
}
function dtMedia(path) { return "/media/" + path.split(/[\\/]/).map(encodeURIComponent).join("/"); }
function dtDrawCast() {
  $("dt-cast").innerHTML = dtRoles.map(k => {
    const person = dtData.plan.cast[k];
    const ch = dtChars.find(c => c.id === person.character_id);
    const v = dtVoices.find(c => c.id === person.voice_id);
    return `<div class="dt-person" data-role="${k}">
      ${ch ? `<img alt="${k} 사진" src="${dEsc(dtMedia(ch.image_path))}">` : ""}
      <div><label>${k} · 인물<select data-field="character_id">${dtChars.map(c => dtOption(c.id, person.character_id, c.name)).join("")}</select></label>
      <label>목소리<select data-field="voice_id">${dtVoices.map(c => dtOption(c.id, person.voice_id, c.name)).join("")}</select></label></div>
      ${v ? `<audio aria-label="${k} 목소리 미리 듣기" controls preload="none" src="${dEsc(dtMedia(v.reference_audio_path))}"></audio>` : ""}
      </div>`;
  }).join("");
}

function dtDrawTurns() {
  const turns = dtData.plan.turns, groups = [];
  for (const [i, t] of turns.entries()) {
    if (!i || dtPair(t) !== dtPair(turns[i - 1])) groups.push([]);
    groups.at(-1).push(i);
  }
  const roleSelect = (t, key) => dtRoles.filter(k => key === "speaker" || k !== t.speaker)
    .map(k => dtOption(k, t[key], k)).join("");
  $("dt-turns").innerHTML = groups.map((indices, s) => {
    const first = indices[0], last = indices.at(-1);
    const end = turns[last + 1]?.start ?? dtData.source.frames;
    return `<section class="dt-scene"><div class="dt-scene-head"><strong>장면 ${s + 1} · ${dtPair(turns[first])}</strong>
      <button type="button" class="chip" data-go="${first}" aria-label="장면 ${s + 1} 원본 위치로 이동">▶ ${dtSec(turns[first].start)}–${dtSec(end)}초</button></div>
      ${indices.map(i => {
        const t = turns[i];
        return `<div class="dt-row" data-index="${i}"><div class="dt-line-head">
          <label>시작(초)<input type="number" min="0" max="9.999" step="any" data-field="start" value="${dtSec(t.start)}" ${i ? "" : "readonly"}></label>
          <label>화자<select data-field="speaker">${roleSelect(t, "speaker")}</select></label>
          <label>대화 상대<select data-field="listener">${roleSelect(t, "listener")}</select></label>
          <button class="chip" data-go="${i}" title="원본에서 이 대사 위치로 이동">원본 보기</button></div>
          <label class="dt-line-text">대사<input data-field="text" maxlength="200" value="${dEsc(t.text)}"></label>
          <div class="dt-row-actions"><button class="chip" data-action="up" ${i ? "" : "disabled"}>↑ 위로</button>
          <button class="chip" data-action="down" ${i + 1 < turns.length ? "" : "disabled"}>↓ 아래로</button>
          <button class="chip" data-action="add">아래에 추가</button>
          <button class="chip" data-action="remove" ${turns.length === 1 ? "disabled" : ""}>삭제</button></div></div>`;
      }).join("")}</section>`;
  }).join("");
  dtHighlight($("dt-ref"));
}

function dtHighlight(video) {
  if (!dtData) return;
  const frame = Math.floor(video.currentTime * dtData.source.fps + 0.00001);
  const i = dtData.plan.turns.findLastIndex(t => t.start <= frame);
  const t = dtData.plan.turns[i];
  if (!t) return;
  const cue = video === $("dt-ref") ? $("dt-cue") : $("dt-result-cue");
  cue.textContent = `${video.currentTime.toFixed(2)}초 · ${t.speaker} → ${t.listener}　${t.text}`;
  $("dt-turns").querySelectorAll(".dt-row").forEach((r, n) => r.classList.toggle("current", n === i));
}

async function duo10Open() {
  if (dtOpening) return;
  dtOpening = true;
  try {
    if (!dtData || !dtDirty) {
      const [data, chars, voices] = await Promise.all([getJSON("/api/duo10"), getJSON("/api/characters"), getJSON("/api/voices")]);
      dtData = data; dtChars = chars; dtVoices = voices;
      if ($("dt-ref").getAttribute("src") !== data.source.url) $("dt-ref").src = data.source.url;
      $("dt-title").textContent = data.source.title + " · 0–10초";
      dtDrawCast(); dtDrawTurns(); dtResult(); dtLock();
      dtMessage(data.error || data.stage || "");
    }
    $("dt-load").textContent = "";
    $("dt-body").hidden = false;
    if (!$("duo10").hidden && dtData.running) dtPoll();
  } catch (e) {
    $("dt-load").textContent = dErr(e) + " 메뉴를 다시 눌러 불러올 수 있어요.";
  } finally { dtOpening = false; }
}

function duo10Leave() {
  clearTimeout(dtTimer);
  for (const v of $("duo10").querySelectorAll("video,audio")) v.pause();
}

async function dtPoll() {
  clearTimeout(dtTimer);
  if ($("duo10").hidden || !dtData.running) return;
  try {
    const status = await getJSON("/api/duo10/status");
    if (status.revision !== dtData.revision) { await duo10Open(); return; }
    Object.assign(dtData, status);
    dtMessage(dtData.error || dtData.stage);
    dtLock(); dtResult();
  } catch { dtMessage("생성 상태를 다시 확인하는 중이에요."); }
  if (dtData.running && !$("duo10").hidden) dtTimer = setTimeout(dtPoll, 2000);
}

async function dtSubmit(generate) {
  if (dtBusy || dtData.running) return;
  if (dtData.plan.turns.some(t => !t.text.trim())) { dtMessage("비어 있는 대사를 입력해 주세요."); return; }
  dtBusy = true; dtLock();
  try {
    const r = await fetch(generate ? "/api/duo10/generate" : "/api/duo10", {
      method: generate ? "POST" : "PUT", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({revision: dtData.revision, plan: dtData.plan})
    });
    if (!r.ok) throw new Error(await r.text());
    const {revision} = await r.json();
    if (revision !== dtData.revision || generate) dtData.final_url = null;
    dtData.revision = revision; dtData.running = generate; dtDirty = false; dtResult();
    dtMessage(generate ? "생성을 시작했어요." : "저장했어요.");
    if (generate) dtPoll();
  } catch (e) { dtMessage(dErr(e)); }
  finally { dtBusy = false; dtLock(); }
}

document.addEventListener("DOMContentLoaded", () => {
  const box = $("dt-turns");
  box.addEventListener("input", (e) => {
    if (e.target.dataset.field !== "text") return;
    dtData.plan.turns[+e.target.closest(".dt-row").dataset.index].text = e.target.value;
    dtChanged(); dtHighlight($("dt-ref"));
  });
  box.addEventListener("change", (e) => {
    const k = e.target.dataset.field;
    if (!k || k === "text") return;
    const i = +e.target.closest(".dt-row").dataset.index, turns = dtData.plan.turns, t = turns[i];
    if (k === "start") {
      const frame = Math.round(e.target.valueAsNumber * dtData.source.fps);
      if (!Number.isInteger(frame) || i === 0 || frame <= turns[i - 1].start || frame >= (turns[i + 1]?.start ?? dtData.source.frames)) {
        dtMessage("시작 시각은 앞뒤 대사 사이에 지정해 주세요."); e.target.value = dtSec(t.start); return;
      }
      t.start = frame;
    } else {
      if (k === "speaker" && e.target.value === t.listener) t.listener = t.speaker;
      t[k] = e.target.value;
    }
    dtChanged(); dtDrawTurns();
  });
  box.addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const turns = dtData.plan.turns;
    if ("go" in btn.dataset) {
      $("dt-video").pause();
      $("dt-ref").currentTime = turns[+btn.dataset.go].start / dtData.source.fps; return;
    }
    const i = +btn.closest(".dt-row").dataset.index, action = btn.dataset.action;
    if (action === "add") {
      const start = Math.floor((turns[i].start + (turns[i + 1]?.start ?? dtData.source.frames)) / 2);
      if (start <= turns[i].start) { dtMessage("새 대사를 넣을 시간 간격이 부족해요."); return; }
      turns.splice(i + 1, 0, {start, speaker: turns[i].listener, listener: turns[i].speaker, text: ""});
    } else if (action === "remove") {
      turns.splice(i, 1); turns[0].start = 0;
    } else {
      const j = i + (action === "up" ? -1 : 1);
      const a = turns[i], b = turns[j];
      turns[i] = {...b, start: a.start}; turns[j] = {...a, start: b.start};
    }
    dtChanged(); dtDrawTurns();
  });
  $("dt-cast").addEventListener("change", (e) => {
    if (!e.target.dataset.field) return;
    dtData.plan.cast[e.target.closest("[data-role]").dataset.role][e.target.dataset.field] = +e.target.value;
    dtChanged(); dtDrawCast();
  });
  for (const id of ["dt-ref", "dt-video"]) {
    $(id).addEventListener("timeupdate", () => dtHighlight($(id)));
    $(id).addEventListener("play", () => $(id === "dt-ref" ? "dt-video" : "dt-ref").pause());
  }
  $("dt-save").onclick = () => dtSubmit(false);
  $("dt-generate").onclick = () => dtSubmit(true);
  window.addEventListener("beforeunload", e => { if (dtDirty) { e.preventDefault(); e.returnValue = ""; } });
});
