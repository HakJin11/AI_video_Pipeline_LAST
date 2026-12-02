// 따라하는 사람 화면의 질문 흐름 (2026-11-02 사용자): 시작 전 소개 한 장 → 컷마다 질문 카드(스무고개처럼 하나씩, 고르면 바로
// 다음 질문이 뜬다. 제작 중 설문에 답하고, 시간이 남으면 이전 영상을 본다.
// 2026-11-04 사용자: 학교·학년은 시작 전이 아니라 맨 마지막 설문에, 시작 전에는 이게 뭔지 간단명료한 소개.
// 화면은 follow.js가 그리고, 여기 함수를 부른다. 타자는 칠 수 없는 터치 화면이라 모든 답은 누르는 칸이다.

// ---------------------------------------------------------------- 컷마다 질문 카드
// "인원"은 뺐다 (사용자): 그 자리에 몸 움직임. 말투와 빠른 렌더는 "말투 · 속도" 창에 남는다.
// 구도를 동작보다 먼저 묻는다 (2026-11-03 립싱크): 동작을 먼저 고르면 얼굴 크게 찍는 컷에 손동작이 남아, 손 없이
// "주먹을 두 번 내리치는" 몸이 위아래로 흔들려 말하는 동안 얼굴이 화면 밖으로 나갔다 (1023 챕터 1)
const F_QUIZ = [
  ["who", "이번 영상에는 누가 나오게 할까요?", "이 컷에서 말할 사람이에요. 2단계에서 고른 사람 중에서 골라요. ⭐가 원본 영상에서 이 컷에 나온 역할이에요."],
  ["framing", "얼마나 크게 보여 줄까요?", "화면에 사람이 얼마나 크게 나올지예요. ⭐가 원본 영상과 같은 크기예요."],
  ["look", "화자는 화면 어느 쪽을 볼까요?", "관객이 보는 화면 기준이에요. 이 컷의 화자가 화면 밖 상대를 바라볼 방향을 골라요."],
  ["action", "인물이 어떻게 움직이면 좋을 것 같나요?", "말하면서 할 몸짓이에요. ⭐ 원래 동작은 원본 영상 속 연기예요. 예시가 있는 동작을 고르면 왼쪽에 예시 영상이 나와요."],
  ["camera", "카메라는 어떻게 찍을까요?", "카메라가 가만히 있을지, 천천히 다가가거나 움직일지예요. ⭐가 원본 영상과 같은 움직임이에요."],
  ["motion", "몸은 어떻게 움직일까요?", "제자리에서 말할지, 몸을 기울이거나 흔들지예요."],
];
const F_QUIZ_FIELD = { who: "cast_id", action: "action", framing: "framing", camera: "camera", motion: "motion", look: "look" };
const fQuizIdx = new Map();      // cut id -> 지금 보이는 질문
const fQuizExample = new Map();  // cut id -> {url, label}: 고른 동작의 예시 영상 (왼쪽에 보임)

function fQuizCurrent(c) {
  return { who: c.cast_id, action: c.action || "", framing: c.framing || "medium", camera: c.camera || "locked",
           motion: c.motion || "", look: c.look || "right" };
}

// 대사 말투와 맞는 동작만 (2026-11-04 사용자: "아 진짜랑 빨리빨리가 자연스럽게"): 1067 챕터 2는 지친 "아 진짜..."에 웃음
// 터짐을 골라, 한숨 섞인 목소리로 크게 웃었다. 처지는 말투에는 밝게 웃거나 신나는 동작을, 밝은 말투에는 팔짱 끼고 한숨 쉬거나
// 손사래 치는 동작을 보여 주지 않는다
const F_DOWN_TONES = new Set(["tired", "annoyed", "flat", "angry"]);
const F_UP_TONES = new Set(["excited", "aegyo", "surprised", "cheer"]);
const F_DOWN_MOTIONS = new Set(["shrug", "fold_arms", "wave_off", "hands_up"]);
function fMotionFits(m, tone) {
  if (F_DOWN_TONES.has(tone)) return F_DOWN_MOTIONS.has(m.key);
  return !(F_UP_TONES.has(tone) && (m.key === "fold_arms" || m.key === "wave_off"));
}

// 원래 동작 + 자주 쓰는 일곱 몸짓. 가까운 구도/말투에 안 맞는 것은 더 줄여 보여 준다.
const F_TOUCH_ACTIONS = ["wave", "shrug", "fold_arms", "wave_off", "thumbs", "laugh", "surprised"];
const F_BODY_CHOICES = new Set(["", "lean", "turn", "step"]);
const F_SLIDING_PANS = new Set(["pan_left", "pan_right"]);

function fCloseupHides(action) {
  return !!action && fMotions.some((m) => m.action_en === action && !m.closeup_ok);
}

function fBaseAction(c, framing) {
  const action = (c.recommended || {}).action || "";
  return framing === "closeup" && fCloseupHides(action) ? "" : action;
}

function fShotAnswer(c, key, value) {
  const changes = { [F_QUIZ_FIELD[key]]: value };
  if (key === "framing" && value === "closeup" && fCloseupHides(c.action)) {
    changes.action = fBaseAction(c, value);
  }
  return changes;
}

function fGazeFallback(box) {
  box.querySelectorAll("[data-gaze-photo]").forEach(img => {
    const failed=()=>{if(!img.isConnected)return; const msg=document.createElement("span");
      msg.className="f-pose-missing";msg.textContent="이 구도의 사진은 아직 준비되지 않았어요";img.replaceWith(msg);};
    img.addEventListener("error",failed,{once:true});
    if(img.complete && !img.naturalWidth) failed();
  });
}
function fGazePhoto(c, side) {
  const cast = fp.cast.find(m => m.id === c.cast_id);
  const token = [cast?.character_id, c.background_id ?? fp.background_id, c.framing, cast?.costume, c.setting].join("|");
  return "/api/follow/" + fp.id + "/cuts/" + c.id + "/gaze-preview?side=" + side + "&v=" + encodeURIComponent(token);
}
function fQuizOptions(c, key) {
  const rec = c.recommended || {};
  const cur = fQuizCurrent(c)[key];
  if (key === "who") {
    const opts = [];
    const prev = fp.cuts[fp.cuts.findIndex((x) => x.id === c.id) - 1];
    const pm = prev && fp.cast.find((m) => m.id === prev.cast_id);
    if (pm) opts.push({ value: pm.id, label: "전이랑 동일", sub: `${pm.character_name || pm.label + "역"} (앞 컷)`, same: true });
    fp.cast.forEach((m) => opts.push({
      value: m.id, label: m.character_name || `${m.label}역`, sub: `${m.label}역`, img: m.character_image_url || m.still_url,
      rec: rec.cast_label === m.label, active: cur === m.id }));
    return opts;
  }
  if (key === "action") {
    const close = (c.framing || "medium") === "closeup";
    const base = fBaseAction(c, c.framing);
    const opts = [{ value: base, label: base ? "원래 동작" : "자연스럽게 말하기", rec: true, active: cur === base }];
    F_TOUCH_ACTIONS.map((key) => fMotions.find((m) => m.key === key)).filter(Boolean)
      .filter((m) => m.action_en !== base && m.result !== "bad" && (!close || m.closeup_ok) && fMotionFits(m, c.tone || ""))
      .forEach((m) => opts.push({ value: m.action_en, label: m.label, active: cur === m.action_en, sample: m.sample_url }));
    if (cur && !(close && fCloseupHides(cur)) && !opts.some((o) => o.value === cur)) {
      const picked = fMotions.find((m) => m.action_en === cur);
      opts.splice(1, 0, { value: cur, label: picked?.label || "지금 고른 동작", sub: "앞에서 선택한 동작", active: true, sample: picked?.sample_url });
    }
    return opts.slice(0, 8);
  }
  if (key === "look") {
    const fixed = fLookFollows(fp.cuts.findIndex((x) => x.id === c.id));
    return [["left", "← 화면 왼쪽"], ["right", "화면 오른쪽 →"]].map(([value, label]) => ({
      value, label, img: fGazePhoto(c,value), rec: rec.look === value, active: cur === value,
      off: fixed && cur !== value, sub: fixed && cur !== value ? "앞 챕터에 맞춰 정해져요" : "",
    }));
  }
  const list = { framing: fp.framing_options, camera: fp.camera_options, motion: fp.motion_options }[key] || [];
  // 팬은 관객 화면에서 뺀다 (2026-11-18 사용자): 한 사람 컷에서 사람은 멈추고 배경만 흘렀다. 서버도 핸드헬드로 찍는다.
  const steady = (v) => key === "camera" && !fp.is_template && F_SLIDING_PANS.has(v) ? "handheld" : v;
  return list.filter((t) => key !== "motion" || F_BODY_CHOICES.has(t.key) || t.key === cur)
    .filter((t) => steady(t.key) === t.key)
    .map((t) => ({ value: t.key, label: t.label, rec: steady(rec[key] || "") === t.key, active: steady(cur) === t.key }));
}

// 질문 카드 (3단계 오른쪽). 만들기 버튼은 id="f-render" (follow.js fMakeCut이 끄고 켠다)
function fQuizHtml(c, member, busy) {
  let i = Math.min(fQuizIdx.get(c.id) || 0, F_QUIZ.length - 1);
  // 앞 챕터에 맞춰 정해지는 시선은 묻지 않는다: 다음 질문으로 넘긴다
  if (F_QUIZ[i][0] === "look" && fLookFollows(fp.cuts.findIndex((x) => x.id === c.id))) {
    i = Math.min(i + 1, F_QUIZ.length - 1);
    fQuizIdx.set(c.id, i);
  }
  const [key, title, help] = F_QUIZ[i];
  const opts = fQuizOptions(c, key);
  const partner = key === "look" ? fPartner(fp.cuts.findIndex((x) => x.id === c.id)) : "";
  const close = (c.framing || "medium") === "closeup";
  const tile = (o, k) => `<button type="button" class="f-quiz-opt ${o.active ? "active" : ""} ${o.same ? "same" : ""} ${o.img ? "has-img" : ""}" data-qopt="${k}" ${o.off ? "disabled" : ""}>
      ${o.img ? `<img src="${o.img}" alt="" draggable="false" />` : ""}
      <span class="f-quiz-opt-text"><b>${fEsc(o.label)}${o.rec ? " ⭐" : ""}</b>${o.sub ? `<small>${fEsc(o.sub)}</small>` : ""}</span>
    </button>`;
  return `
    <div class="f-quiz-head">
      <span class="f-quiz-step">컷 ${fp.cuts.findIndex((x) => x.id === c.id) + 1} · 질문 ${i + 1} / ${F_QUIZ.length}</span>
      <div class="f-quiz-dots">${F_QUIZ.map((q, k) => `<button type="button" class="${k === i ? "on" : k < i ? "done" : ""}" data-qjump="${k}" aria-label="${k + 1}번 질문으로"></button>`).join("")}</div>
    </div>
    <div class="f-quiz-q">${title}${fHelp(help)}</div>
    ${partner ? `<div class="f-quiz-sub">대화 상대: <b>${fEsc(partner)}</b></div>` : ""}
    ${key === "action" && close ? `<div class="f-quiz-sub">얼굴을 가까이 찍는 컷이라 손동작은 빠졌어요.</div>` : ""}
    <div class="f-quiz-opts f-quiz-${key}">${opts.map(tile).join("")}</div>
    <div class="f-quiz-foot">
      <button type="button" class="btn f-quiz-back" ${i === 0 ? "disabled" : ""}>← 이전 질문</button>
      <button type="button" class="btn f-quiz-more" id="f-more-open">말투 · 속도</button>
      <button type="button" class="btn btn-primary f-quiz-make" id="f-render" ${member && !busy ? "" : "disabled"}>
        ${busy ? "만드는 중…" : c.clip_url ? "다음 컷으로 →" : "이대로 만들기 →"}</button>
    </div>`;
}

function fQuizBind(c) {
  const box = $("f-editor");
  const i = Math.min(fQuizIdx.get(c.id) || 0, F_QUIZ.length - 1);
  const key = F_QUIZ[i][0];
  const opts = fQuizOptions(c, key);
  box.querySelectorAll("[data-qopt]").forEach((b) => b.addEventListener("click", () => fQuizAnswer(c, key, opts[+b.dataset.qopt], b)));
  box.querySelectorAll("[data-qjump]").forEach((b) => b.addEventListener("click", () => { fQuizIdx.set(c.id, +b.dataset.qjump); fRenderEditor(); }));
  const back = box.querySelector(".f-quiz-back");
  if (back) back.addEventListener("click", () => {
    let j = Math.max(0, i - 1);
    if (F_QUIZ[j][0] === "look" && fLookFollows(fp.cuts.findIndex((x) => x.id === c.id))) j = Math.max(0, j - 1);
    fQuizIdx.set(c.id, j); fRenderEditor();
  });
  $("f-render").addEventListener("click", () => fQuizFinish(c));
}

const fQuizChanged = new Set();  // cut ids whose answers changed since the cut was made: made again at the end

async function fQuizAnswer(c, key, opt, btn) {
  if (!opt || !fp) return;
  const i = F_QUIZ.findIndex((q) => q[0] === key);
  // 누른 칸이 잠깐 검게 바뀐 뒤 다음 질문으로
  $("f-editor").querySelectorAll("[data-qopt]").forEach((b) => { b.classList.toggle("active", b === btn); b.disabled = true; });
  if (key === "action") {
    if (opt.sample) fQuizExample.set(c.id, { url: opt.sample, label: opt.label }); else fQuizExample.delete(c.id);
  }
  const cut = fp.cuts.find((x) => x.id === c.id) || c;
  if (key === "look" && !fp.is_template) {
    if (!fLookFollows(fp.cuts.findIndex((x) => x.id === cut.id)) && (opt.value !== fQuizCurrent(cut).look || !cut.look_pinned)) {
      const pid = fp.id;
      try {
        if (fPending.length) await Promise.allSettled([...fPending]);
        const next = await patchJSON(`/api/follow/${pid}/cuts/${cut.id}/look`, { look: opt.value });
        if (!fp || fp.id !== pid) return;
        if (cut.look !== opt.value) fQuizChanged.add(cut.id);
        fp = next;
      } catch (e) { fSaveError(e); fRenderEditor(); return; }
    }
  } else if (opt.value !== fQuizCurrent(cut)[key]) {
    // 다음 질문은 바로, 저장은 뒤에서: 서버가 바쁠 때 저장이 2초 넘게 걸려 누를 때마다 멈춰 보였다 (2026-11-02).
    // 만들기 전에는 fMakeCut이 저장(fPending)을 기다린다. 사람은 /person으로 (cast_id는 관리자만 고칠 수 있다)
    const pid = fp.id;
    const member = key === "who" && fp.cast.find((m) => m.id === opt.value);
    const changes = fShotAnswer(cut, key, opt.value);
    Object.assign(cut, changes);
    if (key === "framing" && "action" in changes) fQuizExample.delete(cut.id);
    fQuizChanged.add(cut.id);
    fTrack((member ? postJSON(`/api/follow/${pid}/cuts/${cut.id}/person`, { character_id: member.character_id })
      : patchJSON(`/api/follow/${pid}/cuts/${cut.id}`, changes)).then((r) => {
      if (!fp || fp.id !== pid || fPending.length > 1) return;  // a later answer is still on its way: wait for that one
      fp = r;
      fRenderStrip(); fRenderPrefetch(); fEnsurePrefetchPoll();
      if (fCurrentStep === 3 && !document.activeElement.matches("#f-line")) fRenderEditor();
    }).catch(fSaveError));
  }
  await new Promise((r) => setTimeout(r, 200));
  if (i + 1 >= F_QUIZ.length) { fQuizFinish(cut); return; }
  fQuizIdx.set(c.id, i + 1);
  fRenderEditor();
}

// 이 컷의 질문이 끝났다: 아직 안 만든 컷(또는 답을 바꾼 컷)이면 만들기 시작하고 다음 챕터로, 아니면 그냥 다음 챕터로.
// 마지막 컷이면 렌더 대기열 → 설문 → 결과
function fQuizFinish(c) {
  fQuizIdx.delete(c.id);
  const idx = fp.cuts.findIndex((x) => x.id === c.id);
  const last = idx === fp.cuts.length - 1;
  const changed = fQuizChanged.delete(c.id);
  if ((!c.clip_url || changed) && !fActive(c)) { fMakeCut(c, true); return; }
  if (last) { fFlowAiAuto(); return; }
  fCutIdx = idx + 1;
  fGoToCutStep();
  fRenderStrip(); fRenderEditor();
}

// 왼쪽 "예시 영상": 고른 동작의 예시가 있으면 그것, 아니면 이 컷의 원본 장면 (챕터를 넘길 때마다 바로 재생)
function fQuizExampleHtml(c) {
  const ex = fQuizExample.get(c.id);
  if (ex) return `<video src="${ex.url}" autoplay muted loop playsinline controls></video>
    <span class="f-ed3-badge">예시 · ${fEsc(ex.label)}</span>`;
  return `<video src="${c.ref_clip_url}" autoplay muted loop playsinline controls poster="${c.ref_thumb_url || ""}"></video>
    <span class="f-ed3-badge">컷 ${fp.cuts.findIndex((x) => x.id === c.id) + 1} · 원본 장면</span>`;
}

// ---------------------------------------------------------------- 화면 가득 뜨는 창 (학교·학년, 설문, 기다리기)
function fFlowBox() {
  let el = $("f-flow");
  if (!el) {
    el = document.createElement("div");
    el.id = "f-flow";
    el.className = "f-flow";
    el.hidden = true;
    document.body.appendChild(el);
  }
  return el;
}
function fFlowShow(html) { const el = fFlowBox(); el.innerHTML = `<div class="f-flow-box">${html}</div>`; el.hidden = false; fSurveyProgress(); return el; }
function fFlowHide() {
  const el = $("f-flow");
  if (!el) return;
  el.querySelectorAll("video").forEach((v) => { v.pause(); v.removeAttribute("src"); v.load(); });
  el.hidden = true; el.innerHTML = "";
  clearInterval(fFlowTick); fFlowTick = null;
}

// ---------------------------------------------------------------- 시작 전: 이게 뭔지 한 화면 (2026-11-04 사용자:
// "간단명료하게 소개하는걸 넣는걸 좋은거같음 이게 뭔지 누가 설명을 안해주면 모를거같음"). 학교·학년은 마지막 설문으로 갔다.
const F_INTRO_STEPS = [
  ["장면 보기", "챕터가 열리면 원본을 크게 볼 수 있어요. 누가 말하고 상대를 어느 쪽에서 보는지 살펴보세요."],
  ["촬영하기", "한 장소를 고르고 카메라 위치와 몸짓을 정해요. 같은 역할은 내가 고른 인물이 계속 맡아요."],
  ["완성작 보기", "남은 장면은 AI에 맡겨도 돼요. 영상을 만드는 동안 짧은 설문에 답하고, 내 영상을 원본과 나란히 봐요."],
];

// 부스 화면이 예전 파일로 계속 돌지 않게 (2026-11-19: 새로고침 안 한 화면이 없어진 시선 질문을 계속 띄웠다).
// 다음 관객이 시작 화면에 왔을 때만 확인하므로 만들던 영상은 끊기지 않는다.
async function fReloadIfUpdated() {
  try {
    const html = await (await fetch("/", { cache: "no-store" })).text();
    const live = [...html.matchAll(/(?:src|href)="\/([\w.]+\.(?:js|css))\?v=(\d+)"/g)].map((m) => `${m[1]}?v=${m[2]}`);
    const mine = [...document.scripts, ...document.querySelectorAll('link[rel="stylesheet"]')]
      .map((s) => ((s.src || s.href || "").match(/\/([\w.]+\.(?:js|css)\?v=\d+)$/) || [])[1]).filter(Boolean);
    if (live.length && live.some((v) => !mine.includes(v))) location.reload();
  } catch { /* offline: keep the page */ }
}

function fIntro() {
  fReloadIfUpdated();
  return new Promise((resolve) => {
    const el = fFlowShow(`
      <div class="f-flow-top"><div class="f-flow-crumbs"><span class="on">시작하기 전에</span></div></div>
      <div class="f-intro">
        <div class="f-flow-title">유튜브 장면을 AI로 다시 찍어요</div>
        <div class="f-intro-lead">원본 영상 속 사람을 AI가 만든 사람으로 바꾸고, 장소와 몸짓은 내가 골라요.</div>
      </div>
      <div class="f-intro-steps">${F_INTRO_STEPS.map(([t, d], k) => `
        <div class="f-intro-step"><span class="f-intro-num">${k + 1}</span><b>${t}</b><p>${d}</p></div>`).join("")}</div>
      <div class="f-intro-note">출연자는 모두 AI로 만든 가상 인물이에요. 선택지는 화면을 눌러 고르면 돼요.</div>
      <div class="f-flow-foot f-intro-foot">
        <button type="button" class="btn f-flow-ghost" data-cancel>처음 화면으로</button>
        <button type="button" class="btn btn-primary f-intro-go" data-go>시작하기</button>
      </div>`);
    el.querySelector("[data-go]").addEventListener("click", () => { fFlowHide(); resolve(true); });
    el.querySelector("[data-cancel]").addEventListener("click", () => { fFlowHide(); resolve(false); });
  });
}

// ---------------------------------------------------------------- 렌더 대기 중 설문 (객관식 10개)
// 2026-11-04 사용자: "설문조사는 맨 마지막에만 ... 10개정도로 걍 다 하고 고등학교 등등 도 다 뒤에": 질문 8개 다음에
// 학교 → 학년 (학생이 아니면 나이대) → 이름·학교 이름·나이·이메일 (적지 않아도 된다). 끝나면 학교·학년·적은 것(/profile)과
// 답(/survey)을 함께 보낸다
const F_SCHOOLS = [
  { key: "초등학교", grades: 6, sub: "1 ~ 6학년" },
  { key: "중학교", grades: 3, sub: "1 ~ 3학년" },
  { key: "고등학교", grades: 3, sub: "1 ~ 3학년" },
  // 학생이 아니면 학년 대신 나이대 (2026-11-02 사용자: "학교랑 나잇대")
  { key: "그 외", grades: 0, sub: "선생님 · 어른", ages: ["10대", "20대", "30대", "40대", "50대 이상"] },
];
const F_SURVEY = [
  ["이번 행사에서 이 체험은 처음인가요?", ["처음 참여해요", "다시 참여해요", "잘 모르겠어요"]],
  ["이게 무엇을 하는 건지 바로 이해됐나요?", ["바로 이해됐어요", "하다 보니 알게 됐어요", "아직 잘 모르겠어요"]],
  ["AI로 영상을 만들어 보니 어땠나요?", ["아주 재밌었어요", "재밌었어요", "보통이에요", "별로였어요"]],
  ["만드는 방법은 어땠나요?", ["아주 쉬웠어요", "쉬웠어요", "조금 어려웠어요", "어려웠어요"]],
  ["질문 개수는 어땠나요?", ["딱 좋았어요", "조금 많았어요", "너무 많았어요", "더 있어도 돼요"]],
  ["어떤 걸 고를 때가 가장 재밌었나요?", ["장소 고르기", "사람 고르기", "동작 고르기", "카메라 · 구도 고르기"]],
  ["AI로 만든 영상이 많아지면 어떨 것 같나요?", ["기대돼요", "걱정돼요", "둘 다예요", "잘 모르겠어요"]],
  ["다음에도 AI로 영상을 만들어 보고 싶나요?", ["꼭 해 보고 싶어요", "기회가 되면 해 볼래요", "별로 하고 싶지 않아요"]],
];
const F_SURVEY_TOTAL = F_SURVEY.length + 2;  // 학교, 학년 또는 나이대. 마지막 선택 입력은 문항 수에서 제외한다.
const fSurveyKey = (pid) => `aivp.survey.${pid}`;
const F_ATTENDANCE = ["first", "repeat", "unknown"];

// ---------------------------------------------------------------- 설문 마지막: 이름 · 학교 이름 · 나이 · 이메일 (적지 않아도 된다)
// 2026-11-04 사용자: "이메일이랑 이름 학교 까지 나이도 그걸 넣을수 있게 하셈 설문조사에서". 자판이 없는 터치 화면이라 화면 안의
// 자판으로 적는다: 이름·학교 이름은 한글 (영문으로 바꿀 수 있다), 나이는 숫자, 이메일은 영문·숫자·기호.
const F_CONTACT = [
  { key: "name", label: "이름", kb: "ko", max: 20 },
  { key: "school_name", label: "학교 이름", kb: "ko", max: 30 },
  { key: "age", label: "나이", kb: "num", max: 3 },
  { key: "email", label: "이메일", kb: "en", max: 60 },
];
const F_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ";
const F_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ";
const F_JONG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"];
const F_VOWEL_PAIR = { "ㅗㅏ": "ㅘ", "ㅗㅐ": "ㅙ", "ㅗㅣ": "ㅚ", "ㅜㅓ": "ㅝ", "ㅜㅔ": "ㅞ", "ㅜㅣ": "ㅟ", "ㅡㅣ": "ㅢ" };
const F_JONG_PAIR = { "ㄱㅅ": "ㄳ", "ㄴㅈ": "ㄵ", "ㄴㅎ": "ㄶ", "ㄹㄱ": "ㄺ", "ㄹㅁ": "ㄻ", "ㄹㅂ": "ㄼ", "ㄹㅅ": "ㄽ", "ㄹㅌ": "ㄾ", "ㄹㅍ": "ㄿ", "ㄹㅎ": "ㅀ", "ㅂㅅ": "ㅄ" };
const F_JONG_SPLIT = Object.fromEntries(Object.entries(F_JONG_PAIR).map(([k, v]) => [v, [k[0], k[1]]]));

// 누른 자모를 차례로 글자로 모은다 (두벌식): ["ㅎ","ㅏ","ㄴ","ㄱ","ㅡ","ㄹ"] -> "한글". 자모가 아닌 글자는 그대로
function fHangul(keys) {
  let out = "", cho = "", jung = "", jong = "";
  const flush = () => {
    if (cho && jung) out += String.fromCharCode(0xac00 + (F_CHO.indexOf(cho) * 21 + F_JUNG.indexOf(jung)) * 28 + F_JONG.indexOf(jong));
    else out += cho + jung;
    cho = jung = jong = "";
  };
  for (const k of keys) {
    if (F_JUNG.includes(k)) {
      if (cho && !jung) { jung = k; continue; }
      if (jung && !jong && F_VOWEL_PAIR[jung + k]) { jung = F_VOWEL_PAIR[jung + k]; continue; }
      if (jong) {  // 받침이 다음 글자의 첫소리로 넘어간다: 한 + ㅏ -> 하나, 닭 + ㅏ -> 달가
        const [keep, move] = F_JONG_SPLIT[jong] || ["", jong];
        jong = keep; flush(); cho = move; jung = k; continue;
      }
      flush(); jung = k; continue;
    }
    if (F_CHO.includes(k)) {
      if (cho && jung && !jong && F_JONG.includes(k)) { jong = k; continue; }
      if (jong && F_JONG_PAIR[jong + k]) { jong = F_JONG_PAIR[jong + k]; continue; }
      flush(); cho = k; continue;
    }
    flush(); out += k;
  }
  flush();
  return out;
}

const F_KB = {
  ko: [["ㅂ", "ㅈ", "ㄷ", "ㄱ", "ㅅ", "ㅛ", "ㅕ", "ㅑ", "ㅐ", "ㅔ"], ["ㅁ", "ㄴ", "ㅇ", "ㄹ", "ㅎ", "ㅗ", "ㅓ", "ㅏ", "ㅣ"], ["쌍자음", "ㅋ", "ㅌ", "ㅊ", "ㅍ", "ㅠ", "ㅜ", "ㅡ", "지우기"]],
  en: [["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"], ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p"], ["a", "s", "d", "f", "g", "h", "j", "k", "l", "@"], ["z", "x", "c", "v", "b", "n", "m", ".", "_", "-", "지우기"]],
  num: [["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "지우기"]],
};
const F_KB_SHIFT = { "ㅂ": "ㅃ", "ㅈ": "ㅉ", "ㄷ": "ㄸ", "ㄱ": "ㄲ", "ㅅ": "ㅆ", "ㅐ": "ㅒ", "ㅔ": "ㅖ" };

// 다 적으면 {name, school_name, age, email}, 건너뛰면 {} -- 이전 질문으로 가면 null. keys: 칸마다 누른 글쇠 (돌아와도 남는다)
function fAskContact(head, keys) {
  return new Promise((resolve) => {
    F_CONTACT.forEach((f) => { keys[f.key] = keys[f.key] || []; });
    let cur = F_CONTACT[0].key;
    let mode = F_CONTACT[0].kb;
    let shift = false;
    let warn = "";
    const text = (k) => fHangul(keys[k]);
    const field = () => F_CONTACT.find((f) => f.key === cur);
    const draw = () => {
      const f = field();
      const rows = F_KB[mode].map((r) => r.map((k) => (mode === "ko" && shift && F_KB_SHIFT[k]) || k));
      const extra = mode === "en"
        ? (f.key === "email" ? ["@naver.com", "@gmail.com", ".com"] : ["한글", "띄어쓰기"])
        : mode === "ko" ? ["영문", "띄어쓰기"] : [];
      const el = fFlowShow(`${head}
        <div class="f-flow-title">마지막으로, 나를 적어 주세요</div>
        <div class="f-ct-note">적지 않아도 돼요 · 적은 내용은 이 PC에만 저장돼요${warn ? ` · <b>${fEsc(warn)}</b>` : ""}</div>
        <div class="f-ct-fields">${F_CONTACT.map((x) => {
          const t = text(x.key);
          return `<button type="button" class="f-ct-field ${x.key === cur ? "on" : ""}" data-field="${x.key}"><small>${x.label}</small>
            <b>${t ? fEsc(t) : `<span class="f-ct-ph">눌러서 적기</span>`}${x.key === cur ? `<i class="f-ct-caret"></i>` : ""}</b></button>`;
        }).join("")}</div>
        <div class="f-kb f-kb-${mode}">${rows.map((r) => `<div class="f-kb-row">${r.map((k) =>
          `<button type="button" class="f-kb-key ${k === "지우기" || k === "쌍자음" ? "wide" : ""} ${k === "쌍자음" && shift ? "on" : ""}" data-k="${fEsc(k)}">${fEsc(k)}</button>`).join("")}</div>`).join("")}
          ${extra.length ? `<div class="f-kb-row">${extra.map((k) => `<button type="button" class="f-kb-key ${k === "띄어쓰기" ? "space" : "wide"}" data-k="${fEsc(k)}">${fEsc(k)}</button>`).join("")}</div>` : ""}
        </div>
        <div class="f-flow-foot f-ct-foot">
          <button type="button" class="btn f-flow-ghost" data-back>← 이전 질문</button>
          <span class="f-ct-gap"></span>
          <button type="button" class="btn f-flow-ghost" data-skip>건너뛰기</button>
          <button type="button" class="btn btn-primary f-ct-done" data-done>다 적었어요</button>
        </div>`);
      el.querySelectorAll("[data-field]").forEach((b) => b.addEventListener("click", () => {
        cur = b.dataset.field; mode = field().kb; shift = false; warn = ""; draw();
      }));
      el.querySelectorAll("[data-k]").forEach((b) => b.addEventListener("click", () => {
        const k = b.dataset.k;
        const list = keys[cur];
        warn = "";
        if (k === "지우기") list.pop();
        else if (k === "쌍자음") { shift = !shift; draw(); return; }
        else if (k === "영문") mode = "en";
        else if (k === "한글") mode = "ko";
        else if (k === "띄어쓰기") { if (list.length && list[list.length - 1] !== " ") list.push(" "); }
        else if (fHangul([...list, ...k]).length <= field().max) list.push(...k);  // "@naver.com"은 한 글자씩
        shift = false;
        draw();
      }));
      el.querySelector("[data-back]").addEventListener("click", () => resolve(null));
      el.querySelector("[data-skip]").addEventListener("click", () => resolve({}));
      el.querySelector("[data-done]").addEventListener("click", () => {
        const out = Object.fromEntries(F_CONTACT.map((x) => [x.key, text(x.key).trim()]));
        if (out.email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(out.email)) { cur = "email"; mode = "en"; warn = "이메일 주소를 다시 확인해 주세요"; draw(); return; }
        if (out.age && !(+out.age >= 1 && +out.age <= 120)) { cur = "age"; mode = "num"; warn = "나이를 다시 확인해 주세요"; draw(); return; }
        resolve(out);
      });
    };
    draw();
  });
}

function fSurveyProgress() {
  const panel = $("f-survey-build");
  if (!panel || !fp || fSt.mode !== "survey") return;
  const total = fp.cuts.length;
  const made = fp.cuts.filter(fCutDone).length;
  const ready = fFinalReady(fp);
  const assemblyError = fp.assembly?.status === "error";
  const expired = fExpired(fp);
  const failed = !ready && (expired || assemblyError || (!fp.cuts.some(fActive) && fp.cuts.some((c) => c.status === "error")));
  const current = ready ? 3 : made === total ? 2 : 1;
  const title = expired ? "15분 제한으로 제작을 중단했어요" : fOffline ? "서버 연결을 다시 확인하고 있어요" : ready ? "내 영상이 완성됐어요" :
    failed ? (assemblyError ? "영상 합치기를 다시 시도해 주세요" : "일부 장면을 만들지 못했어요") : "설문에 답하는 동안 AI가 영상을 만들고 있어요";
  const detail = expired ? "완성된 장면은 저장돼 있어요. 연결을 확인한 뒤 남은 장면만 다시 만들 수 있어요" : ready ? "설문을 마치면 바로 내 영상을 볼 수 있어요" : fOffline ? "연결이 복구되면 제작 상태를 갱신해요" :
    failed ? (assemblyError ? "장면은 저장돼 있어요. 설문을 마친 뒤 다시 합칠 수 있어요" : fFailureText(fp) || "답변을 마친 뒤 남은 장면을 다시 만들 수 있어요") :
    fStageText(fp.render_stage?.text) || (made === total ? "완성된 장면들을 하나로 합치는 중" : "저장된 인물과 목소리로 장면을 준비하고 있어요");
  const {counts, steps, finished} = fProductionProgress(made, total, ready);
  const signature = [title, detail, current, counts].join("|");
  if (panel.dataset.signature === signature) return;
  panel.dataset.signature = signature;
  panel.innerHTML = `<div class="f-survey-build-head"><strong>${fEsc(title)}</strong><span>${counts}</span></div>
    <ol class="f-survey-pipeline">${["제작 요청", "장면 제작", "영상 합치기", "완성"].map((label, i) =>
      `<li class="${i < current || ready ? "done" : i === current ? "on" : ""}"><i>${i < current || ready ? "✓" : i + 1}</i><b>${label}</b>${i === current && !ready && !failed && !fOffline ? '<span class="spinner"></span>' : ""}</li>`).join("")}</ol>
    <div class="f-survey-build-bottom"><span>${fEsc(detail)}</span><progress max="${steps}" value="${finished}" aria-label="영상 제작 진행"></progress></div>`;
}

function fSurvey(pid) {
  fStudioStop("survey");
  clearInterval(fFlowTick);
  fFlowTick = setInterval(fSurveyProgress, 1000);
  return new Promise((resolve) => {
    const draftKey = fSurveyKey(pid) + ".draft";
    let draft = {};
    try { draft = JSON.parse(fLoad(draftKey)) || {}; } catch {}
    const answers = draft.answers || {};
    let school = F_SCHOOLS.find((s) => s.key === draft.school) || null;
    let grade = draft.grade || "";
    let contact = {};
    const typed = {};  // 이름·이메일 칸에 누른 글쇠 (이전 질문으로 갔다 와도 남는다)
    const tiles = (items, cls, on) => `<div class="f-flow-tiles ${cls}">${items.map(([b, small], n) =>
      `<button type="button" class="f-flow-tile ${on === n ? "active" : ""}" data-a="${n}"><b>${fEsc(b)}</b>${small ? `<small>${fEsc(small)}</small>` : ""}</button>`).join("")}</div>`;
    const head = (k) => `
        <div class="f-flow-top"><div class="f-flow-crumbs"><span class="on">영상 제작을 맡겼어요 · 기다리는 동안 체험 설문</span></div>
          <div class="f-flow-count">${k === F_SURVEY_TOTAL ? "선택 입력" : `${k + 1} / ${F_SURVEY_TOTAL}`}</div></div>
        <div class="f-flow-dots">${Array.from({ length: F_SURVEY_TOTAL }, (_, n) => `<i class="${n < k ? "done" : n === k ? "on" : ""}"></i>`).join("")}</div>
        <section class="f-survey-build" id="f-survey-build" aria-live="polite" aria-label="영상 제작 현황"></section>`;
    const finish = async () => {
      try {
        await postJSON(`/api/follow/${pid}/survey`, { answers, profile: { school: school.key, grade, ...contact },
          attendance: F_ATTENDANCE[F_SURVEY[0][1].indexOf(answers[F_SURVEY[0][0]])] });
        if (fp && fp.id === pid) fp.survey_done = true;
        fStore(fSurveyKey(pid), 1);
        fStore(draftKey, null);
        clearInterval(fFlowTick); fFlowTick = null;
      } catch (e) {
        fSaveError(e);
        const el = fFlowShow('<div class="f-flow-title">설문을 저장하지 못했어요</div><div class="f-flow-foot"><button class="btn btn-primary" data-retry>답변 다시 저장</button></div>');
        el.querySelector("[data-retry]").onclick = (ev) => { ev.currentTarget.disabled = true; finish(); };
        return;
      }
      resolve(answers);
    };
    const ask = (k) => {
      fStore(draftKey, JSON.stringify({ k, answers, school: school?.key, grade }));
      let title, html, choose;
      if (k === F_SURVEY.length + 2) {  // 이름 · 학교 이름 · 나이 · 이메일
        fAskContact(head(k), typed).then((out) => {
          if (out === null) { ask(school.ages || school.grades ? k - 1 : k - 2); return; }
          contact = out;
          finish();
        });
        return;
      }
      if (k < F_SURVEY.length) {
        const [q, choices] = F_SURVEY[k];
        title = q;
        html = tiles(choices.map((a) => [a]), choices.length === 4 ? "f-flow-tiles-4" : "f-flow-tiles-3", choices.indexOf(answers[q]));
        choose = async (n) => {
          answers[q] = choices[n];
          if (k === 0) {
            try { await postJSON(`/api/follow/${pid}/attendance`, { attendance: F_ATTENDANCE[n] }); }
            catch {} // the final save includes the same answer
          }
          if (fp?.id === pid && fSt.mode === "survey") ask(k + 1);
        };
      } else if (k === F_SURVEY.length) {
        title = "어느 학교에 다니나요?";
        html = tiles(F_SCHOOLS.map((s) => [s.key, s.sub]), "f-flow-tiles-4", F_SCHOOLS.indexOf(school));
        choose = (n) => {
          if (school !== F_SCHOOLS[n]) grade = "";
          school = F_SCHOOLS[n];
          ask(school.ages || school.grades ? k + 1 : k + 2);
        };
      } else {
        const items = school.ages || Array.from({ length: school.grades }, (_, n) => `${n + 1}학년`);
        title = school.ages ? "나이대를 골라 주세요" : "몇 학년인가요?";
        html = tiles(items.map((a) => [a]), items.length === 5 ? "f-flow-tiles-5" : "f-flow-tiles-3", items.indexOf(grade));
        choose = (n) => { grade = items[n]; ask(k + 1); };
      }
      const el = fFlowShow(`${head(k)}
        <div class="f-flow-title">${fEsc(title)}</div>
        ${html}
        <div class="f-flow-foot">${k ? `<button type="button" class="btn f-flow-ghost" data-back>← 이전 질문</button>` : ""}</div>`);
      el.querySelectorAll("[data-a]").forEach((b) => b.addEventListener("click", async () => {
        el.querySelectorAll("[data-a]").forEach((x) => { x.classList.toggle("active", x === b); x.disabled = true; });
        await new Promise((r) => setTimeout(r, 220));
        choose(+b.dataset.a);
      }));
      const back = el.querySelector("[data-back]");
      if (back) back.addEventListener("click", () => ask(k - 1));
    };
    ask(Number.isInteger(draft.k) && draft.k >= 0 && draft.k <= F_SURVEY_TOTAL &&
        (draft.k <= F_SURVEY.length || school) ? draft.k : 0);
  });
}

// ---------------------------------------------------------------- AI한테 알아서 맡기기 · 렌더 시작 → 설문 → 내 영상
let fFlowTick = null;
let fFlowRun = null;  // 지금 기다리는 영상 (run id)

async function fFlowAiAuto() {
  if (!fp) return;
  const pid = fp.id;
  fStudioStop("wait");
  try {
    if (fPending.length) await Promise.allSettled([...fPending]);
    const family = new Set(fStTurns().map((b) => b.id));
    const first = fp.cuts[0];
    const fallback = ((fBgInfo && fBgInfo.examples) || []).find((b) => b.recommended);
    if (first && (!first.background_id ? fallback : fp.cuts.some((c) => family.size && !family.has(c.background_id)))) {
      fp = await postJSON(`/api/follow/${pid}/background/use`, { cut_id: first.id, same_space: true,
        background_id: first.background_id || fallback.id });
    }
    if (fp.cuts.some((c) => c.cast_id && !c.clip_url && !fActive(c))) await postJSON(`/api/follow/${pid}/render-all`, {});
    fAutoAssemble = pid;
    fp = await getJSON(`/api/follow/${pid}`);
    fRenderAll(); fEnsurePoll();
  } catch (e) { toast(fEsc(e.message), "bad", 8000); fStudioOpen(); return; }
  if (fp && fp.id === pid) fWhileRendering(pid);
}

async function fWhileRendering(pid) {
  if (!fp || fp.id !== pid) return;
  if (!fp.survey_done && !fLoad(fSurveyKey(pid))) await fSurvey(pid);
  if (!fp || fp.id !== pid) return;
  if (fFinalReady(fp)) fStudioResult();
  else fFlowWait(pid);
}

function fProductionProgress(made, total, ready) {
  return {counts: `영상 생성 ${made} / ${total}`,
    steps: total + 1, finished: made + Number(ready)};
}

async function fFlowWait(pid) {
  fStudioStop("wait");
  fFlowRun = pid;
  const t0 = Date.now();
  let saved = [];
  try { saved = (await getJSON("/api/follow/history")).filter((h) => h.id !== pid && h.final_video_url); } catch {}
  if (!fp || fp.id !== pid || fSt.mode !== "wait") return;
  let pick = 0;
  const el = fFlowShow(`
    <div class="f-wait">
      <div class="f-wait-main">
        <div class="f-wait-title" id="f-wait-title"><span class="spinner"></span> AI가 다 자동으로 해주는 중입니다</div>
        <div class="f-wait-sub" id="f-wait-sub">인물 합성 · 목소리 · 입 모양 · 영상까지 AI가 알아서 만들고 있어요</div>
        <div class="f-wait-clock">경과 <b id="f-wait-el">0초</b></div>
        <div class="f-wait-bar"><span id="f-wait-fill"></span></div>
        <div class="f-wait-meta"><span id="f-wait-count"></span><span id="f-wait-left"></span></div>
        <div class="f-wait-stage" id="f-wait-stage"></div>
        <div class="f-wait-actions" id="f-wait-actions"></div>
      </div>
      <div class="f-wait-side">
        <div class="f-wait-side-title">기다리는 동안 · 이전에 만든 영상</div>
        <div class="f-wait-player">${saved.length ? `<video id="f-wait-video" autoplay muted ${saved.length > 1 ? "" : "loop"} playsinline></video>` : `<div class="f-wait-empty">아직 저장된 영상이 없어요</div>`}</div>
        <div class="f-wait-side-foot">
          <span id="f-wait-vtitle"></span>
          ${saved.length > 1 ? `<button type="button" class="btn" id="f-wait-prev">‹</button><button type="button" class="btn" id="f-wait-next">›</button>` : ""}
          ${saved.length ? `<button type="button" class="btn" id="f-wait-sound">소리 켜기</button>` : ""}
        </div>
      </div>
    </div>`);
  const video = $("f-wait-video");
  const show = () => {
    if (!video || !saved.length) return;
    const h = saved[pick % saved.length];
    video.src = h.final_video_url; video.play().catch(() => {});
    const names = (h.cast || []).map((m) => m.character_name).filter(Boolean).join(", ");
    $("f-wait-vtitle").textContent = `${(h.background && h.background.name) || h.title}${names ? " · " + names : ""}`;
  };
  show();
  // 기다리는 동안 이전 영상이 끝나면 다음 영상으로 저절로 넘어간다 (2026-11-19 사용자: "이전에 만든영상 게속 넘겨지게 자동으로")
  if (video && saved.length > 1) {
    video.addEventListener("ended", () => { pick += 1; show(); });
    video.addEventListener("error", () => setTimeout(() => { pick += 1; show(); }, 1500));
  }
  if ($("f-wait-prev")) $("f-wait-prev").addEventListener("click", () => { pick = (pick + saved.length - 1) % saved.length; show(); });
  if ($("f-wait-next")) $("f-wait-next").addEventListener("click", () => { pick += 1; show(); });
  if ($("f-wait-sound")) $("f-wait-sound").addEventListener("click", (e) => { video.muted = !video.muted; e.currentTarget.textContent = video.muted ? "소리 켜기" : "소리 끄기"; });
  let doneShown = false;
  let stoppedAt = null;
  const draw = () => {
    if (!fp || fp.id !== pid || $("f-flow").hidden || !$("f-wait-el")) { clearInterval(fFlowTick); fFlowTick = null; return; }
    const total = fp.cuts.length;
    const made = fp.cuts.filter(fCutDone).length;
    const ready = fFinalReady(fp);
    const expired = fExpired(fp);
    const stopped = expired || (!ready && (fp.assembly?.status === "error" || (!fp.cuts.some(fActive) && fp.cuts.some((c) => c.status === "error"))));
    if (stopped) stoppedAt ||= Date.now(); else stoppedAt = null;
    const began = fp.render_deadline ? (fp.render_deadline - 900) * 1000 : fp.work_started_at ? fp.work_started_at * 1000 : t0;
    const elapsed = ready && fp.total_sec != null ? fp.total_sec : ((stoppedAt || Date.now()) - began) / 1000;
    $("f-wait-el").textContent = fTime(Math.max(0, Math.min(expired ? 900 : Infinity, elapsed)));
    const {counts, steps, finished} = fProductionProgress(made, total, ready);
    $("f-wait-fill").style.width = `${Math.round(finished / steps * 100)}%`;
    $("f-wait-count").textContent = counts;
    $("f-wait-left").textContent = ready ? "" : fRemainingText(fp) || (made >= total ? "영상을 하나로 합치는 중" : "");
    $("f-wait-stage").textContent = ready ? "" : `지금: ${fStageText(fp.render_stage && fp.render_stage.text) || (made >= total ? "완성 영상으로 합치는 중" : "차례를 기다리는 중")}`;
    const assemblyError = !ready && (fp.assembly?.status === "error" || (expired && fp.cuts.every(fCutDone)));
    const stuck = !ready && !fp.cuts.some(fActive) && fp.cuts.some((c) => !fCutDone(c));
    if (!ready) {
      $("f-wait-title").textContent = expired ? "15분 제한으로 제작을 중단했어요" : fOffline ? "서버 연결이 끊겼어요" : assemblyError ? "영상을 합치지 못했어요" : stuck ? "장면 제작을 완료하지 못했어요" : "AI가 영상을 만들고 있어요";
      $("f-wait-sub").textContent = assemblyError ? "완성된 장면은 모두 저장돼 있어요. 아래에서 다시 합칠 수 있어요" : expired || stuck ? "완성된 장면은 저장돼 있어요. 아래에서 남은 장면만 다시 만들 수 있어요" : fOffline ? "연결 상태를 다시 확인하고 있어요" : "인물 합성 · 목소리 · 입 모양 · 영상 제작을 진행하고 있어요";
      if (expired || stuck) {
        $("f-wait-stage").textContent = fFailureText(fp) || "아직 완성되지 않은 장면이 있어요. 남은 컷 다시 만들기를 눌러 주세요.";
        $("f-wait-left").textContent = expired ? "15분 제작 시간 종료" : "남은 장면 재시도 가능";
      }
    }
    if (assemblyError) {
      $("f-wait-stage").textContent = fp.render_error || fp.assembly?.error || "영상 합치기를 완료하지 못했어요";
      $("f-wait-left").textContent = "장면은 저장되어 있어요";
    }
    if (ready && !doneShown) {
      doneShown = true;
      $("f-wait-title").innerHTML = "내 영상이 완성됐어요!";
      $("f-wait-sub").textContent = "아래 버튼을 누르면 내가 고른 인물·배경으로 만든 영상을 볼 수 있어요";
      $("f-wait-actions").innerHTML = `<button type="button" class="btn btn-primary f-wait-go" id="f-wait-go">내 영상 보기</button>`;
      $("f-wait-go").addEventListener("click", () => fStudioResult());
    } else if (assemblyError && !$("f-wait-join-retry")) {
      $("f-wait-actions").innerHTML = `<button type="button" class="btn btn-primary" id="f-wait-join-retry">저장된 장면 다시 합치기</button>`;
      $("f-wait-join-retry").addEventListener("click", async () => {
        $("f-wait-join-retry").disabled = true;
        await fAssemble();
        if ($("f-wait-join-retry")) $("f-wait-join-retry").disabled = false;
      });
    } else if (stuck && !$("f-wait-retry")) {
      $("f-wait-actions").innerHTML = `<div class="f-wait-warn">만들지 못한 컷이 있어요</div><button type="button" class="btn btn-primary" id="f-wait-retry">남은 컷 다시 만들기</button>`;
      $("f-wait-retry").addEventListener("click", async () => {
        $("f-wait-retry").disabled = true;
        try { await postJSON(`/api/follow/${pid}/render-all`, {}); fAutoAssemble = pid; fp = await getJSON(`/api/follow/${pid}`); fEnsurePoll(); } catch (e) { toast(fEsc(e.message), "bad"); }
        $("f-wait-actions").innerHTML = "";
      });
    } else if (!stuck && !ready && $("f-wait-retry")) {
      $("f-wait-actions").innerHTML = "";
    }
  };
  draw();
  clearInterval(fFlowTick);
  fFlowTick = setInterval(draw, 1000);
}

// ---------------------------------------------------------------- 대시보드 (2026-11-02 사용자 두 번째 요청)
// "인물로 넘어가는 걸 애초에 없애고, 화면을 일정하게 두지 말고 대시보드 형식으로 화면에 확 뜨게": 따라하는 사람은 시작(학교·나이)
// 다음부터 이 창 하나로 간다 -- 챕터(컷)마다 화면 가득 뜨는 질문 [어디서 찍을까요 (배경 묶음의 첫 챕터)] → 누가 (아무나) → 동작 →
// 구도 → 카메라 → 몸 움직임 → 시선, 왼쪽에는 그 챕터의 예시 영상. 질문이 끝나면 그 컷을 만들기 시작하고 다음 챕터가 뜬다.
// 마지막 챕터나 "AI한테 알아서 맡기기" 뒤에는 기다리기 → 내 영상 → 설문. 단계 화면(1~4단계)은 관리자에게만 남는다.
const F_PLACE_Q = ["place", "어디서 찍을까요?", "처음 고른 장소가 영상 전체의 공간이에요. 다음 묶음에서는 같은 공간을 다른 구도로 찍어서, 한 곳에서 찍은 영상처럼 보여요."];
const F_PLACE_Q2 = ["place", "첫 화자를 어느 구도로 찍을까요?", "이 묶음의 첫 화자를 찍을 구도예요. 상대가 답하면 같은 장소의 다른 카메라 자리에서 찍어요."];
// 한 공간 (2026-11-04 사용자: "어디서 찍을까요 면 그대로 새로 보여주는게 아니라 거기에 비슷한곳 카메라 구도마다 다른곳으로
// 보여줘서 한공간인걸 보여줘야"): 1088은 여섯 챕터가 같은 사진 하나, 1090은 묶음마다 교실 → 원래 장소 → 분식집으로 바뀌었다.
// 장소는 첫 묶음에서만 고르고, 다음 묶음은 그 장소의 다른 구도만 고른다 ("다른 장소" 칸은 없다). 고르지 않고 넘어가도 묶음마다
// 다른 구도가 들어가 있다 (서버에서 함께 저장). 첫 묶음이 원래 장소면 다음 묶음은 묻지 않는다 (원본 장소 하나).
const F_TURN_ORDER = ["오른쪽으로 살짝", "왼쪽으로 살짝", "가까이", "오른쪽 부분", "왼쪽 부분"];  // bg_angles.LABELS
const F_WHO_HELP = "원본에서 같은 사람이 다시 말할 때도 이 배우와 목소리가 이어져요. 다른 역할을 맡은 배우는 흐리게 보여요.";
const fSt = { mode: null, pid: null, ch: 0, q: 0, allPlaces: false, people: null, exAi: false, tick: null, sig: "" };

function fStudioStop(mode) {
  fSt.mode = mode;
  clearInterval(fSt.tick); fSt.tick = null;
  document.body.classList.add("f-studio-open");
}

function fStudioClose() {
  fSt.mode = null; fSt.pid = null;
  clearInterval(fSt.tick); fSt.tick = null;
  document.body.classList.remove("f-studio-open");
  fFlowHide();
}

// fRenderAll이 부른다: 따라하는 사람의 영상이 열려 있으면 대시보드 (다시 열었을 때는 이어서, 다 됐으면 결과)
function fStudioEnsure() {
  if (!fp || !fp.locked || fAdmin || !fp.cuts.length) return;
  if (window.duoShown && window.duoShown()) return;  // 두 화자·세 사람 메뉴가 열려 있으면 그 위를 덮지 않음
  if (fSt.mode && fSt.pid === fp.id) return;
  fSt.pid = fp.id;
  if (!fFinalReady(fp) && (fp.render_error || fp.cuts.some((c) => c.status === "error"))) {
    fWhileRendering(fp.id);
    return;
  }
  if (fFinalReady(fp)) {
    if (fLoad(fSurveyKey(fp.id) + ".draft")) fWhileRendering(fp.id);
    else fStudioResult();
    return;
  }
  if (fp.cuts.every((c) => c.clip_url || fActive(c))) {
    // every cut is made or being made: put it together if nothing else will (a reload after the last cut)
    if (fp.cuts.every(fCutDone) && !fExpired(fp) && fp.assembly?.status !== "error" && !fAssembleTick) fAssemble();
    fWhileRendering(fp.id);
    return;
  }
  fStudioOpen();
}

async function fStudioOpen(ch) {
  if (!fp) return;
  fSt.mode = "studio"; fSt.pid = fp.id;
  if (ch == null) { const k = fp.cuts.findIndex((c) => !c.clip_url && !fActive(c)); ch = k >= 0 ? k : 0; }
  fSt.ch = ch; fSt.q = 0; fSt.allPlaces = false; fSt.exAi = false;
  document.body.classList.add("f-studio-open");
  const el = fFlowBox();
  el.hidden = false;
  el.innerHTML = `<div class="f-st-loading"><span class="spinner"></span></div>`;
  try {
    if (!fSt.people) fSt.people = (await getJSON("/api/characters")).map((p) => ({ ...p, image_url: mediaUrl(p.image_path) }));
    fBgInfo = await getJSON(`/api/follow/backgrounds/examples?run_id=${fSt.pid}`);
  } catch (e) { toast(fEsc(e.message), "bad"); }
  if (fSt.mode !== "studio" || !fp || fp.id !== fSt.pid) return;
  fStRender(true, true);
  clearInterval(fSt.tick);
  fSt.tick = setInterval(fStTick, 1000);
}

// 배역은 이어지고, 구도와 시선 및 동작은 챕터마다 선택한다.
function fStSteps(i) {
  const spoke = fStWhoKnown(i);
  const place = fIsBgGroupStart(i) && (i === 0 || fStTurns().length > 1);
  return (place ? ["place"] : []).concat(F_QUIZ.map((q) => q[0])
    .filter((k) => (k !== "who" || !spoke) && (k !== "look" || !fLookFollows(i))));
}

// 시선은 첫 챕터에서만 고른다. 다음 챕터는 같은 사람이면 같은 쪽, 다른 사람이면 반대쪽을 본다 (2026-11-18/19 사용자:
// "한 인물이 한쪽을 쳐다보면 다음컷에도 그 인물이면 못 고치게", "왼쪽 고르면 그다음 인물 나올떄는 무조건 오른쪽").
// 서버 _follows_prev / _chained_look / _chain_looks와 같은 규칙.
function fLookFollows(i) {
  if (!fp || fp.is_template || i <= 0) return false;
  const prev = fp.cuts[i - 1], c = fp.cuts[i];
  return !!(prev && c && c.cast_id && prev.cast_id && (prev.people || 1) < 2 && (c.people || 1) < 2);
}

// 첫 묶음에서 고른 장소의 구도들 [처음 구도, 돌린 사진들 ...] (원래 장소이거나 목록에 없는 장소면 [])
function fStTurns() {
  const f = fp && fp.cuts.length ? fBgFind(fp.cuts[0].background_id) : null;
  if (!f) return [];
  const turns = [...(f.root.angles || [])].sort((a, b) => {
    const k = (x) => (F_TURN_ORDER.indexOf(x.label) + 99) % 99;
    return k(a) - k(b);
  });
  return [{ id: f.root.id, label: "처음 구도", image_url: f.root.image_url, name: f.root.name }].concat(turns.map((a) => ({ ...a, name: f.root.name })));
}

// 묶음 g (0부터)의 추천 구도: 첫 묶음은 처음 구도, 그다음 묶음부터 돌린 사진을 차례로
function fStTurnFor(g) {
  const turns = fStTurns();
  if (!turns.length) return null;
  return g === 0 || turns.length === 1 ? turns[0] : turns[1 + ((g - 1) % (turns.length - 1))];
}

// 원본에서 이 챕터와 같은 사람이 말하는 챕터들 (이 챕터 포함, 앞에서부터)
function fStSameSpeaker(i) {
  const side = (fp.cuts[i].recommended || {}).cast_label;
  if (!side) return [i];
  return fp.cuts.map((x, j) => ((x.recommended || {}).cast_label === side ? j : -1)).filter((j) => j >= 0);
}

// 같은 사람이 앞 챕터에서 이미 말했고 이 챕터도 그 사람이다 (이 기능 전에 시작한 영상처럼 다르면 다시 묻는다)
function fStWhoKnown(i) {
  const first = fStSameSpeaker(i)[0];
  return first < i && fStPersonOf(fp.cuts[first]) === fStPersonOf(fp.cuts[i]);
}

function fStTalk() {
  return !!(fp.cuts.length && (fp.cuts[0].recommended || {}).cast_label);
}

// 원본에서 말하는 사람의 이름: 여자 / 남자 1 / 남자 2 ... (처음 말하는 차례, 프리셋이 그 역할에 고른 사람의 성별)
function fStSpeakerName(label) {
  const gender = (l) => {
    const m = fp.cast.find((x) => x.label === l);
    const p = m && (fSt.people || []).find((q) => q.id === m.character_id);
    return p ? p.gender : "";
  };
  const g = gender(label);
  const same = [...new Set(fp.cuts.map((x) => (x.recommended || {}).cast_label).filter(Boolean))].filter((l) => gender(l) === g);
  const word = g === "female" ? "여자" : g === "male" ? "남자" : "사람";
  return same.length > 1 ? `${word} ${same.indexOf(label) + 1}` : word;
}

// 이 챕터의 대화 상대들: 원본에서 말하는 다른 사람과 내 영상에서 그 사람을 하는 사람
function fStPartners(i) {
  const me = (fp.cuts[i].recommended || {}).cast_label;
  const firsts = new Map();
  fp.cuts.forEach((x, j) => { const l = (x.recommended || {}).cast_label; if (l && l !== me && !firsts.has(l)) firsts.set(l, j); });
  return [...firsts].map(([l, j]) => {
    const p = (fSt.people || []).find((q) => q.id === fStPersonOf(fp.cuts[j]));
    return `${fStSpeakerName(l)}${p ? ` (${p.name})` : ""}`;
  }).join(" · ");
}

// 이 장면에서 말하는 사람 (2026-11-04 사용자: "그 인물들을 다 파악해서 어떤 목소리인지도 파악을 해서 ... 누가 했다 전에는
// 어디를 쳐다 봤다 이런 것도 나오면 좋은 거 같음"): 원본의 누구(원본 얼굴) → 내 영상의 누구, 목소리, 보는 쪽, 앞에서 말한 챕터
function fStIntroWho(i) {
  const c = fp.cuts[i];
  const label = (c.recommended || {}).cast_label;
  if (!label) return "";
  const orig = fp.cast.find((m) => m.label === label) || {};
  const pid = fStPersonOf(c);
  const person = (fSt.people || []).find((p) => p.id === pid);
  const role = fp.cast.find((m) => m.character_id === pid);
  const v = voiceById((role && role.voice_id) || (person && person.voice_id));
  const side = (l) => (l === "left" ? "화면 왼쪽" : "화면 오른쪽");
  const prev = fStSameSpeaker(i).filter((j) => j < i);
  const last = prev.length ? prev[prev.length - 1] : null;
  const lastWho = last == null ? null : (fSt.people || []).find((p) => p.id === fStPersonOf(fp.cuts[last]));
  const face = orig.ref_face_url || orig.ref_frame_url || "";
  const listener = c.people >= 2 && fp.cast.find((m) => m.id === c.cast_id2);
  const listenerName = listener && (fSt.people || []).find((p) => p.id === listener.character_id)?.name;
  const rows = [
    ["내 배우 목소리", v ? `${v.name} · ${v.gender === "female" ? "여자" : "남자"} 목소리` : "-"],
    ["보는 쪽", `${side(c.look)} · ${listenerName ? listenerName + " 배우와 마주 봐요" : "화면 밖 대화 상대 쪽"}`],
    ["앞에서", last == null ? "이 사람이 처음 말하는 장면이에요"
      : `챕터 ${last + 1} · ${lastWho ? lastWho.name : "-"} · ${side(fp.cuts[last].look)}을 봤어요`],
  ];
  return `
    <div class="f-st-introwho">
      <span>말하는 사람</span>
      <div class="f-st-whopair">
        <figure>${face ? `<img src="${face}" alt="" draggable="false" />` : "<i></i>"}<figcaption>원본 · ${fStSpeakerName(label)}</figcaption></figure>
        <b>→</b>
        <figure>${person ? `<img src="${person.image_url}" alt="" draggable="false" />` : "<i></i>"}<figcaption>내 영상 · ${fEsc(person ? person.name : "-")}</figcaption></figure>
      </div>
      <div class="f-st-whofacts">${rows.map(([k, val]) => `<div><span>${k}</span><b>${fEsc(val)}</b></div>`).join("")}</div>
    </div>`;
}

function fStPersonOf(c) {
  if (!c) return null;
  const m = fp.cast.find((x) => x.id === c.cast_id);
  return m ? m.character_id : null;
}

// 한 사람은 한 역할만 (2026-11-03 사용자): 원본에서 다른 사람이 나오는 챕터에 이미 나오는 사람은 고를 수 없다.
// 같은 사람이 대화 양쪽에 나오면 시선을 기억하느라 양쪽이 같은 쪽을 본다 (서버 set_cut_person도 같은 규칙으로 막는다)
function fStTakenPeople(i) {
  const side = (fp.cuts[i].recommended || {}).cast_label;
  const taken = new Set();
  if (!side) return taken;
  fp.cuts.forEach((x, j) => {
    const s = (x.recommended || {}).cast_label;
    if (s === side && x.people >= 2) {
      const partner = fp.cast.find((m) => m.id === x.cast_id2);
      if (partner?.character_id) taken.add(partner.character_id);
    }
    const who = fStPersonOf(x);
    if (j !== i && s && s !== side && who != null) taken.add(who);
  });
  return taken;
}

function fStOptions(i, key) {
  const c = fp.cuts[i];
  if (key === "place") {
    const cur = c.background_id || null;
    if (i > 0) {  // 다음 묶음: 첫 묶음 장소의 구도만 (한 공간)
      const rec = fStTurnFor(Math.floor(i / ((fp && fp.bg_group) || 3)));
      return fStTurns().map((t) => ({ value: { id: t.id }, label: t.label, sub: t.name, img: t.image_url, active: cur === t.id, rec: rec && rec.id === t.id }));
    }
    // 원래 장소(촬영 원본 배경)는 고를 수 없다 (2026-11-19 사용자: "원본 배경은 없어도 될듯"). 시작하면 서버가 기본 장소를 넣는다.
    const places = ((fBgInfo && fBgInfo.examples) || []).filter((b) => b.recommended);
    return places.map((b) => ({ value: { id: b.id }, label: b.name, img: b.image_url, active: cur === b.id }));
  }
  if (key === "who") {
    const cur = fStPersonOf(c);
    const recRole = c.recommended && fp.cast.find((m) => m.label === c.recommended.cast_label);
    const rec = recRole && recRole.character_id;
    const inRun = new Set(fp.cast.map((m) => m.character_id));
    const taken = fStTakenPeople(i);
    const off = (p) => taken.has(p.id) && p.id !== cur;
    const people = [...(fSt.people || [])].sort((a, b) => (off(a) - off(b)) || ((b.id === rec) - (a.id === rec)) || (inRun.has(b.id) - inRun.has(a.id)) || (b.id - a.id));
    const opts = [];
    const prevId = i > 0 ? fStPersonOf(fp.cuts[i - 1]) : null;
    const prev = prevId && people.find((p) => p.id === prevId && !off(p));
    if (prev) opts.push({ value: prev.id, label: "전이랑 동일", sub: `${prev.name} (앞 챕터)`, img: prev.image_url, same: true });
    people.forEach((p) => opts.push({ value: p.id, label: p.name, img: p.image_url, rec: p.id === rec, active: p.id === cur,
                                      off: off(p), sub: off(p) ? "다른 역할로 나와요" : "" }));
    return opts;
  }
  return fQuizOptions(c, key);
}

// intro: 챕터로 들어갈 때 (처음 열 때, 위의 챕터 칸, 앞 챕터를 마쳤을 때) 그 장면을 먼저 화면 크게 (fStRenderIntro)
function fStRender(newChapter, intro) {
  const el = fFlowBox();
  el.hidden = false;
  if (!el.querySelector(".f-st")) {
    el.innerHTML = `
      <div class="f-st">
        <div class="f-st-top">
          <button type="button" class="btn f-st-home" id="f-st-home">처음 화면</button>
          <div class="f-st-chapters"><span class="f-st-chap-label">챕터</span><div id="f-st-chapters"></div></div>
          <button type="button" class="btn f-st-ai" id="f-st-ai">AI한테 알아서 맡기기<small id="f-st-ai-n"></small></button>
        </div>
        <div class="f-st-body" id="f-st-body">
          <div class="f-st-ex" id="f-st-ex"></div>
          <div class="f-st-q" id="f-st-q"></div>
          <div class="f-st-intro" id="f-st-intro"></div>
        </div>
      </div>`;
    $("f-st-home").addEventListener("click", () => fRestart("follow"));
    $("f-st-ai").addEventListener("click", (e) => { e.currentTarget.disabled = true; fFlowAiAuto(); });
  }
  fStRenderTop();
  if (intro) { fStRenderIntro(); return; }
  if ($("f-st-body").classList.contains("intro")) fStIntroClear();
  if (newChapter || !$("f-st-ex").firstElementChild) fStRenderExample();
  fStRenderQuestion();
}

function fStGo(ch) {
  fSt.showRef = false;
  fSt.ch = ch; fSt.q = 0; fSt.allPlaces = false; fSt.exAi = false;
  fStRender(true, true);
}

// 챕터를 시작할 때 이번에 만들 원본 장면을 먼저 화면 크게 (2026-11-02 사용자: "화면 크게 한번 나와야 뭘 만들어야 할지 안다").
// 컷이 1~2초라 되풀이해 보여 주고, F_INTRO_SEC초가 지나거나 누르면 질문으로 (버튼이 차오르며 남은 시간을 보여 준다)
const F_INTRO_SEC = 6;
function fStRenderIntro() {
  const i = fSt.ch;
  const c = fp.cuts[i];
  const steps = fStSteps(i);
  $("f-st-ex").innerHTML = "";
  $("f-st-q").innerHTML = "";
  $("f-st-body").classList.add("intro");
  const box = $("f-st-intro");
  box.innerHTML = `
    <div class="f-st-introcard pop">
      <div class="f-st-introvideo"><video src="${c.ref_clip_url}" autoplay muted loop playsinline poster="${c.ref_thumb_url || ""}"></video>
        <button type="button" class="btn f-st-listen" aria-pressed="false">원본 소리 듣기</button></div>
      <div class="f-st-introside">
        <div class="f-st-introch">챕터 ${i + 1}<small>/ ${fp.cuts.length}</small></div>
        <div class="f-st-introtitle">이 장면을 만들어요</div>
        <div class="f-st-introline">${c.line ? `<span>대사</span><q>${fEsc(c.line)}</q>` : `<span>대사 없음</span>말 없이 표정으로 반응하는 장면`}</div>
        ${fStIntroWho(i)}
        <div class="f-st-introhint">장면을 보고 ${steps.includes("place") ? "어디서 · " : ""}${steps.includes("who") ? "누가 · " : ""}어떻게 할지 하나씩 골라요. 질문 ${steps.length}개에 다 답하면 AI가 이 장면을 새로 만들어요.</div>
        <button type="button" class="btn f-st-introgo"><i style="animation-duration: ${F_INTRO_SEC}s"></i><span>고르기 시작 →</span></button>
      </div>
    </div>`;
  const go = () => { if (fSt.mode === "studio" && box.firstElementChild) fStRender(true); };
  box.querySelector(".f-st-introgo").addEventListener("click", go);
  const video = box.querySelector("video");
  video.addEventListener("click", go);
  box.querySelector(".f-st-listen").addEventListener("click", (e) => {
    video.muted = !video.muted;
    if (!video.muted) { video.currentTime = 0; video.play().catch(() => {}); }
    e.currentTarget.textContent = video.muted ? "원본 소리 듣기" : "소리 끄기";
    e.currentTarget.setAttribute("aria-pressed", String(!video.muted));
    box.querySelector(".f-st-introgo i").style.animationPlayState = video.muted ? "running" : "paused";
  });
  box.querySelector(".f-st-introgo i").addEventListener("animationend", go);
}

function fStIntroClear() {
  const box = $("f-st-intro");
  box.querySelectorAll("video").forEach((v) => { v.pause(); v.removeAttribute("src"); v.load(); });
  box.innerHTML = "";
  $("f-st-body").classList.remove("intro");
}

function fStRenderTop() {
  const box = $("f-st-chapters");
  if (!box) return;
  fSt.sig = fStSig();
  // 칸마다 "챕터 N"과 상태. 20·30초 영상은 챕터가 16·23개라 칸이 좁아서 번호만
  const many = fp.cuts.length > 10;
  box.parentElement.classList.toggle("many", many);
  box.innerHTML = fp.cuts.map((c, k) => {
    const made = fCutDone(c);
    const st = k === fSt.ch ? "now" : made ? "done" : fActive(c) ? "making" : "";
    const sub = made ? "✓ 완성" : fActive(c) ? (c.status === "rendering" ? "만드는 중" : "대기") : k === fSt.ch ? "고르는 중" : "";
    return `<button type="button" class="f-st-chap ${st}" data-ch="${k}">${many ? `<b>${made ? "✓" : k + 1}</b>` : `<b>챕터 ${k + 1}</b><small>${sub}</small>`}</button>`;
  }).join("");
  box.querySelectorAll("[data-ch]").forEach((b) => b.addEventListener("click", () => fStGo(+b.dataset.ch)));
  const left = fp.cuts.filter((c) => !c.clip_url && !fActive(c)).length;
  $("f-st-ai-n").textContent = left ? `남은 ${left}챕터 자동으로` : "완성 영상 기다리기";
}

function fStSig() {
  return fp.cuts.map((c) => `${c.status}${c.clip_url ? 1 : 0}`).join("|");
}

function fStTick() {
  if (fSt.mode !== "studio" || !fp || fp.id !== fSt.pid || !$("f-st-chapters")) return;
  if (fStSig() === fSt.sig) return;
  fStRenderTop();
  fStRenderExFoot();
}

function fStRenderExample() {
  const c = fp.cuts[fSt.ch];
  const ex = fQuizExample.get(c.id);
  const ai = fSt.exAi && c.clip_url;
  const pose = !ai && !ex && !fSt.showRef;
  const src = ai ? c.clip_url : ex ? ex.url : c.ref_clip_url;
  $("f-st-ex").innerHTML = `
    <div class="f-st-excard pop">
      <div class="f-st-exhead"><b>챕터 ${fSt.ch + 1}</b><span>${pose ? "내 배우와 장소 · 구도 미리보기" : ai ? "AI가 만든 영상" : ex ? `동작 예시 · ${fEsc(ex.label)}` : "촬영 원본"}</span></div>
      <div class="f-st-exvideo">${pose ? `<img class="f-pose" src="${fEsc(fGazePhoto(c,c.look==="left"?"left":"right"))}" alt="선택한 배우·장소·구도로 본 시선" data-gaze-photo>` : `<video src="${src}" autoplay muted loop playsinline></video>`}</div>
      <div class="f-st-exline">${c.line ? `대사 <q>${fEsc(c.line)}</q>` : "말 없이 표정으로 반응하는 장면"}</div>
      <div class="f-st-picks" id="f-st-picks"></div>
      <div class="f-st-exfoot" id="f-st-exfoot"></div>
    </div>`;
  fGazeFallback($("f-st-ex"));
  fStRenderPicks();
  fStRenderExFoot();
}

// 이 챕터에서 지금까지 고른 것 (예시 영상 아래): 지금 묻는 줄은 검게
function fStRenderPicks() {
  const box = $("f-st-picks");
  if (!box) return;
  const c = fp.cuts[fSt.ch];
  const label = (list, key) => ((list || []).find((t) => t.key === key) || {}).label || "";
  const placeName = () => {
    if (!c.background_id) return "원래 장소";
    const f = fBgFind(c.background_id);
    return f ? (f.bg === f.root ? f.root.name : `${f.root.name} · ${f.bg.label}`) : "고른 장소";
  };
  const person = (fSt.people || []).find((p) => p.id === fStPersonOf(c));
  const motion = fMotions.find((m) => m.action_en === c.action);
  const rows = [
    ["place", "장소", placeName()],
    ["who", "누가", person ? person.name + (fStWhoKnown(fSt.ch) ? " · 앞과 같은 사람" : "") : ""],
    ["framing", "구도", label(fp.framing_options, c.framing || "medium")],
    ["look", "시선", c.look === "left" ? "← 화면 왼쪽" : "화면 오른쪽 →"],
    ["action", "동작", motion ? motion.label : "원래 동작"],
    ["camera", "카메라", label(fp.camera_options, F_SLIDING_PANS.has(c.camera) ? "handheld" : c.camera || "locked")],
    ["motion", "몸", label(fp.motion_options, c.motion || "")],
  ];
  const steps = fStSteps(fSt.ch);
  // 앞 챕터와 같은 사람이면 시선은 묻지도 보이지도 않는다 (2026-11-18 사용자: "아예 안뜨면 좋을거같은데")
  box.innerHTML = rows.filter(([key]) => key !== "look" || !fLookFollows(fSt.ch)).map(([key, label, value]) => {
    const index = steps.indexOf(key);
    const content = `<span>${label}</span><b>${fEsc(value || "-")}</b>`;
    return index < 0 ? `<div class="f-st-pick">${content}</div>`
      : `<button type="button" class="f-st-pick ${index === fSt.q ? "on" : ""}" data-pick="${index}" aria-label="${label} 변경">${content}</button>`;
  }).join("");
  box.querySelectorAll("[data-pick]").forEach((button) => button.addEventListener("click", () => {
    fSt.q = Number(button.dataset.pick);
    fStRenderQuestion();
  }));
}

function fStRenderExFoot() {
  const foot = $("f-st-exfoot");
  if (!foot) return;
  const c = fp.cuts[fSt.ch];
  const made = fCutDone(c);
  const text = made ? "이 챕터 영상이 완성됐어요" : fActive(c)
    ? (c.status === "rendering" ? "이 챕터 영상을 만드는 중이에요" : "이 챕터 영상이 차례를 기다리고 있어요")
    : "질문에 다 답하면 이 챕터 영상을 만들기 시작해요";
  foot.innerHTML = `<span class="f-st-exstate ${made ? "done" : fActive(c) ? "busy" : ""}">${fActive(c) ? `<span class="spinner"></span>` : ""}${text}</span>
    <button type="button" class="btn f-st-exbtn" id="f-st-refswap">${fSt.showRef || fSt.exAi || fQuizExample.has(c.id) ? "내 구도 보기" : "촬영 원본 보기"}</button>
    ${c.clip_url ? `<button type="button" class="btn f-st-exbtn" id="f-st-exswap">${fSt.exAi ? "내 구도 보기" : "만든 영상 보기"}</button>` : ""}`;
  $("f-st-refswap").onclick = () => {
    fSt.showRef = !(fSt.showRef || fSt.exAi || fQuizExample.has(c.id));
    fSt.exAi=false; fQuizExample.delete(c.id); fStRenderExample();
  };
  if ($("f-st-exswap")) $("f-st-exswap").addEventListener("click", () => { fSt.exAi = !fSt.exAi; fStRenderExample(); });
}

function fStRenderQuestion() {
  const i = fSt.ch;
  const c = fp.cuts[i];
  const steps = fStSteps(i);
  fSt.q = Math.max(0, Math.min(fSt.q, steps.length - 1));
  const key = steps[fSt.q];
  const [, title, help] = key === "place" ? (i > 0 ? F_PLACE_Q2 : F_PLACE_Q) : key === "who" ? ["who", F_QUIZ[0][1], F_WHO_HELP] : F_QUIZ.find((x) => x[0] === key);
  const opts = fStOptions(i, key);
  const partner = key === "look" ? (fStTalk() ? fStPartners(i) : fPartner(i)) : "";
  const root = key === "place" && i > 0 ? fStTurns()[0] : null;
  const sub = key === "place" ? (root ? `<div class="f-st-location"><img src="${fEsc(root.image_url)}" alt=""><div><small>처음 고른 촬영 장소</small><b>${fEsc(root.name)}</b></div><span>${fBgGroup(i)}에 쓸 구도를 골라 주세요</span></div>`
      : `장소는 ${fp.cuts.length}컷 전체에 적용돼요. 지금은 ${fBgGroup(i)}의 첫 구도를 정하고, 다음 묶음에서도 같은 장소를 다른 각도로 찍어요.`)
    : partner ? `대화 상대: <b>${fEsc(partner)}</b>`
    : key === "action" && (c.framing || "medium") === "closeup" ? "얼굴을 가까이 찍는 장면이라 손동작은 빠졌어요" : "";
  // 누가: 원본의 누구 역할인지와 고른 사람이 나올 챕터들은 머리줄에 (설명 줄을 쓰면 사람 칸이 작아진다)
  const same = key === "who" ? fStSameSpeaker(i) : [];
  const spk = key === "who" && fStTalk() ? `원본 ${fStSpeakerName(c.recommended.cast_label)} 역할 · ` : "";
  const note = key === "who" && (spk || same.length > 1)
    ? `${spk}고른 사람이 챕터 ${same.map((j) => j + 1).join(" · ")}에 ${same.length > 1 ? "모두 " : ""}나와요`
    : key === "look" && !fLookFollows(i + 1) ? "두 사진의 배우와 장소는 같아요. 고른 시선은 이 챕터에만 적용돼요." : "";
  const last = i >= fp.cuts.length - 1;
  const again = c.clip_url && !fQuizChanged.has(c.id);
  const largeChoices = ["action", "framing", "camera", "motion", "look"].includes(key);
  const columns = Math.min(opts.length || 1, key === "action" ? 4 : key === "motion" || key === "look" ? 2 : 3);
  const gridStyle = largeChoices ? `style="--choice-columns:${columns};--choice-rows:${Math.ceil(opts.length / columns)}"` : "";
  const tile = (o, k) => `<button type="button" class="f-st-tile ${o.active ? "active" : ""} ${o.same ? "same" : ""} ${o.more ? "more" : ""} ${o.off ? "off" : ""} ${o.img ? "has-img" : ""}" data-sopt="${k}" ${o.off ? "disabled" : ""}>
      ${o.img ? `<img src="${fEsc(o.img)}" alt="" draggable="false" ${key==="look" ? "data-gaze-photo" : ""} />` : ""}
      <span class="f-st-tile-text"><b>${fEsc(o.label)}${o.rec ? " ⭐" : ""}</b>${o.sub ? `<small>${fEsc(o.sub)}</small>` : ""}</span>
    </button>`;
  $("f-st-q").innerHTML = `
    <div class="f-st-qcard pop">
      <div class="f-st-qhead"><span>질문 ${fSt.q + 1} / ${steps.length}</span>${note ? `<span class="f-st-qnote">${note}</span>` : ""}
        <div class="f-st-qdots">${steps.map((s, k) => `<i class="${k < fSt.q ? "done" : k === fSt.q ? "on" : ""}"></i>`).join("")}</div></div>
      <div class="f-st-qtitle">${title}${fHelp(help)}</div>
      ${sub ? `<div class="f-st-qsub">${sub}</div>` : ""}
      <div class="f-st-tiles f-st-${key}${root ? " f-st-angles" : ""}${largeChoices ? " f-st-large-choices" : ""}" ${gridStyle}>${opts.map(tile).join("")}</div>
      <div class="f-st-foot">
        <button type="button" class="btn f-st-back" ${i === 0 && fSt.q === 0 ? "disabled" : ""}>← 이전</button>
        <button type="button" class="btn f-st-tone">말투 · 속도</button>
        <button type="button" class="btn btn-primary f-st-make">${again ? (last ? "마무리하기 →" : "다음 챕터 →") : last ? "이대로 만들고 마무리 →" : "이대로 만들기 →"}</button>
      </div>
    </div>`;
  const box = $("f-st-q");
  fGazeFallback(box);
  box.querySelectorAll("[data-sopt]").forEach((b) => b.addEventListener("click", () => fStAnswer(key, opts[+b.dataset.sopt], b)));
  box.querySelector(".f-st-back").addEventListener("click", () => {
    if (fSt.q > 0) { fSt.q -= 1; fStRenderQuestion(); return; }
    if (fSt.ch > 0) { fSt.ch -= 1; fSt.q = fStSteps(fSt.ch).length - 1; fSt.exAi = false; fStRender(true); }
  });
  box.querySelector(".f-st-tone").addEventListener("click", fStTone);
  box.querySelector(".f-st-make").addEventListener("click", fStFinishChapter);
  fStRenderPicks();
}

async function fStAnswer(key, opt, btn) {
  if (!opt || !fp) return;
  const pid = fp.id;
  const c = fp.cuts[fSt.ch];
  $("f-st-q").querySelectorAll("[data-sopt]").forEach((b) => { b.classList.toggle("active", b === btn); b.disabled = true; });
  // Keep the selected answer on screen until the server has accepted it. A failed role pick
  // must never advance the quiz or render a chapter with a different actor.
  const studio = btn.closest(".f-st");
  let path, body, method = postJSON;
  if (key === "place") {
    path = `/api/follow/${pid}/background/use`;
    body = { cut_id: c.id, same_space: true, ...(opt.value.original ? { original: true } : { background_id: opt.value.id }) };
  } else if (key === "who" && opt.value !== fStPersonOf(c)) {
    path = `/api/follow/${pid}/cuts/${c.id}/person`;
    body = { character_id: opt.value };
  } else if (key === "look" && !fLookFollows(fSt.ch) && (opt.value !== fQuizCurrent(c).look || !c.look_pinned)) {
    path = `/api/follow/${pid}/cuts/${c.id}/look`;
    method = patchJSON;
    body = { look: opt.value };
  } else if (key !== "who" && opt.value !== fQuizCurrent(c)[key]) {
    path = `/api/follow/${pid}/cuts/${c.id}`;
    method = patchJSON;
    body = fShotAnswer(c, key, opt.value);
  }
  if (path) {
    studio.inert = true;
    btn.querySelector("b").textContent = "선택 적용 중…";
    try {
      if (fPending.length) await Promise.allSettled([...fPending]);
      const next = await method(path, body);
      if (!fp || fp.id !== pid || fSt.mode !== "studio") return;
      next.cuts.forEach((x, j) => {
        const prev = fp.cuts[j];
        if (prev.clip_url && !x.clip_url || prev.cast_id !== x.cast_id || prev.background_id !== x.background_id)
          fQuizChanged.add(x.id);
      });
      fp = next;
      if (body.action !== undefined && key === "framing") fQuizExample.delete(c.id);
    } catch (e) { fSaveError(e); fStRenderQuestion(); return; }
    finally { studio.inert = false; }
  }
  if (key === "action") {
    if (opt.sample) fQuizExample.set(c.id, { url: opt.sample, label: opt.label }); else fQuizExample.delete(c.id);
  }
  await new Promise((r) => setTimeout(r, 200));
  if (fSt.mode !== "studio" || !fp || fp.id !== pid || !btn.isConnected || fp.cuts[fSt.ch].id !== c.id) return;
  if (["place","who","framing","look","action"].includes(key)) {
    fSt.exAi=false; fSt.showRef=false;
    if(key!=="action") fQuizExample.delete(c.id);
    fStRenderExample();
  }
  if (fSt.q + 1 >= fStSteps(fSt.ch).length) { fStFinishChapter(); return; }
  fSt.q += 1;
  fStRenderQuestion();
}

// 이 챕터를 렌더 대기열에 넣고 다음 챕터로, 마지막에는 제작 중 설문으로 넘어간다.
async function fStFinishChapter() {
  if (!fp) return;
  const pid = fp.id;
  const i = fSt.ch;
  const c = fp.cuts[i];
  const btn = $("f-st-q") && $("f-st-q").querySelector(".f-st-make");
  if (btn) btn.disabled = true;
  const changed = fQuizChanged.delete(c.id);
  if ((!c.clip_url || changed) && !fActive(c)) {
    try {
      if (fPending.length) await Promise.allSettled([...fPending]);
      await postJSON(`/api/follow/${pid}/cuts/${c.id}/render`, {});
      if (!fp || fp.id !== pid || fSt.mode !== "studio") return;
      const accepted = fp.cuts.find((cut) => cut.id === c.id);
      if (accepted && !fCutDone(accepted) && !fActive(accepted)) accepted.status = "queued";
      fEnsurePoll();
    } catch (e) {
      if (changed) fQuizChanged.add(c.id);
      if (btn) btn.disabled = false;
      toast(fEsc(e.message), "bad", 8000);
      return;
    }
  }
  if (!fp || fp.id !== pid || fSt.mode !== "studio") return;
  if (i >= fp.cuts.length - 1) { fFlowAiAuto(); return; }
  toast(`챕터 ${i + 1} 영상을 만들기 시작했어요 — 다음 챕터를 골라 주세요`, "info", 3500);
  fStGo(i + 1);
}

// 말투와 빠른 렌더: 질문은 아니고, 필요할 때 여는 창
function fStTone() {
  const c = fp.cuts[fSt.ch];
  const old = $("f-st-tone");
  if (old) old.remove();
  const m = document.createElement("div");
  m.className = "f-more-modal";
  m.id = "f-st-tone";
  m.innerHTML = `
    <div class="f-more-box" role="dialog" aria-label="말투 · 속도">
      <div class="f-more-head"><b>말투 · 속도</b><span>챕터 ${fSt.ch + 1}</span><button type="button" class="btn f-more-close">닫기</button></div>
      <div class="f-side-label">말투 (목소리 + 표정)${fHelp("고르면 목소리 느낌과 얼굴 표정이 함께 바뀌어요.")}</div>
      <div class="f-opt-grid">${(fp.tone_options || []).map((t) => `<button type="button" class="f-opt-btn ${(c.tone || "") === t.key ? "active" : ""}" data-tone="${t.key}">${fEsc(t.label)}${c.recommended && (c.recommended.tone || "") === t.key ? " ⭐" : ""}</button>`).join("")}</div>
      <div class="f-side-label">만드는 속도</div>
      <label class="f-more-check"><input type="checkbox" ${fp.fast_preview ? "checked" : ""} /> 영상 제작 속도 우선</label>
      <div class="mini-note">목소리 재생 속도는 바뀌지 않아요.</div>
    </div>`;
  $("f-flow").appendChild(m);
  const close = () => { m.remove(); if (fSt.mode === "studio") fStRenderQuestion(); };
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".f-more-close").addEventListener("click", close);
  m.querySelectorAll("[data-tone]").forEach((b) => b.addEventListener("click", () => {
    if (b.dataset.tone !== (c.tone || "")) {
      c.tone = b.dataset.tone;
      fQuizChanged.add(c.id);
      fTrack(patchJSON(`/api/follow/${fp.id}/cuts/${c.id}`, { tone: b.dataset.tone }).then((r) => { if (fp && fp.id === r.id && fPending.length <= 1) fp = r; }).catch(fSaveError));
    }
    m.querySelectorAll("[data-tone]").forEach((x) => x.classList.toggle("active", x === b));
  }));
  m.querySelector("input").addEventListener("change", (e) => fPatchProject({ fast_preview: e.target.checked }));
}

// 내 영상: 화면 가득 (단계 화면 대신)
function fStudioResult() {
  if (!fp || !fp.final_video_url) return;
  fStudioStop("result");
  clearInterval(fFlowTick); fFlowTick = null;  // the waiting screen's clock
  fSt.pid = fp.id;
  const el = fFlowShow(`
    <div class="f-res">
      <div class="f-res-head"><div class="f-res-title">내 영상이 완성됐어요!</div>${fp.total_sec ? fTotalBadge(fp.total_sec) : ""}</div>
      <div class="f-res-videos">
        <figure><figcaption>원본과 나란히 보기</figcaption><video src="${fp.compare_video_url}" controls playsinline></video></figure>
        <figure><figcaption>내가 만든 영상</figcaption><video src="${fp.final_video_url}" controls autoplay playsinline></video></figure>
      </div>
      <div class="f-res-foot"><button type="button" class="btn btn-primary f-res-restart">처음부터 다시 하기</button></div>
    </div>`);
  el.querySelector(".f-res-restart").addEventListener("click", async (event) => {
    event.currentTarget.disabled = true;
    fRestart("follow");
  });
}
