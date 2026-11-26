/* Food ordering voice agent – ChatGPT-style frontend (vanilla JS). */
(() => {
  "use strict";

  const $ = (s) => document.querySelector(s);
  const els = {
    app: $("#app"), main: $("#main"), scroll: $("#scroll"), messages: $("#messages"),
    form: $("#composer"), input: $("#textInput"), send: $("#sendBtn"), mic: $("#micBtn"), plus: $("#plusBtn"),
    wave: $("#wave"), hint: $("#hint"), suggestions: $("#suggestions"),
    brand: $("#brandName"), title: $("#topTitle"), statusDot: $("#statusDot"), statusText: $("#statusText"),
    cartList: $("#cartList"), cartCount: $("#cartCount"), cartBadge: $("#cartBadge"), bill: $("#billBox"),
    orderCard: $("#orderCard"), orderBox: $("#orderBox"), refreshOrder: $("#refreshOrder"),
    sbClose: $("#sidebarClose"), sbOpen: $("#sidebarOpen"), scrim: $("#scrim"), cartBtn: $("#cartBtn"),
    newChat: $("#newChatBtn"), menuBtn: $("#menuBtn"), settingsBtn: $("#settingsBtn"),
    menuDlg: $("#menuDialog"), settingsDlg: $("#settingsDialog"),
    menuSearch: $("#menuSearch"), tabs: $("#categoryTabs"), menuList: $("#menuList"),
    sttMode: $("#sttMode"), ttsMode: $("#ttsMode"), lang: $("#langSel"), voiceSel: $("#voiceSel"), testVoice: $("#testVoice"), hero: $("#hero"),
  };
  const DEFAULT_HINT = els.hint.textContent;
  const isMobile = () => matchMedia("(max-width: 860px)").matches;

  // ---------------------------------------------------------------- storage / state
  const store = {
    get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* unavailable */ } },
    del(k) { try { localStorage.removeItem(k); } catch { /* unavailable */ } },
  };
  const newId = () => (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "") :
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join(""));

  let sessionId = store.get("foodagent.session") || newId();
  store.set("foodagent.session", sessionId);
  const logKey = () => `foodagent.chat.${sessionId}`;
  let log = [];
  try { log = JSON.parse(store.get(logKey(), "[]")) || []; } catch { log = []; }
  const saveLog = () => store.set(logKey(), JSON.stringify(log.slice(-100)));

  let currency = "₹";
  let assistantName = "Priya";
  let menuData = [];
  let activeCategory = "All";
  let busy = false;
  let currentAudio = null;

  for (const [el, key] of [[els.sttMode, "stt"], [els.ttsMode, "tts"], [els.lang, "lang"]]) {
    el.value = store.get(`foodagent.${key}`, el.value);
    el.addEventListener("change", () => store.set(`foodagent.${key}`, el.value));
  }
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    els.sttMode.querySelector('[value="browser"]').disabled = true;
    if (els.sttMode.value === "browser") els.sttMode.value = "gemini";
  }
  if (isMobile()) els.input.placeholder = "Message or tap the mic";
  if (store.get("foodagent.sbCollapsed") === "1" && !isMobile()) els.app.classList.add("sb-collapsed");

  // ---------------------------------------------------------------- api
  async function api(path, opts = {}) {
    const json = opts.body && !(opts.body instanceof FormData);
    const res = await fetch(path, { ...opts, headers: { ...(json ? { "Content-Type": "application/json" } : {}), ...(opts.headers || {}) } });
    const isJson = (res.headers.get("content-type") || "").includes("application/json");
    const data = isJson ? await res.json() : await res.blob();
    if (!res.ok) {
      const msg = (isJson && (data.message || data.detail?.message || data.detail)) || `Request failed (${res.status})`;
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = res.status; err.data = data;
      throw err;
    }
    return data;
  }
  const S = (p) => `/api/sessions/${sessionId}${p}`;
  const fmt = (n) => `${currency}${Number(n).toLocaleString("en-IN", { minimumFractionDigits: Number.isInteger(n) ? 0 : 2, maximumFractionDigits: 2 })}`;

  // ---------------------------------------------------------------- messages
  const TOOL_LABELS = {
    search_menu: "Searched menu", get_menu: "Read menu", check_availability: "Checked availability",
    get_food_details: "Looked up dish", add_to_cart: "Added to cart", update_cart: "Updated cart",
    remove_from_cart: "Removed item", view_cart: "Checked cart", clear_cart: "Cart", calculate_bill: "Calculated bill",
    get_delivery_details: "Checked delivery details", set_delivery_details: "Saved delivery details",
    place_order: "Order", track_order: "Tracked order", get_order_history: "Order history", cancel_order: "Cancellation",
  };
  const ICONS = {
    speak: '<svg viewBox="0 0 24 24" width="17" height="17"><path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" d="M11 5 6 9H3v6h3l5 4V5Zm4.5 3.5a5 5 0 0 1 0 7M18.4 6a8.5 8.5 0 0 1 0 12"/></svg>',
    copy: '<svg viewBox="0 0 24 24" width="17" height="17"><rect x="9" y="9" width="11" height="11" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><path fill="none" stroke="currentColor" stroke-width="1.8" d="M5 15V6a2 2 0 0 1 2-2h8"/></svg>',
    check: '<svg viewBox="0 0 24 24" width="17" height="17"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="m5 12 5 5 9-10"/></svg>',
  };

  function updateEmptyState() {
    els.main.classList.toggle("is-empty", els.messages.children.length === 0);
  }
  function scrollDown() { els.scroll.scrollTop = els.scroll.scrollHeight; }

  function renderMessage(entry) {
    const div = document.createElement("div");
    if (entry.role === "user") {
      div.className = "msg user";
      div.textContent = entry.text;
      if (entry.voice) {
        const v = document.createElement("span"); v.className = "via"; v.textContent = "🎤 voice";
        div.appendChild(v);
      }
    } else if (entry.role === "bot") {
      div.className = "msg bot";
      const tools = [...new Set((entry.tools || []).map((t) => TOOL_LABELS[t] || t))];
      if (tools.length) {
        const row = document.createElement("div"); row.className = "tools";
        for (const t of tools) { const s = document.createElement("span"); s.textContent = `✓ ${t}`; row.appendChild(s); }
        div.appendChild(row);
      }
      const body = document.createElement("div"); body.textContent = entry.text;
      div.appendChild(body);
      const actions = document.createElement("div"); actions.className = "actions";
      actions.innerHTML = `<button type="button" title="Read aloud">${ICONS.speak}</button><button type="button" title="Copy">${ICONS.copy}</button>`;
      const [speakBtn, copyBtn] = actions.querySelectorAll("button");
      speakBtn.onclick = () => speak(entry.text, true);
      copyBtn.onclick = async () => {
        try { await navigator.clipboard.writeText(entry.text); copyBtn.innerHTML = ICONS.check; setTimeout(() => (copyBtn.innerHTML = ICONS.copy), 1200); } catch { /* ignore */ }
      };
      div.appendChild(actions);
    } else if (entry.role === "order") {
      div.className = "order-card";
      div.innerHTML = `<div class="tick">${ICONS.check}</div><div>Order placed <strong></strong><small>Track it from the sidebar or just ask “Where is my order?”</small></div>`;
      div.querySelector("strong").textContent = entry.text;
    } else {
      div.className = "msg error";
      div.textContent = entry.text;
    }
    els.messages.appendChild(div);
    updateEmptyState();
    scrollDown();
    return div;
  }
  function addMessage(entry, persist = true) {
    if (persist && entry.role !== "error") { log.push(entry); saveLog(); }
    return renderMessage(entry);
  }
  function showThinking(label = "Thinking") {
    const div = document.createElement("div");
    div.className = "thinking";
    div.innerHTML = '<span class="pulse"></span><span></span>';
    div.lastChild.textContent = label;
    els.messages.appendChild(div);
    updateEmptyState(); scrollDown();
    return { set: (t) => (div.lastChild.textContent = t), remove: () => { div.remove(); updateEmptyState(); } };
  }

  function setBusy(on) {
    busy = on;
    syncSend();
  }
  function syncSend() { els.send.disabled = busy || !els.input.value.trim(); }

  function handleReply(data) {
    const tools = (data.tool_calls || []).map((t) => t.name);
    addMessage({ role: "bot", text: data.reply, tools });
    if (data.order_id) addMessage({ role: "order", text: data.order_id });
    if (data.cart) renderCart(data.cart);
    refreshBill();
    if (data.order_id || tools.some((t) => ["track_order", "cancel_order", "place_order", "get_order_history"].includes(t))) refreshOrder();
    speak(data.reply);
  }

  async function sendText(text) {
    text = text.trim();
    if (!text || busy) return;
    stopSpeaking();
    addMessage({ role: "user", text });
    els.input.value = ""; autoGrow();
    const t = showThinking();
    setBusy(true);
    try {
      handleReply(await api("/api/chat", { method: "POST", body: JSON.stringify({ session_id: sessionId, message: text }) }));
    } catch (e) {
      addMessage({ role: "error", text: e.message });
    } finally {
      t.remove(); setBusy(false); els.input.focus();
    }
  }

  function autoGrow() {
    els.input.style.height = "auto";
    els.input.style.height = Math.min(els.input.scrollHeight, 200) + "px";
    els.input.style.overflowY = els.input.scrollHeight > 200 ? "auto" : "hidden";
    syncSend();
  }

  // ---------------------------------------------------------------- TTS
  function stopSpeaking() {
    if (currentAudio) { currentAudio.pause(); currentAudio = null; }
    if (window.speechSynthesis) speechSynthesis.cancel();
  }
  // ---- Browser voice selection: prefer natural-sounding female voices.
  const FEMALE_HINTS = /female|woman|neerja|swara|heera|kalpana|aashi|ananya|aria|jenny|sonia|libby|natasha|clara|emma|ava|michelle|samantha|karen|moira|tessa|veena|lekha|zira|susan|hazel|catherine|serena|allison|google us english|google uk english female|google हिन्दी|pallavi/i;
  const MALE_HINTS = /\bmale\b|prabhat|madhur|valluvar|ravi|hemant|guy|ryan|david|mark|george|james|daniel|rishi|alex|fred|thomas|christopher|eric|roger|brian|andrew/i;

  function voiceScore(v, lang) {
    let s = 0;
    const base = lang.split("-")[0];
    if (v.lang === lang) s += 40; else if (v.lang.toLowerCase().startsWith(base)) s += 20; else return -1;
    if (FEMALE_HINTS.test(v.name)) s += 30;
    if (MALE_HINTS.test(v.name) && !/female/i.test(v.name)) s -= 50;
    if (/natural|neural|online|premium|enhanced/i.test(v.name)) s += 15;  // Edge/Apple high-quality voices
    if (/google/i.test(v.name)) s += 5;
    return s;
  }
  function voicesFor(lang) {
    return speechSynthesis.getVoices().map((v) => ({ v, s: voiceScore(v, lang) })).filter((x) => x.s >= 0)
      .sort((a, b) => b.s - a.s).map((x) => x.v);
  }
  function pickVoice() {
    if (!window.speechSynthesis) return null;
    const chosen = els.voiceSel.value && speechSynthesis.getVoices().find((v) => v.name === els.voiceSel.value);
    return chosen || voicesFor(els.lang.value)[0] || null;
  }
  function populateVoices() {
    if (!window.speechSynthesis) return;
    const saved = store.get("foodagent.voice", "");
    const list = voicesFor(els.lang.value);
    els.voiceSel.innerHTML = '<option value="">Auto – natural female voice</option>';
    for (const v of list) {
      const o = document.createElement("option");
      o.value = v.name;
      o.textContent = `${v.name.replace(/^Microsoft\s+/, "").replace(/\s+-\s+.*$/, "")} (${v.lang})${FEMALE_HINTS.test(v.name) ? " ♀" : ""}`;
      els.voiceSel.appendChild(o);
    }
    els.voiceSel.value = list.some((v) => v.name === saved) ? saved : "";
  }

  function browserSpeak(text) {
    if (!window.speechSynthesis) return;
    const voice = pickVoice();
    // Speak sentence by sentence: more natural pauses, and avoids Chrome cutting off long utterances.
    const parts = text.replace(/\s+/g, " ").match(/[^.!?]+[.!?]*["')]*\s*/g) || [text];
    for (const part of parts) {
      if (!part.trim()) continue;
      const u = new SpeechSynthesisUtterance(part.trim());
      u.lang = voice?.lang || els.lang.value;
      if (voice) u.voice = voice;
      u.rate = 1.02;
      u.pitch = 1.08;
      speechSynthesis.speak(u);
    }
  }
  async function speak(text, force = false) {
    const mode = els.ttsMode.value;
    if (mode === "off" && !force) return;
    stopSpeaking();
    if (mode !== "gemini") return browserSpeak(text);
    try {
      const blob = await api("/api/voice/tts", { method: "POST", body: JSON.stringify({ text }) });
      const url = URL.createObjectURL(blob);
      currentAudio = new Audio(url);
      currentAudio.addEventListener("ended", () => URL.revokeObjectURL(url));
      await currentAudio.play();
    } catch (e) {
      console.warn("Gemini TTS failed, using browser voice:", e.message);
      browserSpeak(text);
    }
  }

  // ---------------------------------------------------------------- recording UI (waveform)
  let waveRaf = null, waveCtx = null;
  function startRecordingUI(stream) {
    els.form.classList.add("recording");
    els.mic.setAttribute("aria-label", "Stop and send");
    els.input.hidden = true; els.wave.hidden = false;
    els.hint.textContent = "Listening… tap ■ to send.";
    if (!stream) return;
    waveCtx = new (window.AudioContext || window.webkitAudioContext)();
    const analyser = waveCtx.createAnalyser();
    analyser.fftSize = 256;
    waveCtx.createMediaStreamSource(stream).connect(analyser);
    const data = new Uint8Array(analyser.frequencyBinCount);
    const canvas = els.wave, ctx = canvas.getContext("2d");
    const color = getComputedStyle(document.body).color;
    const draw = () => {
      canvas.width = canvas.clientWidth * devicePixelRatio; canvas.height = 36 * devicePixelRatio;
      analyser.getByteTimeDomainData(data);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = color;
      const bars = Math.floor(canvas.width / (5 * devicePixelRatio));
      for (let i = 0; i < bars; i++) {
        const v = Math.abs(data[Math.floor((i / bars) * data.length)] - 128) / 128;
        const h = Math.max(2 * devicePixelRatio, v * canvas.height * 1.8);
        ctx.fillRect(i * 5 * devicePixelRatio, (canvas.height - h) / 2, 2.5 * devicePixelRatio, Math.min(h, canvas.height));
      }
      waveRaf = requestAnimationFrame(draw);
    };
    draw();
  }
  function stopRecordingUI() {
    els.form.classList.remove("recording");
    els.mic.setAttribute("aria-label", "Voice input");
    els.input.hidden = false; els.wave.hidden = true;
    els.hint.textContent = DEFAULT_HINT;
    if (waveRaf) cancelAnimationFrame(waveRaf);
    if (waveCtx) waveCtx.close();
    waveRaf = waveCtx = null;
  }

  // ---------------------------------------------------------------- STT: Gemini (record -> WAV)
  let recorder = null, chunks = [], stream = null, browserRec = null;

  async function toggleMic() {
    if (busy && !recorder && !browserRec) return;
    stopSpeaking();
    if (els.sttMode.value === "browser") return toggleBrowserRec();
    if (recorder && recorder.state === "recording") { recorder.stop(); return; }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch {
      addMessage({ role: "error", text: "Microphone permission denied or unavailable." });
      return;
    }
    chunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    recorder.onstop = onRecordingStop;
    recorder.start();
    startRecordingUI(stream);
  }

  async function onRecordingStop() {
    stopRecordingUI();
    stream.getTracks().forEach((t) => t.stop());
    const blob = new Blob(chunks, { type: recorder.mimeType });
    recorder = null;
    if (blob.size < 2000) { els.hint.textContent = "That was too short – try again."; return; }

    const t = showThinking("Transcribing");
    setBusy(true);
    try {
      const form = new FormData();
      form.append("session_id", sessionId);
      form.append("audio", await toWav(blob), "speech.wav");
      const req = api("/api/voice/chat", { method: "POST", body: form });
      setTimeout(() => t.set("Thinking"), 1500);
      const data = await req;
      t.remove();
      if (data.transcript) addMessage({ role: "user", text: data.transcript, voice: true });
      handleReply(data);
    } catch (e) {
      t.remove();
      addMessage({ role: "error", text: e.message });
    } finally {
      setBusy(false);
    }
  }

  // Decode the browser recording and re-encode as 16 kHz mono 16-bit WAV.
  async function toWav(blob) {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    ctx.close();
    const rate = 16000;
    const offline = new OfflineAudioContext(1, Math.ceil(decoded.duration * rate), rate);
    const src = offline.createBufferSource();
    src.buffer = decoded; src.connect(offline.destination); src.start();
    const samples = (await offline.startRendering()).getChannelData(0);
    const buf = new ArrayBuffer(44 + samples.length * 2);
    const v = new DataView(buf);
    const w = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
    w(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); w(8, "WAVE"); w(12, "fmt ");
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
    w(36, "data"); v.setUint32(40, samples.length * 2, true);
    for (let i = 0; i < samples.length; i++) {
      const s = Math.max(-1, Math.min(1, samples[i]));
      v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([buf], { type: "audio/wav" });
  }

  // ---------------------------------------------------------------- STT: browser
  function toggleBrowserRec() {
    if (browserRec) { browserRec.stop(); return; }
    browserRec = new SpeechRec();
    browserRec.lang = els.lang.value;
    browserRec.interimResults = true;
    let finalText = "";
    browserRec.onresult = (e) => {
      let interim = "";
      for (const r of e.results) (r.isFinal ? (finalText = r[0].transcript) : (interim += r[0].transcript));
      els.hint.textContent = `“${finalText || interim}”`;
    };
    browserRec.onerror = (e) => { if (e.error !== "no-speech") addMessage({ role: "error", text: `Speech recognition error: ${e.error}` }); };
    browserRec.onend = () => {
      const ms = browserRec?._stream; browserRec = null;
      if (ms) ms.getTracks().forEach((t) => t.stop());
      stopRecordingUI();
      if (finalText.trim()) sendText(finalText);
    };
    browserRec.start();
    // Optional waveform for feedback; recognition works without it.
    navigator.mediaDevices?.getUserMedia({ audio: true }).then((s) => {
      if (browserRec) { browserRec._stream = s; startRecordingUI(s); } else s.getTracks().forEach((t) => t.stop());
    }).catch(() => startRecordingUI(null));
  }

  // ---------------------------------------------------------------- cart / bill / order
  function renderCart(cart) {
    const n = cart.item_count || 0;
    els.cartCount.textContent = n;
    els.cartBadge.textContent = n; els.cartBadge.hidden = n === 0;
    els.cartList.innerHTML = "";
    if (cart.is_empty) {
      els.cartList.innerHTML = '<li class="empty">Empty — ask the assistant or browse the menu.</li>';
      return;
    }
    for (const it of cart.items) {
      const li = document.createElement("li");
      li.innerHTML = `
        <div class="item-main">
          <div class="item-name"><span class="diet ${it.food_type}"></span><span></span></div>
          <div class="item-sub">${it.quantity} × ${fmt(it.unit_price)} = ${fmt(it.line_total)}${it.available ? "" : " · unavailable"}</div>
        </div>
        <div class="qty">
          <button type="button" aria-label="Decrease" title="Decrease">−</button>
          <button type="button" aria-label="Increase" title="Increase">+</button>
          <button type="button" aria-label="Remove" title="Remove">✕</button>
        </div>`;
      li.querySelector(".item-name span:last-child").textContent = it.food_name;
      const [dec, inc, rm] = li.querySelectorAll(".qty button");
      dec.onclick = () => cartOp("PATCH", it.food_id, { quantity: it.quantity - 1 });
      inc.onclick = () => cartOp("PATCH", it.food_id, { quantity: it.quantity + 1 });
      rm.onclick = () => cartOp("DELETE", it.food_id);
      els.cartList.appendChild(li);
    }
  }
  async function cartOp(method, foodId, body) {
    try {
      const res = await api(S(`/cart/items/${foodId}`), { method, body: body ? JSON.stringify(body) : undefined });
      renderCart(res.cart); refreshBill();
    } catch (e) { addMessage({ role: "error", text: e.message }); }
  }
  async function refreshCart() { try { renderCart(await api(S("/cart"))); } catch (e) { console.warn(e); } }
  async function refreshBill() {
    try {
      const b = await api(S("/bill"));
      if (b.is_empty) { els.bill.innerHTML = ""; return; }
      const rows = [["Subtotal", b.subtotal]];
      if (b.discount) rows.push([`Discount${b.coupon_code ? ` (${b.coupon_code})` : ""}`, -b.discount]);
      rows.push([`Tax (${b.tax_rate_percent}%)`, b.tax], ["Delivery", b.delivery_charge]);
      els.bill.innerHTML = rows.map(([k, v]) => `<div class="row"><span>${k}</span><span>${v < 0 ? "−" + fmt(-v) : fmt(v)}</span></div>`).join("") +
        `<div class="row total"><span>Total</span><span>${fmt(b.total_amount)}</span></div>`;
      for (const n of b.notes || []) {
        const d = document.createElement("div"); d.className = "note"; d.textContent = n; els.bill.appendChild(d);
      }
    } catch (e) { console.warn(e); }
  }

  const STEPS = ["Confirmed", "Preparing", "Out for Delivery", "Delivered"];
  async function refreshOrder() {
    try {
      const { order } = await api(S("/orders/latest"));
      els.orderCard.hidden = false;
      const idx = STEPS.indexOf(order.status);
      const done = order.status === "Cancelled" || order.status === "Delivered";
      const eta = new Date(order.estimated_delivery_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      els.orderBox.innerHTML = `
        <div class="oid"></div>
        <div class="status-label ${order.status === "Cancelled" ? "cancelled" : ""}">${order.status}</div>
        ${order.status === "Cancelled" ? "" : `<div class="status-steps">${STEPS.map((_, i) => `<span class="${i <= idx ? "done" : ""}"></span>`).join("")}</div>`}
        <div class="order-meta">${fmt(order.total_amount)} · ${order.items.reduce((a, i) => a + i.quantity, 0)} items${done ? "" : ` · ETA ${eta}`}</div>`;
      els.orderBox.querySelector(".oid").textContent = order.order_id;
    } catch (e) {
      if (e.status !== 404) console.warn(e);
    }
  }

  // ---------------------------------------------------------------- menu dialog
  async function loadMenu() {
    try {
      menuData = (await api("/api/menu")).categories;
      renderTabs(); renderMenu();
    } catch (e) {
      els.menuList.innerHTML = '<li class="desc">Could not load the menu.</li>';
    }
  }
  function renderTabs() {
    els.tabs.innerHTML = "";
    for (const name of ["All", ...menuData.map((c) => c.category)]) {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = name; b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(name === activeCategory));
      b.onclick = () => { activeCategory = name; renderTabs(); renderMenu(); };
      els.tabs.appendChild(b);
    }
  }
  function renderMenu() {
    const q = els.menuSearch.value.trim().toLowerCase();
    els.menuList.innerHTML = "";
    const items = menuData
      .filter((c) => activeCategory === "All" || c.category === activeCategory)
      .flatMap((c) => c.items)
      .filter((i) => !q || i.food_name.toLowerCase().includes(q) || (i.category || "").toLowerCase().includes(q));
    if (!items.length) { els.menuList.innerHTML = '<li class="desc">No dishes match.</li>'; return; }
    for (const it of items) {
      const li = document.createElement("li");
      li.innerHTML = `
        <span class="diet ${it.food_type}"></span>
        <div class="item-main"><div class="item-name"><span></span></div><div class="desc">${it.category}</div></div>
        <span class="price">${fmt(it.price)}</span>
        <button type="button" class="add-btn">Add</button>`;
      li.querySelector(".item-name span").textContent = it.food_name;
      const btn = li.querySelector(".add-btn");
      btn.onclick = async () => {
        try {
          const res = await api(S("/cart/items"), { method: "POST", body: JSON.stringify({ food_id: it.food_id, quantity: 1 }) });
          renderCart(res.cart); refreshBill();
          btn.textContent = "Added"; btn.classList.add("added");
          setTimeout(() => { btn.textContent = "Add"; btn.classList.remove("added"); }, 1000);
        } catch (e) { btn.textContent = "Error"; console.warn(e); }
      };
      els.menuList.appendChild(li);
    }
  }

  // ---------------------------------------------------------------- sidebar & dialogs
  function openSidebar() {
    if (isMobile()) els.app.classList.add("sb-open");
    else { els.app.classList.remove("sb-collapsed"); store.set("foodagent.sbCollapsed", "0"); }
  }
  function closeSidebar() {
    if (isMobile()) els.app.classList.remove("sb-open");
    else { els.app.classList.add("sb-collapsed"); store.set("foodagent.sbCollapsed", "1"); }
  }
  const openDialog = (d) => { if (isMobile()) els.app.classList.remove("sb-open"); d.showModal(); };
  for (const d of [els.menuDlg, els.settingsDlg]) {
    d.addEventListener("click", (e) => { if (e.target === d || e.target.closest("[data-close]")) d.close(); });
  }

  // ---------------------------------------------------------------- wiring
  els.form.addEventListener("submit", (e) => { e.preventDefault(); sendText(els.input.value); });
  els.input.addEventListener("input", autoGrow);
  els.input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendText(els.input.value); }
  });
  els.mic.addEventListener("click", toggleMic);
  els.plus.addEventListener("click", () => openDialog(els.menuDlg));
  els.menuBtn.addEventListener("click", () => openDialog(els.menuDlg));
  els.settingsBtn.addEventListener("click", () => openDialog(els.settingsDlg));
  els.suggestions.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (chip) sendText(chip.lastChild.textContent);
  });
  els.menuSearch.addEventListener("input", renderMenu);
  els.refreshOrder.addEventListener("click", refreshOrder);
  if (window.speechSynthesis) {
    populateVoices();
    speechSynthesis.addEventListener?.("voiceschanged", populateVoices);
  }
  els.lang.addEventListener("change", () => { store.set("foodagent.voice", ""); populateVoices(); });
  els.voiceSel.addEventListener("change", () => store.set("foodagent.voice", els.voiceSel.value));
  els.testVoice.addEventListener("click", () => {
    stopSpeaking();
    browserSpeak(`Hi, I'm ${assistantName}. What would you like to eat today?`);
  });
  els.sbClose.addEventListener("click", closeSidebar);
  els.sbOpen.addEventListener("click", openSidebar);
  els.cartBtn.addEventListener("click", () => {
    const hidden = isMobile() ? !els.app.classList.contains("sb-open") : els.app.classList.contains("sb-collapsed");
    hidden ? openSidebar() : closeSidebar();
  });
  els.scrim.addEventListener("click", () => els.app.classList.remove("sb-open"));
  els.newChat.addEventListener("click", async () => {
    if (log.length && !confirm("Start a new order? The current conversation and cart will be cleared from view.")) return;
    try { await api(`/api/chat/${sessionId}/reset`, { method: "POST" }); } catch { /* ignore */ }
    store.del(logKey());
    sessionId = newId(); store.set("foodagent.session", sessionId);
    log = [];
    els.messages.innerHTML = ""; els.orderCard.hidden = true;
    updateEmptyState(); refreshCart(); refreshBill();
    if (isMobile()) els.app.classList.remove("sb-open");
    els.input.focus();
  });
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.key.toLowerCase() === "m") { e.preventDefault(); toggleMic(); }
  });

  async function init() {
    for (const entry of log) renderMessage(entry);
    updateEmptyState();
    try {
      const [health, cfg] = await Promise.all([api("/api/health"), api("/api/config")]);
      currency = cfg.currency;
      assistantName = cfg.assistant_name || assistantName;
      els.hero.textContent = `Hi, I'm ${assistantName}. What are you craving today?`;
      els.brand.textContent = cfg.restaurant_name; els.title.textContent = cfg.restaurant_name; document.title = cfg.restaurant_name;
      els.statusText.textContent = health.gemini_configured ? "Assistant online" : "Gemini API key missing";
      els.statusDot.className = `dot ${health.gemini_configured ? "ok" : "err"}`;
    } catch {
      els.statusText.textContent = "Server offline"; els.statusDot.className = "dot err";
    }
    loadMenu(); refreshCart(); refreshBill(); refreshOrder();
    if (!isMobile()) els.input.focus();
  }
  init();
})();
