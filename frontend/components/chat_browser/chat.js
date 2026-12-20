// Browser-owned chat state. Lives ONLY in this iframe's JavaScript memory:
// no localStorage/sessionStorage/cookies/URL params, nothing sent back to Streamlit's Python side.
// Every request carries the full state to the stateless Chat API, which returns the next state.
(function () {
  "use strict";

  const T = {
    he: {
      collect: "איסוף פרטים", review: "אישור", qa: "שאלות ותשובות", lang: "English", reset: "שיחה חדשה",
      send: "שליחה", placeholder: "כתבו הודעה…", thinking: "חושב…",
      notice: "השיחה נשמרת רק בזיכרון הלשונית הזו. רענון או ניווט יאפסו אותה.",
      privacy: "פרטיות: שמות ומזהים מוסתרים מקומית לפני שטקסט כלשהו מגיע למודל השפה; סיכום הפרטים מוצג בדפדפן מתוך הזיכרון המקומי.",
      reviewTitle: "סיכום הפרטים שלך", reviewHint: "לתיקון — פשוט כתבו בצ׳אט מה לשנות.", confirm: "הפרטים נכונים, אישור",
      welcome: "שלום! אני העוזר לשירותי קופות החולים. כדי להתאים את המידע עבורך, ספרו לי קצת על עצמכם — למשל שם, גיל וקופה.",
      network: "לא ניתן להתחבר לשירות הצ׳אט. בדקו שהשירות פועל ונסו שוב.",
      fields: { firstName: "שם פרטי", lastName: "שם משפחה", idNumber: "תעודת זהות", gender: "מין", age: "גיל",
        hmo: "קופת חולים", cardNumber: "מספר כרטיס", tier: "מסלול" },
      values: { male: "זכר", female: "נקבה", other: "אחר", maccabi: "מכבי", meuhedet: "מאוחדת", clalit: "כללית",
        gold: "זהב", silver: "כסף", bronze: "ארד" },
      mode: { mock: "מצב הדגמה (mock)", live: "Azure חי" },
    },
    en: {
      collect: "Details", review: "Review", qa: "Q&A", lang: "עברית", reset: "New chat", send: "Send",
      placeholder: "Type a message…", thinking: "Thinking…",
      notice: "This conversation is kept only in this tab's memory. Refreshing or navigating away clears it.",
      privacy: "Privacy: names and identifiers are masked locally before any text reaches the language model; the review summary is rendered in your browser from local memory.",
      reviewTitle: "Your details", reviewHint: "To correct something, just tell me in the chat.",
      confirm: "Details are correct — confirm",
      welcome: "Hello! I help with HMO medical-services questions. To personalize answers, tell me a bit about yourself — e.g. your name, age and HMO.",
      network: "Cannot reach the chat service. Make sure it is running and try again.",
      fields: { firstName: "First name", lastName: "Last name", idNumber: "ID number", gender: "Gender", age: "Age",
        hmo: "HMO", cardNumber: "HMO card number", tier: "Tier" },
      values: { male: "Male", female: "Female", other: "Other", maccabi: "Maccabi", meuhedet: "Meuhedet",
        clalit: "Clalit", gold: "Gold", silver: "Silver", bronze: "Bronze" },
      mode: { mock: "Mock mode", live: "Live Azure" },
    },
  };
  const FIELD_ORDER = ["firstName", "lastName", "idNumber", "gender", "age", "hmo", "cardNumber", "tier"];

  function emptyState() {
    return { phase: "collect", profile: { firstName: "", lastName: "", idNumber: "", gender: null, age: null,
      hmo: null, cardNumber: "", tier: null }, history: [], profileRevision: 0, review: null, confirmation: null };
  }

  // ---- in-memory state (the ONLY copy of the conversation) ----
  let chatUrl = "";
  let locale = "en";
  let state = emptyState();
  let display = [];          // [{role, text, sources}]
  let inFlight = false;
  let seq = 0;               // ignore stale responses (double clicks / reset during request)
  let mode = "";
  let initialized = false;

  const $ = (id) => document.getElementById(id);

  function setFrame() { window.StreamlitBridge.setFrameHeight(640); }

  function render() {
    const t = T[locale];
    document.documentElement.lang = locale;
    document.documentElement.dir = locale === "he" ? "rtl" : "ltr";
    $("app").setAttribute("dir", locale === "he" ? "rtl" : "ltr");
    ["collect", "review", "qa"].forEach(function (p, i) {
      const el = $("step-" + p);
      el.textContent = t[p];
      const order = ["collect", "review", "qa"].indexOf(state.phase);
      el.className = "step" + (p === state.phase ? " active" : i < order ? " done" : "");
    });
    $("lang").textContent = t.lang;
    $("reset").textContent = t.reset;
    $("send").textContent = t.send;
    $("input").placeholder = t.placeholder;
    $("notice").textContent = t.notice;
    $("privacy").textContent = t.privacy;
    const badge = $("mode");
    badge.textContent = mode ? t.mode[mode] || mode : "";
    badge.className = "badge " + (mode || "");
    badge.hidden = !mode;

    const log = $("log");
    log.replaceChildren();
    const welcome = { role: "assistant", text: t.welcome, sources: [] };
    [welcome].concat(display).forEach(function (m) {
      const div = document.createElement("div");
      div.className = "msg " + m.role + (m.pending ? " pending" : "");
      div.setAttribute("dir", "auto");
      div.setAttribute("data-testid", "msg-" + m.role);
      div.textContent = m.text; // textContent only: never render model/user text as HTML
      if (m.sources && m.sources.length) {
        const s = document.createElement("div");
        s.className = "sources";
        m.sources.forEach(function (src) {
          const chip = document.createElement("span");
          chip.className = "src";
          chip.setAttribute("data-testid", "source");
          // service name in the chat language (the knowledge base is Hebrew; English labels come with the source)
          const service = locale === "en" && src.service_en ? src.service_en : src.service;
          chip.textContent = src.file + " · " + service + (src.tier ? " · " + src.tier : "");
          chip.title = src.id;
          s.appendChild(chip);
        });
        div.appendChild(s);
      }
      log.appendChild(div);
    });
    log.scrollTop = log.scrollHeight;

    // Read-only review card rendered locally from browser state (values never re-generated by the model).
    const review = $("review");
    const showReview = state.phase === "review" && state.review && state.review.revision === state.profileRevision;
    review.hidden = !showReview;
    if (showReview) {
      $("review-title").textContent = t.reviewTitle;
      $("review-hint").textContent = t.reviewHint;
      $("confirm").textContent = t.confirm;
      const dl = $("review-list");
      dl.replaceChildren();
      FIELD_ORDER.forEach(function (f) {
        const dt = document.createElement("dt");
        dt.textContent = t.fields[f];
        const dd = document.createElement("dd");
        const v = state.profile[f];
        dd.textContent = v === null || v === "" ? "—" : (t.values[v] || String(v));
        dd.setAttribute("dir", "auto");
        dd.setAttribute("data-testid", "review-" + f);
        dl.appendChild(dt); dl.appendChild(dd);
      });
    }
    $("send").disabled = inFlight;
    $("confirm").disabled = inFlight;
    $("input").disabled = inFlight;
  }

  function showError(text) {
    const e = $("error");
    e.hidden = !text;
    e.textContent = text || "";
  }

  async function call(body) {
    const mySeq = ++seq;
    inFlight = true;
    showError("");
    render();
    try {
      const res = await fetch(chatUrl.replace(/\/$/, "") + "/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign({ state: state, locale: locale }, body)),
        credentials: "omit",
        cache: "no-store",
      });
      const data = await res.json().catch(function () { return null; });
      if (mySeq !== seq) return null; // superseded (reset)
      if (!res.ok || !data) {
        const err = data && data.error;
        showError(err ? (locale === "he" ? err.message_he : err.message) : T[locale].network);
        return null;
      }
      state = data.state; // server-validated next state replaces ours
      mode = data.mode || mode;
      return data;
    } catch (e) {
      if (mySeq === seq) showError(T[locale].network);
      return null;
    } finally {
      if (mySeq === seq) { inFlight = false; render(); }
    }
  }

  async function send(text) {
    if (inFlight || !text.trim()) return;
    display.push({ role: "user", text: text });
    const pending = { role: "assistant", text: T[locale].thinking, pending: true };
    display.push(pending);
    $("input").value = "";
    const data = await call({ event: "message", message: text });
    display.splice(display.indexOf(pending), 1);
    if (data) display.push({ role: "assistant", text: data.reply, sources: data.sources || [] });
    else display.pop(); // drop the unsent user message so the user can retry
    if (!data) $("input").value = text;
    render();
  }

  async function confirm() {
    if (inFlight || !state.review) return;
    const data = await call({ event: "confirm", reviewRevision: state.review.revision });
    if (data) display.push({ role: "assistant", text: data.reply, sources: [] });
    render();
  }

  function reset() {
    seq++; // invalidate any in-flight response
    inFlight = false;
    state = emptyState();
    display = [];
    showError("");
    render();
  }

  $("form").addEventListener("submit", function (e) { e.preventDefault(); send($("input").value); });
  $("input").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send($("input").value); }
  });
  $("confirm").addEventListener("click", confirm);
  $("reset").addEventListener("click", reset);
  $("lang").addEventListener("click", function () { locale = locale === "he" ? "en" : "he"; render(); });

  window.StreamlitBridge.onRender(function (args) {
    chatUrl = args.chat_url || chatUrl;
    if (!initialized) {
      locale = args.locale === "he" ? "he" : "en";
      initialized = true;
      setFrame();
    }
    render();
  });
  window.StreamlitBridge.ready();
  render();
})();
