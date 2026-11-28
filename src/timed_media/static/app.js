"use strict";

const byId = (id) => document.getElementById(id);
const buttons = Array.from(document.querySelectorAll("[data-action]"));
let token = "";
try {
  token = sessionStorage.getItem("timed-media-token") || "";
  byId("privacy").checked = sessionStorage.getItem("timed-media-audience") === "on";
} catch {}
let status;
let fetchedAt = 0;
let historyKey = "";
let configKey = "";
let requestPending = false;
let commandPending = false;
let waitingForToken = false;
let commandError = "";
let connectionError = "";
let revealKey = "";

function setText(id, value) {
  const element = byId(id);
  if (element.textContent !== value) element.textContent = value;
}

function showError() {
  const message = connectionError || commandError || status?.last_error;
  byId("error").hidden = !message;
  byId("error").textContent = message || "";
}

async function api(path, method = "GET", data) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (method !== "GET") headers["X-Timed-Media-Control"] = "1";
  if (data !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method, headers, cache: "no-store",
    body: data === undefined ? undefined : JSON.stringify(data),
    signal: AbortSignal.timeout(25000),
  });
  if (response.status === 401) {
    waitingForToken = true;
    byId("login").hidden = false;
    byId("dashboard").hidden = true;
    setText("connection", "Access token required");
    delete byId("connection").dataset.ready;
    throw new Error("Enter the access token shown on the Mac.");
  }
  if (response.status === 204) return;
  const result = await response.json();
  if (!response.ok) {
    throw new Error(Array.isArray(result.detail)
      ? result.detail.map((error) => `${error.loc.at(-1)}: ${error.msg}`).join(" · ")
      : result.detail || "Request failed.");
  }
  return result;
}

function setPreset(id, value) {
  const select = byId(id);
  select.value = String(value);
  if (select.selectedIndex === -1) select.value = "custom";
  byId(`${id}-value`).value = value;
}

function showSettingsFields() {
  for (const id of ["duration", "gap"]) {
    byId(`${id}-custom`).hidden = byId(id).value !== "custom";
  }
  byId("offset-field").hidden = byId("start-mode").value !== "offset";
}

function currentConfig() {
  const readPreset = (id) => byId(id).value === "custom"
    ? byId(`${id}-value`).valueAsNumber : Number(byId(id).value);
  for (const id of ["duration", "gap", "offset"]) {
    const input = id === "offset" ? byId(id) : byId(`${id}-value`);
    if (!input.parentElement.hidden && (!Number.isFinite(input.valueAsNumber) || !input.reportValidity())) {
      throw new Error("Enter a valid number of seconds.");
    }
  }
  const mode = byId("start-mode").value;
  return {
    duration: readPreset("duration"), gap: readPreset("gap"),
    start_mode: mode,
    offset: mode === "offset" ? byId("offset").valueAsNumber : (status?.config.offset ?? 30),
  };
}

function drawClock() {
  if (!status) return;
  const gap = status.state === "gap" || status.gap_remaining > 0;
  const running = status.state === "playing" || status.state === "gap";
  const ready = ["idle", "stopped", "error"].includes(status.state);
  const elapsed = running ? (performance.now() - fetchedAt) / 1000 : 0;
  const pendingDuration = byId("duration").value === "custom"
    ? byId("duration-value").valueAsNumber : Number(byId("duration").value);
  const validDuration = Number.isInteger(pendingDuration) && pendingDuration >= 1 && pendingDuration <= 3600;
  const remaining = ready ? (validDuration ? pendingDuration : status.config.duration)
    : Math.max(0, (gap ? status.gap_remaining : status.playback_remaining) - elapsed);
  const max = gap ? status.config.gap : status.config.duration;
  const seconds = Math.ceil(remaining);
  setText("countdown", `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`);
  setText("timer-label", ready ? "Song duration" : gap ? "Next song in" : "Song time remaining");
  byId("progress").max = max || 1;
  byId("progress").value = running || status.state === "paused" ? max - remaining : 0;
}

function trackKey() {
  return `${status?.song_number}:${status?.track?.id}`;
}

function showMetadata() {
  const privacy = byId("privacy").checked;
  const concealed = privacy && revealKey !== trackKey();
  byId("history-panel").hidden = privacy;
  byId("reveal").hidden = !privacy || !status?.track;
  byId("reveal").textContent = concealed ? "Reveal song" : "Hide song";
  byId("title").textContent = status?.track ? (concealed ? "Song hidden" : status.track.title)
    : "Select a playlist in the player";
  byId("artist").textContent = concealed ? "" : status?.track?.artist || "";
}

function render(value) {
  status = value;
  fetchedAt = performance.now();
  const { state, player_available, song_number, config } = status;
  const active = ["playing", "paused", "gap", "transitioning"].includes(state);
  const labels = { idle: "Ready", gap: "Between songs", error: "Playback error", transitioning: "Changing song" };
  const pauseLabel = { bingo: "Bingo pause", spotify: "Paused in player" };
  setText("state", pauseLabel[status.pause_reason] || labels[state] || state[0].toUpperCase() + state.slice(1));
  byId("state").dataset.state = status.pause_reason === "bingo" ? "bingo" : state;
  if (!connectionError) {
    setText("connection", player_available ? "Player connected" : "Player unavailable");
    byId("connection").dataset.ready = String(player_available);
  }
  setText("song", song_number ? `Song ${song_number}` : "No session");
  byId("settings").disabled = active || commandPending;
  byId("start").hidden = active;
  byId("pause").hidden = !["playing", "gap"].includes(state);
  byId("resume").hidden = state !== "paused";
  byId("start").disabled = commandPending;
  byId("stop").disabled = commandPending || (!active && state !== "error");
  for (const id of ["previous", "restart", "next", "bingo", "pause", "resume"]) {
    byId(id).disabled = !active || commandPending || state === "transitioning";
  }
  byId("clear").disabled = active || commandPending || status.history_count === 0;
  const nextConfigKey = JSON.stringify(config);
  if (nextConfigKey !== configKey) {
    configKey = nextConfigKey;
    setPreset("duration", config.duration);
    setPreset("gap", config.gap);
    byId("start-mode").value = config.start_mode;
    byId("offset").value = config.offset;
    showSettingsFields();
  }
  showMetadata();
  showError();
  drawClock();
}

function historyRow(entry, full) {
  const row = document.createElement("li");
  const number = document.createElement("span");
  number.className = "track-number";
  number.textContent = entry.number;
  const info = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = entry.track.title;
  info.append(title);
  const details = document.createElement("span");
  const time = new Date(entry.started_at).toLocaleTimeString();
  details.textContent = entry.track.artist;
  info.append(details);
  if (full) {
    const status = document.createElement("span");
    const outcome = entry.outcome[0].toUpperCase() + entry.outcome.slice(1);
    status.textContent = `${time} · ${entry.played_seconds.toFixed(1)} s · ${outcome}`;
    info.append(status);
  }
  row.append(number, info);
  return row;
}

async function refresh() {
  if (requestPending || commandPending || waitingForToken) return;
  requestPending = true;
  try {
    const value = await api("/api/status");
    if (commandPending) return;
    byId("login").hidden = true;
    byId("dashboard").hidden = false;
    connectionError = "";
    render(value);
    const nextHistoryKey = `${status.history_count}:${status.state}`;
    if (historyKey !== nextHistoryKey) {
      const rows = (await api("/api/history")).slice().reverse();
      if (commandPending) return;
      byId("recent").replaceChildren(...rows.slice(0, 5).map((row) => historyRow(row, false)));
      byId("history").replaceChildren(...rows.map((row) => historyRow(row, true)));
      byId("history-empty").hidden = rows.length > 0;
      byId("full-history").hidden = rows.length === 0;
      historyKey = nextHistoryKey;
    }
  } catch (error) {
    if (!waitingForToken) {
      setText("connection", "Browser disconnected");
      delete byId("connection").dataset.ready;
    }
    connectionError = error.message;
    showError();
  } finally {
    requestPending = false;
  }
}

for (const button of buttons) {
  button.addEventListener("click", async (event) => {
    if (commandPending) return;
    const path = button.dataset.action;
    if (button.id === "clear" && !window.confirm("Clear the full playback history?")) return;
    commandError = "";
    commandPending = true;
    const viaKeyboard = event.detail === 0;
    buttons.forEach((control) => { control.disabled = true; });
    try {
      const next = await api(path, "POST", button.id === "start" ? currentConfig() : undefined);
      if (next) render(next);
    } catch (error) {
      commandError = error.message;
    } finally {
      commandPending = false;
      if (status) render(status);
      if (viaKeyboard && button.hidden) {
        const visible = ["start", "pause", "resume"].map(byId).find((item) => !item.hidden);
        visible?.focus();
      }
      showError();
      void refresh();
    }
  });
}

for (const id of ["duration", "gap", "start-mode"]) {
  byId(id).addEventListener("change", showSettingsFields);
}
byId("login").addEventListener("submit", (event) => {
  event.preventDefault();
  token = byId("token").value.trim();
  byId("token").value = "";
  try { sessionStorage.setItem("timed-media-token", token); } catch {}
  waitingForToken = false;
  void refresh();
});
byId("privacy").addEventListener("change", () => {
  revealKey = "";
  try {
    sessionStorage.setItem("timed-media-audience", byId("privacy").checked ? "on" : "off");
  } catch {}
  showMetadata();
});
byId("reveal").addEventListener("click", () => {
  revealKey = revealKey === trackKey() ? "" : trackKey();
  showMetadata();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) void refresh();
});
setInterval(refresh, 650);
setInterval(drawClock, 150);
void refresh();
