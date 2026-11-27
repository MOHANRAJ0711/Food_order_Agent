/* Food ordering voice agent – voice-only, hands-free frontend (vanilla JS).
 *
 * Conversation loop while a call is active:
 *   listening ──(user pauses)──▶ thinking ──(reply)──▶ speaking ──(done)──▶ listening …
 * Tapping the orb: idle → start, listening → send now, speaking → interrupt and listen.
 */
(() => {
  "use strict";

  const $ = (s) => document.querySelector(s);
  const els = {
    app: $("#app"), hint: $("#hint"), hero: $("#hero"),
    orb: $("#orb"), stateLabel: $("#stateLabel"), endBtn: $("#endBtn"),
    captions: $("#captions"), capUser: $("#capUser"), capBot: $("#capBot"), capTools: $("#capTools"),
    capError: $("#capError"), botName: $("#botName"), orderNote: $("#orderNote"), orderNoteId: $("#orderNoteId"),
    brand: $("#brandName"), title: $("#topTitle"), statusDot: $("#statusDot"), statusText: $("#statusText"),
    cartList: $("#cartList"), cartCount: $("#cartCount"), cartBadge: $("#cartBadge"), bill: $("#billBox"),
    orderCard: $("#orderCard"), orderBox: $("#orderBox"), refreshOrder: $("#refreshOrder"),
    sbClose: $("#sidebarClose"), sbOpen: $("#sidebarOpen"), scrim: $("#scrim"), cartBtn: $("#cartBtn"),
    newOrder: $("#newOrderBtn"), menuBtn: $("#menuBtn"), settingsBtn: $("#settingsBtn"),
    menuDlg: $("#menuDialog"), settingsDlg: $("#settingsDialog"),
    menuSearch: $("#menuSearch"), tabs: $("#categoryTabs"), menuList: $("#menuList"),
    sttMode: $("#sttMode"), ttsMode: $("#ttsMode"), lang: $("#langSel"), voiceSel: $("#voiceSel"), testVoice: $("#testVoice"),
    bargeIn: $("#bargeIn"), sensitivity: $("#sensitivity"),
    shopRow: $("#shopRow"), shopDot: $("#shopDot"), shopText: $("#shopText"), pause: $("#pauseSel"),
    callTimer: $("#callTimer"),
  };
  const isMobile = () => matchMedia("(max-width: 860px)").matches;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---------------------------------------------------------------- storage / state
  const store = {
    get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* unavailable */ } },
  };
  const newId = () => (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "") :
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join(""));

  let sessionId = store.get("foodagent.session") || newId();
  store.set("foodagent.session", sessionId);

  let currency = "₹";
  let assistantName = "Priya";
  let restaurantName = "our kitchen";
  let cartItemCount = 0;
  let shop = null;  // /api/branches: are our kitchens open right now?
  let serverTts = "gemini";
  let greeted = false;  // greet once per page load (and again after "New order")
  let menuData = [];
  let activeCategory = "All";

  for (const [el, key] of [[els.sttMode, "stt2"], [els.ttsMode, "tts"], [els.lang, "lang"], [els.sensitivity, "sensitivity"],
                           [els.pause, "pause"]]) {
    el.value = store.get(`foodagent.${key}`, el.value);
    if (el.selectedIndex < 0) el.selectedIndex = 0;  // stale saved value (e.g. the removed "off" voice option)
    el.addEventListener("change", () => store.set(`foodagent.${key}`, el.value));
  }
  // Two-way talk: on by default (with browser recognition it tells the user's words from the assistant's echo).
  els.bargeIn.checked = store.get("foodagent.twoWay", "1") === "1";
  els.bargeIn.addEventListener("change", () => store.set("foodagent.twoWay", els.bargeIn.checked ? "1" : "0"));
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    els.sttMode.querySelector('[value="browser"]').disabled = true;
    if (els.sttMode.value === "browser") els.sttMode.value = "gemini";
  }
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

  // ---------------------------------------------------------------- call state
  // idle | listening | thinking | speaking
  let state = "idle";
  let inCall = false;

  const LABELS = {
    idle: () => `Tap to call ${assistantName}`,
    listening: () => "Listening… just talk",
    thinking: () => "Thinking…",
    speaking: () => (els.bargeIn.checked && els.sttMode.value === "browser"
      ? `${assistantName} is speaking · just talk to interrupt`
      : `${assistantName} is speaking · tap to interrupt`),
  };
  const ARIA = { idle: "Start talking", listening: "Send now", thinking: "Working", speaking: "Interrupt and talk" };

  function setState(next, label) {
    state = next;
    els.orb.dataset.state = next;
    els.orb.setAttribute("aria-label", ARIA[next]);
    els.orb.style.setProperty("--level", "0");
    els.stateLabel.textContent = label || LABELS[next]();
    els.endBtn.hidden = !inCall;
  }

  async function onOrb() {
    if (state === "idle") return startCall();
    if (state === "listening") return finishListening();
    if (state === "speaking") { stopSpeaking(); return listen(); }  // barge-in
    // thinking: ignore taps until the reply arrives
  }

  // A new call = a new customer session with an empty cart. Earlier orders stay in the database and can be
  // found on any call by order number + mobile; an unfinished cart from a dropped call is offered back by
  // the assistant once the caller gives their mobile number.
  async function startFreshSession() {
    sessionId = newId();
    store.set("foodagent.session", sessionId);
    greeted = false;
    cartItemCount = 0;
    clearCaptions();
    els.orderCard.hidden = true;
    await refreshCart();
    refreshBill();
  }

  let starting = false;
  async function startCall() {
    if (inCall || starting) return;
    starting = true;
    try {
      clearError();
      if (!(await openMic())) return;  // mic level is used for turn-taking and for talking over the assistant
      await startFreshSession();  // every call is a new caller: empty cart (old orders: ask by order number)
      inCall = true;
      silencePrompts = 0;
      startCallTimer();
      startMonitor();
      if (!greeted) {
        setState("thinking", "Connecting…");
        await ring();
        if (!inCall) return;
        return greet();
      }
      listen();
    } finally {
      starting = false;
    }
  }

  // ---------------------------------------------------------------- start without tapping
  // Browsers only let a page play sound on its own if the site is allowed to (site "Sound" setting, or after
  // regular use). If it is, the conversation starts by itself; otherwise the first click or key press anywhere
  // on the page starts it.
  function audioAllowedWithoutGesture() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const ok = ctx.state === "running";  // "suspended" means the browser is blocking sound until a click
      ctx.close();
      return ok;
    } catch { return false; }
  }
  function waitForFirstInteraction() {
    setState("idle", "Click anywhere or press any key, then just talk");
    const go = () => {
      document.removeEventListener("pointerdown", go, true);
      document.removeEventListener("keydown", go, true);
      startCall();
    };
    document.addEventListener("pointerdown", go, true);
    document.addEventListener("keydown", go, true);
  }
  function autoStart() {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) return;
    if (audioAllowedWithoutGesture()) startCall();
    else waitForFirstInteraction();
  }

  // ---------------------------------------------------------------- greeting (no LLM call: instant)
  // Everything the app itself says on the call, in the customer's chosen language (Settings → Language).
  const PHRASES = {
    en: {
      greet: () => `Vanakkam! Welcome to ${restaurantName}. Thank you for calling us. How can I help you today?`,
      closed: (hello, opens) => `${hello}! ${restaurantName}, this is ${assistantName}. I'm so sorry, our kitchens are ` +
        `closed right now - we take orders again from ${opens}. I can still check on an order you've placed.`,
      back: (hello, n) => `${hello}, welcome back! You've still got ${n} item${n === 1 ? "" : "s"} in your cart. ` +
        `Shall I add anything, or place the order?`,
      fillers: FILLER_EN_GENERIC(), still: ["Still on it, just a moment.", "Almost there, thanks for waiting."],
      stillThere: "Hello? Are you still there?",
      hangup: "I'll hang up now - call back anytime. Thank you!",
      trouble: "Sorry, I had a little trouble there. Could you say that again?",
    },
    ta: {
      greet: () => `வணக்கம்! ${restaurantName}-க்கு வரவேற்கிறோம். அழைத்ததற்கு நன்றி. உங்களுக்கு எப்படி உதவலாம்?`,
      closed: (_, opens) => `வணக்கம்! ${restaurantName}, நான் ${assistantName}. மன்னிக்கணும், இப்போ கிச்சன் மூடியிருக்கு. ` +
        `${opens} முதல் ஆர்டர் எடுப்போம்.`,
      back: (_, n) => `வணக்கம்! மறுபடியும் வந்ததுக்கு நன்றி. உங்க கார்ட்ல ${n} ஐட்டம் இருக்கு. இன்னும் ஏதாவது ` +
        `சேர்க்கணுமா, இல்ல ஆர்டர் பண்ணிடலாமா?`,
      fillers: ["ஒரு நிமிஷம்.", "சரி, பார்க்கிறேன்.", "கொஞ்சம் பொறுங்க."],
      still: ["இன்னும் கொஞ்சம் நேரம் தான்.", "கிட்டத்தட்ட முடிஞ்சது, காத்திருந்ததுக்கு நன்றி."],
      stillThere: "ஹலோ? லைன்ல இருக்கீங்களா?",
      hangup: "சரி, கால் கட் பண்றேன். எப்போ வேணும்னாலும் மறுபடியும் கூப்பிடுங்க. நன்றி!",
      trouble: "மன்னிக்கணும், சின்ன பிரச்சனை. இன்னொரு தடவை சொல்ல முடியுமா?",
    },
    hi: {
      greet: () => `नमस्ते! ${restaurantName} में आपका स्वागत है। कॉल करने के लिए धन्यवाद। मैं आपकी कैसे मदद कर सकती हूँ?`,
      closed: (_, opens) => `नमस्ते! ${restaurantName}, मैं ${assistantName}। माफ़ कीजिए, अभी किचन बंद है। ` +
        `हम ${opens} से ऑर्डर लेंगे।`,
      back: (_, n) => `नमस्ते, फिर से स्वागत है! आपके कार्ट में ${n} आइटम हैं। और कुछ जोड़ना है या ऑर्डर कर दें?`,
      fillers: ["एक सेकंड।", "ठीक है, देखती हूँ।", "बस एक पल।"],
      still: ["बस थोड़ा सा और।", "लगभग हो गया, इंतज़ार के लिए शुक्रिया।"],
      stillThere: "हैलो? आप लाइन पर हैं?",
      hangup: "ठीक है, मैं कॉल रख रही हूँ। जब चाहें दोबारा कॉल कीजिए। धन्यवाद!",
      trouble: "माफ़ कीजिए, थोड़ी दिक्कत हुई। क्या आप दोबारा बोल सकते हैं?",
    },
  };
  function FILLER_EN_GENERIC() { return ["One sec.", "Okay, one moment.", "Sure, give me a second.", "Let me see.", "Alright, one sec."]; }
  const langBase = () => els.lang.value.split("-")[0];
  const phrase = (key) => (PHRASES[langBase()] || PHRASES.en)[key];

  function greetingText() {
    const h = new Date().getHours();
    const hello = h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
    if (shop && !shop.any_open && shop.branches.length) return phrase("closed")(hello, shop.branches[0].opens_at);
    if (cartItemCount > 0) return phrase("back")(hello, cartItemCount);
    return phrase("greet")(hello);
  }

  // Two short rings before the greeting: it should feel like the call is being picked up.
  async function ring() {
    if (!audioCtx) return;
    try {
      if (audioCtx.state === "suspended") await audioCtx.resume();
      const t0 = audioCtx.currentTime + 0.05;
      for (const start of [0, 0.45]) {
        const gain = audioCtx.createGain();
        gain.gain.setValueAtTime(0, t0 + start);
        gain.gain.linearRampToValueAtTime(0.08, t0 + start + 0.02);
        gain.gain.setValueAtTime(0.08, t0 + start + 0.33);
        gain.gain.linearRampToValueAtTime(0, t0 + start + 0.38);
        gain.connect(audioCtx.destination);
        for (const f of [400, 450]) {  // the classic Indian/UK "ring-ring" pair
          const osc = audioCtx.createOscillator();
          osc.frequency.value = f; osc.connect(gain); osc.start(t0 + start); osc.stop(t0 + start + 0.4);
        }
      }
      await sleep(1300);
    } catch { /* a missing ring must never block the call */ }
  }

  // ---------------------------------------------------------------- call timer
  let callTimer = null, callStartedAt = 0;
  function startCallTimer() {
    callStartedAt = Date.now();
    els.callTimer.hidden = false;
    const tick = () => {
      const s = Math.floor((Date.now() - callStartedAt) / 1000);
      els.callTimer.textContent = `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
    };
    tick();
    callTimer = setInterval(tick, 1000);
  }
  function stopCallTimer() { clearInterval(callTimer); callTimer = null; }

  // ---------------------------------------------------------------- silence on the line
  // Like a person on the phone: after a long silence ask "are you still there?", then hang up politely.
  const CALL = { stillThereMs: 10000, hangupMs: 14000 };
  let silencePrompts = 0, silenceBusy = false;
  async function onSilence() {
    if (silenceBusy) return;
    silenceBusy = true;
    stopListening();
    try {
      if (silencePrompts === 0) {
        silencePrompts = 1;
        if (await say(phrase("stillThere"))) listen();
      } else {
        silencePrompts = 0;
        await say(phrase("hangup"));
        endCall("Call ended · no one on the line");
      }
    } finally {
      silenceBusy = false;
    }
  }

  async function greet() {
    greeted = true;
    const text = greetingText();
    showUser("");
    showReply(text, []);
    const finished = await say(text);
    if (soundBlocked) {  // the browser refused to play the greeting: wait for one click, then greet again
      soundBlocked = false; greeted = false;
      endCall();
      return waitForFirstInteraction();
    }
    if (finished) listen();
  }

  // ---------------------------------------------------------------- fillers (hide the wait while the agent works)
  // Spoken in the browser voice so they start instantly; never sent to the LLM.
  const FILLER = {
    delayMs: 600,                        // reply faster than this? then no filler at all
    stillMs: [7000, 15000],              // extra "still working" lines on long waits
    generic: ["One sec.", "Okay, one moment.", "Sure, give me a second.", "Let me see.", "Alright, one sec."],
    still: ["Still on it, just a moment.", "Almost there, thanks for waiting."],
    intents: [                           // used when we already know the words (browser recognition)
      [/\b(bill|total|how much|cost|price)\b/i, ["Let me add that up.", "One sec, I'll work out the total."]],
      [/\b(where|track|status|when will)\b/i, ["Let me check on your order.", "One moment, checking that now."]],
      [/\b(menu|have|available|veg|spicy|sweet|recommend|suggest)\b/i, ["Let me have a look.", "Good question, one sec."]],
      [/\b(cancel)\b/i, ["Okay, let me pull that up."]],
    ],
  };
  let fillerTimers = [], fillerPlaying = null, lastFiller = "";

  function pickFiller(pool) {
    const options = pool.filter((p) => p !== lastFiller);
    lastFiller = options[Math.floor(Math.random() * options.length)] || pool[0];
    return lastFiller;
  }
  function playFiller(text) {
    if (!inCall || state !== "thinking") return;
    fillerPlaying = new Promise((resolve) => {
      if (serverTts !== "edge") return browserSpeak(text, resolve);
      // Same natural voice as the replies (cached on the server, so it starts quickly).
      api("/api/voice/tts", { method: "POST", body: JSON.stringify({ text }) }).then((blob) => {
        if (!inCall || state !== "thinking") return resolve();
        const url = URL.createObjectURL(blob), audio = new Audio(url);
        audio.addEventListener("ended", () => { URL.revokeObjectURL(url); resolve(); });
        audio.addEventListener("error", resolve);
        audio.play().catch(resolve);
      }).catch(() => browserSpeak(text, resolve));
    }).then(() => { fillerPlaying = null; });
  }
  function startFillers(userText) {
    stopFillers();
    const english = langBase() === "en";
    const pool = (english && userText && FILLER.intents.find(([re]) => re.test(userText))?.[1]) || phrase("fillers");
    const still = phrase("still");
    fillerTimers.push(setTimeout(() => playFiller(pickFiller(pool)), FILLER.delayMs));
    FILLER.stillMs.forEach((ms, i) => fillerTimers.push(setTimeout(() => playFiller(still[i]), ms)));
  }
  function stopFillers() {  // cancels upcoming fillers; one already playing is allowed to finish
    fillerTimers.forEach(clearTimeout);
    fillerTimers = [];
  }

  function endCall(label) {
    inCall = false;
    stopCallTimer();
    stopFillers();
    stopDuplex();
    stopListening();
    stopSpeaking();
    closeMic();
    setState("idle", label);
  }

  // ---------------------------------------------------------------- captions
  const TOOL_LABELS = {
    search_menu: "Searched menu", get_menu: "Read menu", check_availability: "Checked availability",
    get_food_details: "Looked up dish", add_to_cart: "Added to cart", update_cart: "Updated cart",
    remove_from_cart: "Removed item", view_cart: "Checked cart", clear_cart: "Cart", calculate_bill: "Calculated bill",
    get_delivery_details: "Checked delivery details", set_delivery_details: "Saved delivery details",
    place_order: "Order", track_order: "Tracked order", get_order_history: "Order history", cancel_order: "Cancellation",
  };
  function setCaption(el, text) {
    el.querySelector(".txt").textContent = text || "";
    el.hidden = !text;
    els.captions.hidden = false;
  }
  function showUser(text) {
    setCaption(els.capUser, text);
    setCaption(els.capBot, "");
    els.capTools.innerHTML = "";
  }
  function showReply(text, tools) {
    setCaption(els.capBot, text);
    els.capTools.innerHTML = "";
    for (const t of [...new Set(tools.map((n) => TOOL_LABELS[n] || n))]) {
      const s = document.createElement("span"); s.textContent = `✓ ${t}`; els.capTools.appendChild(s);
    }
  }
  function showError(text) {
    els.capError.textContent = text;
    els.capError.hidden = false;
    els.captions.hidden = false;
  }
  function clearError() { els.capError.hidden = true; }
  function clearCaptions() {
    setCaption(els.capUser, ""); setCaption(els.capBot, "");
    els.capTools.innerHTML = ""; clearError();
    els.captions.hidden = true; els.orderNote.hidden = true;
  }

  // ---------------------------------------------------------------- reply handling
  async function handleReply(data, userText) {
    stopFillers();
    if (fillerPlaying) await fillerPlaying;  // let "one sec…" finish instead of cutting it off mid-word
    const tools = (data.tool_calls || []).map((t) => t.name);
    if (userText) showUser(userText);
    showReply(data.reply, tools);
    if (data.order_id) { els.orderNoteId.textContent = data.order_id; els.orderNote.hidden = false; }
    if (data.cart) renderCart(data.cart);
    refreshBill();
    if (data.order_id || tools.some((t) => ["track_order", "cancel_order", "place_order", "get_order_history"].includes(t))) refreshOrder();

    if (!inCall) return;  // call ended while we were thinking: show the reply, don't speak
    silencePrompts = 0;
    if (await say(data.reply)) {
      // The assistant said goodbye (customer was done): hang up, like a real call.
      if (data.end_call) return endCall("Call ended · thanks for calling!");
      await sleep(250);    // let the speaker go quiet before the mic re-opens
      if (inCall && state === "speaking") listen();
    }
  }

  // Speak while still listening for the user (two-way talk). Resolves true if the assistant finished its
  // sentence, false if the user interrupted (then we're already listening) or the call ended.
  async function say(text) {
    setState("speaking");
    const usedDuplex = startDuplex(text);
    await speak(text);
    if (stopDuplex() || usedDuplex) await sleep(300);  // let that recognizer release the mic before the next starts
    return inCall && state === "speaking";
  }

  async function sendText(text) {  // used by browser speech recognition
    setState("thinking");
    showUser(text);
    startFillers(text);
    try {
      const data = await api("/api/chat", { method: "POST",
        body: JSON.stringify({ session_id: sessionId, message: text, language: els.lang.value }) });
      if (data.ignored) { showUser(""); return listenQuietly(); }
      await handleReply(data);
    } catch (e) {
      await recoverFromError(e);
    }
  }

  async function listenQuietly() {
    stopFillers();
    if (fillerPlaying) await fillerPlaying;
    if (inCall) listen();
  }

  // Always-on: a failed turn shouldn't end the conversation. Apologise out loud and keep listening.
  async function recoverFromError(e) {
    showError(e.message);
    stopFillers();
    if (fillerPlaying) await fillerPlaying;
    if (!inCall) return;
    if (await say(phrase("trouble"))) listen();
  }

  // ---------------------------------------------------------------- two-way talk (interrupt by speaking)
  // While the assistant talks, speech recognition keeps running. The mic also hears the assistant's own
  // voice, so we compare: words that are in the sentence being spoken are echo; words that aren't are the
  // user talking over it -> stop speaking and listen. Works on speakers, no headphones needed.
  const STOP_WORDS = new Set("a an the and or to of i you it is are am me my we in on at for with that this so yes ok okay please its".split(" "));
  const INTERRUPT_WORDS = new Set("wait stop hold no sorry excuse hello hey actually cancel".split(" "));
  let duplexRec = null;

  const wordsOf = (t) => (t.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []);
  function userWords(heard, agentWords) {
    const agentSet = new Set(agentWords);
    const isEcho = (w) => agentSet.has(w) ||
      (w.length >= 4 && agentWords.some((a) => a.length >= 4 && a.slice(0, 4) === w.slice(0, 4)));  // "biryani"≈"biryanis"
    return wordsOf(heard).filter((w) => w.length > 1 && !STOP_WORDS.has(w) && !isEcho(w));
  }
  function isUserTalking(words) {
    return words.length >= 2 || words.some((w) => INTERRUPT_WORDS.has(w));
  }

  function startDuplex(agentText) {
    stopDuplex();
    if (!inCall || !SpeechRec || els.sttMode.value !== "browser" || !els.bargeIn.checked) return;
    const agentWords = wordsOf(agentText);
    const rec = new SpeechRec();
    duplexRec = rec;
    rec.lang = els.lang.value; rec.continuous = true; rec.interimResults = true; rec.maxAlternatives = 1;
    rec.onresult = (e) => {
      if (duplexRec !== rec || state !== "speaking") return;
      for (let i = 0; i < e.results.length; i++) {
        if (!isUserTalking(userWords(e.results[i][0].transcript, agentWords))) continue;
        duplexRec = null;          // hand this recognizer over to normal listening, keeping the user's words
        stopSpeaking();
        clearError();
        turn = newTurn(); turn.heard = true; turn.lastVoice = performance.now();
        listenBrowser(rec, i);     // results before i were the assistant's own echo
        return;
      }
    };
    let failed = false;
    rec.onerror = (e) => {
      if (e.error === "no-speech" || e.error === "aborted") return;
      failed = true;               // can't recognise on this device: stop trying and switch listening mode
      reportClientError("duplex", e.error);
      duplexRec = null;
      fallBackToGeminiListening(e.error, { whileSpeaking: true });
    };
    rec.onend = () => {            // recognition stopped by itself mid-sentence (normal): keep watching
      if (duplexRec === rec && !failed) { duplexRec = null; if (inCall && state === "speaking") startDuplex(agentText); }
    };
    try { rec.start(); } catch (err) { duplexRec = null; reportClientError("duplex-start", err.name || String(err)); }
    return !!duplexRec;
  }
  function stopDuplex() {  // returns true if a recognizer was running
    if (!duplexRec) return false;
    const r = duplexRec; duplexRec = null;
    r.onend = null; r.onresult = null;
    try { r.abort(); } catch { /* already stopped */ }
    return true;
  }

  // ---------------------------------------------------------------- TTS
  let currentAudio = null, speakDone = null;
  let soundBlocked = false;  // set when the browser refuses speech because nobody has clicked the page yet

  function stopSpeaking() {
    if (currentAudio) { currentAudio.pause(); currentAudio = null; }
    if (window.speechSynthesis) speechSynthesis.cancel();
    const done = speakDone; speakDone = null;
    if (done) done();
  }

  // Resolves when the reply has finished playing (or was interrupted).
  function speak(text) {
    stopSpeaking();
    return new Promise((resolve) => {
      speakDone = resolve;
      const finish = () => { if (speakDone === resolve) { speakDone = null; resolve(); } };
      // Natural server voice by default; the browser's own voice only if chosen or the server has none.
      if (serverTts === "browser" || (serverTts === "gemini" && els.ttsMode.value !== "gemini")) {
        return browserSpeak(text, finish);
      }
      api("/api/voice/tts", { method: "POST", body: JSON.stringify({ text }) }).then((blob) => {
        if (speakDone !== resolve) return;  // interrupted while fetching audio
        const url = URL.createObjectURL(blob);
        currentAudio = new Audio(url);
        currentAudio.addEventListener("ended", () => { URL.revokeObjectURL(url); finish(); });
        currentAudio.addEventListener("error", finish);
        return currentAudio.play();
      }).catch((e) => {
        console.warn("Server voice failed, using browser voice:", e.message);
        if (speakDone === resolve) browserSpeak(text, finish);
      });
    });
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

  let voiceNoticeShown = false;
  function showVoiceNotice(text) {
    if (voiceNoticeShown) return;  // once per page load is enough
    voiceNoticeShown = true;
    els.hint.textContent = text;
    reportClientError("no-browser-voice", els.lang.value);
  }

  // Calls onDone exactly once: when the last sentence ends, is cancelled, or the safety timer fires.
  function browserSpeak(text, onDone = () => {}) {
    let finished = false, timer = null;
    const fin = () => { if (finished) return; finished = true; clearTimeout(timer); onDone(); };
    if (!window.speechSynthesis) return fin();
    const voice = pickVoice();
    const base = els.lang.value.split("-")[0];
    if (base !== "en" && (!voice || !voice.lang.toLowerCase().startsWith(base))) {
      // e.g. Tamil in Chrome on Windows: no Tamil voice exists, and an English voice can't read Tamil script
      // (it stays silent or garbles it). Say so instead of failing quietly; the reply is still on screen.
      showVoiceNotice(`This browser has no ${els.lang.selectedOptions[0]?.textContent || base} voice, so replies are shown as ` +
        "text only. Open this page in Microsoft Edge for a natural female Tamil/Hindi voice.");
      return fin();
    }
    // Speak sentence by sentence: more natural pauses, and avoids Chrome cutting off long utterances.
    const parts = (text.replace(/\s+/g, " ").match(/[^.!?]+[.!?]*["')]*\s*/g) || [text]).filter((p) => p.trim());
    if (!parts.length) return fin();
    parts.forEach((part, i) => {
      const u = new SpeechSynthesisUtterance(part.trim());
      u.lang = voice?.lang || els.lang.value;
      if (voice) u.voice = voice;
      u.rate = 1.02;
      u.pitch = 1.08;
      u.onerror = (e) => {
        if (e.error === "not-allowed") { soundBlocked = true; speechSynthesis.cancel(); fin(); }
        else if (i === parts.length - 1) fin();
      };
      if (i === parts.length - 1) u.onend = fin;
      speechSynthesis.speak(u);
    });
    // Safety net: some browsers occasionally never fire `end`.
    timer = setTimeout(fin, text.length * 90 + 4000);
  }

  // ---------------------------------------------------------------- mic monitor: turn-taking + talking over the assistant
  const VAD = {
    intervalMs: 50,
    cooldownMs: 700,     // right after the assistant stops talking, ignore sound (its voice echoing in the room)
    silenceMs: 1500,     // pause length that ends the user's turn (long enough for "I want... the chicken 65")
    idleResetMs: 15000,  // nobody spoke for this long: quietly drop the silent audio and keep listening
    maxMs: 30000,        // hard cap on one utterance
    // Talking over the assistant: the mic also hears the assistant's own voice (echo), so require clearly
    // louder sound than that echo, for long enough, before treating it as the user interrupting.
    bargeInMs: 400,
    bargeInMin: 0.06,
    bargeInFactor: 3,
    bargeInCalibrateMs: 700,  // first learn how loud the assistant's own echo is, without reacting
  };
  // How loud and how long a sound must be to count as the user talking. Stricter = ignores voices further away.
  const SENSITIVITY = {
    low:    { min: 0.05,  minSpeechMs: 600 },  // noisy room / people talking nearby
    normal: { min: 0.03,  minSpeechMs: 450 },
    high:   { min: 0.015, minSpeechMs: 300 },  // quiet voice or far from the mic
  };
  // How long a pause must last before the customer counts as finished ("Wait before replying" setting).
  // Callers pause mid-order to think ("paneer tikka... and... butter chicken"); cutting in there split one
  // order into several turns. A short burst of speech gets extra time: it's usually the start of a sentence.
  const PAUSE_MS = { short: 1200, normal: 2000, long: 3000 };
  function endOfTurnMs(t) {
    const base = PAUSE_MS[els.pause?.value] || PAUSE_MS.normal;
    return t.speechMs < 1200 ? base + 800 : base;
  }
  let micStream = null, audioCtx = null, analyser = null;
  let recorder = null, chunks = [], vadTimer = null;
  let turn = null;   // per-utterance detector state, reset by listen()

  function newTurn() {
    const now = performance.now();
    return { t0: now, lastVoice: now, speechMs: 0, heard: false };
  }

  // One loop for the whole conversation; what it does depends on the current state.
  function startMonitor() {
    stopMonitor();
    const buf = new Float32Array(analyser.fftSize);
    let last = performance.now(), floor = 0.005, echo = 0, bargeMs = 0, wasSpeaking = false, speakStart = 0;
    vadTimer = setInterval(() => {
      if (!analyser) return stopMonitor();
      const now = performance.now(), dt = now - last; last = now;
      analyser.getFloatTimeDomainData(buf);
      let sum = 0; for (const x of buf) sum += x * x;
      const rms = Math.sqrt(sum / buf.length);

      if (state === "speaking") {
        if (!wasSpeaking) { wasSpeaking = true; echo = 0; bargeMs = 0; speakStart = now; }
        // Loudness-based interrupt: only for Gemini audio mode (browser mode compares words instead, see
        // startDuplex). Needs headphones, because on speakers the assistant's own voice is loud too.
        if (!els.bargeIn.checked || els.sttMode.value !== "gemini") return;
        if (now - speakStart < VAD.bargeInCalibrateMs) { echo = Math.max(echo, rms); return; }  // loudest echo so far
        echo = Math.max(echo * 0.995, rms > echo * VAD.bargeInFactor ? echo : rms);              // follow the echo level
        const threshold = Math.max(VAD.bargeInMin, echo * VAD.bargeInFactor);
        if (rms > threshold) bargeMs += dt;
        else bargeMs = Math.max(0, bargeMs - dt / 2);
        // Clearly louder than the echo: the user is talking. Keep the words that triggered the detection.
        if (bargeMs >= VAD.bargeInMs) { const pre = bargeMs + 300; stopSpeaking(); listen(pre); }
        return;
      }
      wasSpeaking = false;

      if (state !== "listening" || !turn) return;
      const sens = SENSITIVITY[els.sensitivity.value] || SENSITIVITY.normal;
      const threshold = Math.max(sens.min, floor * 3.5);  // adapts to background noise
      if (now - turn.t0 < VAD.cooldownMs) {           // echo of the assistant's last words: learn the room, don't react
        floor = floor * 0.9 + rms * 0.1;
        return;
      }
      if (rms > threshold) {
        turn.speechMs += dt; turn.lastVoice = now;
        if (turn.speechMs >= sens.minSpeechMs) turn.heard = true;
      } else {
        floor = floor * 0.95 + rms * 0.05;
      }
      els.orb.style.setProperty("--level", Math.min(1, rms * 10).toFixed(3));
      const browserMode = !!browserRec;  // browser recognition: words arriving also count as voice (see listenBrowser)
      if (!browserMode && (!recorder || recorder.state !== "recording")) return;
      if (turn.heard) silencePrompts = 0;
      if (turn.heard && now - turn.lastVoice > endOfTurnMs(turn)) return finishListening();
      if (!turn.heard && turn.speechMs < 300 && now - turn.t0 >(silencePrompts ? CALL.hangupMs : CALL.stillThereMs)) {
        return onSilence();
      }
      if (!browserMode && !turn.heard && now - turn.t0 > VAD.idleResetMs) return restartRecorder();
      if (now - turn.t0 > VAD.maxMs) return finishListening();
    }, VAD.intervalMs);
  }
  function stopMonitor() { clearInterval(vadTimer); vadTimer = null; }

  async function openMic() {
    if (micStream) return true;
    try {
      micStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch {
      showError("Microphone permission denied or unavailable.");
      return false;
    }
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    const source = audioCtx.createMediaStreamSource(micStream);
    source.connect(analyser);
    startTap(source);
    return true;
  }

  // ---------------------------------------------------------------- always-on mic tap (no lost first words)
  // MediaRecorder only starts after the assistant stops talking (or ~400 ms into an interruption) and needs a
  // moment to spin up, so the start of what people say was lost: "can you tell me all the items" arrived as
  // "all the items", "I'd like the paneer tikka" as "paneer tikka". The tap keeps the last PREROLL_MAX_MS of raw
  // audio at all times, so a turn can begin with the words spoken just before recording "started".
  const PREROLL_MAX_MS = 2000;
  let tap = null;
  function startTap(source) {
    if (!audioCtx.createScriptProcessor) return;  // very old browser: MediaRecorder fallback below
    const node = audioCtx.createScriptProcessor(2048, 1, 1);
    tap = { node, source, rate: audioCtx.sampleRate, ring: [], ringSamples: 0, capture: null };
    node.onaudioprocess = (e) => {
      const data = new Float32Array(e.inputBuffer.getChannelData(0));  // copy: the browser reuses the buffer
      if (tap.capture) tap.capture.push(data);
      tap.ring.push(data); tap.ringSamples += data.length;
      const keep = tap.rate * PREROLL_MAX_MS / 1000;
      while (tap.ring.length > 1 && tap.ringSamples - tap.ring[0].length >= keep) tap.ringSamples -= tap.ring.shift().length;
    };
    source.connect(node);
    node.connect(audioCtx.destination);  // must be connected to run; it outputs silence
  }
  class TapRecorder {  // same surface as MediaRecorder as far as this file is concerned
    constructor(prerollMs = 0) {
      this.state = "recording"; this.onstop = null; this.mimeType = "audio/pcm";
      const want = Math.round(tap.rate * Math.min(prerollMs, PREROLL_MAX_MS) / 1000);
      const pre = []; let have = 0;
      for (let i = tap.ring.length - 1; i >= 0 && have < want; i--) {
        const chunk = tap.ring[i], need = want - have;
        pre.unshift(chunk.length <= need ? chunk : chunk.subarray(chunk.length - need));
        have += Math.min(chunk.length, need);
      }
      this.chunks = pre;
      tap.capture = this.chunks;
    }
    get samples() { return this.chunks.reduce((n, c) => n + c.length, 0); }
    stop() {
      if (this.state !== "recording") return;
      this.state = "inactive";
      if (tap && tap.capture === this.chunks) tap.capture = null;
      if (this.onstop) this.onstop();
    }
  }

  function closeMic() {
    stopMonitor();
    if (tap) { tap.node.onaudioprocess = null; tap.source.disconnect(tap.node); tap.node.disconnect(); tap = null; }
    if (micStream) micStream.getTracks().forEach((t) => t.stop());
    if (audioCtx) audioCtx.close();
    micStream = audioCtx = analyser = null;
  }

  // prerollMs: include this much audio from just before now (used when the user talked over the assistant).
  function listen(prerollMs = 0) {
    if (!inCall) return;
    clearError();
    turn = newTurn();
    if (els.sttMode.value === "browser") return listenBrowser();
    if (!micStream) return endCall();
    startRecorder(prerollMs);
    setState("listening");
  }

  function startRecorder(prerollMs = 0) {
    chunks = [];
    if (tap) {
      recorder = new TapRecorder(prerollMs);
      recorder.onstop = onRecorded;
      return;
    }
    recorder = new MediaRecorder(micStream);
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    recorder.onstop = onRecorded;
    recorder.start();
  }
  function restartRecorder() {  // long silence: throw the silent audio away, keep listening
    if (recorder) { recorder.onstop = null; if (recorder.state === "recording") recorder.stop(); }
    turn = newTurn();
    startRecorder();
  }

  function finishListening() {  // user is done: send what we have
    if (recorder && recorder.state === "recording") return recorder.stop();
    if (browserRec) browserRec.stop();
  }
  function stopListening() {    // discard what we have
    turn = null;
    if (recorder) { recorder.onstop = null; if (recorder.state === "recording") recorder.stop(); recorder = null; }
    if (browserRec) { const r = browserRec; browserRec = null; r.onend = null; r.abort(); }
  }

  async function onRecorded() {
    const rec = recorder;
    recorder = null;
    if (!inCall) return;
    const fromTap = rec instanceof TapRecorder;
    const blob = fromTap ? null : new Blob(chunks, { type: rec.mimeType });
    if (fromTap ? rec.samples < tap.rate * 0.25 : blob.size < 2000) return listen();
    setState("thinking", "Listening done · thinking…");
    startFillers();  // words aren't known yet (transcription happens on the server): generic fillers
    try {
      const form = new FormData();
      form.append("session_id", sessionId);
      form.append("language", els.lang.value);  // transcribe in this script and reply in this language
      form.append("audio", fromTap ? await pcmToWav(rec.chunks, tap.rate) : await toWav(blob), "speech.wav");
      const data = await api("/api/voice/chat", { method: "POST", body: form });
      // Only noise, or talk not meant for the assistant (someone else, a TV): don't answer, keep listening.
      if (!data.transcript || data.ignored) return listenQuietly();
      await handleReply(data, data.transcript);
    } catch (e) {
      await recoverFromError(e);
    }
  }

  // Decode the browser recording and re-encode as 16 kHz mono 16-bit WAV.
  async function toWav(blob) {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    ctx.close();
    return encodeWav16k(decoded);
  }
  // Raw tap samples (mic sample rate) -> 16 kHz mono 16-bit WAV.
  async function pcmToWav(chunkList, sampleRate) {
    const total = chunkList.reduce((n, c) => n + c.length, 0);
    const buffer = new AudioBuffer({ length: Math.max(1, total), numberOfChannels: 1, sampleRate });
    const data = buffer.getChannelData(0);
    let offset = 0;
    for (const c of chunkList) { data.set(c, offset); offset += c.length; }
    return encodeWav16k(buffer);
  }
  async function encodeWav16k(decoded) {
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

  // ---------------------------------------------------------------- STT: browser (Chrome/Edge speech recognition)
  // Runs continuously; the turn ends when no new words have arrived for VAD.silenceMs (see the monitor).
  let browserRec = null;

  // `existing`/`fromIndex`: take over the recognizer that caught the user talking over the assistant, and
  // keep only results from where the user started (earlier results were the assistant's own echo).
  function listenBrowser(existing = null, fromIndex = 0) {
    const rec = existing || new SpeechRec();
    browserRec = rec;
    if (!existing) {
      rec.lang = els.lang.value;
      rec.interimResults = true;
      rec.continuous = true;   // don't stop at the first short pause; our silence timer decides
      rec.maxAlternatives = 1;
    }
    let finalText = "", interimText = "", fatal = null;
    const collect = (results) => {
      let fin = "", interim = "";
      for (let i = fromIndex; i < results.length; i++) {
        const r = results[i];
        r.isFinal ? (fin += r[0].transcript) : (interim += r[0].transcript);
      }
      finalText = fin; interimText = interim;
      showUser((fin + " " + interim).trim());  // live captions: see what was heard while speaking
    };
    rec.onresult = (e) => {
      collect(e.results);
      if (turn) { turn.heard = true; turn.lastVoice = performance.now(); }  // words = the user is talking
    };
    rec.onerror = (e) => {
      // "no-speech" / "aborted" are normal while waiting: we simply listen again.
      // Anything else means browser recognition can't work here (mic busy or not reachable, e.g. some
      // Bluetooth headsets; speech service blocked; offline). Don't end the conversation over it.
      if (e.error !== "no-speech" && e.error !== "aborted") fatal = e.error;
      reportClientError("browser-stt", e.error);
    };
    rec.onend = () => {
      if (browserRec !== rec) return;
      browserRec = null;
      const heardText = (finalText + " " + interimText).trim();
      if (heardText) return sendText(heardText);
      if (fatal) return fallBackToGeminiListening(fatal);
      restartBrowserListening();  // always listening
    };
    setState("listening");
    if (!existing) {
      try { rec.start(); }
      catch (err) {  // e.g. the previous recognizer hasn't fully released the mic yet
        reportClientError("browser-stt-start", err.name || String(err));
        browserRec = null;
        restartBrowserListening(400);
      }
    }
  }

  let browserRestarts = [];
  function restartBrowserListening(delay = 250) {
    // Restarting is normal (Chrome ends a session after a while). Restarting many times within seconds
    // means it keeps failing silently: use Gemini listening instead.
    const now = Date.now();
    browserRestarts = browserRestarts.filter((t) => now - t < 10000).concat(now);
    if (browserRestarts.length > 6) return fallBackToGeminiListening("keeps-restarting");
    setTimeout(() => { if (inCall && state === "listening" && !browserRec) listenBrowser(); }, delay);
  }

  // Browser recognition isn't working on this device: record the mic and let Gemini transcribe instead.
  async function fallBackToGeminiListening(reason, { whileSpeaking = false } = {}) {
    if (els.sttMode.value === "gemini") return;  // already switched
    reportClientError("fallback-to-gemini-stt", reason);
    els.sttMode.value = "gemini";  // for this page only; the saved preference is left alone
    const notice = `Browser speech recognition isn't available here (${reason}), so I switched to Gemini listening. ` +
      `It's a little slower, but works with any microphone.`;
    if (!inCall) return showError(notice);
    if (!(await openMic())) return endCall();
    startMonitor();
    if (!whileSpeaking) listen();  // while the assistant is talking, listening starts when it finishes
    showError(notice);             // after listen(), which clears old messages
  }

  // Send browser-side problems to the server log so they can be diagnosed (no audio or speech content).
  function reportClientError(event, detail) {
    try {
      fetch("/api/client-log", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ event, detail: String(detail || "").slice(0, 200), stt: els.sttMode.value, ua: navigator.userAgent.slice(0, 160) }) });
    } catch { /* logging must never break the app */ }
  }

  // ---------------------------------------------------------------- cart / bill / order
  function renderCart(cart) {
    const n = cart.item_count || 0;
    cartItemCount = n;
    els.cartCount.textContent = n;
    els.cartBadge.textContent = n; els.cartBadge.hidden = n === 0;
    els.cartList.innerHTML = "";
    if (cart.is_empty) {
      els.cartList.innerHTML = '<li class="empty">Empty — just tell the assistant what you want.</li>';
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
      if (it.note) {  // customisation, e.g. "less spicy" (textContent: customer text is never parsed as HTML)
        const note = document.createElement("div"); note.className = "item-sub"; note.textContent = `“${it.note}”`;
        li.querySelector(".item-main").appendChild(note);
      }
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
    } catch (e) { showError(e.message); }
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

  const STEPS = ["Scheduled", "Confirmed", "Preparing", "Out for Delivery", "Delivered"];
  const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  async function refreshOrder() {
    try {
      const { order } = await api(S("/orders/latest"));
      els.orderCard.hidden = false;
      // Scheduled orders show all five steps; ASAP orders skip "Scheduled".
      const takeaway = order.fulfilment === "takeaway";
      let steps = order.order_type === "scheduled" ? STEPS : STEPS.slice(1);
      if (takeaway) steps = steps.map((s) => s === "Out for Delivery" ? "Ready for Pickup" : s).filter((s) => s !== "Delivered");
      const idx = steps.indexOf(order.status);
      const done = order.status === "Cancelled" || order.status === "Delivered";
      const eta = new Date(order.estimated_delivery_at);
      const when = order.order_type === "scheduled"
        ? `Scheduled: ${eta.toLocaleDateString([], { day: "numeric", month: "short" })}, ${eta.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`
        : `${takeaway ? "Ready" : "Arrives"} ~${eta.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
      const where = takeaway ? `Takeaway${order.branch ? ` from ${esc(order.branch)}` : ""}` : order.area ?`${esc(order.area)}${order.distance_km != null ? ` · ${order.distance_km} km` : ""}` : "";
      els.orderBox.innerHTML = `
        <div class="oid"></div>
        <div class="status-label ${order.status === "Cancelled" ? "cancelled" : ""}">${esc(order.status)}</div>
        ${order.status === "Cancelled" ? "" : `<div class="status-steps">${steps.map((_, i) => `<span class="${i <= idx ? "done" : ""}"></span>`).join("")}</div>`}
        <div class="order-meta">${fmt(order.total_amount)} · ${order.items.reduce((a, i) => a + i.quantity, 0)} items${done ? "" : ` · ${when}`}</div>
        ${where ? `<div class="order-meta">${where}${order.branch && !takeaway ? ` · from ${esc(order.branch)}` : ""}</div>` : ""}`;
      els.orderBox.querySelector(".oid").textContent = order.order_id;
    } catch (e) {
      if (e.status !== 404) console.warn(e);
    }
  }

  async function refreshShop() {
    try {
      shop = await api("/api/branches");
      const open = shop.branches.filter((b) => b.open_now);
      els.shopRow.hidden = false;
      els.shopDot.className = `dot ${open.length ? "ok" : "err"}`;
      els.shopText.textContent = open.length
        ? `Kitchens open · closes ${open[0].closes_at}`
        : `Closed · opens ${shop.branches[0]?.opens_at ?? ""}`;
    } catch (e) { console.warn(e); }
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
  els.orb.addEventListener("click", onOrb);
  els.endBtn.addEventListener("click", () => endCall());
  els.menuBtn.addEventListener("click", () => openDialog(els.menuDlg));
  els.settingsBtn.addEventListener("click", () => openDialog(els.settingsDlg));
  els.sttMode.addEventListener("change", () => { if (inCall) endCall(); });  // switch engines cleanly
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
  els.newOrder.addEventListener("click", async () => {
    if (!confirm("Start a new order? The current conversation and cart will be cleared.")) return;
    endCall();
    try { await api(`/api/chat/${sessionId}/reset`, { method: "POST" }); } catch { /* ignore */ }
    sessionId = newId(); store.set("foodagent.session", sessionId);
    clearCaptions(); els.orderCard.hidden = true;
    greeted = false;  // greet again for the new order
    refreshCart(); refreshBill();
    if (isMobile()) els.app.classList.remove("sb-open");
  });
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.key.toLowerCase() === "m") { e.preventDefault(); onOrb(); }
    else if (e.key === "Escape" && inCall && !document.querySelector("dialog[open]")) endCall();
  });

  async function init() {
    setState("idle");
    try {
      const [health, cfg] = await Promise.all([api("/api/health"), api("/api/config")]);
      currency = cfg.currency;
      serverTts = cfg.tts_provider || "gemini";  // "browser": the server has no voice, speak locally straight away
      assistantName = cfg.assistant_name || assistantName;
      restaurantName = cfg.restaurant_name || restaurantName;
      els.botName.textContent = assistantName;
      els.hero.textContent = `Hi, I'm ${assistantName}. Just talk to me like a normal phone call.`;
      els.brand.textContent = cfg.restaurant_name; els.title.textContent = cfg.restaurant_name; document.title = cfg.restaurant_name;
      els.statusText.textContent = health.gemini_configured ? `Assistant online · ${health.model || ""}` : "AI API key missing";
      els.statusDot.className = `dot ${health.gemini_configured ? "ok" : "err"}`;
    } catch {
      els.statusText.textContent = "Server offline"; els.statusDot.className = "dot err";
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      els.hint.textContent = "This browser can't record audio. Use a recent Chrome, Edge or Safari on http://localhost or https.";
    }
    await Promise.all([refreshCart(), refreshShop()]);  // cart call creates the session; shop status feeds the greeting
    loadMenu(); refreshBill(); refreshOrder();
    setInterval(refreshShop, 60_000);
    autoStart();
  }
  init();
})();
