const status = document.getElementById("status");
const buttons = [...document.querySelectorAll("[data-action]")];
const runIncident = document.getElementById("run-incident");
const liveReplay = document.getElementById("live-replay");
const studio = document.getElementById("studio");
const stopStudio = document.getElementById("stop-studio");
let token = "";
let closed = false;

function showStatus(message, failed = false) {
  if (status.textContent !== message) status.textContent = message;
  status.classList.toggle("error", failed);
}

function disableButtons() {
  for (const button of buttons) button.disabled = true;
}

async function refresh() {
  try {
    const response = await fetch("/status", {cache: "no-store"});
    if (!response.ok) throw new Error("Status unavailable");
    const state = await response.json();
    token = state.Token;
    closed = state.Closing;
    for (const button of buttons) button.disabled = state.Busy || closed;
    runIncident.disabled ||= !state.LabRunning;
    stopStudio.disabled ||= !state.StudioRunning;
    studio.hidden = !state.StudioRunning || closed;
    liveReplay.hidden = !state.LabRunning || !state.ReplayURL || closed;
    if (state.ReplayURL) liveReplay.href = state.ReplayURL;
    showStatus(state.Message, state.Failed);
  } catch {
    disableButtons();
    showStatus("Launcher closed. Double-click Start Robot Black Box to reopen it.", true);
  }
}

for (const button of buttons) {
  button.addEventListener("click", async () => {
    disableButtons();
    showStatus("Working…");
    try {
      const response = await fetch("/action/" + button.dataset.action, {
        method: "POST",
        headers: {"X-Launcher-Token": token},
      });
      if (!response.ok) showStatus((await response.text()).trim(), true);
      else await refresh();
    } catch {
      showStatus("Double-click Start Robot Black Box to reconnect.", true);
    }
  });
}

disableButtons();
async function poll() {
  await refresh();
  if (!closed) setTimeout(poll, 700);
}
poll();
