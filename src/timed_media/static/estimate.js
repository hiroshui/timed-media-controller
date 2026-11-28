"use strict";

function renderSessionEstimate(element, estimate) {
  if (!estimate || !estimate.counted_playlists) {
    element.hidden = true;
    return;
  }
  const minutes = Math.round(estimate.seconds / 60);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const time = estimate.seconds < 60 ? `${estimate.seconds} s`
    : hours ? `${hours} h ${rest} min` : `${minutes} min`;
  const complete = estimate.counted_playlists === estimate.playlist_count;
  const label = complete ? "Estimated session" : "Estimate for counted playlists";
  const songs = estimate.song_count === 1 ? "1 song" : `${estimate.song_count} songs`;
  const coverage = complete ? "" : ` · ${estimate.counted_playlists}/${estimate.playlist_count} playlists`;
  element.textContent = `${label} · ${time} · ${songs}${coverage}`;
  element.hidden = false;
}
