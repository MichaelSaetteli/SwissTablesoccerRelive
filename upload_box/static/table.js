/* Which table does this card belong to? Discipline, number, confirm. */
(function () {
  "use strict";

  const IDLE_MS = 180000; // nobody there any more: back to the status page
  const PER_PAGE = 24;
  const LAST = 48;

  const el = (id) => document.getElementById(id);
  const card = new URLSearchParams(window.location.search).get("card") || "";
  let info = null;
  let discipline = null;
  let number = null;
  let first = 1;
  let step = "kinds";
  let idle = 0;

  function say(level, title, text) {
    el("signal").dataset.level = level;
    el("title").textContent = title;
    el("text").textContent = text;
  }

  function home() { window.location.replace("/"); }

  function stayAwake() {
    clearTimeout(idle);
    idle = setTimeout(home, IDLE_MS);
  }

  function show(name) {
    step = name;
    for (const id of ["kinds", "tables", "confirm"]) el(id).hidden = id !== name;
  }

  async function call(url, options) {
    const response = await fetch(url, { cache: "no-store", ...options });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    return data;
  }

  function contents() {
    const gb = info.bytes / 1e9;
    const size = gb >= 10 ? Math.round(gb) : gb.toFixed(1);
    return `${info.files === 1 ? "1 Video" : `${info.files} Videos`}, ${size} GB.`;
  }

  // -- the three questions -------------------------------------------------
  function askKind() {
    show("kinds");
    say("idle", `Karte ${info.name}`, info.conflict
      ? `Für ${info.conflict} ist schon eine andere Karte da. Stimmt der Tisch ` +
        "trotzdem, bitte Michael melden. Sonst hier wählen: Einzel oder Doppel?"
      : `${contents()} Wurde darauf Einzel oder Doppel aufgenommen?`);
  }

  function tile(n, taken) {
    const button = document.createElement("button");
    button.type = "button";
    button.append(String(n));
    if (taken) {
      const note = document.createElement("small");
      note.textContent = "belegt";
      button.append(note);
      button.disabled = true;
    }
    button.addEventListener("click", () => { number = n; askConfirm(); });
    return button;
  }

  function askNumber() {
    show("tables");
    say("idle", `${discipline}: welcher Tisch?`,
      `Karte ${info.name}. Die Nummer des Tisches antippen, an dem die Kamera stand.`);
    const taken = info.taken[discipline];
    el("numbers").replaceChildren(...Array.from({ length: PER_PAGE }, (_, i) =>
      tile(first + i, taken.includes(first + i))));
    const other = first === 1 ? PER_PAGE + 1 : 1;
    el("more").textContent = `Tische ${other} bis ${other === 1 ? PER_PAGE : LAST}`;
  }

  function askConfirm() {
    show("confirm");
    say("yellow", `${discipline}, Tisch ${number}?`,
      `Karte ${info.name}, ${contents()} Danach wird sie hochgeladen.`);
  }

  async function send() {
    el("yes").disabled = true;
    try {
      await call("/api/assign", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ card, discipline, number }),
      });
      show("");
      say("green", "Gespeichert", `${discipline}, Tisch ${number}. Der Upload startet von selbst.`);
      setTimeout(home, 2500);
    } catch (error) {
      say("red", "Nicht gespeichert", error.message);
    }
    el("yes").disabled = false;
  }

  async function start() {
    try {
      info = await call(`/api/assign?card=${encodeURIComponent(card)}`);
    } catch (error) {
      say("red", "Geht nicht", error.message);
      return;
    }
    if (info.guess) {
      ({ discipline, number } = info.guess);
      askConfirm();
    } else {
      askKind();
    }
  }

  // -- buttons -------------------------------------------------------------
  el("kinds").addEventListener("click", (event) => {
    const wanted = event.target.dataset.discipline;
    if (!wanted) return;
    discipline = wanted;
    first = 1;
    askNumber();
  });
  el("more").addEventListener("click", () => {
    first = first === 1 ? PER_PAGE + 1 : 1;
    askNumber();
  });
  el("yes").addEventListener("click", send);
  el("no").addEventListener("click", askKind);
  el("back").addEventListener("click", () => {
    if (step === "tables") askKind();
    else if (step === "confirm") askNumber();
    else home();
  });
  document.addEventListener("pointerdown", stayAwake);
  stayAwake();
  start();
})();
