"use strict";
// Record a loop with the phone's mic, in time with the looper.
//
// The looper counts in and keeps the time; the phone records around the take and cuts
// out the exact bars. "earlier/later" moves the cut, and the phone remembers it.
(() => {
  const RATE = 48000, MARGIN = 0.4;   // seconds kept either side, for moving the cut
  const el = id => document.getElementById(id);
  const say = text => el("recMsg").textContent = text;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let lag = Number(localStorage.getItem("recLag") ?? 0.05);   // how late the mic hears, seconds
  let take = null, busy = false, cancelled = false;

  const padName = i => "AB"[i >> 4] + (i % 16);
  for (let i = 0; i < 32; i++) el("recPad").add(new Option(padName(i), i));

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
      node.port.onmessage = e => chunks.push(e.data);
      ctx.createMediaStreamSource(stream).connect(node);
      node.connect(ctx.destination);   // it outputs silence; unconnected nodes may not run
      return {ctx, chunks, close: () => { stream.getTracks().forEach(t => t.stop()); ctx.close(); }};
    } catch (e) {
      stream?.getTracks().forEach(t => t.stop());
      ctx.close();
      throw e;
    }
  }

  async function record() {
    const pad = Number(el("recPad").value), bars = Number(el("recBars").value);
    const id = Math.random().toString(36).slice(2, 12).padEnd(10, "0");
    el("recAfter").hidden = true;
    const mic = await openMic();
    let lock;
    try {
      lock = await navigator.wakeLock?.request("screen").catch(() => null);
      await postJson("/api/arm", {id, pad, bars, click: el("recClick").checked});
      let {best, c} = await sync();
      for (let n = 0; c.take?.id !== id; n++) {
        if (n > 20) throw new Error("The looper didn't start the take.");
        await sleep(50);
        ({best, c} = await sync(best));
      }
      const {start, end} = c.take, epoch = c.epoch;
      const at = frame => (frame - best.offset) / RATE;           // seconds on performance.now()
      // ctx.currentTime + skew = performance.now() in seconds
      const skews = [];
      while (performance.now() / 1000 < at(end) + lag + MARGIN) {
        ({best, c} = await sync(best));
        if (cancelled || c.epoch !== epoch || (c.take && c.take.id !== id) || (!c.take && c.heard < end - RATE))
          throw new Error("Take cancelled.");
        skews.push(performance.now() / 1000 - mic.ctx.currentTime);
        const left = at(start) - performance.now() / 1000;
        say(left > 0 ? `Count-in… ${left.toFixed(1)} s` : "Recording");
        await sleep(100);
      }
      skews.sort((a, b) => a - b);
      const rate = mic.ctx.sampleRate;
      const from = at(start) - skews[skews.length >> 1] - MARGIN;  // on the mic's clock
      const seconds = bars * c.bar_frames / RATE;
      const raw = new Float32Array(Math.ceil((seconds + 2 * MARGIN + 0.5) * rate));
      for (const {frame, data} of mic.chunks) {
        const i = frame - Math.round(from * rate);
        if (i >= 0 && i + data.length <= raw.length) raw.set(data, i);
      }
      if (!raw.some(v => Math.abs(v) > 0.001)) throw new Error("The mic heard nothing.");
      return {id, pad, bars, seconds, audio: await resample(raw, rate)};
    } finally {
      mic.close();
      lock?.release();
    }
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

  async function upload() {
    const frames = Math.round(take.seconds * RATE), first = Math.round((MARGIN + lag) * RATE);
    const pcm = new Int16Array(frames);
    for (let i = 0; i < frames; i++)
      pcm[i] = Math.max(-1, Math.min(1, take.audio[first + i] || 0)) * 32767;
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

  el("recGo").onclick = () => {
    if (busy) { cancelled = true; post("/api/cancel"); return; }
    run(async () => {
      cancelled = false;
      el("recGo").textContent = "Cancel";
      el("recGo").classList.add("on");
      try {
        take = null;
        take = await record();
        await upload();
        el("recAfter").hidden = false;
        say(`Saved to pad ${padName(take.pad)}. Press it to listen.`);
      } finally {
        el("recGo").textContent = "Record";
        el("recGo").classList.remove("on");
      }
    });
  };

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
