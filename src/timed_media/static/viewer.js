"use strict";

const viewerElement = (id) => document.getElementById(`viewer-${id}`);
let viewerToken = "";
let loading = false;
let needsPin = false;
try { viewerToken = sessionStorage.getItem("timed-media-viewer-token") || ""; } catch {}

function renderViewer(status) {
  const stateLabels = {
    idle: "Ready", playing: "Playing", paused: "Paused", gap: "Between songs",
    transitioning: "Changing song", stopped: "Stopped", error: "Playback interrupted",
  };
  const seconds = Math.ceil(status.remaining);
  const remainder = seconds % 60;
  viewerElement("state").textContent = stateLabels[status.state];
  viewerElement("time").textContent = `${Math.floor(seconds / 60)}:${remainder < 10 ? "0" : ""}${remainder}`;
  viewerElement("time-label").textContent = status.in_gap ? "Next song in" : "Song time remaining";
  const round = status.song_number ? `Round ${status.round_number} · Song ${status.song_number}` : "Waiting for the host";
  viewerElement("round").textContent = status.winning_pattern ? `${round} · ${status.winning_pattern}` : round;
  viewerElement("title").textContent = status.title || (status.song_number ? "Song hidden" : "Music bingo");
  viewerElement("artist").textContent = status.artist || "";
  viewerElement("login").hidden = true;
  viewerElement("display").hidden = false;
}

function refreshViewer() {
  if (loading || needsPin) return;
  loading = true;
  const request = new XMLHttpRequest();
  request.open("GET", "/api/viewer");
  request.timeout = 5000;
  if (viewerToken) request.setRequestHeader("Authorization", `Bearer ${viewerToken}`);
  request.onloadend = () => {
    loading = false;
    if (request.status === 200) {
      renderViewer(JSON.parse(request.responseText));
      return;
    }
    viewerElement("display").hidden = true;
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
refreshViewer();
