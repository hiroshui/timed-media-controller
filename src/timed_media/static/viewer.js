"use strict";

const viewerElement = (id) => document.getElementById(`viewer-${id}`);
let viewerToken = "";
let viewerRequest = null;
let needsPin = false;
let credits;
let creditsFrame = 0;
let playedListKey = "";
let guestCodeKey = "";
let pairAttempt = 0;
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
try { viewerToken = sessionStorage.getItem("timed-media-viewer-token") || ""; } catch {}

function renderViewer(status) {
  const guest = viewerElement("guests");
  guest.hidden = !status.guest_qr || Boolean(status.welcome || status.credits || status.played_list);
  if (!guest.hidden) {
    const key = JSON.stringify(status.guest_qr);
    if (key !== guestCodeKey) {
      guestCodeKey = key;
      const code = viewerElement("guest-qr");
      code.width = code.height = status.guest_qr.length * 4;
      const context = code.getContext("2d");
      context.fillStyle = "#fff";
      context.fillRect(0, 0, code.width, code.height);
      context.fillStyle = "#000";
      status.guest_qr.forEach((row, y) => row.forEach((filled, x) => {
        if (filled) context.fillRect(x * 4, y * 4, 4, 4);
      }));
    }
  }
  const review = viewerElement("review");
  review.hidden = !status.review_table;
  review.textContent = status.review_table ? `Bingo at table ${status.review_table} · checking the card` : "";
  const stateLabels = {
    idle: "Ready", playing: "Playing", paused: "Paused", gap: "Between songs",
    transitioning: "Changing song", stopped: "Stopped", error: "Playback interrupted",
  };
  const seconds = Math.ceil(status.remaining);
  const remainder = seconds % 60;
  viewerElement("playlist").textContent = status.playlist_title || "Music Bingo";
  renderSessionEstimate(viewerElement("session-estimate"), status.session_estimate);
  const confirmed = status.bingo_confirmed || status.triple_bingo_confirmed;
  viewerElement("state").textContent = confirmed ? "Bingo bestätigt" : stateLabels[status.state];
  viewerElement("access").hidden = true;
  const welcome = status.credits || status.played_list ? null : status.welcome;
  viewerElement("welcome").hidden = !welcome;
  if (status.played_list) {
    clearCredits();
    const key = JSON.stringify(status.played_list);
    if (playedListKey !== key) {
      fillSongs(viewerElement("played-list"), status.played_list);
      playedListKey = key;
    }
    viewerElement("display").hidden = true;
    viewerElement("played").hidden = false;
    return;
  }
  viewerElement("played").hidden = true;
  if (status.credits) {
    renderCredits(status);
    return;
  }
  clearCredits();
  if (welcome) {
    viewerElement("display").hidden = true;
    viewerElement("welcome-guest").textContent = welcome.guests[Math.floor(welcome.elapsed / welcome.seconds_per_guest)];
    return;
  }
  viewerElement("time").textContent = `${Math.floor(seconds / 60)}:${remainder < 10 ? "0" : ""}${remainder}`;
  viewerElement("time-label").textContent = status.in_gap ? "Next song in"
    : status.full_song ? "Full song remaining" : "Song time remaining";
  let round = "Waiting for the host";
  if (status.song_number) {
    round = `Round ${status.round_number} · Song ${status.song_number}`;
    if (status.song_total) {
      round += status.song_number <= status.song_total ? ` of ${status.song_total}` : ` · ${status.song_total} planned`;
    }
  }
  viewerElement("round").textContent = status.winning_pattern ? `${round} · ${status.winning_pattern}` : round;
  viewerElement("title").textContent = confirmed ? "Round complete"
    : status.title || (status.song_number ? "Song hidden" : "Music bingo");
  viewerElement("artist").textContent = status.artist || "";
  viewerElement("display").hidden = false;
}

function clearCredits() {
  if (!credits) return;
  credits = null;
  cancelAnimationFrame(creditsFrame);
  creditsFrame = 0;
  const list = viewerElement("credits-list");
  list.textContent = "";
  viewerElement("credits").hidden = true;
}

function renderCredits(status) {
  const current = status.credits;
  if (!credits || credits.round !== status.round_number) {
    fillSongs(viewerElement("credits-list"), current.songs);
    viewerElement("credits-round").textContent = `Round ${status.round_number} · Played songs`;
    viewerElement("display").hidden = true;
    viewerElement("credits").hidden = false;
  }
  credits = {
    round: status.round_number, elapsed: current.elapsed, seconds: current.seconds_per_song,
    intro: current.intro_seconds || 0, received: performance.now(),
  };
  viewerElement("credits-thanks").textContent = current.intro_text || "";
  viewerElement("credits-winner").hidden = !current.winner;
  viewerElement("credits-winner").textContent = current.winner ? `Gewonnen hat: ${current.winner}` : "";
  if (!creditsFrame) creditsFrame = requestAnimationFrame(scrollCredits);
}

function fillSongs(list, songs) {
  list.textContent = "";
  for (const song of songs) {
    const item = document.createElement("li");
    const title = document.createElement("strong");
    const artist = document.createElement("span");
    title.textContent = `${song.number}. ${song.title}`;
    artist.textContent = song.artist;
    item.appendChild(title);
    item.appendChild(artist);
    list.appendChild(item);
  }
}

function scrollCredits(now) {
  creditsFrame = 0;
  if (!credits) return;
  const elapsed = credits.elapsed + (now - credits.received) / 1000;
  const intro = elapsed < credits.intro;
  viewerElement("credits-intro").hidden = !intro;
  const scroll = viewerElement("credits-scroll");
  scroll.hidden = intro;
  const row = viewerElement("credits-list").firstElementChild;
  if (!intro && row) {
    const advance = (elapsed - credits.intro) / credits.seconds;
    scroll.scrollTop = row.offsetHeight * (reduceMotion.matches ? Math.floor(advance) : advance);
  }
  creditsFrame = requestAnimationFrame(scrollCredits);
}

function refreshViewer() {
  if (viewerRequest || needsPin) return;
  const request = new XMLHttpRequest();
  viewerRequest = request;
  request.open("GET", "/api/viewer");
  request.timeout = 5000;
  if (viewerToken) request.setRequestHeader("Authorization", `Bearer ${viewerToken}`);
  request.onloadend = () => {
    if (viewerRequest !== request) return;
    viewerRequest = null;
    if (request.status === 200) {
      renderViewer(JSON.parse(request.responseText));
      return;
    }
    viewerElement("display").hidden = true;
    viewerElement("welcome").hidden = true;
    viewerElement("played").hidden = true;
    viewerElement("guests").hidden = true;
    viewerElement("review").hidden = true;
    clearCredits();
    viewerElement("playlist").textContent = "Music Bingo";
    if (request.status === 401) {
      needsPin = true;
      viewerElement("access").hidden = false;
      viewerElement("login").hidden = false;
      viewerElement("pairing").hidden = false;
      viewerElement("state").textContent = "Pair this TV or enter its PIN";
    } else {
      viewerElement("state").textContent = "Waiting for connection";
    }
  };
  request.send();
}

function reconnectViewer() {
  if (document.hidden || needsPin) return;
  const staleRequest = viewerRequest;
  viewerRequest = null;
  if (staleRequest) staleRequest.abort();
  refreshViewer();
}

function signInViewer(token) {
  resetViewerPair();
  viewerElement("access").hidden = true;
  viewerElement("pairing").hidden = true;
  viewerElement("pin-option").open = false;
  viewerElement("state").textContent = "Connecting…";
  viewerToken = token;
  try { sessionStorage.setItem("timed-media-viewer-token", viewerToken); } catch {}
  needsPin = false;
  refreshViewer();
}

function clearPairLink() {
  viewerElement("pair-preview").hidden = true;
  viewerElement("pair-code").hidden = true;
  const link = viewerElement("pair-link");
  link.hidden = true;
  link.removeAttribute("href");
}

function resetViewerPair() {
  pairAttempt++;
  clearPairLink();
  viewerElement("pair-start").hidden = false;
  viewerElement("pair-start").disabled = false;
  viewerElement("pair-start").textContent = "Show phone pairing QR";
  viewerElement("pair-cancel").hidden = true;
  viewerElement("pair-status").textContent = "";
}

function postViewer(path, data, complete) {
  const request = new XMLHttpRequest();
  request.open("POST", path);
  request.setRequestHeader("Content-Type", "application/json");
  request.setRequestHeader("X-Timed-Media-Control", "1");
  request.timeout = 5000;
  request.onloadend = () => {
    let result;
    try { result = JSON.parse(request.responseText); } catch {}
    complete(request.status, result);
  };
  request.send(JSON.stringify(data));
}

function expireViewerPair() {
  resetViewerPair();
  viewerElement("pair-start").textContent = "Show new pairing QR";
  viewerElement("pair-status").textContent = "Pairing code expired. Show a new code or use the TV PIN.";
}

function pollViewerPair(pair, attempt, end) {
  if (attempt !== pairAttempt) return;
  if (Date.now() >= end) {
    expireViewerPair();
    return;
  }
  postViewer("/api/tv-pair/claim", pair, (code, result) => {
    if (attempt !== pairAttempt) return;
    if (code === 200 && result && result.token) signInViewer(result.token);
    else if (code === 404) expireViewerPair();
    else setTimeout(() => pollViewerPair(pair, attempt, end), 1000);
  });
}

viewerElement("pair-start").addEventListener("click", () => {
  const attempt = ++pairAttempt;
  const button = viewerElement("pair-start");
  const canvas = viewerElement("pair-code");
  const note = viewerElement("pair-status");
  button.disabled = true;
  clearPairLink();
  viewerElement("pair-cancel").hidden = false;
  viewerElement("pin-option").open = false;
  note.textContent = "Preparing pairing code…";
  postViewer("/api/tv-pair/start", {}, (status, data) => {
    if (attempt !== pairAttempt) return;
    button.disabled = false;
    if (status !== 200 || !data) {
      viewerElement("pair-cancel").hidden = true;
      note.textContent = (data && typeof data.detail === "string" && data.detail) || "Could not create a TV pairing code.";
      return;
    }
    const { qr, pair_id, claim, expires_in } = data;
    const end = Date.now() + expires_in * 1000;
    canvas.width = canvas.height = qr.length * 6;
    const context = canvas.getContext("2d");
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = "#000";
    qr.forEach((row, y) => row.forEach((filled, x) => {
      if (filled) context.fillRect(x * 6, y * 6, 6, 6);
    }));
    canvas.hidden = false;
    viewerElement("pair-preview").hidden = false;
    const link = viewerElement("pair-link");
    link.href = "/#pair-tv=" + encodeURIComponent(pair_id);
    link.hidden = false;
    button.hidden = true;
    note.textContent = "Scan with your phone and tap Approve TV. The code lasts two minutes.";
    pollViewerPair({ pair_id, claim }, attempt, end);
  });
});

viewerElement("pair-cancel").addEventListener("click", () => {
  resetViewerPair();
  viewerElement("pair-start").focus();
});

viewerElement("pin-option").addEventListener("toggle", () => {
  if (viewerElement("pin-option").open) resetViewerPair();
});

viewerElement("login").addEventListener("submit", (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector("button");
  if (submit.disabled) return;
  const input = viewerElement("pin");
  const pin = input.value;
  input.value = "";
  const error = viewerElement("pin-error");
  error.hidden = true;
  submit.disabled = true;
  postViewer("/api/auth/viewer", { pin }, (status, result) => {
    submit.disabled = false;
    if (status === 200 && result && result.token) {
      signInViewer(result.token);
      return;
    }
    error.textContent = (result && typeof result.detail === "string" && result.detail)
      || "Could not sign in. Check the TV viewer PIN and try again.";
    error.hidden = false;
    input.focus();
  });
});
setInterval(refreshViewer, 650);
document.addEventListener("visibilitychange", reconnectViewer);
window.addEventListener("pageshow", reconnectViewer);
window.addEventListener("online", reconnectViewer);
refreshViewer();
