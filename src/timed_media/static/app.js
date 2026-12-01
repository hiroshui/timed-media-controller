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
let settingsDirty = false;
let settingsSlot = "";
let requestPending = false;
let commandPending = false;
let waitingForPin = false;
let commandError = "";
let connectionError = "";
let revealKey = "";
let playlists = {};
let playlistsFetched = -Infinity;
let draftDirty = false;
let totalDirty = false;
let backupPending = false;
const roundSlot = byId("round-slot");
const backupInput = byId("round-import-file");
let audioPending = false;
let selectedAudio = "";
let eventSettings;
let eventDirty = false;
let eventPending = false;
let preflightPending = false;
let trackTestPending = false;
let pairingAddresses = [];
let tvPinRequest = 0;
let tvPairFlow = null;
const tvApprovalPath = "/api/tv-pair/approve";

function setText(id, value) {
  const element = byId(id);
  if (element.textContent !== value) element.textContent = value;
}

function showError() {
  const message = !waitingForPin && !tvPairFlow && (connectionError || commandError || status?.last_error);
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
  if (response.status === 401 && path !== tvApprovalPath && path !== "/api/auth/host") {
    hideTvPin();
    waitingForPin = true;
    setText("connection", "Host PIN required");
    delete byId("connection").dataset.ready;
    renderHostAccess();
  }
  if (response.status === 204) return;
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(Array.isArray(result.detail)
      ? result.detail.map((error) => `${error.loc.at(-1)}: ${error.msg}`).join(" · ")
      : result.detail || "Request failed.");
    error.status = response.status;
    throw error;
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
  const fade = byId("transition").value === "fade";
  byId("duration-custom").hidden = byId("duration").value !== "custom";
  byId("gap-field").hidden = fade;
  byId("gap-custom").hidden = fade || byId("gap").value !== "custom";
  byId("gap-value").disabled = fade;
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
  const fade = byId("transition").value === "fade";
  const gap = readPreset("gap");
  const savedGap = playlists[roundSlot.value]?.settings?.gap ?? status?.config.gap ?? 3;
  return {
    duration: readPreset("duration"),
    gap: fade && (!Number.isInteger(gap) || gap < 0 || gap > 300) ? savedGap : gap,
    ...(Object.hasOwn(status?.config ?? {}, "fade") && { fade }),
    start_mode: mode,
    offset: mode === "offset" ? byId("offset").valueAsNumber : (status?.config.offset ?? 30),
  };
}

function drawClock() {
  if (!status) return;
  const gap = status.state === "gap" || status.paused_from === "gap" || status.gap_remaining > 0;
  const running = status.state === "playing" || status.state === "gap";
  const ready = ["idle", "stopped", "error"].includes(status.state);
  const elapsed = running ? (performance.now() - fetchedAt) / 1000 : 0;
  const pendingDuration = byId("duration").value === "custom"
    ? byId("duration-value").valueAsNumber : Number(byId("duration").value);
  const validDuration = Number.isInteger(pendingDuration) && pendingDuration >= 1 && pendingDuration <= 3600;
  const remaining = ready ? (validDuration ? pendingDuration : status.config.duration)
    : Math.max(0, (gap ? status.gap_remaining : status.playback_remaining) - elapsed);
  const max = gap ? (status.config.fade ? 0 : status.config.gap) : status.full_song ? status.track?.duration : status.config.duration;
  const seconds = Math.ceil(remaining);
  setText("countdown", `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`);
  setText("timer-label", ready ? "Song duration" : gap ? "Next song in"
    : status.full_song ? "Full song remaining" : "Song time remaining");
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
  const savedTrack = status?.recovery_available ? status.recovery_track_title : null;
  byId("restore-track").hidden = privacy || !savedTrack;
  setText("restore-track", savedTrack ? `Saved Spotify track · ${savedTrack}` : "");
  byId("reveal").hidden = !privacy || !status?.track;
  byId("reveal").textContent = concealed ? "Reveal song" : "Hide song";
  byId("title").textContent = status?.track ? (concealed ? "Song hidden" : status.track.title)
    : "Select a playlist in the player";
  byId("artist").textContent = concealed ? "" : status?.track?.artist || "";
}

function render(value) {
  if (status && status.round_number !== value.round_number) renderSessionEstimate(byId("session-estimate"), null);
  status = value;
  fetchedAt = performance.now();
  if ("session_estimate" in value) renderSessionEstimate(byId("session-estimate"), value.session_estimate);
  if ("event" in value) {
    eventSettings = value.event;
    renderEventSettings();
  }
  const { state, player_available, song_number } = status;
  const active = ["playing", "paused", "gap", "transitioning"].includes(state);
  const labels = { idle: "Ready", gap: "Between songs", error: "Playback error", transitioning: "Changing song" };
  const pauseLabel = { bingo: "Bingo pause", spotify: "Paused in player" };
  setText("state", pauseLabel[status.pause_reason] || labels[state] || state[0].toUpperCase() + state.slice(1));
  byId("state").dataset.state = status.pause_reason === "bingo" ? "bingo" : state;
  if (!connectionError) {
    setText("connection", player_available ? "Player connected" : "Player unavailable");
    byId("connection").dataset.ready = String(player_available);
  }
  const total = configSongTotal(status.song_total, song_number);
  setText("song", song_number ? `Song ${song_number}${total}` : status.round_name ? "Ready for song 1" : "No session");
  byId("round-info").hidden = !status.round_name;
  setText("round-info", status.round_name
    ? `Round ${status.round_number} · ${status.round_name} · ${status.winning_pattern}` : "");
  byId("start").hidden = active;
  byId("pause").hidden = !["playing", "gap"].includes(state);
  byId("resume").hidden = state !== "paused";
  setText("resume", status.paused_from === "gap" ? "Resume gap" : "Resume song");
  byId("start").disabled = commandPending;
  byId("continue-round").hidden = state !== "error" || !song_number || !status.track;
  byId("continue-round").disabled = commandPending;
  const queueFallback = byId("use-current-queue");
  queueFallback.hidden = status.state !== "error" || !status.track || !planForQueue();
  queueFallback.disabled = commandPending;
  byId("restore-round").hidden = !status.recovery_available;
  byId("restore-round").disabled = commandPending;
  byId("stop").disabled = commandPending || (!active && state !== "error");
  for (const id of ["previous", "restart", "next", "bingo", "pause", "resume"]) {
    byId(id).disabled = !active || commandPending || state === "transitioning";
  }
  const fullSong = byId("full-song");
  fullSong.hidden = !("full_song" in status);
  fullSong.disabled = commandPending || status.full_song
    || !(state === "playing" || (state === "paused" && status.paused_from === "playing"));
  setText("full-song", status.full_song ? "Full song enabled" : "Play full song");
  byId("clear").disabled = active || commandPending || status.history_count === 0;
  byId("viewer-reveal").disabled = !song_number || commandPending || state === "transitioning"
    || status.bingo_confirmed;
  setText("viewer-reveal", status.viewer_revealed ? "Hide on TV" : "Reveal on TV");
  const confirming = "bingo_confirmed" in status && state === "paused" && status.pause_reason === "bingo";
  setText("bingo-label", confirming ? "BINGO bestätigen" : "BINGO");
  setText("bingo-caption", confirming ? "Runde beenden und Abspann zeigen" : "Pause for verification");
  byId("credits-controls").hidden = !status.bingo_confirmed || !("credits_display" in status);
  const creditsRolling = status.credits_display === "rolling";
  const songListShown = status.credits_display === "list";
  byId("credits-skip").hidden = !creditsRolling;
  byId("credits-skip").disabled = commandPending;
  byId("credits-list").hidden = creditsRolling;
  byId("credits-list").disabled = commandPending;
  byId("credits-list").dataset.action = `/api/bingo/credits/${songListShown ? "hidden" : "list"}`;
  setText("credits-list", songListShown ? "Songliste am TV ausblenden" : "Songliste am TV anzeigen");
  renderSettings();
  showMetadata();
  renderPlaylistButtons();
  showError();
  drawClock();
}

function renderSettings() {
  const plan = playlists[roundSlot.value];
  const slot = plan?.settings ? roundSlot.value : "";
  if (slot !== settingsSlot) {
    settingsSlot = slot;
    settingsDirty = false;
    configKey = "";
    settingsFeedback("");
  }
  setText("settings-title", slot ? `Settings · ${plan.name}` : "Session settings");
  byId("settings").disabled = commandPending;
  byId("settings-apply").disabled = !settingsDirty || commandPending;
  byId("settings-apply-current").hidden = !slot || !status || status.round_slot != null
    || !["playing", "paused", "gap"].includes(status.state);
  const config = slot ? plan.settings : status?.config;
  if (!config) return;
  const nextConfigKey = JSON.stringify(config);
  if (!settingsDirty && nextConfigKey !== configKey) {
    configKey = nextConfigKey;
    setPreset("duration", config.duration);
    setPreset("gap", config.gap);
    byId("transition-field").hidden = !Object.hasOwn(config, "fade");
    byId("transition").value = config.fade ? "fade" : "gap";
    byId("start-mode").value = config.start_mode;
    byId("offset").value = config.offset;
    showSettingsFields();
  }
}

function configSongTotal(total, song) {
  if (!total) return "";
  return song <= total ? ` of ${total}` : ` · ${total} planned`;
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
  if (status) byId("use-current-queue").hidden = status.state !== "error" || !status.track || !planForQueue();
  const saved = playlists[roundSlot.value];
  const active = ["playing", "paused", "gap", "transitioning"].includes(status?.state);
  const canSwitch = status && "song_total" in status && status.state !== "transitioning"
    && status.round_slot !== Number(roundSlot.value);
  roundSlot.disabled = commandPending;
  setText("start", saved?.settings ? "Start selected playlist" : "Start session");
  byId("round-total-field").hidden = !status || !("song_total" in status);
  byId("round-total-save").disabled = !saved || !totalDirty || commandPending || backupPending;
  byId("round-start").disabled = !saved || (active && !canSwitch) || commandPending;
  setText("round-start", active && canSwitch ? "Switch and start" : "Start shuffled playlist");
  byId("round-open").disabled = !saved || active || commandPending;
  byId("round-reset").disabled = !saved || !status || commandPending || backupPending
    || status.state === "transitioning" || (active && status.round_slot !== Number(roundSlot.value));
  byId("round-delete").disabled = !saved || commandPending || backupPending;
  byId("round-save").disabled = commandPending || backupPending;
  byId("round-import").disabled = backupPending || commandPending;
  byId("round-export").disabled = backupPending || commandPending;
  const help = active ? (canSwitch && saved ? "Start this playlist and keep the previous round in history."
    : "Select another saved playlist to switch.") : saved ? "" : "Add a playlist to this slot to prepare a round.";
  setText("round-help", help);
  byId("round-help").hidden = !help;
}

function planForQueue() { return playlists[roundSlot.value]; }

byId("use-current-queue").addEventListener("click", async () => {
  if (await confirmAction({
    title: "Use the current Spotify queue?",
    description: "Open the intended playlist in Spotify first. The app will use the queue Spotify already has loaded.",
    confirmText: "Use current queue",
  }) !== null) await playlistAction("use-current");
});

function renderPlaylists() {
  const selected = roundSlot.value || String(status?.round_slot ?? 1);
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
    byId("round-pattern").value = saved?.pattern || "One line";
  }
  if (!totalDirty) byId("round-total").value = playlists[selected]?.song_total ?? "";
  renderPlaylistButtons();
  renderSettings();
}

function roundFeedback(message) {
  setText("round-feedback", message);
  byId("round-feedback").hidden = !message;
}

async function confirmPlaylistAction(action, slot, playlist) {
  const label = `“${playlist.name}” (slot ${slot})`;
  const deleting = action === "delete";
  const effect = deleting ? "This deletes the saved slot. Played songs remain in history."
    : "This stops this round and resets its song counter. Played songs remain in Full history.";
  const input = await confirmAction({
    title: `${deleting ? "Delete" : "Reset"} ${label}?`, description: effect,
    confirmText: deleting ? "Delete playlist" : "Reset playlist", destructive: true,
    fieldLabel: `Type “${playlist.name}” to confirm`, expected: playlist.name,
  });
  if (input === null) return null;
  return { confirm: input, playlist: playlist.playlist };
}

async function playlistAction(action) {
  if (commandPending) return;
  if (backupPending && ["save", "save-total", "delete", "reset"].includes(action)) return;
  const slot = roundSlot.value;
  const path = `/api/playlists/${slot}`;
  const saved = playlists[slot];
  let confirmation;
  const expectedRound = status?.round_number;
  const switching = action === "start" && ["playing", "paused", "gap"].includes(status?.state);
  if (switching && await confirmAction({
    title: `Switch to “${saved?.name}”?`, description: "A new round starts. The previous round stays in history.",
    confirmText: "Switch and start",
  }) === null) return;
  if (action === "delete" || action === "reset") {
    if (!saved) return;
    confirmation = await confirmPlaylistAction(action, slot, saved);
    if (!confirmation) return;
  }
  commandError = "";
  commandPending = true;
  roundFeedback("");
  if (action === "start") setText("state", "Starting playlist in Spotify…");
  renderPlaylistButtons();
  renderSettings();
  buttons.forEach((button) => { button.disabled = true; });
  try {
    if (action === "save") {
      const plan = {
        name: byId("round-name").value,
        playlist: byId("round-playlist").value,
        pattern: byId("round-pattern").value,
        shuffle: true,
      };
      const total = byId("round-total");
      if (!byId("round-total-field").hidden) plan.song_total = total.value ? total.valueAsNumber : null;
      playlists[slot] = await api(path, "PUT", plan);
      draftDirty = false;
      totalDirty = false;
      renderPlaylists();
      byId("round-editor").open = false;
      roundFeedback("Playlist saved. It is available on other connected devices.");
    } else if (action === "save-total") {
      const total = byId("round-total");
      if (!total.reportValidity()) return;
      const song_total = total.value ? total.valueAsNumber : null;
      if ("full_song" in status) {
        playlists[slot] = await api(`${path}/total`, "PATCH", { song_total });
      } else {
        playlists[slot] = await api(path, "PUT", { ...saved, song_total });
      }
      totalDirty = false;
      renderPlaylists();
      roundFeedback("Song total saved.");
    } else if (action === "delete") {
      await api(path, "DELETE", confirmation);
      delete playlists[slot];
      draftDirty = false;
      totalDirty = false;
      renderPlaylists();
      roundFeedback("Saved playlist deleted.");
    } else if (action === "reset") {
      render(await api(`${path}/reset`, "POST", {
        ...confirmation, expected_round: expectedRound,
      }));
      roundFeedback("Playlist reset. Select Start shuffled playlist to begin when ready.");
    } else if (action === "open") {
      await api(`${path}/open`, "POST");
      roundFeedback("Playlist opened on the Mac.");
    } else {
      let config;
      if (saved?.settings) {
        if (settingsDirty) await saveSelectedTiming(slot, saved, currentConfig());
      } else {
        config = currentConfig();
      }
      const next = switching ? await api(`${path}/switch`, "POST", {
        expected_round: expectedRound, playlist: saved.playlist, config,
      }) : await api(`${path}/${action}`, "POST", config);
      settingsDirty = false;
      render(next);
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

function settingsFeedback(message) {
  setText("settings-feedback", message);
  byId("settings-feedback").hidden = !message;
}

async function saveSelectedTiming(slot, plan, settings) {
  playlists[slot] = await api(`/api/playlists/${slot}/settings`, "PATCH", { playlist: plan.playlist, settings });
  settingsDirty = false;
}

async function applySettings(event, applyToPlayback = false) {
  event.preventDefault();
  if (commandPending || (!settingsDirty && !applyToPlayback)) return;
  try {
    const config = currentConfig();
    commandPending = true;
    render(status);
    const slot = roundSlot.value;
    const plan = playlists[slot];
    if (plan?.settings && !applyToPlayback) {
      await saveSelectedTiming(slot, plan, config);
      settingsFeedback(`Settings saved for ${plan.name}.`);
      return;
    }
    const next = await api("/api/config", "PUT", config);
    if (!applyToPlayback) settingsDirty = false;
    render(next);
    settingsFeedback(applyToPlayback ? "Timing applied to the current playback." : "Settings applied.");
  } catch (error) {
    settingsFeedback(error.message);
  } finally {
    commandPending = false;
    if (status) render(status);
    void refresh();
  }
}

async function toggleViewerReveal() {
  if (commandPending || !status?.song_number) return;
  commandPending = true;
  commandError = "";
  render(status);
  try {
    const { viewer_revealed, round_number, song_number } = status;
    render(await api("/api/viewer/reveal", "POST", {
      reveal: !viewer_revealed, round_number, song_number,
    }));
  } catch (error) {
    commandError = error.message;
  } finally {
    commandPending = false;
    render(status);
    void refresh();
  }
}

function renderEventSettings() {
  if (!eventSettings) return;
  byId("event-settings").hidden = false;
  if (!eventDirty) {
    byId("event-guests").value = eventSettings.guests.join("\n");
    byId("credits-message").value = eventSettings.credits_message;
  }
  byId("welcome").disabled = eventPending || (!eventDirty && !eventSettings.guests.length);
  byId("event-save").disabled = eventPending || !eventDirty;
}

function drawPairingCode(id, matrix) {
  const canvas = byId(id);
  canvas.width = canvas.height = matrix.length * 3;
  const context = canvas.getContext("2d");
  context.fillStyle = "#fff";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.fillStyle = "#000";
  matrix.forEach((row, y) => row.forEach((filled, x) => {
    if (filled) context.fillRect(x * 3, y * 3, 3, 3);
  }));
}

function showPairingAddress() {
  const address = pairingAddresses.find(({ base_url }) => base_url === byId("preflight-address").value);
  if (!address) return;
  byId("pairing-phone").href = address.base_url;
  byId("pairing-tv").href = address.base_url + "/viewer";
  drawPairingCode("phone-code", address.phone_qr);
  drawPairingCode("tv-code", address.tv_qr);
}

function hideTvPin() {
  tvPinRequest++;
  const button = byId("tv-pin-toggle");
  button.disabled = false;
  button.setAttribute("aria-expanded", "false");
  setText("tv-pin-toggle", "Show TV PIN");
  byId("tv-pin-display").hidden = true;
  setText("tv-pin-display", "");
}

async function toggleTvPin() {
  const button = byId("tv-pin-toggle");
  if (button.getAttribute("aria-expanded") === "true") {
    hideTvPin();
    return;
  }
  const request = ++tvPinRequest;
  button.disabled = true;
  try {
    const { pin } = await api("/api/preflight/tv-pin");
    if (request !== tvPinRequest || document.hidden || !byId("preflight").open) return;
    setText("tv-pin-display", pin);
    byId("tv-pin-display").hidden = false;
    setText("tv-pin-toggle", "Hide TV PIN");
    button.setAttribute("aria-expanded", "true");
  } catch (error) {
    if (request === tvPinRequest) setText("preflight-feedback", error.message);
  } finally {
    if (request === tvPinRequest) button.disabled = false;
  }
}

async function refreshPreflight() {
  if (!byId("preflight").open || preflightPending || trackTestPending || waitingForPin) return;
  preflightPending = true;
  try {
    const check = await api("/api/preflight");
    setText("preflight-player", check.player_available ? `Player reachable · ${check.player_state}` : "Player unavailable");
    setText("preflight-output", `Mac audio output · ${check.output || check.output_error || "Unknown"}`);
    setText("preflight-clients", check.lan_enabled
      ? `Phone remote · ${check.phone_connected ? "Active" : "Waiting"} · TV viewer · ${check.tv_connected ? "Active" : "Waiting"}`
      : "Local only · start with --lan to connect a phone or TV");
    byId("preflight-pairing").hidden = !check.pairing.length;
    if (JSON.stringify(pairingAddresses) !== JSON.stringify(check.pairing)) {
      pairingAddresses = check.pairing;
      const select = byId("preflight-address");
      select.replaceChildren(...pairingAddresses.map(({ base_url }) => new Option(base_url, base_url)));
      if (pairingAddresses.some(({ base_url }) => base_url === location.origin)) select.value = location.origin;
      showPairingAddress();
    }
    byId("preflight-next").disabled = !check.track_test_available || commandPending || trackTestPending;
  } catch (error) {
    setText("preflight-player", error.message);
    byId("preflight-next").disabled = true;
  } finally {
    preflightPending = false;
  }
}

async function testTrackChange() {
  if (trackTestPending || commandPending) return;
  if (await confirmAction({
    title: "Test the next track?", description: "Spotify may briefly play it before pausing.", confirmText: "Test track change",
  }) === null) return;
  trackTestPending = true;
  byId("preflight-next").disabled = true;
  try {
    await api("/api/preflight/next", "POST");
    setText("preflight-feedback", "Track change confirmed. Player paused.");
  } catch (error) {
    setText("preflight-feedback", error.message);
  } finally {
    trackTestPending = false;
    void refreshPreflight();
    void refresh();
  }
}

async function runEventAction(save) {
  if (eventPending || !eventSettings) return;
  const feedback = byId("event-feedback");
  eventPending = true;
  renderEventSettings();
  try {
    if (save || eventDirty) {
      const guests = byId("event-guests").value.split(/\r?\n/).map((name) => name.trim()).filter(Boolean);
      const creditsMessage = byId("credits-message").value.trim();
      if (!save && !guests.length) throw new Error("Trage mindestens einen Gast ein.");
      if (!creditsMessage) throw new Error("Trage den Dank für den Abspann ein.");
      eventSettings = await api("/api/event", "PUT", {
        guests, credits_message: creditsMessage,
      });
      eventDirty = false;
    }
    if (save) {
      setText("event-feedback", "Gästeliste und Dank gespeichert.");
    } else {
      await api("/api/viewer/welcome", "POST");
      setText("event-feedback", `TV-Begrüßung gestartet (${eventSettings.guests.length} Namen). Lade die TV-Ansicht neu, falls sie nicht erscheint.`);
    }
  } catch (error) {
    setText("event-feedback", error.message);
  } finally {
    eventPending = false;
    feedback.hidden = false;
    renderEventSettings();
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
      downloadBackup({ version: 1, playlists: await api("/api/playlists") });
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
    const draft = draftDirty || totalDirty ? "\nUnsaved edits in this tab will be discarded." : "";
    if (await confirmAction({
      title: "Import this backup?", description: description + draft, confirmText: "Replace saved slots", destructive: true,
    }) === null) return;
    playlists = await api("/api/playlists", "PUT", backup);
    playlistsFetched = performance.now();
    draftDirty = false;
    totalDirty = false;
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
  if (tvPairFlow || requestPending || commandPending || waitingForPin) return;
  requestPending = true;
  try {
    const slot = roundSlot.value;
    const value = await api(slot ? `/api/status?preview_slot=${encodeURIComponent(slot)}` : "/api/status");
    if (commandPending || tvPairFlow) return;
    connectionError = "";
    render(value);
    renderHostAccess();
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
    const nextHistoryKey = `${status.history_count}:${status.state}:${status.round_number}:${status.song_number}`;
    if (historyKey !== nextHistoryKey) {
      const rows = (await api("/api/history")).slice().reverse();
      if (commandPending) return;
      const currentRows = rows.filter((row) => row.round_number === status.round_number);
      byId("recent").replaceChildren(...currentRows.slice(0, 5).map((row) => historyRow(row, false)));
      byId("history").replaceChildren(...rows.map((row) => historyRow(row, true)));
      byId("history-empty").hidden = currentRows.length > 0;
      byId("full-history").hidden = rows.length === 0;
      historyKey = nextHistoryKey;
    }
  } catch (error) {
    if (!waitingForPin) {
      setText("connection", "Browser disconnected");
      delete byId("connection").dataset.ready;
    }
    connectionError = error.message;
    showError();
  } finally {
    requestPending = false;
  }
}

function confirmAction({ title, description, confirmText, cancelText = "Cancel", fieldLabel = "", expected, destructive = false }) {
  const dialog = byId("action-dialog");
  if (dialog.open) return Promise.resolve(null);
  const field = byId("action-input");
  const cancel = byId("action-cancel");
  const primary = byId("action-confirm");
  setText("action-title", title);
  setText("action-description", description);
  setText("action-cancel", cancelText);
  setText("action-confirm", confirmText);
  setText("action-input-label", fieldLabel);
  primary.classList.toggle("danger", destructive);
  byId("action-input-field").hidden = !fieldLabel;
  field.disabled = !fieldLabel;
  field.value = "";
  field.setCustomValidity("");
  return new Promise((resolve) => {
    const events = new AbortController();
    const options = { signal: events.signal };
    const finish = (value) => {
      events.abort();
      dialog.close();
      resolve(value);
    };
    dialog.querySelector("form").addEventListener("submit", (event) => {
      event.preventDefault();
      if (expected !== undefined && field.value !== expected) {
        field.setCustomValidity("Enter the exact playlist name to confirm.");
        field.reportValidity();
        return;
      }
      finish(expected === undefined ? field.value.trim() : field.value);
    }, options);
    field.addEventListener("input", () => field.setCustomValidity(""), options);
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      finish(null);
    }, options);
    cancel.addEventListener("click", () => finish(null), options);
    dialog.showModal();
    (fieldLabel ? field : cancel).focus();
  });
}

for (const button of buttons) {
  button.addEventListener("click", async (event) => {
    if (commandPending) return;
    const selected = playlists[roundSlot.value];
    if (button.id === "start" && selected?.settings) {
      await playlistAction("start");
      if (event.detail === 0 && button.hidden) byId("pause").focus();
      return;
    }
    const confirmingBingo = button.id === "bingo" && status && "bingo_confirmed" in status
      && status.state === "paused" && status.pause_reason === "bingo";
    let bingoResult;
    if (confirmingBingo) {
      const { round_number, song_number } = status;
      const winner = await confirmAction({
        title: "Sicher beenden?", description: "Die Runde endet und der Abspann startet am TV.",
        fieldLabel: "Wer hat gewonnen? (optional)", confirmText: "Gewinn bestätigen", cancelText: "Abbrechen",
      });
      if (winner === null) return;
      bingoResult = { round_number, song_number, winner };
    }
    const path = confirmingBingo ? "/api/bingo/confirm" : button.dataset.action;
    if (button.id === "stop") {
      const round = status?.round_number;
      if (await confirmAction({
        title: "Stop this round?", description: "Playback pauses. Played songs remain in Full history.",
        confirmText: "Stop round", destructive: true,
      }) === null || status?.round_number !== round) return;
    }
    if (button.id === "clear" && await confirmAction({
      title: "Clear playback history?", description: "Played songs and the saved recovery point will be removed.",
      confirmText: "Clear history", destructive: true,
    }) === null) return;
    commandError = "";
    commandPending = true;
    const viaKeyboard = event.detail === 0;
    buttons.forEach((control) => { control.disabled = true; });
    try {
      const manualStart = button.id === "start";
      const continuingRound = button.id === "continue-round";
      const previousTiming = continuingRound ? status.config : null;
      const body = confirmingBingo ? bingoResult
        : button.closest("#credits-controls") ? { round_number: status.round_number, song_number: status.song_number }
        : continuingRound ? { ...previousTiming, start_mode: "continue" }
        : manualStart ? currentConfig() : undefined;
      const next = await api(path, "POST", body);
      if (manualStart) settingsDirty = false;
      if (next) render(next);
      if (continuingRound && previousTiming.start_mode !== "continue") {
        render(await api("/api/config", "PUT", previousTiming));
      }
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

for (const id of ["duration", "gap", "transition", "start-mode"]) {
  byId(id).addEventListener("change", showSettingsFields);
}
byId("settings-form").addEventListener("input", () => {
  settingsDirty = true;
  byId("settings-apply").disabled = false;
  settingsFeedback("");
});
byId("settings-form").addEventListener("submit", (event) => void applySettings(event));
byId("settings-apply-current").addEventListener("click", (event) => void applySettings(event, true));
byId("viewer-reveal").addEventListener("click", toggleViewerReveal);
byId("preflight").addEventListener("toggle", () => {
  if (byId("preflight").open) void refreshPreflight();
  else hideTvPin();
});
byId("open-device-setup").addEventListener("click", () => {
  byId("preflight").open = true;
});
byId("tv-pin-toggle").addEventListener("click", toggleTvPin);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) hideTvPin();
});
byId("preflight-address").addEventListener("change", showPairingAddress);
byId("preflight-next").addEventListener("click", testTrackChange);
setInterval(refreshPreflight, 2500);

function loginFeedback(message) {
  byId("login-feedback").hidden = !message;
  setText("login-feedback", message);
}

function renderHostAccess() {
  const stage = tvPairFlow?.stage;
  const pairing = Boolean(tvPairFlow);
  const needsLogin = pairing ? stage === "sign-in" : waitingForPin;
  byId("connection").hidden = pairing;
  byId("dashboard").hidden = pairing || waitingForPin || !status;
  byId("host-access").hidden = !pairing && !needsLogin;
  byId("login").hidden = !needsLogin;
  byId("tv-pair-approval").hidden = !pairing;
  byId("host-access").dataset.stage = stage || "sign-in";
  setText("access-title", stage === "done" ? "TV connected" : pairing ? "Connect your TV" : "Sign in as host");
  const pairDescription = stage === "done" ? "The TV can now follow the round."
    : stage === "sign-in" ? "Enter the Host PIN shown in the Mac terminal to approve this TV."
    : "Give the TV read-only access to the round.";
  setText("access-description", pairing
    ? pairDescription
    : "Enter the six-digit Host PIN shown in the Mac terminal.");
  setText("access-submit", pairing ? "Sign in and approve" : "Sign in");
  const approve = byId("tv-pair-approve");
  approve.hidden = stage !== "approve" && stage !== "approving";
  approve.disabled = stage === "approving";
  setText("tv-pair-approve", stage === "approving" ? "Approving…" : "Approve TV");
  byId("tv-pair-close").disabled = stage === "approving";
  byId("tv-pair-close").hidden = false;
  setText("tv-pair-close", stage === "done" ? (token ? "Back to controls" : "Done") : "Cancel");
  const messages = {
    checking: "Checking your host sign-in…",
    approve: "Confirm the TV where you opened the pairing code.",
    approving: "Connecting the TV…",
    done: "Return to the TV window to continue.",
  };
  setText("tv-pair-message", tvPairFlow?.message || messages[stage] || "");
  showError();
}

function setPairStage(flow, stage, message = "") {
  if (tvPairFlow !== flow) return;
  flow.stage = stage;
  flow.message = message;
  renderHostAccess();
  if (stage === "sign-in") byId("host-pin").focus();
  if (stage === "done") byId("tv-pair-close").focus();
}

function clearPairLink() {
  history.replaceState(null, "", location.pathname + location.search);
}

function closeTvApproval() {
  tvPairFlow = null;
  clearPairLink();
  loginFeedback("");
  renderHostAccess();
  void refresh();
}

async function openTvApproval() {
  const match = /^#pair-tv=([A-Za-z0-9_-]{22})$/.exec(location.hash);
  if (!match) {
    if (tvPairFlow) closeTvApproval();
    return;
  }
  if (tvPairFlow?.id === match[1]) return;
  const flow = { id: match[1], stage: "checking" };
  tvPairFlow = flow;
  loginFeedback("");
  renderHostAccess();
  try {
    await api(tvApprovalPath);
    setPairStage(flow, "approve");
  } catch (error) {
    if (error.status === 401) setPairStage(flow, "sign-in");
    else if (error.status === 405) setPairStage(flow, "approve");
    else if (error.status === 404) setPairStage(flow, "problem", error.message);
    else setPairStage(flow, "approve", "Could not check the sign-in. Try approving again.");
  }
}

async function approveTvPair(flow) {
  setPairStage(flow, "approving");
  try {
    await api(tvApprovalPath, "POST", { pair_id: flow.id });
    if (tvPairFlow !== flow) return;
    clearPairLink();
    setPairStage(flow, "done");
  } catch (error) {
    if (error.status === 401) setPairStage(flow, "sign-in");
    else setPairStage(flow, error.status === 404 ? "problem" : "approve", error.message);
  }
}

byId("tv-pair-approve").addEventListener("click", () => {
  if (tvPairFlow?.stage === "approve") void approveTvPair(tvPairFlow);
});

byId("tv-pair-close").addEventListener("click", () => {
  if (tvPairFlow?.stage === "done" && !token) {
    window.close();
    setText("tv-pair-message", "You can return to the TV window and close this tab.");
    byId("tv-pair-close").hidden = true;
    return;
  }
  closeTvApproval();
});
window.addEventListener("hashchange", openTvApproval);
openTvApproval();
byId("event-form").addEventListener("input", () => {
  eventDirty = true;
  renderEventSettings();
});
byId("event-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void runEventAction(true);
});
byId("welcome").addEventListener("click", () => void runEventAction(false));
roundSlot.addEventListener("change", async () => {
  if (settingsDirty && settingsSlot) {
    const next = roundSlot.value;
    roundSlot.value = settingsSlot;
    if (await confirmAction({
      title: "Discard timing edits?", description: "The playlist keeps its last saved timing.",
      confirmText: "Discard edits", destructive: true,
    }) === null) return;
    roundSlot.value = next;
  }
  draftDirty = false;
  totalDirty = false;
  roundFeedback("");
  renderPlaylists();
  byId("round-editor").open = !playlists[roundSlot.value];
  void refresh();
});
byId("round-form").addEventListener("input", () => { draftDirty = true; });
byId("round-total").addEventListener("input", () => {
  totalDirty = true;
  renderPlaylistButtons();
});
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
  "round-start": "start", "round-open": "open",
  "round-delete": "delete", "round-reset": "reset", "round-total-save": "save-total",
})) {
  byId(id).addEventListener("click", () => void playlistAction(action));
}
byId("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector("button");
  if (submit.disabled) return;
  const input = byId("host-pin");
  const pin = input.value;
  const flow = tvPairFlow;
  input.value = "";
  loginFeedback("");
  submit.disabled = true;
  setText("access-submit", "Signing in…");
  try {
    const session = await api("/api/auth/host", "POST", { pin });
    token = session.token;
    try { sessionStorage.setItem("timed-media-token", token); } catch {}
    waitingForPin = false;
    connectionError = "";
    if (flow && tvPairFlow === flow) {
      await approveTvPair(flow);
    } else {
      renderHostAccess();
      void refresh();
    }
  } catch (error) {
    if (tvPairFlow === flow) {
      loginFeedback(error.message);
      input.focus();
    }
  } finally {
    submit.disabled = false;
    setText("access-submit", tvPairFlow ? "Sign in and approve" : "Sign in");
  }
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
