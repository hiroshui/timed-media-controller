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
let playlists = {};
let playlistsFetched = -Infinity;
let draftDirty = false;
let backupPending = false;
const roundSlot = byId("round-slot");
const backupInput = byId("round-import-file");
let audioPending = false;
let selectedAudio = "";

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
  return `${status?.round_number}:${status?.song_number}:${status?.track?.id}`;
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
  byId("round-info").hidden = !status.round_name;
  setText("round-info", status.round_name
    ? `Round ${status.round_number} · ${status.round_name} · ${status.winning_pattern}` : "");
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
  renderPlaylistButtons();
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
    const round = entry.round_name ? `Round ${entry.round_number} · ${entry.round_name} · ` : "";
    status.textContent = `${round}${time} · ${entry.played_seconds.toFixed(1)} s · ${outcome}`;
    info.append(status);
  }
  row.append(number, info);
  return row;
}

function renderPlaylistButtons() {
  const saved = playlists[roundSlot.value];
  const active = ["playing", "paused", "gap", "transitioning"].includes(status?.state);
  byId("round-start").disabled = !saved?.first_track || active || commandPending;
  byId("round-open").disabled = !saved || active || commandPending;
  byId("round-current").disabled = !saved || active || commandPending;
  byId("round-delete").disabled = !saved || commandPending || backupPending;
  byId("round-save").disabled = commandPending || backupPending;
  byId("round-import").disabled = backupPending || commandPending;
  byId("round-export").disabled = backupPending || commandPending;
  const help = active ? "Stop the current session before starting a playlist round."
    : saved?.first_track ? "" : saved
    ? "Open the playlist on the Mac, or save its first song link for one-click starts."
    : "Add a playlist to this slot to prepare a round.";
  setText("round-help", help);
  byId("round-help").hidden = !help;
}

function renderPlaylists() {
  const selected = roundSlot.value || "1";
  const options = [];
  for (let slot = 1; slot <= 12; slot += 1) {
    const option = document.createElement("option");
    option.value = slot;
    option.textContent = `${slot} · ${playlists[slot]?.name || "Empty slot"}`;
    options.push(option);
  }
  roundSlot.replaceChildren(...options);
  roundSlot.value = selected;
  if (!draftDirty) {
    const saved = playlists[selected];
    byId("round-name").value = saved?.name || "";
    byId("round-playlist").value = saved?.playlist || "";
    byId("round-first").value = saved?.first_track || "";
    byId("round-pattern").value = saved?.pattern || "One line";
    byId("round-shuffle").checked = saved?.shuffle || false;
  }
  renderPlaylistButtons();
}

function roundFeedback(message) {
  setText("round-feedback", message);
  byId("round-feedback").hidden = !message;
}

async function playlistAction(action) {
  if (commandPending) return;
  if (backupPending && ["save", "delete"].includes(action)) return;
  const slot = roundSlot.value;
  const path = `/api/playlists/${slot}`;
  if (action === "delete" && !window.confirm("Remove this saved playlist? Played songs remain in history.")) return;
  commandError = "";
  commandPending = true;
  roundFeedback("");
  renderPlaylistButtons();
  buttons.forEach((button) => { button.disabled = true; });
  try {
    if (action === "save") {
      playlists[slot] = await api(path, "PUT", {
        name: byId("round-name").value,
        playlist: byId("round-playlist").value,
        first_track: byId("round-first").value,
        pattern: byId("round-pattern").value,
        shuffle: byId("round-shuffle").checked,
      });
      draftDirty = false;
      renderPlaylists();
      byId("round-editor").open = false;
      roundFeedback("Playlist saved. It is available on other connected devices.");
    } else if (action === "delete") {
      await api(path, "DELETE");
      delete playlists[slot];
      draftDirty = false;
      renderPlaylists();
    } else if (action === "open") {
      await api(`${path}/open`, "POST");
      roundFeedback("Playlist sent to Spotify on the Mac. Select a song there, then choose Use current song.");
    } else {
      render(await api(`${path}/${action}`, "POST", currentConfig()));
      byId("round-editor").open = false;
      roundFeedback("Round started with a fresh song counter.");
    }
  } catch (error) {
    roundFeedback(error.message);
  } finally {
    commandPending = false;
    if (status) render(status);
    void refresh();
  }
}

function downloadBackup(backup) {
  const file = new Blob([JSON.stringify(backup, null, 2) + "\n"], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download = "timed-media-playlists.json";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}

async function transferBackup(file) {
  if (commandPending || backupPending) return;
  backupPending = true;
  roundFeedback("");
  renderPlaylistButtons();
  try {
    if (!file) {
      downloadBackup(await api("/api/playlists/export"));
      roundFeedback("Playlist backup downloaded.");
      return;
    }
    if (file.size > 64 * 1024) throw new Error("The playlist backup is too large. Choose a JSON file under 64 KB.");
    let backup;
    try {
      backup = JSON.parse(await file.text());
    } catch {
      throw new Error("The file could not be read as JSON.");
    }
    if (backup?.version !== 1 || !backup.playlists || typeof backup.playlists !== "object" ||
        Array.isArray(backup.playlists)) {
      throw new Error("Choose a version 1 playlist backup exported by Timed Media Controller.");
    }
    const count = Object.keys(backup.playlists).length;
    const description = count === 0 ? "This backup is empty. Importing it will clear all saved slots."
      : `This backup contains ${count === 1 ? "1 playlist" : `${count} playlists`} and will replace all saved slots.`;
    const draft = draftDirty ? "\nUnsaved edits in this tab will be discarded." : "";
    if (!window.confirm(`${description}${draft}\n\nImport this backup?`)) return;
    playlists = await api("/api/playlists", "PUT", backup);
    playlistsFetched = performance.now();
    draftDirty = false;
    renderPlaylists();
    roundFeedback("Playlist backup imported and shared with connected devices.");
  } catch (error) {
    roundFeedback(error.message);
  } finally {
    backupPending = false;
    renderPlaylistButtons();
  }
}

async function refreshAudio(selectDevice = false) {
  if (audioPending) return;
  const menu = byId("audio-device");
  audioPending = true;
  byId("audio-apply").disabled = true;
  byId("audio-refresh").disabled = true;
  menu.disabled = true;
  try {
    const result = selectDevice
      ? await api("/api/audio", "PUT", { device: Number(menu.value) })
      : await api("/api/audio");
    const choices = result.devices.map((device) => {
      const option = document.createElement("option");
      option.value = device.id;
      option.textContent = device.name;
      return option;
    });
    if (!choices.length) {
      const option = document.createElement("option");
      option.textContent = "No Mac outputs found";
      option.value = "";
      choices.push(option);
    }
    menu.replaceChildren(...choices);
    const current = result.devices.find((device) => device.id === result.selected);
    selectedAudio = current ? String(current.id) : "";
    if (current) menu.value = selectedAudio;
    setText("audio-feedback", current ? `Using ${current.name} on the Mac.` : "Connect a speaker to the Mac, then refresh.");
  } catch (error) {
    setText("audio-feedback", error.message);
  } finally {
    audioPending = false;
    menu.disabled = !menu.value;
    byId("audio-refresh").disabled = false;
    byId("audio-apply").disabled = !menu.value || menu.value === selectedAudio;
  }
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
    if (!backupPending && performance.now() - playlistsFetched > 2000) {
      const saved = await api("/api/playlists");
      if (commandPending) return;
      if (!backupPending) {
        playlistsFetched = performance.now();
        if (!roundSlot.options.length || JSON.stringify(saved) !== JSON.stringify(playlists)) {
          playlists = saved;
          renderPlaylists();
        }
      }
    }
    const nextHistoryKey = `${status.history_count}:${status.state}:${status.round_number}`;
    if (historyKey !== nextHistoryKey) {
      const rows = (await api("/api/history")).slice().reverse();
      if (commandPending) return;
      const currentRows = rows.filter((row) => row.round_number === status.round_number);
      byId("recent").replaceChildren(...currentRows.slice(0, 5).map((row) => historyRow(row, false)));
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
roundSlot.addEventListener("change", () => {
  draftDirty = false;
  roundFeedback("");
  renderPlaylists();
  byId("round-editor").open = !playlists[roundSlot.value];
});
byId("round-form").addEventListener("input", () => { draftDirty = true; });
byId("round-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void playlistAction("save");
});
byId("round-export").addEventListener("click", () => void transferBackup());
byId("round-import").addEventListener("click", () => backupInput.click());
backupInput.addEventListener("change", () => {
  const [file] = backupInput.files;
  backupInput.value = "";
  if (file) void transferBackup(file);
});
byId("audio-panel").addEventListener("toggle", () => {
  if (byId("audio-panel").open) void refreshAudio();
});
byId("audio-refresh").addEventListener("click", () => void refreshAudio());
byId("audio-apply").addEventListener("click", () => void refreshAudio(true));
byId("audio-device").addEventListener("change", (event) => {
  byId("audio-apply").disabled = audioPending || event.target.value === selectedAudio;
});
for (const [id, action] of Object.entries({
  "round-start": "start", "round-open": "open", "round-current": "use-current", "round-delete": "delete",
})) {
  byId(id).addEventListener("click", () => void playlistAction(action));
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
