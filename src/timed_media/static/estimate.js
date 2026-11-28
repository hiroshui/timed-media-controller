"use strict";

function renderSessionEstimate(element, estimate) {
  if (!estimate || !estimate.playlist_title) {
    element.hidden = true;
    return;
  }
  const minutes = Math.round(estimate.seconds / 60);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const time = estimate.seconds < 60 ? `${estimate.seconds} s`
    : hours ? `${hours} h ${rest} min` : `${minutes} min`;
  const songs = estimate.song_count === 1 ? "1 song" : `${estimate.song_count} songs`;
  element.textContent = `Estimated playlist · ${time} · ${songs}`;
  element.hidden = false;
}
