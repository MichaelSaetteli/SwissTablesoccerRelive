/* WLAN page with its own keyboard: the box has no other input device. */
(function () {
  "use strict";

  const IDLE_MS = 180000; // nobody there any more: back to the status page
  // A WLAN password consists of printable ASCII only, so no umlauts here.
  const LAYOUTS = {
    lower: ["1234567890", "qwertzuiop", "asdfghjkl", "yxcvbnm"],
    upper: ["1234567890", "QWERTZUIOP", "ASDFGHJKL", "YXCVBNM"],
    signs: ["!\"#$%&'()*", "+,-./:;<=>", "?@[\\]^_`", "{|}~"],
  };

  const el = (id) => document.getElementById(id);
  let layout = "lower";
  let chosen = null;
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

  async function call(options) {
    const response = await fetch("/api/wifi", { cache: "no-store", ...options });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    return data;
  }

  // -- network list --------------------------------------------------------
  function strength(signal) {
    if (signal >= 65) return "stark";
    return signal >= 40 ? "mittel" : "schwach";
  }

  function row(network) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    const name = document.createElement("b");
    name.textContent = network.ssid;
    const info = document.createElement("span");
    info.textContent = network.active ? "verbunden" : strength(network.signal);
    if (network.security === "unsupported") {
      info.textContent = "geht nicht mit der Box";
      button.disabled = true;
    }
    button.append(name, info);
    button.addEventListener("click", () => choose(network));
    item.append(button);
    return item;
  }

  async function list() {
    chosen = null;
    el("secret").hidden = true;
    el("networks").hidden = false;
    el("networks").replaceChildren();
    el("again").disabled = true;
    say("idle", "WLAN wählen", "Netze werden gesucht.");
    try {
      const data = await call();
      el("networks").replaceChildren(...data.networks.map(row));
      say("idle", "WLAN wählen", data.wired
        ? "Das Netzwerkkabel ist verbunden. WLAN ist nicht nötig."
        : data.networks.length
          ? "Antippen und Passwort eingeben."
          : "Kein WLAN gefunden. Näher an den Router stellen.");
    } catch (error) {
      say("red", "WLAN geht nicht", error.message);
    }
    el("again").disabled = false;
  }

  // -- password ------------------------------------------------------------
  function choose(network) {
    chosen = network;
    if (network.security === "open") {
      connect("");
      return;
    }
    el("password").value = "";
    el("networks").hidden = true;
    el("secret").hidden = false;
    layout = "lower";
    drawKeys();
    say("idle", network.ssid, "Passwort eingeben. Gross und klein zählt.");
  }

  function type(text) {
    const input = el("password");
    if (input.value.length < input.maxLength) input.value += text;
  }

  function key(label, action, className, name) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    if (className) button.className = className;
    if (name) button.setAttribute("aria-label", name);
    button.addEventListener("click", action);
    return button;
  }

  function switchTo(name) {
    layout = name;
    drawKeys();
  }

  function drawKeys() {
    const rows = LAYOUTS[layout].map((chars) => {
      const line = document.createElement("div");
      line.append(...Array.from(chars, (c) => key(c, () => type(c))));
      return line;
    });
    rows[3].prepend(layout === "upper"
      ? key("abc", () => switchTo("lower"), "wide", "Kleinbuchstaben")
      : key("ABC", () => switchTo("upper"), "wide", "Grossbuchstaben"));
    rows[3].append(key("Löschen", () => {
      el("password").value = el("password").value.slice(0, -1);
    }, "wide"));
    const last = document.createElement("div");
    last.append(
      layout === "signs"
        ? key("abc", () => switchTo("lower"), "wide", "Buchstaben")
        : key("!?#", () => switchTo("signs"), "wide", "Sonderzeichen"),
      key("Leerzeichen", () => type(" "), "wide space"));
    el("keys").replaceChildren(...rows, last);
  }

  async function connect(password) {
    const network = chosen;
    say("yellow", "Verbinde", `Mit ${network.ssid}. Das dauert bis zu einer Minute.`);
    el("go").disabled = true;
    try {
      await call({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ssid: network.ssid, password }),
      });
      el("password").value = "";
      say("green", "WLAN verbunden", "Die Box merkt sich dieses Netz.");
      setTimeout(home, 3000);
    } catch (error) {
      say("red", "Nicht verbunden", error.message);
    }
    el("go").disabled = false;
  }

  // -- start ---------------------------------------------------------------
  el("secret").addEventListener("submit", (event) => {
    event.preventDefault();
    connect(el("password").value);
  });
  el("back").addEventListener("click", () => (el("secret").hidden ? home() : list()));
  el("again").addEventListener("click", list);
  document.addEventListener("pointerdown", stayAwake);
  stayAwake();
  list();
})();
