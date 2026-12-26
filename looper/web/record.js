"use strict";
// Record a loop with the phone's mic, in time with the looper.
//
// Record, tap a pad, then hold the button: the take starts at once, wherever the loop
// is, and wraps round to the front. The phone cuts out what was held and places it in
// the loop by the looper's clock. "earlier/later" moves the cut, and is remembered.
(() => {
  const RATE = 48000, MARGIN = 0.4;   // seconds kept either side, for moving the cut
  const EDGE = RATE * 3 / 1000;       // fade at each end of a take, so it does not click
  const SHORTEST = 0.25;              // seconds; a shorter hold is taken for a slip
  const el = id => document.getElementById(id);
  const say = text => el("recMsg").textContent = text;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let lag = Number(localStorage.getItem("recLag") ?? 0.05);   // how late the mic hears, seconds
  let take = null, busy = false, cancelled = false;
  // idle -> picking -> opening -> ready -> holding -> saving -> idle
  let phase = "idle", mic = null, lock = null, session = 0, released = null, pressedIn = "idle";

  const padName = i => "AB"[i >> 4] + (i % 16);

  if (!isSecureContext) {   // http: no mic here, so point at the https page
    const a = document.createElement("a");
    a.href = `https://${location.hostname}:8443/`;
    a.textContent = "To record, open the https page";
    a.style.color = "#ffb347";
    el("recMsg").append(a);
    // The certificate only covers its own name, which may not be the one in use here.
    fetch("/api/https").then(r => r.json()).then(({host}) => {
      if (host) a.href = `https://${host}:8443/`;
    });
  }

  const postJson = async (path, body) => {
    const r = await post(path, body);
    if (!r.ok) throw new Error((await r.json()).error);
  };

  // Where the looper is, as frames = offset + performance.now() * RATE / 1000.
  // The quickest round trip gives the best estimate.
  async function sync(best) {
    const t0 = performance.now();
    const c = await (await fetch("/api/clock")).json();
    const t1 = performance.now();
    if (!best || best.epoch !== c.epoch || t1 - t0 < best.rtt)
      best = {rtt: t1 - t0, epoch: c.epoch, offset: c.heard - (t0 + t1) / 2 * RATE / 1000};
    return {best, c};
  }

  async function openMic() {
    if (!navigator.mediaDevices?.getUserMedia)
      throw new Error("The mic needs https. Open this page on port 8443 (see the looper README).");
    const ctx = new AudioContext();   // made during the tap, or iOS keeps it silent
    const resumed = ctx.resume();
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia(
        {audio: {echoCancellation: false, noiseSuppression: false, autoGainControl: false}});
      await resumed;
      const code = `registerProcessor("tap", class extends AudioWorkletProcessor {
        process([input]) { if (input[0]) this.port.postMessage({frame: currentFrame, data: input[0].slice()}); return true; } });`;
      const url = URL.createObjectURL(new Blob([code], {type: "text/javascript"}));
      await ctx.audioWorklet.addModule(url);
      const node = new AudioWorkletNode(ctx, "tap"), chunks = [];
      const mic = {ctx, chunks, holding: false};
      node.port.onmessage = e => {
        chunks.push(e.data);
        // Waiting for the hold, only the last second or so is worth keeping.
        if (!mic.holding && chunks.length > 1000) chunks.splice(0, chunks.length - 400);
      };
      ctx.createMediaStreamSource(stream).connect(node);
      node.connect(ctx.destination);   // it outputs silence; unconnected nodes may not run
      mic.close = () => { stream.getTracks().forEach(t => t.stop()); ctx.close(); };
      return mic;
    } catch (e) {
      stream?.getTracks().forEach(t => t.stop());
      ctx.close();
      throw e;
    }
  }

  // From the press of the button to its release, or one whole loop.
  async function record() {
    const down = performance.now(), pad = target, bars = Number(el("recBars").value);
    const id = Math.random().toString(36).slice(2, 12).padEnd(10, "0");
    const click = el("recClick").checked;
    let best, c, fresh, up, seconds;
    const skews = [];                 // ctx.currentTime + skew = performance.now() in seconds
    const skew = () => skews.push(performance.now() / 1000 - mic.ctx.currentTime);
    try {
      await postJson("/api/arm", {id, pad, bars, click});
      ({best, c} = await sync());
      for (let n = 0; c.take?.id !== id; n++) {
        if (n > 50) throw new Error("The looper didn't start the take.");
        await sleep(20);
        ({best, c} = await sync(best));
      }
      fresh = c.take.fresh;
      const epoch = c.epoch;
      seconds = bars * c.bar_frames / RATE;
      skew();
      while (released === null && performance.now() < down + seconds * 1000) {
        ({best, c} = await sync(best));
        if (cancelled || c.epoch !== epoch || (c.take && c.take.id !== id)) throw new Error("Take cancelled.");
        skew();
        say("Recording… release to stop");
        await sleep(50);
      }
      up = Math.min(released ?? performance.now(), down + seconds * 1000);
    } finally {
      await post("/api/cancel");      // the looper turns the volume back up
    }
    if (cancelled) throw new Error("Take cancelled.");
    const held = (up - down) / 1000;
    if (held < SHORTEST) throw Object.assign(new Error("Hold the button while you sing."), {slip: true});
    phase = "saving";
    show();
    await sleep(up + (MARGIN + 0.1) * 1000 - performance.now());   // the mic runs behind
    skews.sort((a, b) => a - b);
    const rate = mic.ctx.sampleRate;
    const from = down / 1000 - skews[skews.length >> 1] - MARGIN;  // on the mic's clock
    const raw = new Float32Array(Math.ceil((held + 2 * MARGIN) * rate));
    for (const {frame, data} of mic.chunks) {
      const i = frame - Math.round(from * rate);
      if (i >= 0 && i + data.length <= raw.length) raw.set(data, i);
    }
    if (!raw.some(v => Math.abs(v) > 0.001)) throw new Error("The mic heard nothing.");
    const frames = Math.round(seconds * RATE);
    // Where in the loop the press landed. From silence with no click there is no beat
    // to have sung to, so the press itself is the front of the loop.
    const landed = fresh && !click ? 0 : Math.round(best.offset + down * RATE / 1000);
    return {id, pad, bars, frames, at: (landed % frames + frames) % frames,
            length: Math.min(frames, Math.round(held * RATE)), audio: await resample(raw, rate)};
  }

  async function resample(samples, rate) {
    if (rate === RATE) return samples;
    const off = new OfflineAudioContext(1, Math.ceil(samples.length * RATE / rate), RATE);
    const buffer = off.createBuffer(1, samples.length, rate);
    buffer.copyToChannel(samples, 0);
    const source = off.createBufferSource();
    source.buffer = buffer;
    source.connect(off.destination);
    source.start();
    return (await off.startRendering()).getChannelData(0);
  }

  // The loop is silent except for the take, which wraps past the end to the front.
  async function upload() {
    const first = Math.round((MARGIN + lag) * RATE);
    const pcm = new Int16Array(take.frames);
    for (let i = 0; i < take.length; i++) {
      const fade = Math.min(1, i / EDGE, (take.length - 1 - i) / EDGE);
      pcm[(take.at + i) % take.frames] = Math.max(-1, Math.min(1, take.audio[first + i] || 0)) * fade * 32767;
    }
    const r = await fetch(`/api/take?id=${take.id}&pad=${take.pad}&bars=${take.bars}`,
                          {method: "POST", headers: {"X-Jambox": "1"}, body: pcm});
    if (!r.ok) throw new Error((await r.json()).error);
  }

  // One thing at a time, with any failure shown under the button.
  async function run(job) {
    if (busy) return;
    busy = true;
    try { await job(); }
    catch (e) { say(e.message); }
    busy = false;
  }

  const button = el("recGo");

  function show() {
    button.textContent = {idle: "Record", picking: "Tap a pad…", opening: "Opening the mic…",
                          ready: `Hold to record on ${padName(target)}`, holding: "Recording",
                          saving: "Saving…"}[phase];
    button.classList.toggle("ready", phase === "ready");
    button.classList.toggle("on", phase === "holding");
    el("recCancel").hidden = phase === "idle" || phase === "saving";
    document.querySelector("main").classList.toggle("picking", phase !== "idle");
  }

  // Back to playing: the pads play again and the mic is let go.
  function leave() {
    session++;
    mic?.close();
    lock?.release();
    mic = lock = picker = target = null;
    phase = "idle";
    show();
  }

  // The mic is opened now, so that holding the button records at once.
  async function pick(pad) {
    if (phase === "holding" || phase === "saving") return;
    target = pad;
    if (phase !== "picking") return show();
    phase = "opening";
    show();
    const mine = session;
    try {
      const opened = await openMic();
      if (mine !== session) return opened.close();
      mic = opened;
      phase = "ready";
      show();
      say("Hold the button and sing. Tap another pad to change the target.");
      const held = await navigator.wakeLock?.request("screen").catch(() => null);
      if (mine === session) lock = held;
      else held?.release();
    } catch (e) {
      if (mine !== session) return;
      leave();
      say(e.message);
    }
  }

  function hold() {
    if (phase !== "ready" || busy) return;
    phase = "holding";
    released = null;
    cancelled = false;
    mic.holding = true;
    el("recAfter").hidden = true;
    show();
    run(async () => {
      try {
        const next = await record();
        take = next;
        await upload();
        leave();
        el("recAfter").hidden = false;
        say(`Saved to pad ${padName(take.pad)}. Press it to listen.`);
      } catch (e) {
        if (e.slip && mic) {          // still aimed at the same pad
          mic.holding = false;
          phase = "ready";
          show();
        } else leave();
        throw e;
      }
    });
  }

  const release = () => { if (phase === "holding") released ??= performance.now(); };

  button.onpointerdown = e => {
    pressedIn = phase;
    if (e.button !== 0 || phase !== "ready") return;
    button.setPointerCapture(e.pointerId);
    hold();
  };
  button.onpointerup = button.onpointercancel = button.onlostpointercapture = release;
  button.oncontextmenu = e => e.preventDefault();   // a long press is a hold, not a menu
  button.onkeydown = e => {
    if ((e.key !== " " && e.key !== "Enter") || phase === "idle") return;
    e.preventDefault();
    if (!e.repeat) hold();
  };
  button.onkeyup = e => {
    if (e.key !== " " && e.key !== "Enter") return;
    if (phase !== "idle") e.preventDefault();
    release();
  };
  button.onclick = e => {
    // The click that ends a hold must not start choosing again.
    if (phase !== "idle" || (e.detail && pressedIn !== "idle")) return;
    phase = "picking";
    picker = pick;
    show();
    say("Tap the pad to record onto.");
  };
  el("recCancel").onclick = () => {
    if (phase === "holding") { cancelled = true; released ??= performance.now(); return; }
    leave();
    say("");
  };
  addEventListener("keydown", e => {
    if (e.key === "Escape" && phase !== "idle" && phase !== "saving") el("recCancel").click();
  });
  addEventListener("blur", release);
  document.addEventListener("visibilitychange", () => { if (document.hidden) release(); });

  const nudge = by => run(async () => {
    const next = Math.max(-MARGIN, Math.min(MARGIN, lag + by));
    lag = Math.round(next * 100) / 100;
    localStorage.setItem("recLag", lag);
    await upload();
    say(`Timing correction ${Math.round(lag * 1000)} ms (remembered on this phone).`);
  });
  // If the loop plays late, cut from later in the recording, which moves the sound earlier.
  el("recEarlier").onclick = () => nudge(0.01);
  el("recLater").onclick = () => nudge(-0.01);

  el("recUndo").onclick = () => run(async () => {
    await postJson("/api/revert", {id: take.id});
    el("recAfter").hidden = true;
    say("Put back.");
  });
})();
