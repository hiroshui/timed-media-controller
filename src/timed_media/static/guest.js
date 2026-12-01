"use strict";

const room = new URLSearchParams(location.hash.slice(1)).get("room");
const form = document.getElementById("guest-form");
const feedback = document.getElementById("guest-feedback");
const button = form.querySelector("button");
if (!room) {
  form.hidden = true;
  feedback.textContent = "Scan the guest QR code on the TV to call Bingo.";
}
form.addEventListener("submit", async event => {
  event.preventDefault();
  button.disabled = true;
  try {
    const response = await fetch("/api/bingo-tools/guest", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Timed-Media-Control": "1" },
      body: JSON.stringify({ room, table: document.getElementById("guest-table").valueAsNumber }),
    });
    if (!response.ok) {
      const body = await response.json();
      throw new Error(typeof body.detail === "string" ? body.detail : "Could not send this call.");
    }
    form.hidden = true;
    feedback.textContent = "Bingo sent. Wait for the host to check your card.";
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
