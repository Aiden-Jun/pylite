"use strict";
const $ = (id) => document.getElementById(id);
const isMac = /Mac|iPhone|iPad/.test(navigator.platform);
const MOD = isMac ? "Cmd" : "Ctrl";

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function api(action, body = {}) {
  let response;
  try {
    response = await fetch("/api/" + action, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    throw new Error("PyLite isn't running. Start it again to carry on.");
  }
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.message), { status: response.status });
  return data;
}

// Wraps button actions so any problem is shown instead of lost.
const guard = (action) => async (...args) => {
  try { return await action(...args); } catch (error) { await tell(error.message); }
};

/* ---------- Dialogs ---------- */

// Shows a dialog and resolves to {choice, value}. `submit` can throw to keep it open.
let dialogs = Promise.resolve();
function ask(options) {
  const result = dialogs.then(() => showDialog(options));
  dialogs = result.catch(() => {});
  return result;
}

function showDialog({ title, text = "", input, list, buttons, submit }) {
  const dialog = $("dialog"), field = $("dialog-input");
  return new Promise((resolve) => {
    let busy = false;
    const finish = (choice) => { dialog.close(); resolve({ choice, value: field.value.trim() }); };
    const choose = async (choice) => {
      if (busy) return;
      busy = true;
      try {
        if (submit && choice !== "cancel") await submit(choice, field.value.trim());
        finish(choice);
      } catch (error) {
        $("dialog-problem").textContent = error.message;
      } finally { busy = false; }
    };
    $("dialog-title").textContent = title;
    $("dialog-text").textContent = text;
    $("dialog-problem").textContent = "";
    field.hidden = input === undefined;
    field.value = input || "";
    $("dialog-list").hidden = !list;
    $("dialog-list").replaceChildren();
    $("dialog-buttons").replaceChildren(...buttons.map(([label, choice], index) =>
      el("button", {
        type: "button", textContent: label,
        className: index === buttons.length - 1 ? "primary" : "", onclick: () => choose(choice),
      })));
    dialog.querySelector("form").onsubmit = (event) => {
      event.preventDefault();
      choose(buttons[buttons.length - 1][1]);
    };
    dialog.oncancel = (event) => { event.preventDefault(); finish("cancel"); };
    dialog.showModal();
    if (input !== undefined) {
      field.focus();
      const dot = field.value.lastIndexOf(".");
      field.setSelectionRange(0, dot > 0 ? dot : field.value.length);
    } else $("dialog-buttons").lastChild.focus();
    if (list) list($("dialog-list"));
  });
}

const tell = (title) => ask({ title, buttons: [["OK", "cancel"]] });

/* ---------- Editor ---------- */

const KEYWORDS = ("False None True and as assert break class continue def del elif else except finally for from " +
  "global if import in is lambda not or pass raise return try while with abs all any bool chr dict enumerate " +
  "filter float format input int isinstance len list map max min open ord print range reversed round set " +
  "sorted str sum super tuple type zip append random math time").split(" ");

function complete(editor) {
  const cursor = editor.getCursor();
  const before = editor.getLine(cursor.line).slice(0, cursor.ch);
  const word = /[A-Za-z_]\w*$/.exec(before)?.[0] || "";
  if (word.length < 2) return null;
  const seen = new Set(KEYWORDS);
  for (const match of editor.getValue().matchAll(/[A-Za-z_]\w{2,}/g)) seen.add(match[0]);
  const list = [...seen].filter((w) => w.startsWith(word) && w !== word).sort().slice(0, 8);
  return list.length ? {
    list, from: CodeMirror.Pos(cursor.line, cursor.ch - word.length), to: cursor,
  } : null;
}

const editor = CodeMirror($("editor"), {
  mode: null, theme: "pylite", lineNumbers: true, indentUnit: 4, tabSize: 4,
  autoCloseBrackets: true, matchBrackets: true, styleActiveLine: true,
  inputStyle: "contenteditable", screenReaderLabel: "Code editor",
  extraKeys: {
    Tab: (cm) => cm.somethingSelected() ? cm.execCommand("indentMore") : cm.execCommand("insertSoftTab"),
    "Shift-Tab": "indentLess",
    Backspace: (cm) => {
      const { line, ch } = cm.getCursor();
      const before = cm.getLine(line).slice(0, ch);
      if (cm.somethingSelected() || !ch || ch % 4 || /[^ ]/.test(before)) return CodeMirror.Pass;
      cm.replaceRange("", CodeMirror.Pos(line, ch - 4), CodeMirror.Pos(line, ch), "+delete");
    },
    "Ctrl-/": "toggleComment", "Cmd-/": "toggleComment",
    Esc: (cm) => cm.getInputField().blur(), // lets keyboard users leave the editor
  },
});
editor.getWrapperElement().hidden = true;

editor.on("inputRead", (cm, change) => {
  if (!/^\w$/.test(change.text[0]) || !isPython(active)) return;
  if (/string|comment/.test(cm.getTokenTypeAt(cm.getCursor()) || "")) return;
  cm.showHint({
    hint: complete, completeSingle: false,
    // Enter always starts a new line. Only Tab accepts a suggestion.
    customKeys: {
      Up: (_, menu) => menu.moveFocus(-1), Down: (_, menu) => menu.moveFocus(1),
      Tab: (_, menu) => menu.pick(), Esc: (_, menu) => menu.close(),
    },
  });
});

/* ---------- Open files ---------- */

const tabs = new Map(); // path -> {path, doc, version, crlf, clean, checkTimer, marks}
let active = null;
const isPython = (tab) => !!tab && /\.pyw?$/i.test(tab.path);
const isDirty = (tab) => !tab.doc.isClean(tab.clean);
const baseName = (path) => path.split("/").pop();

function addTab(path, file) {
  const doc = CodeMirror.Doc(file.text, /\.pyw?$/i.test(path) ? "python" : null);
  const tab = { path, doc, version: file.version, crlf: file.crlf, clean: doc.changeGeneration(true), marks: [] };
  doc.on("change", () => { clearErrorLine(tab); drawTabs(); scheduleCheck(tab, 900); });
  tabs.set(path, tab);
  return tab;
}

async function openFile(path) {
  const tab = tabs.get(path) || addTab(path, await api("read", { path }));
  show(tabs.get(path) || tab);
}

function show(tab) {
  active = tab;
  editor.getWrapperElement().hidden = !tab;
  $("empty").hidden = !!tab;
  if (tab) {
    if (editor.getDoc() !== tab.doc) editor.swapDoc(tab.doc);
    editor.setOption("mode", isPython(tab) ? "python" : null);
    editor.refresh();
    editor.focus();
    scheduleCheck(tab, 0);
  }
  showHintFor(tab);
  drawTabs();
  markOpenRow();
}

function drawTabs() {
  $("tabs").replaceChildren(...[...tabs.values()].map((tab) => {
    const name = baseName(tab.path), dirty = isDirty(tab);
    return el("div", { className: "file-tab" + (tab === active ? " active" : "") },
      Object.assign(el("button", { textContent: name + (dirty ? " *" : ""), title: tab.path, onclick: () => show(tab) }),
        { role: "tab", ariaSelected: String(tab === active) }),
      Object.assign(el("button", { className: "close", textContent: "\u00d7", onclick: guard(() => closeTab(tab)) }),
        { ariaLabel: "Close " + name }));
  }));
  $("save").disabled = !active || !isDirty(active);
  $("run").disabled = !isPython(active);
  document.title = (active ? baseName(active.path) + " - " : "") + "PyLite";
}

function dropTab(tab) {
  const order = [...tabs.values()], index = order.indexOf(tab);
  tabs.delete(tab.path);
  clearTimeout(tab.checkTimer);
  if (tab === active) show(order[index + 1] || order[index - 1] || null);
  else drawTabs();
}

async function closeTab(tab) {
  if (isDirty(tab)) {
    const { choice } = await ask({
      title: `Save ${baseName(tab.path)} before closing?`,
      buttons: [["Cancel", "cancel"], ["Don't save", "drop"], ["Save", "save"]],
    });
    if (choice === "cancel" || (choice === "save" && !(await save(tab)))) return false;
  }
  dropTab(tab);
  return true;
}

// Saves run one at a time, so two quick ones can't trip over each other.
let saving = Promise.resolve(true);
function save(tab) {
  const result = saving.then(() => saveNow(tab));
  saving = result.catch(() => {});
  return result;
}

async function saveNow(tab) {
  if (!isDirty(tab)) return true;
  const send = async (version) => {
    const clean = tab.doc.changeGeneration(true);
    const saved = await api("write", { path: tab.path, text: tab.doc.getValue(), version, crlf: tab.crlf });
    tab.version = saved.version;
    tab.clean = clean;
  };
  try {
    await send(tab.version);
  } catch (error) {
    if (error.status !== 409) throw error;
    const { choice } = await ask({
      title: `${baseName(tab.path)} was changed outside PyLite`,
      text: "Keep the version you have here, or load the other one? The one you don't pick is lost.",
      buttons: [["Cancel", "cancel"], ["Load the other one", "load"], ["Keep mine", "keep"]],
    });
    if (choice === "cancel") return false;
    if (choice === "keep") await send(null);
    else await reload(tab);
  }
  drawTabs();
  refreshTree();
  return true;
}

async function reload(tab) {
  const file = await api("read", { path: tab.path });
  if (file.text !== tab.doc.getValue()) tab.doc.setValue(file.text);
  Object.assign(tab, { version: file.version, crlf: file.crlf, clean: tab.doc.changeGeneration(true) });
  drawTabs();
}

/* ---------- Mistakes, shown while typing ---------- */

function scheduleCheck(tab, delay) {
  clearTimeout(tab.checkTimer);
  if (isPython(tab)) tab.checkTimer = setTimeout(() => check(tab).catch(() => {}), delay);
}

async function check(tab) {
  const generation = tab.doc.changeGeneration();
  const { error } = await api("check", { text: tab.doc.getValue() });
  if (!tab.doc.isClean(generation)) return; // edited meanwhile; another check is coming
  tab.marks.forEach((clear) => clear());
  tab.marks = [];
  tab.problem = error;
  if (error) {
    const line = Math.min(error.line - 1, tab.doc.lastLine());
    const text = tab.doc.getLine(line);
    const start = Math.min(Math.max(error.column - 1, 0), Math.max(text.length - 1, 0));
    const length = /^\w+/.exec(text.slice(start))?.[0].length || 1;
    const mark = tab.doc.markText({ line, ch: start }, { line, ch: start + length }, { className: "typo" });
    const handle = tab.doc.addLineClass(line, "wrap", "typo-line");
    tab.marks = [() => mark.clear(), () => tab.doc.removeLineClass(handle, "wrap", "typo-line")];
  }
  if (tab === active) showHintFor(tab);
}

function showHintFor(tab) {
  const problem = isPython(tab) && tab.problem;
  $("hint").className = problem ? "bad" : "";
  $("hint").textContent = problem ? `Line ${problem.line}: ${problem.help || problem.message}`
    : tab ? `${MOD}+Enter runs. ${MOD}+S saves.` : "";
}

function clearErrorLine(tab) {
  if (tab.errorLine) tab.doc.removeLineClass(tab.errorLine, "wrap", "error-line");
  tab.errorLine = null;
}

/* ---------- File list ---------- */

const expanded = new Set();
let treeRun = 0;

async function refreshTree() {
  const run = ++treeRun;
  const build = async (path, depth) => {
    const rows = [];
    for (const entry of (await api("list", { path })).entries) {
      const open = expanded.has(entry.path);
      const name = el("button", {
        className: "name", title: entry.path,
        textContent: entry.dir ? `${open ? "\u25be" : "\u25b8"} ${entry.name}` : entry.name,
        onclick: guard(async () => {
          if (!entry.dir) return openFile(entry.path);
          open ? expanded.delete(entry.path) : expanded.add(entry.path);
          await refreshTree();
        }),
      });
      if (entry.dir) name.ariaExpanded = String(open);
      name.style.paddingLeft = 12 + depth * 14 + "px";
      const more = el("button", { className: "more", textContent: "\u2026", onclick: guard(() => fileMenu(entry)) });
      more.ariaLabel = "Rename or delete " + entry.name;
      const row = el("div", { className: "row" }, name, more);
      row.dataset.path = entry.path;
      rows.push(row);
      if (entry.dir && open) {
        try { rows.push(...await build(entry.path, depth + 1)); } catch { expanded.delete(entry.path); }
      }
    }
    return rows;
  };
  try {
    const rows = await build("", 0);
    if (run !== treeRun) return;
    const focused = document.activeElement.closest?.(".row")?.dataset.path;
    $("tree").replaceChildren(...(rows.length ? rows : [el("p", { className: "none", textContent: "No files yet." })]));
    markOpenRow();
    if (focused) [...$("tree").children].find((r) => r.dataset.path === focused)?.firstChild.focus();
  } catch (error) {
    if (run === treeRun) $("tree").replaceChildren(el("p", { className: "none", textContent: error.message }));
  }
}

function markOpenRow() {
  for (const row of $("tree").children) row.classList.toggle("open", !!active && row.dataset.path === active.path);
}

async function newFile(folder = "") {
  let path;
  const { choice } = await ask({
    title: folder ? `New file in ${folder}` : "Name your new file", input: "program.py",
    buttons: [["Cancel", "cancel"], ["Create", "create"]],
    submit: async (_, value) => {
      if (value && !value.includes(".")) value += ".py";
      if (value.includes("/")) throw new Error("Names can't contain /");
      path = (folder ? folder + "/" : "") + value;
      await api("create", { path });
    },
  });
  if (choice !== "create") return;
  if (folder) expanded.add(folder);
  await refreshTree();
  await openFile(path);
}

async function fileMenu(entry) {
  const affected = () => [...tabs.values()].filter((t) => t.path === entry.path || t.path.startsWith(entry.path + "/"));
  const { choice } = await ask({
    title: entry.name, input: entry.name,
    text: "Type a new name to rename it.",
    buttons: [["Cancel", "cancel"], ...(entry.dir ? [["New file inside", "new"]] : []), ["Delete", "delete"], ["Rename", "rename"]],
    submit: async (picked, value) => {
      if (picked !== "rename" || value === entry.name) return;
      await saving; // don't rename a file halfway through saving it
      const { path } = await api("rename", { path: entry.path, name: value });
      const moved = new Map(affected().map((tab) => [tab, path + tab.path.slice(entry.path.length)]));
      const order = [...tabs.values()];
      tabs.clear();
      for (const tab of order) {
        if (moved.has(tab)) tab.path = moved.get(tab);
        tabs.set(tab.path, tab);
      }
      if (active && moved.has(active)) editor.setOption("mode", isPython(active) ? "python" : null);
    },
  });
  if (choice === "new") return newFile(entry.path);
  if (choice === "delete") {
    const { choice: sure } = await ask({
      title: `Delete ${entry.name}?`, text: "This can't be undone.",
      buttons: [["Delete", "delete"], ["Keep it", "cancel"]],
    });
    if (sure !== "delete") return;
    await saving;
    await api("delete", { path: entry.path });
    affected().forEach(dropTab);
  }
  drawTabs();
  await refreshTree();
}

async function chooseFolder() {
  let current;
  const { choice } = await ask({
    title: "Open a folder", buttons: [["Cancel", "cancel"], ["Open this folder", "open"]],
    list: (box) => {
      const visit = async (path) => {
        try {
          const result = await api("browse", { path });
          current = result.path;
          $("dialog-text").textContent = result.path;
          $("dialog-problem").textContent = "";
          const go = (label, target) => el("button", { type: "button", textContent: label, onclick: () => visit(target) });
          box.replaceChildren(
            go("Home", result.home),
            ...(result.parent !== result.path ? [go("\u2191 Up one folder", result.parent)] : []),
            ...result.folders.map((f) => go(f.name, f.path)));
          box.scrollTop = 0;
        } catch (error) { $("dialog-problem").textContent = error.message; }
      };
      visit();
    },
  });
  if (choice !== "open" || !current) return;
  for (const tab of [...tabs.values()]) if (!(await closeTab(tab))) return;
  const state = await api("open_folder", { path: current });
  expanded.clear();
  showFolder(state);
  await refreshTree();
  if (selected === "shell") await api("shell");
}

function showFolder(state) {
  $("folder-name").textContent = state.name || state.folder;
  $("folder-name").title = state.folder;
}

/* ---------- Output and terminal ---------- */

const terms = {};
let selected = "run";

for (const name of ["run", "shell"]) {
  const term = new Terminal({ fontFamily: "Menlo, Consolas, 'DejaVu Sans Mono', monospace", scrollback: 5000, cursorBlink: true, screenReaderMode: false });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open($("term-" + name));
  const item = terms[name] = { term, fit, running: false, pending: "", sending: false, replaying: 0 };
  // Keystrokes go in order, bundled while the previous ones are on their way.
  term.onData(async (data) => {
    if (item.replaying || !item.running) return;
    item.pending += data;
    if (item.sending) return;
    item.sending = true;
    try {
      while (item.pending) {
        const chunk = item.pending;
        item.pending = "";
        await api("type", { term: name, data: chunk });
      }
    } catch { item.pending = ""; } finally { item.sending = false; }
  });
  term.onResize(({ rows, cols }) => api("resize", { term: name, rows, cols }).catch(() => {}));
  term.attachCustomKeyEventHandler((event) => !((isMac ? event.metaKey : event.ctrlKey) && event.key === "Enter"));
}

function fitTerm() {
  if ($("term-" + selected).clientHeight > 20) terms[selected].fit.fit();
}

function selectPanel(name) {
  selected = name;
  for (const other of ["run", "shell"]) {
    $("term-" + other).hidden = other !== name;
    $("tab-" + other).ariaSelected = String(other === name);
  }
  drawPanel();
  fitTerm();
}

let lastRun = { status: "Press Run to start your program.", error: null, path: null };

function drawPanel() {
  const running = terms.run.running;
  $("stop").hidden = !running;
  $("run").textContent = running ? "Run again" : "Run";
  $("status").textContent = selected === "shell" ? "" : lastRun.status;
  const error = selected === "run" && lastRun.error;
  $("error").hidden = !error;
  if (error) {
    $("error-title").textContent = (error.line ? `Line ${error.line}: ` : "") + error.kind + (error.message ? `: ${error.message}` : "");
    $("error-help").textContent = error.help;
    $("error-go").hidden = !error.line;
  }
}

async function goToError() {
  const { error, path } = lastRun;
  if (!error?.line || !path) return;
  await openFile(path);
  const tab = tabs.get(path);
  const line = Math.min(error.line - 1, tab.doc.lastLine());
  clearErrorLine(tab);
  tab.errorLine = tab.doc.addLineClass(line, "wrap", "error-line");
  editor.setCursor({ line, ch: 0 });
  editor.scrollIntoView(null, 80);
}

async function run() {
  if (!isPython(active)) return;
  const path = active.path;
  for (const tab of [...tabs.values()]) if (isDirty(tab) && !(await save(tab))) return;
  tabs.forEach(clearErrorLine);
  selectPanel("run");
  await api("run", { path });
  terms.run.term.focus();
}

function onEvent(event) {
  const item = terms[event.term];
  if (event.type === "snapshot") {
    item.running = event.running;
    item.replaying++;
    item.term.reset();
    // Old output can contain questions to the terminal; don't answer them again.
    item.term.write(event.data, () => { item.replaying--; });
    if (event.term === "run" && event.running) lastRun = { status: "Running", error: null };
  } else if (event.type === "start") {
    item.running = true;
    item.pending = "";
    item.term.reset();
    if (event.term === "run") lastRun = { status: "Running", error: null };
  } else if (event.type === "output") {
    item.term.write(event.data);
  } else if (event.type === "exit") {
    item.running = false;
    if (event.term === "run") {
      const status = event.code === 0 ? "Finished" : event.error ? "Stopped by an error"
        : event.code < 0 ? "Stopped" : `Finished with code ${event.code}`;
      lastRun = { status, error: event.error, path: event.path };
      refreshTree();
    } else item.term.write("\r\n[Terminal closed. Click the Terminal tab to start a new one.]\r\n");
  }
  drawPanel();
}

function connect() {
  const events = new EventSource("/events");
  let timer;
  events.onmessage = (message) => onEvent(JSON.parse(message.data));
  events.onopen = () => { clearTimeout(timer); timer = null; $("offline").hidden = true; fitAll(); };
  events.onerror = () => {
    if (events.readyState === EventSource.CLOSED) $("offline").hidden = false;
    else timer ||= setTimeout(() => { $("offline").hidden = false; }, 4000);
  };
}

function fitAll() {
  fitTerm();
  const { rows, cols } = terms[selected].term;
  for (const name of ["run", "shell"]) api("resize", { term: name, rows, cols }).catch(() => {});
}

/* ---------- Layout and settings ---------- */

const settings = { theme: "dark", fontSize: 15 };

function applySettings() {
  document.documentElement.dataset.theme = settings.theme;
  document.documentElement.style.setProperty("--size", settings.fontSize + "px");
  $("theme").textContent = settings.theme === "dark" ? "Light" : "Dark";
  const style = getComputedStyle(document.documentElement);
  const color = (name) => style.getPropertyValue(name).trim();
  const light = settings.theme === "light";
  for (const { term } of Object.values(terms)) {
    term.options.fontSize = settings.fontSize - 1;
    term.options.theme = {
      background: color("--bg"), foreground: color("--text"), cursor: color("--link"),
      cursorAccent: color("--bg"), selectionBackground: color("--select"),
      ...(light ? { yellow: "#7a5b00", brightYellow: "#7a5b00", white: "#55636c", brightWhite: "#101416", green: "#2f6b1c", brightGreen: "#2f6b1c", cyan: "#0b6b78", brightCyan: "#0b6b78" } : { blue: "#62b8ec", brightBlack: "#82919b" }),
    };
  }
  editor.refresh();
  fitTerm();
}

function change(update) {
  Object.assign(settings, update);
  settings.fontSize = Math.max(10, Math.min(settings.fontSize, 32));
  applySettings();
  api("save_settings", settings).catch(() => {});
}

function setPanelHeight(height) {
  const limit = $("work").clientHeight - 160;
  $("panel").style.height = Math.max(90, Math.min(height, limit)) + "px";
}

$("splitter").onpointerdown = (event) => {
  const start = event.clientY, height = $("panel").offsetHeight;
  $("splitter").setPointerCapture(event.pointerId);
  $("splitter").onpointermove = (move) => setPanelHeight(height + start - move.clientY);
};
$("splitter").onpointerup = $("splitter").onpointercancel = () => { $("splitter").onpointermove = null; };
$("splitter").onkeydown = (event) => {
  const step = { ArrowUp: 24, ArrowDown: -24 }[event.key];
  if (step) { event.preventDefault(); setPanelHeight($("panel").offsetHeight + step); }
};
new ResizeObserver(() => editor.refresh()).observe($("editor"));
const termResize = new ResizeObserver(fitTerm);
termResize.observe($("term-run"));
termResize.observe($("term-shell"));

$("run").onclick = guard(run);
$("stop").onclick = guard(() => api("stop", { term: "run" }));
$("save").onclick = guard(() => active && save(active));
$("new-file").onclick = guard(() => newFile());
$("open-folder").onclick = guard(chooseFolder);
$("error-go").onclick = guard(goToError);
$("theme").onclick = () => change({ theme: settings.theme === "dark" ? "light" : "dark" });
$("smaller").onclick = () => change({ fontSize: settings.fontSize - 1 });
$("bigger").onclick = () => change({ fontSize: settings.fontSize + 1 });
$("tab-run").onclick = () => selectPanel("run");
$("tab-shell").onclick = guard(async () => {
  selectPanel("shell");
  await api("shell");
  terms.shell.term.focus();
});
$("run").title = `${MOD}+Enter`;
$("save").title = `${MOD}+S`;

window.addEventListener("keydown", (event) => {
  if (!(isMac ? event.metaKey : event.ctrlKey) || event.altKey || $("dialog").open) return;
  const action = { s: () => active && save(active), enter: run }[event.key.toLowerCase()];
  // In the terminal, Ctrl+S belongs to the program that's running.
  if (!action || (!isMac && event.key.toLowerCase() === "s" && event.target.closest?.(".term"))) return;
  event.preventDefault();
  event.stopPropagation();
  if (!event.repeat) guard(action)();
}, true);

window.addEventListener("beforeunload", (event) => {
  if ([...tabs.values()].some(isDirty)) event.preventDefault();
});

// Pick up changes made elsewhere, but never touch a file with unsaved edits.
window.addEventListener("focus", async () => {
  refreshTree();
  for (const tab of tabs.values()) {
    if (isDirty(tab)) continue;
    try {
      const file = await api("read", { path: tab.path });
      if (file.version !== tab.version && !isDirty(tab)) await reload(tab);
    } catch { /* deleted or unreadable: keep what's on screen */ }
  }
});

guard(async () => {
  const state = await api("state");
  Object.assign(settings, state.settings);
  applySettings();
  showFolder(state);
  connect();
  await refreshTree();
  const first = (await api("list", { path: "" })).entries.find((entry) => /\.py$/.test(entry.name));
  if (first) await openFile(first.path);
})();
