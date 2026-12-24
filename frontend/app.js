/* SkyDive DeepSeek — browser/Electron renderer.
 * Audio capture: AudioWorklet -> 16 kHz PCM -> WebSocket
 * Interrupt: energy VAD with adaptive noise floor -> stop playback immediately -> send speech_start
 * Playback: queued PCM chunks via Web Audio (server-side PCM 16-bit mono)
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const SAMPLE_RATE = 16000;
  const FRAME_SAMPLES = 320; // 20 ms @ 16 kHz
  const HANGOVER_FRAMES = 38; // ~760 ms trailing silence
  const SPEECH_TRIGGER_FRAMES = 2;
  const PRE_ROLL_FRAMES = 22; // ~440 ms before speech onset, avoids clipping the first syllable

  const state = {
    ws: null,
    wsReady: false,
    retryTimer: null,
    info: null,
    micOn: false,
    selectedMicId: (() => { try { return localStorage.getItem("skydive.micId") || "default"; } catch (_) { return "default"; } })(),
    pttActive: false,
    pttPressed: false,
    micSilent: false,
    micSilentWarned: false,
    levelPeak: 0,
    levelSince: 0,
    micStream: null,
    captureCtx: null,
    captureNode: null,
    playbackCtx: null,
    pendingSamples: new Float32Array(0),
    noiseFloor: 0.0012,
    threshold: 0.0028,
    speechActive: false,
    speechFrames: 0,
    silenceFrames: 0,
    preRoll: [],
    sources: new Set(),
    playbackTurnId: null,
    playbackActive: false,
    nextPlayTime: 0,
    activeTurnId: null,
    deadTurns: new Set(),
    currentAssistantTurn: null,
    currentAssistantContent: null,
    ui: "idle",
    tasks: new Map(),
    screen: {
      available: false,
      enabled: false,
      allow_input: false,
      monitors: [],
      active_monitor: 1,
      width: 0,
      height: 0,
      cursorX: 0,
      cursorY: 0,
    },
    metrics: {
      speechEndSentAt: null,
      speechEndedAt: null,
      firstAudioMs: null,
      asrFinalMs: null,
      audioMs: null,
      refineMs: 0,
    },
    waveHistory: new Array(120).fill(0),
    toastTimer: null,
  };

  // ------------------------------------------------------------------ helpers
  function now() { return performance.now(); }
  function toast(text, ms = 2600) {
    const el = $("toast");
    el.textContent = text;
    el.classList.add("show");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.remove("show"), ms);
  }
  function wsSend(obj) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return false;
    state.ws.send(JSON.stringify(obj));
    return true;
  }
  function scrollChat() {
    const chat = $("chat");
    requestAnimationFrame(() => { chat.scrollTop = chat.scrollHeight; });
  }
  function stripWelcome() {
    const w = $("welcome");
    if (w) w.remove();
  }
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // ------------------------------------------------------------------ UI state
  const UI_TEXT = {
    idle: "点击“开始对话”，允许使用麦克风",
    listening: "正在聆听…直接说话就行",
    capturing: "正在听你说…",
    thinking: "正在思考…",
    speaking: "正在说话 · 随时可以打断",
    working: "后台任务执行中，可以继续和我说话",
  };

  function setUiState(kind) {
    state.ui = kind;
    refreshUiState();
  }
  function refreshUiState() {
    const dot = $("stateDot");
    const text = $("stateText");
    let kind = state.ui;
    if (kind === "listening" || kind === "idle") {
      const running = runningTaskCount();
      if (kind === "listening" && running > 0) {
        text.textContent = "正在聆听… · 后台有 " + running + " 个任务执行中";
      } else {
        text.textContent = UI_TEXT[kind] || UI_TEXT.idle;
      }
    } else {
      text.textContent = UI_TEXT[kind] || UI_TEXT.idle;
    }
    dot.className = "dot " + (kind === "speaking" ? "speaking" : ["listening", "capturing", "thinking", "working"].includes(kind) ? (kind === "capturing" ? "listening" : kind) : "");
    if (kind === "capturing") dot.className = "dot listening";
    if (kind === "working") dot.className = "dot listening";
    const caption = $("liveCaption");
    if (kind === "idle") {
      caption.textContent = "正在输入的语音会实时显示在这里…";
      caption.className = "caption dim";
    } else if (kind === "listening" && !caption.dataset.active) {
      if (state.micSilent) {
        caption.textContent = "没有检测到声音：请换一个输入设备，或按住“按住说话”试试";
        caption.className = "caption";
      } else {
        caption.textContent = "我在听，请说…";
        caption.className = "caption dim";
      }
    } else if (kind === "thinking" && !caption.dataset.active) {
      caption.textContent = "正在理解你的意思…";
      caption.className = "caption dim";
    } else if (kind === "speaking") {
      caption.textContent = "";
      caption.classList.add("dim");
    }
    $("metrics").textContent = metricsText();
  }

  function metricsText() {
    if (!state.info) return "等待连接…";
    const parts = [];
    parts.push("模型 " + (state.info.model || "deepseek"));
    parts.push("ASR " + (state.info.asr_loaded ? "本地流式识别 + 离线校正" : "未加载"));
    parts.push("TTS " + (state.info.tts_loaded ? "本地 VITS" : "未加载"));
    const m = state.metrics;
    if (m.firstAudioMs != null) parts.push("语音结束→首音 " + Math.round(m.firstAudioMs) + " ms");
    else if (m.asrFinalMs != null) parts.push("ASR 最终结果 " + Math.round(m.asrFinalMs) + " ms");
    if (m.audioMs != null) parts.push("语音时长 " + (m.audioMs / 1000).toFixed(1) + " s");
    return parts.join("  ·  ");
  }

  // ------------------------------------------------------------------ chat DOM
  function addMessage(role, text) {
    stripWelcome();
    const msg = el("div", "msg " + role);
    const who = el("div", "who", role === "user" ? "你" : "SkyDive");
    const bubble = el("div", "bubble", text || "");
    msg.append(who, bubble);
    $("chat").appendChild(msg);
    scrollChat();
    return { msg, bubble, who };
  }
  function addAssistantDelta(turnId, text) {
    if (state.currentAssistantTurn !== turnId) {
      const added = addMessage("assistant", "");
      state.currentAssistantTurn = turnId;
      state.currentAssistantContent = added.bubble;
    }
    state.currentAssistantContent.textContent += text;
    scrollChat();
  }
  function addSystemNote(text, cls = "") {
    stripWelcome();
    const note = el("div", "sysnote " + cls, text);
    $("chat").appendChild(note);
    scrollChat();
  }
  function resetChatDom() {
    const chat = $("chat");
    chat.innerHTML = "";
    const welcome = el("div", "welcome");
    welcome.id = "welcome";
    welcome.innerHTML = `
      <div class="welcome-orb"><span></span></div>
      <h2>开口就行，我在听。</h2>
      <p>点击下方麦克风开始对话。你可以随时插话打断，也可以在我说到一半时直接改口。</p>
      <div class="suggestions">
        <button class="suggestion" data-text="先用一句话介绍一下你能做什么。">先介绍一下你能做什么</button>
        <button class="suggestion" data-text="看一下我的屏幕，告诉我屏幕上最主要的内容是什么。">看看我的屏幕</button>
        <button class="suggestion" data-text="启动一个 15 秒的演示任务，开始后你继续陪我聊天，我中途会打断你。">演示“边说边做”</button>
        <button class="suggestion" data-text="现在后台任务进度怎么样？">查询后台进度</button>
      </div>
      <p class="welcome-small">当前版本：本地实时语音 + DeepSeek 对话 + 可打断 + 后台演示任务 + 屏幕共享与鼠标键盘控制（在右侧开启）。</p>`;
    chat.appendChild(welcome);
    bindSuggestions();
  }
  function bindSuggestions() {
    document.querySelectorAll(".suggestion").forEach((btn) => {
      btn.onclick = () => sendUserText(btn.dataset.text || btn.textContent);
    });
  }

  // ------------------------------------------------------------------ task sidebar
  function runningTaskCount() {
    let n = 0;
    for (const t of state.tasks.values()) if (t.status === "running") n++;
    return n;
  }
  function upsertTask(task) {
    state.tasks.set(task.id, task);
    renderTasks();
    refreshUiState();
  }
  const STATUS_LABEL = { running: "运行中", completed: "已完成", cancelled: "已取消", failed: "失败" };
  function renderTasks() {
    const root = $("tasks");
    const tasks = Array.from(state.tasks.values()).sort((a, b) => b.created_at - a.created_at);
    const running = runningTaskCount();
    $("taskCount").textContent = running > 0 ? running + " 个运行中" : "暂无运行中的任务";
    if (!tasks.length) {
      root.innerHTML = `<div class="tasks-empty"><div class="empty-icon">◌</div>暂无后台任务<br /><small>试试说：“启动一个 15 秒的演示任务”</small></div>`;
      return;
    }
    root.innerHTML = "";
    for (const t of tasks) {
      const card = el("div", "task-card " + t.status);
      const top = el("div", "task-top");
      const left = el("div");
      left.appendChild(el("div", "task-label", t.label || "演示任务"));
      left.appendChild(el("div", "task-id", t.id));
      const status = el("span", "task-status", STATUS_LABEL[t.status] || t.status);
      top.append(left, status);
      const bar = el("div", "task-bar");
      const fill = el("i");
      fill.style.width = Math.round((t.progress || 0) * 100) + "%";
      bar.appendChild(fill);
      const foot = el("div", "task-foot");
      foot.appendChild(el("span", "", "真实进度 " + Math.round(t.progress_percent ?? (t.progress || 0) * 100) + "%"));
      if (t.status === "running") {
        const cancel = el("button", "task-cancel", "取消任务");
        cancel.type = "button";
        cancel.onclick = () => wsSend({ type: "cancel_task", task_id: t.id });
        foot.appendChild(cancel);
      }
      card.append(top, bar, foot);
      root.appendChild(card);
    }
  }

  // ------------------------------------------------------------------ audio playback
  function renderScreenState() {
    const s = state.screen;
    const status = $("screenStatus");
    status.textContent = s.available ? (s.enabled ? "共享中" : "未开启") : "不可用";
    status.style.color = s.enabled ? "#4ee0a5" : "#55d7ff";
    const btn = $("shareBtn");
    btn.textContent = s.enabled ? "停止共享" : "共享屏幕";
    btn.classList.toggle("on", s.enabled);
    btn.disabled = !s.available;
    const cb = $("allowInput");
    cb.checked = !!s.allow_input;
    cb.disabled = !s.available || !s.enabled;
    cb.closest(".check-label").classList.toggle("disabled", cb.disabled);
    if (s.enabled) {
      const mon = (s.monitors || []).find((m) => m.index === s.active_monitor);
      $("screenMeta").textContent =
        "显示器 " + s.active_monitor + (s.width ? " · " + s.width + "×" + s.height : (mon ? " · " + mon.width + "×" + mon.height : "")) +
        " · 鼠标 (" + s.cursorX + ", " + s.cursorY + ") · 截图会发送给 DeepSeek";
    } else {
      $("screenMeta").textContent = "截图仅在本机采集；开启共享后会发送给 DeepSeek 模型。";
    }
  }

  function applyScreenPreview(ev) {
    state.screen.width = ev.width;
    state.screen.height = ev.height;
    state.screen.cursorX = ev.cursor_x;
    state.screen.cursorY = ev.cursor_y;
    state.screen.active_monitor = ev.monitor;
    $("screenImg").src = "data:image/jpeg;base64," + ev.jpeg_base64;
    $("screenPreview").classList.add("has-shot");
    $("screenMarker").classList.remove("show");
    renderScreenState();
  }

  function showScreenMarker(x, y) {
    if (!state.screen.width || !state.screen.height) return;
    const marker = $("screenMarker");
    marker.style.left = (100 * x / state.screen.width) + "%";
    marker.style.top = (100 * y / state.screen.height) + "%";
    marker.classList.add("show");
  }

  function resetScreenUi() {
    state.screen.available = false;
    state.screen.enabled = false;
    state.screen.allow_input = false;
    state.screen.monitors = [];
    state.screen.width = 0;
    state.screen.height = 0;
    $("screenPreview").classList.remove("has-shot");
    $("screenImg").removeAttribute("src");
    $("screenMarker").classList.remove("show");
    renderScreenState();
  }

  // ------------------------------------------------------------------ audio playback
  function ensurePlaybackCtx() {
    if (!state.playbackCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      state.playbackCtx = new AC({ latencyHint: "interactive" });
    }
    if (state.playbackCtx.state === "suspended") state.playbackCtx.resume().catch(() => {});
    return state.playbackCtx;
  }

  function stopAudio() {
    for (const src of Array.from(state.sources)) {
      try { src.onended = null; src.stop(); } catch (_) {}
      try { src.disconnect(); } catch (_) {}
    }
    state.sources.clear();
    state.nextPlayTime = 0;
    state.playbackActive = false;
    state.playbackTurnId = null;
  }

  function b64ToInt16(b64) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Int16Array(bytes.buffer, 0, Math.floor(bytes.byteLength / 2));
  }

  function playPcm(ev) {
    const ctx = ensurePlaybackCtx();
    let i16;
    try { i16 = b64ToInt16(ev.pcm_base64); } catch (e) { console.warn("bad audio chunk", e); return; }
    if (!i16.length) return;
    const f32 = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
    const sr = ev.sample_rate || state.info?.tts_sample_rate || 22050;
    const buffer = ctx.createBuffer(1, f32.length, sr);
    buffer.copyToChannel(f32, 0);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(ctx.destination);
    const startAt = Math.max(ctx.currentTime + 0.03, state.nextPlayTime || 0);
    src.start(startAt);
    state.nextPlayTime = startAt + buffer.duration;
    state.sources.add(src);
    if (state.playbackTurnId === null) state.playbackTurnId = ev.turn_id;
    if (!state.playbackActive) {
      state.playbackActive = true;
      if (!state.speechActive) setUiState("speaking");
    }
    src.onended = () => {
      state.sources.delete(src);
      try { src.disconnect(); } catch (_) {}
      if (state.sources.size === 0) {
        state.playbackActive = false;
        state.playbackTurnId = null;
        state.nextPlayTime = 0;
        if (!state.speechActive) setUiState(state.micOn ? "listening" : "idle");
      }
    };
  }

  // ------------------------------------------------------------------ microphone capture + VAD
  const WORKLET_SOURCE = `
    class PcmCapture extends AudioWorkletProcessor {
      process(inputs) {
        const input = inputs[0];
        if (input && input[0]) {
          const copy = input[0].slice();
          this.port.postMessage(copy, [copy.buffer]);
        }
        return true;
      }
    }
    registerProcessor("pcm-capture", PcmCapture);
  `;

  function floatToInt16(frame) {
    const out = new Int16Array(frame.length);
    for (let i = 0; i < frame.length; i++) {
      let s = Math.max(-1, Math.min(1, frame[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }

  function sendPcm(int16) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
    state.ws.send(int16.buffer);
  }

  function onSamples(samples) {
    if (!state.micOn) return;
    // AudioWorklet posts Float32Array chunks at 16 kHz (captureCtx sampleRate).
    const merged = new Float32Array(state.pendingSamples.length + samples.length);
    merged.set(state.pendingSamples, 0);
    merged.set(samples, state.pendingSamples.length);
    let offset = 0;
    while (merged.length - offset >= FRAME_SAMPLES) {
      processFrame(merged.subarray(offset, offset + FRAME_SAMPLES));
      offset += FRAME_SAMPLES;
    }
    state.pendingSamples = merged.slice(offset);
  }

  let lastVadUi = 0;
  function processFrame(frame) {
    let sum = 0;
    for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
    const rms = Math.sqrt(sum / frame.length);
    state.waveHistory.push(Math.min(1, rms * 18));
    state.waveHistory.shift();

    if (!state.micOn) return;

    // Watchdog: if the chosen input device is effectively silent for ~1.8s while we
    // are supposed to be listening, surface it and tell the user which knob to turn.
    if (!state.speechActive) {
      state.levelPeak = Math.max(state.levelPeak, rms);
      if (now() - state.levelSince > 1800) {
        const silent = state.levelPeak < 0.0008;
        if (silent !== state.micSilent) {
          state.micSilent = silent;
          refreshUiState();
        }
        if (silent && !state.micSilentWarned) {
          state.micSilentWarned = true;
          toast("麦克风几乎没有声音。请在上方选择正确的输入设备（如 Realtek 麦克风），或按住“按住说话”试试。", 5200);
        }
        if (!silent) state.micSilentWarned = false;
        state.levelPeak = 0;
        state.levelSince = now();
      }
    }

    if (now() - lastVadUi > 200) {
      lastVadUi = now();
      const modeLabel = state.pttActive ? " · 按住说话中" : state.speechActive ? " · 收音中" : "";
      $("vadReadout").textContent =
        "电平 " + rms.toFixed(4) + " · 阈值 " + state.threshold.toFixed(4) + modeLabel;
    }

    if (!state.speechActive) {
      // Slow noise-floor tracking; never adapt quickly to speech.
      if (rms < state.noiseFloor) state.noiseFloor = state.noiseFloor * 0.95 + rms * 0.05;
      else state.noiseFloor = state.noiseFloor * 0.998 + rms * 0.002;
      state.noiseFloor = Math.max(0.0003, Math.min(0.03, state.noiseFloor));
      // If our own TTS is audibly playing, be a bit conservative (residual echo protection).
      const echoGuard = state.playbackActive ? 1.5 : 1.0;
      state.threshold = Math.max(0.0022, state.noiseFloor * 2.2) * echoGuard;
      state.preRoll.push(floatToInt16(frame));
      if (state.preRoll.length > PRE_ROLL_FRAMES) state.preRoll.shift();
      if (rms > state.threshold) state.speechFrames += 1;
      else state.speechFrames = 0;
      if (state.speechFrames >= SPEECH_TRIGGER_FRAMES && state.wsReady) beginSpeech();
    } else {
      sendPcm(floatToInt16(frame));
      if (!state.pttActive) {
        const loud = rms > Math.max(0.0015, state.noiseFloor * 1.8);
        if (loud) state.silenceFrames = 0;
        else state.silenceFrames += 1;
        if (state.silenceFrames >= HANGOVER_FRAMES) endSpeech();
      }
    }
  }

  function beginSpeech() {
    state.speechActive = true;
    state.speechFrames = 0;
    state.silenceFrames = 0;
    state.metrics.speechEndSentAt = null;
    state.metrics.speechEndedAt = null;
    state.metrics.firstAudioMs = null;
    state.metrics.asrFinalMs = null;
    state.metrics.audioMs = null;
    state.metrics.refineMs = 0;

    // Barge-in: the moment the user speaks, silence the assistant locally.
    if (state.activeTurnId !== null) state.deadTurns.add(state.activeTurnId);
    if (state.playbackTurnId !== null) state.deadTurns.add(state.playbackTurnId);
    stopAudio();
    wsSend({ type: "speech_start" });
    setUiState("capturing");
    const caption = $("liveCaption");
    caption.dataset.active = "1";
    caption.className = "caption partial";
    caption.textContent = "正在听…";
    // Send the pre-roll so the first syllable is not clipped.
    for (const pcm of state.preRoll) sendPcm(pcm);
    state.preRoll = [];
  }

  function endSpeech() {
    state.speechActive = false;
    state.pttActive = false;
    $("pttBtn").classList.remove("active");
    state.micSilent = false;
    state.levelPeak = 0;
    state.levelSince = now();
    state.metrics.speechEndSentAt = now();
    wsSend({ type: "speech_end" });
    setUiState("thinking");
  }

  async function refreshMicDevices() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const inputs = devices.filter((d) => d.kind === "audioinput");
      const select = $("micSelect");
      const def = inputs.find((d) => d.deviceId === "default");
      const options = [{ id: "default", label: def && def.label ? def.label : "系统默认麦克风" }];
      for (const d of inputs) {
        if (!d.deviceId || d.deviceId === "default") continue;
        options.push({ id: d.deviceId, label: d.label || "麦克风" });
      }
      select.innerHTML = "";
      for (const opt of options) {
        const o = document.createElement("option");
        o.value = opt.id;
        o.textContent = opt.label;
        select.appendChild(o);
      }
      if (!options.some((o) => o.id === state.selectedMicId)) state.selectedMicId = "default";
      select.value = state.selectedMicId;
    } catch (err) {
      console.warn("enumerateDevices failed", err);
    }
  }

  async function startMic() {
    if (!state.wsReady) { toast("后端还在连接中，请稍等一秒…"); return; }
    let openedStream = null;
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error("当前环境不支持麦克风采集");
      }
      ensurePlaybackCtx();
      const audioConstraints = {
        channelCount: 1,
        sampleRate: 16000,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      };
      if (state.selectedMicId && state.selectedMicId !== "default") {
        audioConstraints.deviceId = { exact: state.selectedMicId };
      }
      const stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints });
      openedStream = stream;
      const trackLabel = stream.getAudioTracks()[0]?.label || "默认麦克风";
      const AC = window.AudioContext || window.webkitAudioContext;
      const captureCtx = new AC({ sampleRate: SAMPLE_RATE, latencyHint: "interactive" });
      if (captureCtx.sampleRate !== SAMPLE_RATE) {
        throw new Error("麦克风采样率不是 16 kHz（实际 " + captureCtx.sampleRate + " Hz）");
      }
      const blobUrl = URL.createObjectURL(new Blob([WORKLET_SOURCE], { type: "application/javascript" }));
      await captureCtx.audioWorklet.addModule(blobUrl);
      URL.revokeObjectURL(blobUrl);
      const source = captureCtx.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(captureCtx, "pcm-capture");
      const sink = captureCtx.createGain();
      sink.gain.value = 0;
      node.port.onmessage = (e) => onSamples(e.data);
      source.connect(node);
      node.connect(sink);
      sink.connect(captureCtx.destination);
      await captureCtx.resume();
      state.micStream = stream;
      state.captureCtx = captureCtx;
      state.captureNode = node;
      state.micOn = true;
      state.noiseFloor = 0.0012;
      state.threshold = 0.003;
      state.speechActive = false;
      state.pttActive = false;
      state.pttPressed = false;
      state.micSilent = false;
      state.micSilentWarned = false;
      state.levelPeak = 0;
      state.levelSince = now();
      state.pendingSamples = new Float32Array(0);
      state.preRoll = [];
      $("micBtn").classList.add("live");
      $("micLabel").textContent = "暂停聆听";
      const caption = $("liveCaption");
      delete caption.dataset.active;
      await refreshMicDevices();
      setUiState("listening");
      toast("麦克风已开启：" + trackLabel + "。没反应时请切换输入设备，或按住“按住说话”试试。", 4200);
    } catch (err) {
      if (openedStream) openedStream.getTracks().forEach((t) => t.stop());
      console.error(err);
      if (state.selectedMicId !== "default") {
        state.selectedMicId = "default";
        try { localStorage.removeItem("skydive.micId"); } catch (_) {}
        await refreshMicDevices();
      }
      toast("无法开启麦克风：" + (err.message || err), 5200);
      $("vadReadout").textContent = "";
    }
  }

  function stopMic() {
    if (state.speechActive) { state.speechActive = false; wsSend({ type: "speech_end" }); }
    state.micOn = false;
    state.speechActive = false;
    state.pttActive = false;
    state.pttPressed = false;
    state.micSilent = false;
    $("pttBtn").classList.remove("active");
    state.pendingSamples = new Float32Array(0);
    if (state.micStream) state.micStream.getTracks().forEach((t) => t.stop());
    if (state.captureNode) { try { state.captureNode.disconnect(); } catch (_) {} }
    if (state.captureCtx) { state.captureCtx.close().catch(() => {}); }
    state.micStream = null; state.captureCtx = null; state.captureNode = null;
    $("micBtn").classList.remove("live");
    $("micLabel").textContent = "开始对话";
    $("vadReadout").textContent = "";
    const caption = $("liveCaption");
    delete caption.dataset.active;
    caption.className = "caption dim";
    caption.textContent = "正在输入的语音会实时显示在这里…";
    if (!state.playbackActive) setUiState("idle");
  }

  async function pttPress() {
    state.pttPressed = true;
    if (!state.micOn) await startMic();
    if (!state.pttPressed || !state.micOn || state.pttActive) return;
    state.pttActive = true;
    $("pttBtn").classList.add("active");
    if (!state.speechActive) beginSpeech();
  }

  function pttRelease() {
    state.pttPressed = false;
    $("pttBtn").classList.remove("active");
    if (!state.pttActive) return;
    state.pttActive = false;
    if (state.speechActive) endSpeech();
  }

  // ------------------------------------------------------------------ text input / commands
  function cutCurrentTurn() {
    if (state.activeTurnId !== null) state.deadTurns.add(state.activeTurnId);
    if (state.playbackTurnId !== null) state.deadTurns.add(state.playbackTurnId);
    stopAudio();
  }
  function sendUserText(text) {
    text = (text || "").trim();
    if (!text) return;
    if (!state.wsReady) { toast("后端还在连接中，请稍等…"); return; }
    ensurePlaybackCtx();
    cutCurrentTurn();
    // A typed turn has no preceding voice utterance, so do not show a bogus voice latency.
    state.metrics.speechEndSentAt = null;
    state.metrics.speechEndedAt = null;
    state.metrics.firstAudioMs = null;
    state.metrics.asrFinalMs = null;
    state.metrics.audioMs = null;
    state.metrics.refineMs = 0;
    wsSend({ type: "user_text", text });
  }
  function interruptAssistant() {
    cutCurrentTurn();
    wsSend({ type: "barge_in" });
    setUiState(state.micOn ? "listening" : "idle");
  }
  function resetConversation() {
    cutCurrentTurn();
    wsSend({ type: "reset" });
    state.metrics.speechEndSentAt = null;
    state.metrics.speechEndedAt = null;
    state.metrics.firstAudioMs = null;
    state.metrics.asrFinalMs = null;
    state.metrics.audioMs = null;
    state.metrics.refineMs = 0;
    state.tasks.clear();
    renderTasks();
    state.currentAssistantTurn = null;
    state.currentAssistantContent = null;
    state.activeTurnId = null;
    resetChatDom();
    setUiState(state.micOn ? "listening" : "idle");
    const caption = $("liveCaption");
    delete caption.dataset.active;
    refreshUiState();
  }

  // ------------------------------------------------------------------ WebSocket messages
  function handleServerEvent(ev) {
    switch (ev.type) {
      case "ready":
        state.info = ev;
        $("badgeModel").textContent = ev.model || "DeepSeek";
        $("badgeAsr").textContent = ev.asr_loaded ? "本地 ASR ✓" : "ASR 未加载";
        $("badgeTts").textContent = ev.tts_loaded ? "本地 TTS ✓" : "TTS 未加载";
        $("metrics").textContent = metricsText();
        break;
      case "asr_partial": {
        const caption = $("liveCaption");
        caption.dataset.active = "1";
        caption.className = "caption partial";
        caption.textContent = ev.text || "正在听…";
        break;
      }
      case "asr_final": {
        state.metrics.asrFinalMs = state.metrics.speechEndSentAt != null ? now() - state.metrics.speechEndSentAt : null;
        state.metrics.speechEndedAt = state.metrics.speechEndSentAt || now();
        state.metrics.audioMs = ev.audio_ms ?? null;
        state.metrics.refineMs = ev.refine_ms ?? 0;
        const caption = $("liveCaption");
        caption.dataset.active = "1";
        caption.className = "caption";
        caption.textContent = ev.text || "（没有听清）";
        if (!ev.text) setTimeout(() => { if (!state.speechActive) { delete caption.dataset.active; } }, 1200);
        break;
      }
      case "user_text": {
        addMessage("user", ev.text);
        const caption = $("liveCaption");
        delete caption.dataset.active;
        caption.className = "caption dim";
        caption.textContent = "正在听…";
        state.currentAssistantTurn = null;
        state.currentAssistantContent = null;
        setUiState("thinking");
        break;
      }
      case "assistant_delta": {
        if (state.deadTurns.has(ev.turn_id)) break;
        state.activeTurnId = ev.turn_id;
        addAssistantDelta(ev.turn_id, ev.text);
        if (!state.playbackActive && !state.speechActive) setUiState("thinking");
        break;
      }
      case "audio": {
        if (ev.turn_id !== 0 && state.deadTurns.has(ev.turn_id)) break;
        if (ev.turn_id !== 0 && state.playbackTurnId !== null && ev.turn_id !== state.playbackTurnId && state.sources.size === 0) {
          state.playbackTurnId = ev.turn_id;
        }
        if (state.metrics.speechEndedAt != null && state.metrics.firstAudioMs == null) {
          state.metrics.firstAudioMs = now() - state.metrics.speechEndedAt;
        }
        playPcm(ev);
        break;
      }
      case "turn_cancelled": {
        if (ev.turn_id !== undefined && ev.turn_id !== null) state.deadTurns.add(ev.turn_id);
        if (ev.turn_id === state.playbackTurnId || (ev.turn_id === undefined && state.playbackActive)) stopAudio();
        if (state.currentAssistantTurn === ev.turn_id) {
          if (state.currentAssistantContent && state.currentAssistantContent.textContent.trim()) {
            const msg = state.currentAssistantContent.closest(".msg");
            if (msg && !msg.querySelector(".interrupted-tag")) {
              msg.classList.add("interrupted");
              msg.appendChild(el("div", "interrupted-tag", "已被你打断 · 还有什么要调整的？"));
            }
          }
          state.currentAssistantTurn = null;
          state.currentAssistantContent = null;
        }
        state.activeTurnId = null;
        if (!state.speechActive) {
          const caption = $("liveCaption");
          delete caption.dataset.active;
        }
        if (!state.speechActive && !state.playbackActive) setUiState(state.micOn ? "listening" : "idle");
        break;
      }
      case "tool_call": {
        const screenTools = ["get_screen", "mouse_move", "mouse_click", "mouse_drag", "mouse_scroll", "keyboard_type", "keyboard_press", "wait"];
        if (screenTools.includes(ev.name)) break; // shown as a concise note once the action is actually performed
        const names = {
          start_demo_task: "正在启动后台演示任务…",
          cancel_background_task: "正在取消后台任务…",
          list_background_tasks: "正在查看后台任务真实进度…",
        };
        addSystemNote(names[ev.name] || ("调用工具：" + ev.name));
        break;
      }
      case "screen_state": {
        const s = state.screen;
        s.available = !!ev.available;
        s.enabled = !!ev.enabled;
        s.allow_input = !!ev.allow_input;
        s.monitors = ev.monitors || [];
        s.active_monitor = ev.active_monitor || 1;
        if (!s.enabled) {
          s.width = 0;
          s.height = 0;
          $("screenPreview").classList.remove("has-shot");
          $("screenMarker").classList.remove("show");
        }
        renderScreenState();
        break;
      }
      case "screen_preview": {
        applyScreenPreview(ev);
        break;
      }
      case "screen_action": {
        const a = ev.arguments || {};
        if (ev.name === "mouse_click" && typeof a.x === "number" && typeof a.y === "number") {
          showScreenMarker(a.x, a.y);
          addSystemNote("AI 点击屏幕 (" + a.x + ", " + a.y + ")");
        } else if (ev.name === "mouse_move" && typeof a.x === "number" && typeof a.y === "number") {
          showScreenMarker(a.x, a.y);
        } else if (ev.name === "mouse_drag") {
          if (typeof a.to_x === "number" && typeof a.to_y === "number") showScreenMarker(a.to_x, a.to_y);
          addSystemNote("AI 从 (" + a.from_x + ", " + a.from_y + ") 拖动到 (" + a.to_x + ", " + a.to_y + ")");
        } else if (ev.name === "mouse_scroll") {
          addSystemNote("AI 在屏幕上向" + (a.direction === "up" ? "上" : "下") + "滚动");
        } else if (ev.name === "keyboard_type") {
          const preview = typeof a.text === "string" ? a.text.slice(0, 30) + (a.text.length > 30 ? "…" : "") : "";
          addSystemNote("AI 输入文字：" + preview);
        } else if (ev.name === "keyboard_press") {
          addSystemNote("AI 按键：" + (a.keys || ""));
        }
        break;
      }
      case "task_update": {
        if (ev.task) upsertTask(ev.task);
        break;
      }
      case "error": {
        console.error("server error", ev);
        addSystemNote("出错了：" + (ev.message || "未知错误"), "error");
        toast("出错了：" + (ev.message || "未知错误"), 3600);
        break;
      }
      case "listening": {
        if (!state.speechActive) setUiState(state.micOn ? "listening" : "idle");
        break;
      }
      case "toast": {
        if (ev.text) toast(ev.text);
        break;
      }
      case "reset_done": {
        toast("已开始新会话");
        break;
      }
      default: break;
    }
    refreshUiState();
  }

  function connectWs() {
    clearTimeout(state.retryTimer);
    const proto = location.protocol === "https:" ? "wss://" : "ws://";
    let ws;
    try { ws = new WebSocket(proto + location.host + "/ws"); }
    catch (e) { scheduleReconnect(); return; }
    ws.binaryType = "arraybuffer";
    state.ws = ws;
    ws.onopen = () => {
      state.wsReady = true;
      const badge = $("badgeConn");
      badge.textContent = "● 后端在线";
      badge.classList.add("ok");
    };
    ws.onmessage = (event) => {
      if (typeof event.data !== "string") return;
      let ev;
      try { ev = JSON.parse(event.data); } catch (_) { return; }
      handleServerEvent(ev);
    };
    ws.onerror = () => {};
    ws.onclose = () => {
      state.wsReady = false;
      state.ws = null;
      const badge = $("badgeConn");
      badge.textContent = "● 已断开，重连中…";
      badge.classList.remove("ok");
      if (state.micOn) stopMic();
      resetScreenUi();
      setUiState("idle");
      scheduleReconnect();
    };
  }
  function scheduleReconnect() {
    clearTimeout(state.retryTimer);
    state.retryTimer = setTimeout(connectWs, 1500);
  }

  // ------------------------------------------------------------------ waveform animation
  function drawWave() {
    const canvas = $("wave");
    if (!state.micOn && !state.playbackActive) {
      for (let i = 0; i < state.waveHistory.length; i++) state.waveHistory[i] *= 0.92;
    }
    if (canvas) {
      const ctx = canvas.getContext("2d");
      const w = canvas.width, h = canvas.height;
      ctx.clearRect(0, 0, w, h);
      const n = state.waveHistory.length;
      const bw = w / n;
      for (let i = 0; i < n; i++) {
        const v = Math.min(1, state.waveHistory[i] * 1.35);
        const bh = Math.max(2, v * (h - 4));
        ctx.fillStyle = state.speechActive
          ? "rgba(125, 227, 255, 0.95)"
          : state.playbackActive
            ? "rgba(110, 235, 180, 0.8)"
            : "rgba(105, 143, 200, 0.35)";
        const x = i * bw;
        ctx.fillRect(x + 1, (h - bh) / 2, Math.max(1, bw - 2), bh);
      }
    }
    requestAnimationFrame(drawWave);
  }

  // ------------------------------------------------------------------ wiring
  $("micBtn").onclick = async () => {
    if (state.micOn) stopMic(); else await startMic();
  };
  $("micSelect").onchange = async (e) => {
    state.selectedMicId = e.target.value || "default";
    try { localStorage.setItem("skydive.micId", state.selectedMicId); } catch (_) {}
    const selectedLabel = e.target.selectedOptions && e.target.selectedOptions[0] ? e.target.selectedOptions[0].textContent : state.selectedMicId;
    toast("已选择输入设备：" + selectedLabel);
    if (state.micOn) {
      stopMic();
      await startMic();
    }
  };
  const pttBtn = $("pttBtn");
  pttBtn.addEventListener("pointerdown", async (e) => {
    e.preventDefault();
    try { pttBtn.setPointerCapture(e.pointerId); } catch (_) {}
    await pttPress();
  });
  pttBtn.addEventListener("pointerup", (e) => { e.preventDefault(); pttRelease(); });
  pttBtn.addEventListener("pointercancel", () => pttRelease());
  pttBtn.addEventListener("lostpointercapture", () => { if (state.pttPressed || state.pttActive) pttRelease(); });
  pttBtn.addEventListener("contextmenu", (e) => e.preventDefault());
  $("stopBtn").onclick = interruptAssistant;
  $("shareBtn").onclick = () => {
    if (!state.wsReady) { toast("后端还在连接中，请稍等…"); return; }
    wsSend({ type: state.screen.enabled ? "screen_share_stop" : "screen_share_start" });
  };
  $("allowInput").onchange = (e) => {
    if (!state.wsReady) { toast("后端还在连接中，请稍等…"); e.target.checked = false; return; }
    wsSend({ type: "allow_input", value: !!e.target.checked });
  };
  $("composer").onsubmit = (e) => {
    e.preventDefault();
    const input = $("textInput");
    const text = input.value;
    input.value = "";
    sendUserText(text);
  };
  $("demoBtn").onclick = () => {
    sendUserText("启动一个 15 秒的演示任务。开始后你继续陪我聊天，我中途会打断你。");
  };
  $("resetBtn").onclick = resetConversation;
  bindSuggestions();
  if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
    navigator.mediaDevices.addEventListener("devicechange", () => { refreshMicDevices(); });
  }
  refreshMicDevices();
  renderScreenState();
  drawWave();
  connectWs();

  window.addEventListener("beforeunload", () => {
    try { state.micStream?.getTracks().forEach((t) => t.stop()); } catch (_) {}
  });
})();
