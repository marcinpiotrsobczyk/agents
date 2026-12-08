"use strict";
// The webchat page. It builds every element with createElement and textContent, never from HTML strings,
// so transcript text cannot inject markup or script.

const INLINE = String.raw`(\x60+)([^\x60]|[^\x60][\s\S]*?[^\x60])\1(?!\x60)` +
  String.raw`|\*\*(?=\S)([\s\S]*?\S)\*\*` +
  String.raw`|\*(?=[^\s*])([^*\n]*?[^\s*])\*(?!\*)` +
  String.raw`|\[([^\]\n]+)\]\(([^)\s]+)\)` +
  String.raw`|(https?:\/\/[^\s<>"'\x60]*[^\s<>"'\x60.,;:!?)\]])`;
const LIST = /^(\s*)([-*+•]|\d{1,3}[.)])\s+(.*)$/;

function safeLink(doc, href, label) {
  if (!/^https?:\/\//i.test(href)) {
    return doc.createTextNode(label === href ? label : `[${label}](${href})`);
  }
  const anchor = doc.createElement("a");
  anchor.href = href;
  anchor.textContent = label;
  anchor.rel = "noopener noreferrer";
  anchor.target = "_blank";
  return anchor;
}

function inline(doc, parent, text) {
  const pattern = new RegExp(INLINE, "g");
  let last = 0;
  for (let match; (match = pattern.exec(text)); ) {
    if (match.index > last) parent.appendChild(doc.createTextNode(text.slice(last, match.index)));
    if (match[1]) {
      const code = doc.createElement("code");
      code.textContent = match[2];
      parent.appendChild(code);
    } else if (match[3] !== undefined) {
      const strong = doc.createElement("strong");
      inline(doc, strong, match[3]);
      parent.appendChild(strong);
    } else if (match[4] !== undefined) {
      const em = doc.createElement("em");
      inline(doc, em, match[4]);
      parent.appendChild(em);
    } else if (match[5] !== undefined) {
      parent.appendChild(safeLink(doc, match[6], match[5]));
    } else {
      parent.appendChild(safeLink(doc, match[7], match[7]));
    }
    last = pattern.lastIndex;
  }
  if (last < text.length) parent.appendChild(doc.createTextNode(text.slice(last)));
  return parent;
}

// A small Markdown subset: fenced code, headings, lists, quotes, pipe tables (shown as written), paragraphs.
function markdown(doc, text) {
  const root = doc.createElement("div");
  root.className = "md";
  const lines = String(text).split("\n");
  let paragraph = [];
  const flush = () => {
    if (!paragraph.length) return;
    root.appendChild(inline(doc, doc.createElement("p"), paragraph.join("\n")));
    paragraph = [];
  };
  for (let i = 0; i < lines.length; ) {
    const line = lines[i];
    let match = line.match(/^\s*(`{3,}|~{3,})/);
    if (match) {
      flush();
      const body = [];
      for (i++; i < lines.length && !lines[i].trimStart().startsWith(match[1]); i++) body.push(lines[i]);
      i++;
      const pre = doc.createElement("pre");
      const code = doc.createElement("code");
      code.textContent = body.join("\n");
      pre.appendChild(code);
      root.appendChild(pre);
      continue;
    }
    if ((match = line.match(/^(#{1,6})\s+(.*)$/))) {
      flush();
      root.appendChild(inline(doc, doc.createElement("h" + Math.min(6, match[1].length + 2)), match[2]));
      i++;
      continue;
    }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      flush();
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      const table = doc.createElement("div");
      table.className = "table";
      table.textContent = rows.join("\n");
      root.appendChild(table);
      continue;
    }
    if (LIST.test(line)) {
      flush();
      const list = doc.createElement("ul");
      while (i < lines.length && (match = lines[i].match(LIST))) {
        const item = doc.createElement("li");
        const depth = Math.min(3, Math.floor(match[1].replace(/\t/g, "  ").length / 2));
        if (depth) item.className = "deep l" + depth;
        const marker = doc.createElement("span");
        marker.className = "marker";
        marker.textContent = /\d/.test(match[2]) ? match[2] + " " : "• ";
        item.appendChild(marker);
        inline(doc, item, match[3]);
        for (i++; i < lines.length && /^\s{2,}\S/.test(lines[i]) && !LIST.test(lines[i]); i++) {
          item.appendChild(doc.createTextNode("\n"));
          inline(doc, item, lines[i].trim());
        }
        list.appendChild(item);
      }
      root.appendChild(list);
      continue;
    }
    if (/^\s*>/.test(line)) {
      flush();
      const quote = doc.createElement("div");
      quote.className = "quote";
      const body = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) body.push(lines[i++].replace(/^\s*>\s?/, ""));
      root.appendChild(inline(doc, quote, body.join("\n")));
      continue;
    }
    if (!line.trim()) {
      flush();
      i++;
      continue;
    }
    paragraph.push(line);
    i++;
  }
  flush();
  return root;
}

function firstLine(text, limit) {
  const line = String(text || "").split("\n")[0];
  return line.length > limit ? line.slice(0, limit) + "…" : line;
}

function preview(text, count) {
  const lines = String(text || "").replace(/\s+$/, "").split("\n");
  const head = lines.slice(0, count).join("\n");
  return lines.length > count ? `${head}\n… +${lines.length - count} lines` : head;
}

function element(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function clock(ts) {
  return ts ? new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
}

// One transcript or web event as a DOM node.
function render(doc, ev) {
  const kind = ev.kind;
  if (kind === "tool") {
    const node = element(doc, "div", "ev tool" + (ev.is_error ? " error" : "") + (ev.running ? " running" : "") +
      (ev.dim ? " dim" : ""));
    node.appendChild(element(doc, "span", "dot", "●"));
    const details = doc.createElement("details");
    const summary = doc.createElement("summary");
    summary.appendChild(element(doc, "span", "name", ev.name || "tool"));
    if (ev.input) summary.appendChild(element(doc, "span", "args", `(${firstLine(ev.input, 300)})`));
    details.appendChild(summary);
    details.appendChild(element(doc, "div", "full", ev.detail || ev.input || ""));
    if (ev.output) details.appendChild(element(doc, "div", "out full-out" + (ev.is_error ? " error" : ""), ev.output));
    node.appendChild(details);
    if (ev.output || ev.running) {
      node.appendChild(element(doc, "div", "out preview" + (ev.is_error ? " error" : ""),
        ev.output ? preview(ev.output, 3) : "running…"));
    }
    return node;
  }
  const node = element(doc, "div", "ev " + kind);
  if (ev.ts) node.title = new Date(ev.ts).toLocaleString();
  if (kind === "web") {
    const meta = element(doc, "span", "meta");
    meta.appendChild(element(doc, "span", "badge web", `web #${ev.n}`));
    meta.appendChild(element(doc, "span", "badge " + ev.state, ev.state));
    meta.appendChild(doc.createTextNode(clock(ev.ts)));
    node.appendChild(meta);
    node.appendChild(doc.createTextNode(ev.text));
    if (ev.error) node.appendChild(element(doc, "span", "meta error", ev.error));
  } else if (kind === "user") {
    if (ev.via) {
      const meta = element(doc, "span", "meta");
      meta.appendChild(element(doc, "span", "badge via", ev.via));
      node.appendChild(meta);
    }
    node.appendChild(doc.createTextNode(ev.text));
  } else if (kind === "assistant") {
    node.appendChild(markdown(doc, ev.text));
  } else if (kind === "thinking") {
    const details = doc.createElement("details");
    details.appendChild(element(doc, "summary", "", "✻ Thinking…"));
    details.appendChild(element(doc, "div", "body", ev.text));
    node.appendChild(details);
  } else if (kind === "result") {
    const details = doc.createElement("details");
    details.appendChild(element(doc, "summary", "out" + (ev.is_error ? " error" : ""), preview(ev.output, 3)));
    details.appendChild(element(doc, "div", "out full-out" + (ev.is_error ? " error" : ""), ev.output));
    node.appendChild(details);
  } else {
    if (ev.command) node.className += " command";
    node.textContent = ev.text;
  }
  return node;
}

function before(a, b) {
  if ((a.ts || 0) !== (b.ts || 0)) return (a.ts || 0) < (b.ts || 0);
  if ((a.ord || 0) !== (b.ord || 0)) return (a.ord || 0) < (b.ord || 0);
  return a.key < b.key;
}

function main() {
  const doc = document;
  const $ = (id) => doc.getElementById(id);
  const token = new URLSearchParams(location.hash.slice(1)).get("t") || "";
  const log = $("log"), list = $("events"), older = $("older"), banners = $("banners"), working = $("working");
  const input = $("input"), form = $("composer"), sendButton = $("send"), dot = $("state"), title = $("title");
  const themeButton = $("theme");
  const items = [];                 // {ev, node}, in display order
  const byKey = new Map();
  let cursor = 0, version = -1, status = {}, skew = 0, minOrd = Infinity, server = "";
  let initialized = false, reachable = true, unauthorized = false, sendError = "";

  // Theme: auto follows the system; the button cycles auto → dark → light.
  const themes = { auto: "◐ auto", dark: "☾ dark", light: "☀ light" };
  let theme = "auto";
  try { theme = localStorage.getItem("webchat-theme") || "auto"; } catch (error) { /* storage blocked */ }
  const applyTheme = () => {
    if (theme === "auto") delete doc.documentElement.dataset.theme;
    else doc.documentElement.dataset.theme = theme;
    themeButton.textContent = themes[theme] || themes.auto;
  };
  themeButton.addEventListener("click", () => {
    const order = Object.keys(themes);
    theme = order[(order.indexOf(theme) + 1) % order.length];
    try { localStorage.setItem("webchat-theme", theme); } catch (error) { /* storage blocked */ }
    applyTheme();
  });
  applyTheme();

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options, cache: "no-store",
      headers: { "X-Webchat-Token": token, ...(options.headers || {}) },
    });
    if (response.status === 401) {
      unauthorized = true;
      showBanners();
      throw new Error("unauthorized");
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    if (data.now) skew = data.now - Date.now();
    return data;
  }

  const nearBottom = () => log.scrollHeight - log.scrollTop - log.clientHeight < 120;

  function place(ev) {
    const old = byKey.get(ev.key);
    if (ev.kind === "gone") {
      // The server folded this event into another one.
      if (old) {
        items.splice(items.indexOf(old), 1);
        old.node.remove();
        byKey.delete(ev.key);
      }
      return;
    }
    const node = render(doc, ev);
    if (old) {
      // Keep expanded tools expanded when their output arrives.
      const wasOpen = old.node.querySelector && old.node.querySelector("details[open]");
      const details = node.querySelector && node.querySelector("details");
      if (wasOpen && details) details.open = true;
      const index = items.indexOf(old);
      const prev = items[index - 1], next = items[index + 1];
      if ((!prev || before(prev.ev, ev)) && (!next || before(ev, next.ev))) {
        old.node.replaceWith(node);
        old.node = node;
        old.ev = ev;
        return;
      }
      items.splice(index, 1);
      old.node.remove();
    }
    let low = 0, high = items.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (before(items[mid].ev, ev)) low = mid + 1; else high = mid;
    }
    const item = { ev, node };
    if (low < items.length) list.insertBefore(node, items[low].node); else list.appendChild(node);
    items.splice(low, 0, item);
    byKey.set(ev.key, item);
    if (ev.kind !== "web" && typeof ev.ord === "number") minOrd = Math.min(minOrd, ev.ord);
  }

  function apply(events, keepView) {
    const stick = !keepView && nearBottom();
    const height = log.scrollHeight, top = log.scrollTop;
    for (const ev of events) place(ev);
    if (keepView) log.scrollTop = top + (log.scrollHeight - height);
    else if (stick) log.scrollTop = log.scrollHeight;
  }

  function banner(text, command, bad) {
    const node = element(doc, "div", "banner" + (bad ? " bad" : ""), text);
    if (command) {
      node.appendChild(doc.createTextNode(" "));
      node.appendChild(element(doc, "code", "", command));
    }
    return node;
  }

  function showBanners() {
    const shown = [];
    const rearm = status.rearm || "/webchat";
    if (unauthorized) {
      shown.push(banner("This page needs its access token: open the whole URL that webchat start printed" +
        " (it ends with #t=…).", "", true));
    } else if (!reachable) {
      shown.push(banner("Cannot reach the webchat server: it stopped, or the network is down. Retrying…", "", true));
    } else if (status.agent_alive === false) {
      shown.push(banner("The agent session has exited. Commands sent now are only logged.", "", true));
    } else {
      if (status.cleared) {
        shown.push(banner("The agent's context was cleared or switched, so it no longer listens here." +
          " Type this in its terminal:", rearm));
      } else if (status.delivery === "wait" && status.listening === false && status.quiet_for >= 15) {
        shown.push(banner("No listener is armed: new commands wait until the agent re-arms it, usually when" +
          " its turn ends. If nothing happens, type this in its terminal:", rearm));
      }
      const now = Date.now() + skew;
      const late = items.filter(({ ev }) => ev.kind === "web" && (ev.state === "failed" ||
        (ev.state === "queued" && now - ev.ts > (status.undelivered_after || 30) * 1000 && !status.busy)));
      if (late.length) {
        const numbers = late.map(({ ev }) => "#" + ev.n).join(", ");
        const error = late.map(({ ev }) => ev.error).find(Boolean);
        shown.push(banner(`Not delivered yet: ${numbers}.` + (error ? ` ${error}.` : "") +
          (status.delivery === "native" ? " Is the agent's terminal still open? To reconnect, type in it:" :
            " To reconnect, type in the agent's terminal:"), rearm));
      }
    }
    if (sendError) shown.push(banner(`Sending failed: ${sendError}`, "", true));
    banners.replaceChildren(...shown);
  }

  function showStatus() {
    const name = (status.cwd || "").split("/").filter(Boolean).pop() || "";
    const label = [status.client, name, status.title].filter(Boolean).join(" · ") || "webchat";
    title.textContent = label;
    doc.title = "webchat · " + label;
    let state = "ok";
    if (!reachable || unauthorized || status.agent_alive === false) state = "bad";
    else if (status.cleared || (status.delivery === "wait" && status.listening === false)) state = "warn";
    dot.className = "state " + state;
    dot.title = state === "ok" ? "connected; the agent takes commands" :
      state === "warn" ? "connected; no listener armed right now" : "disconnected";
    working.hidden = !status.busy || !reachable;
    showBanners();
  }

  const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

  async function poll() {
    while (!unauthorized) {
      try {
        const query = initialized ? `after=${cursor}&sv=${version}&wait=1` : "init=1&wait=1";
        const data = await api("/api/events?" + query);
        reachable = true;
        if (data.loading) {
          status = data.status || status;
          showStatus();
          await sleep(500);
          continue;
        }
        if (initialized && !data.init && data.server !== server) {
          // The server restarted under the same URL: its cursors mean something else now.
          initialized = false;
          continue;
        }
        server = data.server;
        if (data.init) {
          initialized = true;
          older.hidden = !data.has_older;
        }
        apply(data.events || []);
        cursor = data.cursor;
        version = data.sv;
        status = data.status || status;
        showStatus();
      } catch (error) {
        if (unauthorized) break;
        reachable = false;
        showStatus();
        await sleep(3000);
      }
    }
  }

  older.addEventListener("click", async () => {
    older.disabled = true;
    try {
      const data = await api(`/api/older?before=${Number.isFinite(minOrd) ? minOrd : Number.MAX_SAFE_INTEGER}`);
      apply(data.events || [], true);
      older.hidden = !data.has_older;
    } catch (error) {
      sendError = String(error.message || error);
      showBanners();
    } finally {
      older.disabled = false;
    }
  });

  const autosize = () => { input.rows = Math.min(8, Math.max(1, input.value.split("\n").length)); };
  input.addEventListener("input", autosize);
  let shift = false;
  input.addEventListener("keydown", (event) => {
    shift = event.shiftKey;
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    }
  });
  // Android keyboards often send Enter while a word is still being composed; the line break it would
  // insert is the reliable signal there.
  input.addEventListener("beforeinput", (event) => {
    if ((event.inputType === "insertLineBreak" || event.inputType === "insertParagraph") && !shift) {
      event.preventDefault();
      submit();
    }
  });
  async function submit(event) {
    if (event) event.preventDefault();
    const text = input.value;
    if (!text.trim() || sendButton.disabled) return;
    sendButton.disabled = true;
    try {
      await api("/api/send", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }),
      });
      input.value = "";
      sendError = "";
      autosize();
      log.scrollTop = log.scrollHeight;
    } catch (error) {
      sendError = String(error.message || error);
    } finally {
      sendButton.disabled = false;
      showBanners();
    }
  }
  form.addEventListener("submit", submit);

  if (!token) unauthorized = true;
  showStatus();
  setInterval(showBanners, 5000);
  poll();
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { markdown, inline, render, safeLink };
} else if (typeof document !== "undefined") {
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", main);
  else main();
}
