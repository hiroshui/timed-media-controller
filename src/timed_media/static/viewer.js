"use strict";

const viewerElement = (id) => document.getElementById(`viewer-${id}`);
let viewerToken = "";
let loading = false;
let needsToken = false;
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
  if (loading || needsToken) return;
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
      needsToken = true;
      viewerElement("login").hidden = false;
      viewerElement("state").textContent = "TV viewer token required";
    } else {
      viewerElement("state").textContent = "Waiting for connection";
    }
  };
  request.send();
}

viewerElement("login").addEventListener("submit", (event) => {
  event.preventDefault();
  viewerToken = viewerElement("token").value.trim();
  viewerElement("token").value = "";
  try { sessionStorage.setItem("timed-media-viewer-token", viewerToken); } catch {}
  needsToken = false;
  refreshViewer();
});
setInterval(refreshViewer, 650);
refreshViewer();
