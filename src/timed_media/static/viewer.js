"use strict";

const viewerElement = (id) => document.getElementById(`viewer-${id}`);
let viewerToken = "";
let viewerRequest = null;
let needsPin = false;
let credits;
let creditsFrame = 0;
let playedListKey = "";
try { viewerToken = sessionStorage.getItem("timed-media-viewer-token") || ""; } catch {}

function renderViewer(status) {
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
  viewerElement("login").hidden = true;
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
  viewerElement("login").hidden = true;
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
  if (!intro && row) scroll.scrollTop = row.offsetHeight * (elapsed - credits.intro) / credits.seconds;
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
    clearCredits();
    viewerElement("playlist").textContent = "Music Bingo";
    if (request.status === 401) {
      needsPin = true;
      viewerElement("login").hidden = false;
      viewerElement("state").textContent = "TV viewer PIN required";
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

viewerElement("login").addEventListener("submit", (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector("button");
  if (submit.disabled) return;
  const input = viewerElement("pin");
  const pin = input.value;
  input.value = "";
  submit.disabled = true;
  const request = new XMLHttpRequest();
  request.open("POST", "/api/auth/viewer");
  request.setRequestHeader("Content-Type", "application/json");
  request.setRequestHeader("X-Timed-Media-Control", "1");
  request.timeout = 5000;
  request.onloadend = () => {
    submit.disabled = false;
    let result;
    try { result = JSON.parse(request.responseText); } catch {}
    if (request.status === 200 && result && result.token) {
      viewerToken = result.token;
      try { sessionStorage.setItem("timed-media-viewer-token", viewerToken); } catch {}
      needsPin = false;
      refreshViewer();
      return;
    }
    viewerElement("state").textContent = (result && typeof result.detail === "string" && result.detail)
      || "Could not sign in. Check the TV viewer PIN and try again.";
    input.focus();
  };
  request.send(JSON.stringify({ pin }));
});
setInterval(refreshViewer, 650);
document.addEventListener("visibilitychange", reconnectViewer);
window.addEventListener("pageshow", reconnectViewer);
window.addEventListener("online", reconnectViewer);
refreshViewer();
