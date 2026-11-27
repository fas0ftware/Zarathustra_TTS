// Zarathustra Web. Script text and titles are inserted with textContent only.
"use strict";

const form = $("#form");
let voices = [];
let playing = null; // { id, audio, cues, node }

const fmtTime = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const signed = (v, unit) => `${v >= 0 ? "+" : ""}${v}${unit}`;

function settings() {
  const f = new FormData(form);
  return {
    title: f.get("title").trim(), text: f.get("text"), voice: f.get("voice"),
    rate: signed(Number(f.get("rate")), "%"), pitch: signed(Number(f.get("pitch")), "Hz"),
    volume: signed(Number(f.get("volume")), "%"), srt: f.has("srt"),
  };
}

function updateCounter() {
  const words = form.elements.text.value.trim().split(/\s+/).filter(Boolean).length;
  const rate = 1 + Number(form.elements.rate.value) / 100;
  const minutes = words / (150 * rate);
  $("#counter").textContent = `${words} words · about ${minutes < 1 ? `${Math.max(1, Math.round(minutes * 60))} s` : `${minutes.toFixed(1)} min`} of audio`;
}
form.elements.text.addEventListener("input", updateCounter);
for (const name of ["rate", "pitch", "volume"]) {
  form.elements[name].addEventListener("input", () => {
    $(`#${name}-out`).textContent = signed(Number(form.elements[name].value), name === "pitch" ? "Hz" : "%");
    updateCounter();
  });
}

// ---------- voices ----------
async function loadVoices() {
  try {
    const data = await api("/api/voices");
    voices = data.voices;
    const locales = [...new Map(voices.map((v) => [v.locale, v.language])).entries()].sort((a, b) => a[1].localeCompare(b[1]));
    $("#locale").replaceChildren(...locales.map(([code, name]) => el("option", { value: code }, `${name} (${code})`)));
    const preferred = localStorage.getItem("voice") || data.default;
    const initial = voices.find((v) => v.name === preferred) || voices[0];
    $("#locale").value = initial.locale;
    fillVoices(initial.name);
  } catch (error) {
    showError(error.message);
  }
}
function fillVoices(selected) {
  const list = voices.filter((v) => v.locale === $("#locale").value);
  $("#voice").replaceChildren(...list.map((v) => el("option", { value: v.name }, `${v.name.split("-").slice(2).join("-").replace("Neural", "")} · ${v.gender}`)));
  if (selected && list.some((v) => v.name === selected)) $("#voice").value = selected;
  showTraits();
}
function showTraits() {
  const v = voices.find((x) => x.name === $("#voice").value);
  $("#traits").textContent = v ? `${v.name}${v.traits ? ` · ${v.traits}` : ""}` : "";
}
$("#locale").addEventListener("change", () => fillVoices());
$("#voice").addEventListener("change", () => { showTraits(); try { localStorage.setItem("voice", $("#voice").value); } catch {} });

// ---------- generate ----------
function showError(text) { const e = $("#error"); e.textContent = text; e.hidden = !text; }

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = settings();
  showError("");
  if (!body.text.trim()) return showError("Write or paste a script first.");
  const go = $("#go");
  go.disabled = true;
  go.textContent = "Generating…";
  try {
    const item = await api("/api/generate", body);
    toast(`Ready: ${fmtTime(item.seconds)} of audio in ${item.took} s`);
    await loadLibrary(item.id);
  } catch (error) {
    showError(error.message);
  } finally {
    go.disabled = false;
    go.textContent = "Generate narration";
  }
});

// ---------- library ----------
async function loadLibrary(openId) {
  const { items, version } = await api("/api/library");
  $("#version").textContent = `v${version}`;
  const list = $("#library");
  if (!items.length) {
    list.replaceChildren(el("div", { class: "empty" }, el("p", {}, "No narrations yet."), el("p", { class: "muted" }, "Write a script on the left and press Generate.")));
    return;
  }
  list.replaceChildren(...items.map((item, i) => card(item, item.id === openId || (!openId && i === 0))));
  const first = list.querySelector(".item--open");
  if (first && first.dataset.srt === "1") loadCues(first.dataset.id, first);
}

function card(item, open) {
  const created = new Date(item.created);
  const node = el("article", { class: `item${open ? " item--open" : ""}`, "data-id": item.id, "data-srt": item.srt ? "1" : "0" },
    el("div", { class: "item__head" },
      el("button", { class: "play", type: "button", "aria-label": `Play ${item.title}`, onclick: () => play(item, node) }, "▶"),
      el("div", { class: "item__title" },
        el("h3", {}, item.title),
        el("p", { class: "note" }, `${item.voice} · ${item.rate} · ${item.words} words · ${created.toLocaleDateString()} ${created.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`)),
      el("span", { class: "duration mono" }, fmtTime(item.seconds))),
    el("div", { class: "progress" }, el("span")),
    el("div", { class: "item__body" },
      el("div", { class: "cues", "aria-live": "off" }, el("p", { class: "excerpt" }, item.excerpt + (item.chars > 280 ? "…" : ""))),
      el("div", { class: "actions" },
        el("a", { class: "btn btn--small", href: `/api/files/${item.id}.mp3`, download: "" }, "Download mp3"),
        item.srt ? el("a", { class: "btn btn--small", href: `/api/files/${item.id}.srt`, download: "" }, "Download .srt") : null,
        el("button", { class: "btn btn--small btn--ghost", type: "button", onclick: () => remove(item) }, "Delete"))));
  node.querySelector(".item__head").addEventListener("click", (event) => {
    if (event.target.closest(".play")) return;
    node.classList.toggle("item--open");
    if (node.classList.contains("item--open") && item.srt) loadCues(item.id, node);
  });
  return node;
}

async function loadCues(id, node) {
  if (node.dataset.loaded) return node._cues;
  try {
    const cues = await api(`/api/cues/${id}`);
    node.dataset.loaded = "1";
    node._cues = cues;
    if (cues.length) {
      node.querySelector(".cues").replaceChildren(...cues.map((c, i) =>
        el("p", { class: "cue", "data-i": i }, el("span", { class: "cue__time mono" }, fmtTime(c.start)), el("span", {}, c.text))));
    }
    return cues;
  } catch { return []; }
}

async function play(item, node) {
  if (playing && playing.id === item.id) {
    if (playing.audio.paused) playing.audio.play(); else playing.audio.pause();
    return;
  }
  if (playing) { playing.audio.pause(); playing.node.classList.remove("item--playing"); }
  node.classList.add("item--open", "item--playing");
  const cues = item.srt ? await loadCues(item.id, node) : [];
  // fetched as a blob so seeking works without HTTP range support
  let blob;
  try {
    const response = await fetch(`/api/files/${item.id}.mp3`);
    if (!response.ok) throw new Error(`the audio file could not be loaded (HTTP ${response.status})`);
    blob = await response.blob();
  } catch (error) {
    node.classList.remove("item--playing");
    toast(error.message.startsWith("the audio") ? error.message : "The audio file could not be loaded: is Zarathustra still running?");
    return;
  }
  const audio = new Audio(URL.createObjectURL(blob));
  playing = { id: item.id, audio, cues, node };
  const button = node.querySelector(".play");
  const bar = node.querySelector(".progress span");
  audio.addEventListener("play", () => { button.textContent = "❚❚"; });
  audio.addEventListener("pause", () => { button.textContent = "▶"; });
  audio.addEventListener("ended", () => { button.textContent = "▶"; node.classList.remove("item--playing"); });
  audio.addEventListener("timeupdate", () => {
    bar.style.width = `${(audio.currentTime / (audio.duration || item.seconds)) * 100}%`;
    const i = cues.findIndex((c) => audio.currentTime >= c.start && audio.currentTime < c.end);
    node.querySelectorAll(".cue--now").forEach((n) => n.classList.remove("cue--now"));
    const now = i >= 0 ? node.querySelector(`.cue[data-i="${i}"]`) : null;
    if (now) { now.classList.add("cue--now"); now.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
  });
  node.querySelector(".progress").onclick = (event) => {
    const rect = event.currentTarget.getBoundingClientRect();
    audio.currentTime = ((event.clientX - rect.left) / rect.width) * (audio.duration || item.seconds);
  };
  audio.play();
}

async function remove(item) {
  if (!confirm(`Delete "${item.title}" and its files?`)) return;
  if (playing && playing.id === item.id) { playing.audio.pause(); playing = null; }
  try { await api("/api/library/delete", { id: item.id }); loadLibrary(); } catch (error) { toast(error.message); }
}

updateCounter();
loadVoices();
loadLibrary();
