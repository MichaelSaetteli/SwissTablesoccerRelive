/* Shows /api/status. All decisions are made on the box (status.py). */
(function () {
  "use strict";

  const POLL_MS = 2000;
  const LOST_AFTER = 3; // failed polls in a row

  const el = (id) => document.getElementById(id);
  let failed = 0;
  let version = null;

  function setText(node, value) {
    if (node.textContent !== value) node.textContent = value;
  }

  function setSignal(level, title, text) {
    if (el("signal").dataset.level !== level) el("signal").dataset.level = level;
    setText(el("title"), title);
    setText(el("text"), text);
  }

  function duration(seconds) {
    const minutes = Math.max(1, Math.round(seconds / 60));
    if (minutes < 60) return `noch etwa ${minutes} min`;
    const hours = Math.floor(minutes / 60);
    const rest = Math.round((minutes % 60) / 10) * 10;
    if (rest === 60) return `noch etwa ${hours + 1} h`;
    return rest ? `noch etwa ${hours} h ${rest} min` : `noch etwa ${hours} h`;
  }

  function slot(card) {
    const item = document.createElement("li");
    item.className = "slot";
    item.dataset.color = card ? card.color : "empty";
    if (!card) {
      item.setAttribute("aria-hidden", "true");
      return item;
    }
    const name = document.createElement("b");
    name.textContent = card.name;
    const state = document.createElement("span");
    state.textContent = card.short;
    item.append(name, state);
    return item;
  }

  function showCards(data) {
    // Pulled cards that are safe need no slot any more; the bars count them.
    const cards = data.cards.filter((c) => c.present || c.color === "red");
    const empty = Math.max(0, data.slots - cards.length);
    el("slots").replaceChildren(
      ...cards.map(slot), ...Array.from({ length: empty }, () => slot(null)));
  }

  function showTasks(cards) {
    const open = cards.filter((c) => c.can_assign);
    // Only on a change: a button replaced under the finger swallows the tap.
    const key = JSON.stringify(open.map((c) => [c.id, c.name]));
    if (el("tasks").dataset.key === key) return;
    el("tasks").dataset.key = key;
    el("tasks").replaceChildren(...open.map((card) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = `/tisch?card=${encodeURIComponent(card.id)}`;
      const name = document.createElement("b");
      name.textContent = card.name;
      const action = document.createElement("span");
      action.textContent = "Tisch wählen";
      link.append(name, action);
      item.append(link);
      return item;
    }));
  }

  function showBar(id, done, total, text) {
    const percent = total > 0 ? Math.min(100, (100 * done) / total) : 0;
    el(`${id}-bar`).value = percent;
    setText(el(`${id}-text`), text);
  }

  function showProgress(p) {
    const count = (n) => (p.cards ? `${n} von ${p.cards} Karten` : "");
    showBar("copy", p.copied_bytes, p.copy_bytes, count(p.cards_copied));
    const left = p.seconds_left ? `, ${duration(p.seconds_left)}` : "";
    showBar("send", p.sent_bytes, p.send_bytes, count(p.cards_uploaded) + left);
  }

  function showNotices(list) {
    el("notices").replaceChildren(...list.map((text) => {
      const item = document.createElement("li");
      item.textContent = text;
      return item;
    }));
  }

  function show(data) {
    // After an update the open page still runs the old script.
    if (version !== null && version !== data.version) window.location.reload();
    version = data.version;
    setSignal(data.headline.level, data.headline.title, data.headline.text);
    showTasks(data.cards);
    showCards(data);
    showProgress(data.progress);
    showNotices(data.notices);
    el("nas").dataset.ok = data.nas.ok === null ? "unknown" : String(data.nas.ok);
    setText(el("nas"), data.nas.ok ? "Mit der NAS verbunden" : data.nas.message);
    setText(el("address"), data.address ? `Aufs Handy: ${data.address}` : "");
    el("wifi").hidden = !data.wifi_setup;
  }

  async function poll() {
    try {
      const response = await fetch("/api/status", {
        cache: "no-store", signal: AbortSignal.timeout(8000),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      show(await response.json());
      failed = 0;
    } catch (error) {
      failed += 1;
      if (failed >= LOST_AFTER) {
        // Never leave an old "may be removed" on the screen.
        setSignal("red", "Box antwortet nicht",
          "Karten stecken lassen. Dauert es länger als zwei Minuten: Box aus- und wieder einstecken.");
        el("slots").replaceChildren();
        showTasks([]);
      }
    }
    setTimeout(poll, POLL_MS);
  }

  poll();
})();
