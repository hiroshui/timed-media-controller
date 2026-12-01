"use strict";

const toolsPanel = byId("bingo-tools");
let cardsKey = "";
let callsKey = "";
let toolsPending = false;
let toolsChanging = false;

function cardGrid(songs, size, marks = []) {
  const grid = document.createElement("ol");
  grid.className = "bingo-grid bingo-grid-" + size;
  songs.forEach((song, i) => {
    const cell = document.createElement("li");
    cell.textContent = song.title + " – " + song.artist;
    if (marks[i]) {
      cell.classList.add("heard");
      cell.setAttribute("aria-label", cell.textContent + " (played)");
    }
    grid.appendChild(cell);
  });
  return grid;
}

function renderBingoTools(value) {
  const deck = value.deck;
  const key = JSON.stringify(deck);
  if (cardsKey !== key) {
    cardsKey = key;
    byId("card-result").replaceChildren();
    byId("printed-cards").replaceChildren(...(deck?.grids || []).map((songs, index) => {
      const card = document.createElement("article");
      const heading = document.createElement("h2");
      heading.textContent = "Music Bingo · Card " + (index + 1);
      card.append(heading, cardGrid(songs, deck.size));
      return card;
    }));
  }
  byId("print-cards").hidden = !deck;
  byId("card-verify").hidden = !deck || deck.round_number !== status?.round_number;
  byId("card-number").max = deck?.grids.length || 60;
  const pattern = byId("card-pattern");
  if (Array.from(pattern.options).some(option => option.value === value.round_pattern)) {
    pattern.value = value.round_pattern;
    pattern.disabled = true;
  } else {
    pattern.disabled = false;
  }
  byId("guest-calls").disabled = !value.lan_enabled || toolsChanging;
  byId("guest-calls").checked = value.guest_enabled;
  const inboxKey = JSON.stringify(value.pending_tables);
  if (inboxKey !== callsKey) {
    callsKey = inboxKey;
    byId("guest-inbox").replaceChildren(...value.pending_tables.map(table => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Review Bingo from table " + table;
      button.addEventListener("click", () => updateBingoTools(async () => {
        render(await api(`/api/bingo-tools/calls/${table}/review`, "POST"));
        return "Round paused. Check the card, then confirm Bingo or resume.";
      }));
      item.appendChild(button);
      return item;
    }));
  }
}

async function refreshBingoTools() {
  if (!toolsPanel.open || toolsPending || toolsChanging || waitingForPin || !status) return;
  toolsPending = true;
  try {
    const value = await api("/api/bingo-tools");
    if (!toolsChanging) renderBingoTools(value);
  } catch (error) {
    setText("bingo-tools-feedback", error.message);
  } finally {
    toolsPending = false;
  }
}

async function updateBingoTools(action) {
  if (toolsChanging) return;
  toolsChanging = true;
  try { setText("bingo-tools-feedback", await action()); }
  catch (error) { setText("bingo-tools-feedback", error.message); }
  finally {
    toolsChanging = false;
    void refreshBingoTools();
  }
}

byId("card-generator").addEventListener("submit", event => {
  event.preventDefault();
  void updateBingoTools(async () => {
    await api("/api/bingo-tools/cards", "POST", {
      songs: byId("card-songs").value, count: byId("card-count").valueAsNumber, size: Number(byId("card-size").value),
    });
    return "Cards ready. Print them or save as PDF before starting.";
  });
});

byId("card-csv").addEventListener("change", async event => {
  const [file] = event.target.files;
  if (!file) return;
  try {
    if (file.size > 40000) throw new Error("Choose a CSV file under 40 KB.");
    byId("card-songs").value = await file.text();
    setText("bingo-tools-feedback", "CSV loaded. Review it before generating cards.");
  } catch (error) {
    setText("bingo-tools-feedback", error.message);
  } finally {
    event.target.value = "";
  }
});

byId("print-cards").addEventListener("click", () => {
  document.body.classList.add("printing-cards");
  window.addEventListener("afterprint", () => document.body.classList.remove("printing-cards"), { once: true });
  window.print();
});

byId("card-verify").addEventListener("submit", event => {
  event.preventDefault();
  void updateBingoTools(async () => {
    const number = byId("card-number").valueAsNumber;
    const result = await api("/api/bingo-tools/check", "POST", { number, pattern: byId("card-pattern").value });
    const deck = JSON.parse(cardsKey);
    const message = document.createElement("p");
    message.textContent = result.won ? "The pattern matches the played songs." : "The pattern could not be confirmed.";
    byId("card-result").replaceChildren(message, cardGrid(deck.grids[number - 1], deck.size, result.marked));
    if (result.ambiguous.length) {
      const note = document.createElement("p");
      note.textContent = "Check manually: " + result.ambiguous.map(song => song.title + " – " + song.artist).join(", ");
      byId("card-result").appendChild(note);
    }
    return `Card ${number} · ${result.lines} complete lines`;
  });
});

byId("guest-calls").addEventListener("change", event => {
  const enabled = event.target.checked;
  void updateBingoTools(async () => {
    await api("/api/bingo-tools/guest", "PUT", { enabled });
    return enabled ? "Guests can now scan the QR code on the TV." : "Guest calls disabled.";
  });
});
toolsPanel.addEventListener("toggle", refreshBingoTools);
setInterval(refreshBingoTools, 1500);
