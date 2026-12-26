/* The page: routing, the event stream, and the wiring between them.
 *
 * One window, one shape: the tasks on the left, one big pane for the task in
 * hand, and two small panes stacked beside it. The tabs change what fills them
 * — in the task view the big pane is the conversation and the small ones are
 * this task's files and the file you opened; in the files view the file being
 * read takes the big pane and the small ones become the folder and the file
 * areas. A task is one piece of work with the agent, from the request to the
 * files it leaves behind; a *run* in this app means what the lab platform does
 * with those files, and nothing else.
 *
 * Both views are addressable — #/task/<id> and #/files?root=…&path=…&file=… —
 * so any screen can be linked, reloaded or screenshotted.
 *
 * The browser holds no agent state. Everything on screen came from a snapshot
 * or from an event, and a reload rebuilds it from the server. */

import { api } from "./api.js";
import { el, clear, bytes, when, plural, toast, confirmDialog, promptDialog, infoDialog } from "./dom.js";
import { Stream } from "./stream.js";
import * as filesUI from "./files.js";

const $ = (id) => document.getElementById(id);

const state = {
  view: "task",
  taskId: null,
  tasks: [],
  app: null,
  source: null,
  lastSeq: 0,
  runState: "idle",
  gate: null,
  busyWith: null,
  alwaysAllow: [],
  scope: { root: "outputs", rel: "" },
  files: { root: "outputs", path: "", current: null },
  expandAll: false,
  steps: 0,
};

let stream = null;

/* ------------------------------------------------------------------ hash -- */
function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [path, query] = raw.split("?");
  const params = new URLSearchParams(query || "");
  const parts = path.split("/").filter(Boolean);
  if (parts[0] === "files") {
    return { view: "files", root: params.get("root") || "outputs",
             path: params.get("path") || "", file: params.get("file") || "" };
  }
  // "run" is the name this view had before; a link from then still opens.
  if ((parts[0] === "task" || parts[0] === "run") && parts[1]) {
    return { view: "task", id: decodeURIComponent(parts[1]) };
  }
  return { view: "task", id: null };
}

function goTask(id) {
  location.hash = `#/task/${encodeURIComponent(id)}`;
}

function goFiles(root, path = "", file = "") {
  const params = new URLSearchParams({ root, path });
  if (file) params.set("file", file);
  location.hash = `#/files?${params.toString()}`;
}

/* ----------------------------------------------------------------- chrome -- */
function paintTopMeta() {
  const host = clear($("topmeta"));
  if (!state.app) return;
  // The model and the platform live in the status bar; up here only what is
  // wrong or busy earns the space.
  if (!state.app.api_key_set) {
    host.append(el("span", { class: "chip warn", text: "no API key" }));
  }
  if (state.busyWith && state.busyWith !== state.taskId) {
    const other = state.tasks.find((run) => run.id === state.busyWith);
    host.append(el("button", {
      class: "chip info",
      text: `working: ${other?.title || state.busyWith}`,
      onclick: () => goTask(state.busyWith),
    }));
  }
}

/* The status bar reads like Maestro's footer: the value, and under it what the
 * value is. Everything in it is already known to the page; it just says so. */
function paintStatus() {
  const words = { idle: "idle", running: "working", waiting: "needs you" };
  const field = (id) => $(id).parentElement;
  $("sb-state").textContent = words[state.runState] || state.runState;
  field("sb-state").classList.toggle("live", state.runState === "running");
  field("sb-state").classList.toggle("alert", state.runState === "waiting");
  $("sb-task").textContent = state.taskId || "—";
  $("sb-steps").textContent = String(state.steps);
  if (state.app) {
    $("sb-model").textContent = state.app.model || "—";
    $("sb-platform").textContent = state.app.platform?.name || "—";
    paintThinking();
  }
}

/* How hard the model thinks. The default is in .env and the lab sets it there;
 * this is for the turn in front of you, and it wins while it is set. A level
 * is a ceiling the model need not use, so the words say "on" and then how far
 * it may go — not "fast" and "careful", which would promise more than it does. */
const THINKING_WORDS = { off: "off", on: "on · default", low: "on · low",
                         medium: "on · medium", xhigh: "on · xhigh" };

function paintThinking() {
  const reasoning = state.app?.reasoning;
  const node = $("sb-thinking");
  if (!reasoning) return;
  const fromFile = reasoning.env_error
    ? "from .env (unreadable)"
    : `from .env (${THINKING_WORDS[reasoning.env_choice] || reasoning.env_choice})`;
  // paintStatus runs on every event of a turn. Rebuilding the list each time
  // would shut the menu in the hand of whoever just opened it, so the options
  // are rebuilt only when they would read differently.
  const shape = `${(reasoning.options || []).join(",")}|${fromFile}`;
  if (node.dataset.shape !== shape) {
    clear(node).append(...(reasoning.options || []).map((value) =>
      el("option", { value }, value === "env" ? fromFile : THINKING_WORDS[value] || value)));
    node.dataset.shape = shape;
  }
  node.value = reasoning.chosen ? reasoning.choice : "env";
  node.dataset.chosen = String(Boolean(reasoning.chosen));
  node.title = reasoning.env_error
    || (reasoning.budget ? `At most ${reasoning.budget} thinking tokens a call `
        + "(OPENLLM_THINKING_BUDGET). A choice here holds until Otto restarts."
      : "The default is in .env; a choice here holds until Otto restarts.");
}

async function chooseThinking(choice) {
  try {
    state.app.reasoning = await api.setReasoning(choice);
    const now = state.app.reasoning;
    toast(now.chosen
      ? `Thinking: ${THINKING_WORDS[now.choice] || now.choice} — from your next request.`
      : `Thinking: back to what .env says (${THINKING_WORDS[now.choice] || now.choice}).`);
  } catch (error) {
    toast(error.message, "bad");
  }
  paintThinking();
}

function paintRunState() {
  const running = state.runState !== "idle";
  $("activity").classList.toggle("off", !running);
  $("stop-task").hidden = !running;
  $("gate-pending").hidden = !(state.gate && state.runState === "waiting");
  const blocked = state.busyWith && state.busyWith !== state.taskId;
  $("send").disabled = running || Boolean(blocked);
  $("composer").disabled = running || Boolean(blocked);
  $("composer-hint").textContent = blocked
    ? "Another task is working. Wait for it, or open it from the top bar."
    : state.runState === "waiting"
      ? "The agent is waiting for your decision above."
      : running
        ? "The agent is working. Stop it to take back the keyboard."
        : "Enter sends · Shift+Enter adds a line";
  document.title = state.runState === "waiting" ? "Needs you · Otto" : "Otto";
  $("favicon").href = state.runState === "waiting"
    ? "/static/favicon-alert.svg" : "/static/favicon.svg";
  paintStatus();
}

/* ------------------------------------------------------------------ tasks -- */
async function loadTasks() {
  const data = await api.conversations();
  state.tasks = data.conversations || [];
  state.busyWith = data.busy_with;
  paintTaskList();
  paintTopMeta();
  paintRunState();
}

function paintTaskList() {
  const host = clear($("rail-body"));
  if (!state.tasks.length) {
    host.append(el("div", { class: "empty" }, [
      el("strong", { text: "No tasks yet" }),
      el("div", { text: "Describe what you need below and the agent starts one." }),
    ]));
    return;
  }
  for (const task of state.tasks) {
    const working = state.busyWith === task.id;
    host.append(el("button", {
      class: "task-row",
      type: "button",
      "aria-current": task.id === state.taskId ? "true" : null,
      onclick: () => goTask(task.id),
    }, [
      el("span", { class: "title", text: task.title || "Untitled task" }),
      el("span", { class: "sub" }, [
        el("span", { text: when(task.updated_at) }),
        el("span", { text: task.message_count === null || task.message_count === undefined
          ? "" : plural(task.message_count, "message", "messages") }),
        working && el("span", { class: "working", text: "working" }),
      ]),
    ]));
  }
}

/* The file areas: the bottom small pane in the files view. */
function paintRoots() {
  filesUI.renderRoots(clear($("roots-body")), state.app?.roots || [], {
    current: state.files.root,
    onPick: (root) => goFiles(root, ""),
  });
}

/* ----------------------------------------------------------------- stream -- */
function applyEvent(event) {
  if (event.seq) {
    if (event.seq <= state.lastSeq) return;
    state.lastSeq = event.seq;
  }
  if (event.type === "state") {
    state.runState = event.state;
    paintRunState();
    return;
  }
  if (event.type === "turn_end") {
    state.runState = "idle";
    state.gate = null;
    paintRunState();
    loadTasks().catch(() => {});
    if (state.view === "task") loadTaskFiles().catch(() => {});
    return;
  }
  if (event.type === "ping") return;
  if (event.type === "tool_call") { state.steps += 1; paintStatus(); }
  if (event.type === "gate") {
    state.gate = event.gate;
    state.runState = "waiting";
    paintRunState();
  }
  if (event.type === "gate_closed") {
    state.gate = null;
    state.runState = "running";
    paintRunState();
  }
  stream.add(event);
}

function connect(id) {
  if (state.source) state.source.close();
  state.lastSeq = 0;
  const source = new EventSource(`/api/conversations/${encodeURIComponent(id)}/stream`);
  state.source = source;
  source.onmessage = (message) => {
    const event = JSON.parse(message.data);
    if (event.type === "snapshot") {
      state.lastSeq = event.seq || 0;
      state.runState = event.state;
      state.gate = event.gate;
      state.alwaysAllow = event.always_allow || [];
      state.steps = (event.events || []).filter((item) => item.type === "tool_call").length;
      stream.reset();
      stream.setExpandAll(state.expandAll);
      for (const item of event.events || []) stream.add(item);
      if (event.gate) stream.showGate(event.gate);
      else if (!(event.events || []).length) showEmptyTask();
      paintRunState();
      return;
    }
    applyEvent(event);
  };
  source.onerror = () => { /* EventSource reconnects on its own */ };
}

async function openTask(id) {
  state.taskId = id;
  $("conv-id").textContent = id;
  stream.reset();
  connect(id);
  const data = await api.conversation(id).catch(() => null);
  if (data) {
    $("conv-title").textContent = data.title || "New task";
    state.scope = data.scope || { root: "outputs", rel: id };
    state.busyWith = data.busy_with;
  }
  paintTaskList();
  paintTopMeta();
  paintRunState();
  // A file from the task before this one has nothing to do with this one.
  showPreviewPane(false);
  await loadTaskFiles().catch(() => {});
}

async function startNewTask() {
  const { id } = await api.newConversation();
  await loadTasks();
  goTask(id);
}

/* ------------------------------------------------------------------ files -- */
async function loadTaskFiles() {
  const host = $("files-body");
  $("files-title").textContent = "Files of this task";
  try {
    const listing = await api.files(state.scope.root, state.scope.rel);
    state.files = { root: state.scope.root, path: state.scope.rel, current: state.files.current };
    filesUI.renderCrumbs($("crumbs"), listing, (rel) => openFolder(state.scope.root, rel));
    filesUI.renderList(host, listing, {
      current: state.files.current,
      onOpenDir: (rel) => openFolder(state.scope.root, rel),
      onOpenFile: (item) => openPreview(item.root, item.rel),
    });
    $("sb-files").textContent = String((listing.files || []).length + (listing.dirs || []).length);
  } catch (error) {
    $("sb-files").textContent = "0";
    clear($("crumbs"));
    clear(host).append(el("div", { class: "empty" }, [
      el("strong", { text: "No files yet" }),
      el("div", { text: "Briefs, washer programs, figures and the work log appear here as "
        + "soon as the agent writes them." }),
    ]));
  }
}

async function openFolder(root, path) {
  if (state.view === "files") { goFiles(root, path); return; }
  state.files = { root, path, current: null };
  const listing = await api.files(root, path);
  filesUI.renderCrumbs($("crumbs"), listing, (rel) => openFolder(root, rel));
  filesUI.renderList($("files-body"), listing, {
    current: null,
    onOpenDir: (rel) => openFolder(root, rel),
    onOpenFile: (item) => openPreview(item.root, item.rel),
  });
}

function previewHost() {
  return state.view === "files" ? $("preview-host-files") : $("preview-host-task");
}

/* The lower small pane either holds a file or says how to put one there. */
function showPreviewPane(open) {
  $("side").classList.toggle("has-preview", open);
  $("preview-close").hidden = !open;
  $("preview-expand").hidden = !open;
  if (!open) {
    state.files.current = null;
    filesUI.renderEmptyPreview($("preview-host-task"), "No file open",
      "Pick a file from the list above to read it here.");
  }
}

async function openPreview(root, rel) {
  state.files.current = rel;
  if (state.view === "task") showPreviewPane(true);
  const host = previewHost();
  filesUI.renderEmptyPreview(host, "Opening", rel);
  let data;
  try {
    data = await api.preview(root, rel);
  } catch (error) {
    filesUI.renderEmptyPreview(host, "Cannot open this file", error.message);
    return;
  }
  if (state.view === "files") {
    const params = new URLSearchParams({ root, path: state.files.path, file: rel });
    history.replaceState(null, "", `#/files?${params.toString()}`);
  }
  filesUI.renderPreview(host, data, {
    onDelete: async (file) => {
      const ok = await confirmDialog({
        title: `Delete ${file.name}?`,
        body: [`${file.path} will be removed from disk. This cannot be undone.`],
        confirm: "Delete the file",
      });
      if (!ok) return;
      await api.deleteFile(file.root, file.rel);
      toast(`Deleted ${file.name}.`);
      state.files.current = null;
      filesUI.renderEmptyPreview(host, "Deleted", `${file.name} is gone.`);
      refreshFileList();
    },
    onRename: async (file) => {
      const name = await promptDialog({
        title: "Rename file", label: "New name", value: file.name, confirm: "Rename",
      });
      if (!name || name === file.name) return;
      const result = await api.renameFile(file.root, file.rel, name);
      toast(`Renamed to ${result.name}.`);
      refreshFileList();
      openPreview(file.root, result.rel);
    },
    onValidate: async (file, button) => {
      const label = button.textContent;
      button.textContent = "Validating…";
      button.disabled = true;
      try {
        const result = await api.validate(file.root, file.rel);
        showValidation(host, result);
      } catch (error) {
        toast(error.message, "bad");
      } finally {
        button.textContent = label;
        button.disabled = false;
      }
    },
  });
}

function showValidation(host, result) {
  const body = host.querySelector(".preview-body");
  if (!body) return;
  body.querySelector(".validation")?.remove();
  const rows = (result.checks || []).map((check) => el("div", { class: `check ${check.verdict || ""}`.trim() }, [
    el("span", { class: "g", text: check.verdict === "pass" ? "✓"
      : check.verdict === "fail" ? "✕" : check.verdict === "warn" ? "!" : "·" }),
    el("span", { class: "t", text: check.text }),
  ]));
  const passed = (result.checks || []).every((check) => check.verdict === "pass");
  body.prepend(el("div", { class: `lint validation ${passed ? "PASS" : "FAIL"}` }, [
    el("h4", { text: passed ? "Validator: all layers passed" : "Validator: not ready" }),
    el("div", { class: "checks" }, rows),
  ]));
}

function refreshFileList() {
  if (state.view === "files") loadFilesView();
  else loadTaskFiles();
}

async function loadFilesView() {
  const { root, path } = state.files;
  $("files-title").textContent = state.app?.roots?.find((item) => item.key === root)?.label || "Files";
  let listing;
  try {
    listing = await api.files(root, path);
  } catch (error) {
    clear($("files-body")).append(el("div", { class: "empty" }, [
      el("strong", { text: "Folder not found" }),
      el("div", { text: error.message }),
    ]));
    return;
  }
  filesUI.renderCrumbs($("crumbs"), listing, (rel) => goFiles(root, rel));
  filesUI.renderList($("files-body"), listing, {
    current: state.files.current,
    onOpenDir: (rel) => goFiles(root, rel),
    onOpenFile: (item) => openPreview(item.root, item.rel),
  });
}

async function uploadFiles(fileList) {
  const { root, path } = state.view === "files" ? state.files : state.scope;
  for (const file of fileList) {
    try {
      await api.upload(root, path, file);
      toast(`Added ${file.name}.`);
    } catch (error) {
      toast(error.message, "bad");
    }
  }
  refreshFileList();
}

/* ------------------------------------------------------ an empty task -- */
// Real requests from this lab's own work, so a first-time user can see the
// register the agent expects rather than guess at it.
const EXAMPLES = [
  "Optimise the BlueWasher wash programme for loosely adherent cells in 384-well plates.",
  "Design a cell painting experiment for three plates of Vero E6 and write the process file.",
  "The last run stopped at the wash step. Read the error and tell me what to do about it.",
];

function showEmptyTask() {
  const lines = EXAMPLES.map((text) => el("button", {
    class: "example",
    type: "button",
    text,
    onclick: () => {
      const box = $("composer");
      box.value = text;
      box.dispatchEvent(new Event("input"));
      box.focus();
    },
  }));
  stream.setPlaceholder(el("div", { class: "block" }, [
    el("div", { class: "block-label", text: "New task" }),
    el("div", { class: "prose quiet" }, [
      el("p", { text: "Say what you want the lab to do. The agent works out the experiment, "
        + "writes the washer programmes and process files the robots run, and asks you "
        + "before anything reaches the hardware." }),
      el("p", { text: "Things people ask it here:" }),
    ]),
    el("div", { class: "examples" }, lines),
  ]));
}

/* ------------------------------------------------------------------ setup -- */
function thinkingLine(reasoning) {
  if (!reasoning) return "—";
  // Nothing is in force: .env holds a switch the service would refuse, and the
  // same error is waiting for the next model call. Say that, not "null".
  if (!reasoning.choice) return `unreadable — ${reasoning.env_error}`;
  const words = THINKING_WORDS[reasoning.choice] || reasoning.choice;
  const where = reasoning.chosen ? "picked in the status bar" : "from .env";
  const cap = reasoning.budget ? `, at most ${reasoning.budget} tokens a call` : "";
  return `${words} — ${where}${cap}`;
}

function openSetup() {
  const info = state.app || {};
  const content = [
    el("h3", { text: "This installation" }),
    el("dl", {}, [
      el("dt", { text: "Model" }), el("dd", { text: info.model || "—" }),
      el("dt", { text: "API key" }), el("dd", { text: info.api_key_set
        ? "found in .env" : "missing — the agent cannot run" }),
      el("dt", { text: "Thinking" }), el("dd", { text: thinkingLine(info.reasoning) }),
      el("dt", { text: "Lab platform" }), el("dd", { text: `${info.platform?.name || "—"} `
        + `${info.platform?.address || ""}`.trim() }),
      el("dt", { text: "Agent output" }), el("dd", { text: info.output_root || "—" }),
      el("dt", { text: "Port" }), el("dd", { text: `${info.port} — set OTTO_WEB_PORT to move it` }),
    ]),
    el("h3", { text: "Tools you stopped being asked about" }),
    state.alwaysAllow.length
      ? el("dl", {}, state.alwaysAllow.flatMap((tool) => [
          el("dt", { text: tool }), el("dd", { text: "runs without asking in this task" })]))
      : el("p", { text: "None. Every tool call still asks." }),
    el("h3", { text: "Keys" }),
    el("dl", {}, [
      el("dt", {}, el("kbd", { text: "Enter" })), el("dd", { text: "send the request" }),
      el("dt", {}, el("kbd", { text: "Shift+Enter" })), el("dd", { text: "new line" }),
      el("dt", {}, el("kbd", { text: "Ctrl+O" })), el("dd", { text: "show or hide every step's output" }),
      el("dt", {}, el("kbd", { text: "Esc" })), el("dd", { text: "close a dialog" }),
    ]),
  ];
  infoDialog("Setup", content);
}

/* ------------------------------------------------------------------ wiring */
function setView(view) {
  state.view = view;
  document.body.dataset.view = view;
  document.querySelectorAll(".tabs button").forEach((button) => {
    if (button.dataset.goto === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  // The rail is the tasks in both views now, so it never changes meaning.
  $("files-open").hidden = view === "files";
  $("side-bottom-title").textContent = view === "files" ? "File areas" : "Preview";
  $("preview-close").hidden = view === "files";
  $("preview-expand").hidden = view === "files";
  if (view === "task") returnToTask();
  paintTaskList();
  if (view === "files") paintRoots();
}

/* Coming back from the files view, the small panes may be pointing at another
 * root entirely. The task view is about this task, so put them back on it, and
 * re-open the file in the pane that is now the one on screen. */
function returnToTask() {
  const { root, rel } = state.scope;
  const inScope = state.files.root === root
    && (state.files.path === rel || state.files.path.startsWith(`${rel}/`));
  if (!inScope) {
    state.files.current = null;
    loadTaskFiles().catch(() => {});
  }
  if (state.files.current) openPreview(state.files.root, state.files.current).catch(() => {});
  else showPreviewPane(false);
}

async function route() {
  const target = parseHash();
  if (target.view === "files") {
    setView("files");
    state.files = { root: target.root, path: target.path, current: target.file || null };
    await loadFilesView();
    if (target.file) await openPreview(target.root, target.file);
    else filesUI.renderEmptyPreview(previewHost(), "No file selected",
      "Pick a file from the list to read it here.");
    return;
  }
  setView("task");
  if (!target.id) {
    const { id } = await api.newConversation();
    goTask(id);
    return;
  }
  if (target.id !== state.taskId) await openTask(target.id);
}

function send() {
  const box = $("composer");
  const text = box.value.trim();
  if (!text) return;
  box.value = "";
  box.style.height = "auto";
  api.send(state.taskId, text).catch((error) => {
    toast(error.message, "bad");
    box.value = text;
  });
}

function wire() {
  stream = new Stream($("stream-inner"), {
    onAnswer: (gateId, choice, message) =>
      api.answer(state.taskId, gateId, choice, message).catch((error) => toast(error.message, "bad")),
    onOpenFile: (link) => {
      if (state.view === "files") goFiles(link.root, link.rel.split("/").slice(0, -1).join("/"), link.rel);
      else openPreview(link.root, link.rel);
    },
  });

  document.querySelectorAll(".tabs button").forEach((button) => {
    button.addEventListener("click", () => {
      if (button.dataset.goto === "files") {
        // Take the folder and the file you already have, not the task's root:
        // the tab changes which pane a file fills, not which file that is.
        goFiles(state.files.root || state.scope.root,
                state.files.path ?? state.scope.rel,
                state.files.current || "");
      }
      else if (state.taskId) goTask(state.taskId);
      else location.hash = "#/task";
    });
  });

  $("new-task").addEventListener("click", () => startNewTask().catch((e) => toast(e.message, "bad")));
  $("rail-refresh").addEventListener("click", () => loadTasks().catch((e) => toast(e.message, "bad")));
  $("files-open").addEventListener("click", () => goFiles(state.files.root, state.files.path));
  $("preview-close").addEventListener("click", () => showPreviewPane(false));
  $("preview-expand").addEventListener("click", () => {
    const rel = state.files.current;
    if (rel) goFiles(state.files.root, rel.split("/").slice(0, -1).join("/"), rel);
  });

  $("send").addEventListener("click", send);
  $("composer").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); send(); }
  });
  $("composer").addEventListener("input", (event) => {
    const box = event.target;
    box.style.height = "auto";
    box.style.height = `${Math.min(box.scrollHeight, 220)}px`;
  });

  $("stop-task").addEventListener("click", () => api.stop(state.taskId).catch(() => {}));
  $("gate-jump").addEventListener("click", () => stream.jumpToGate());

  $("toggle-output").addEventListener("click", () => {
    state.expandAll = !state.expandAll;
    stream.setExpandAll(state.expandAll);
    $("toggle-output").setAttribute("aria-pressed", String(state.expandAll));
    $("toggle-output").textContent = state.expandAll ? "Hide step output" : "Show all output";
  });

  $("rename-task").addEventListener("click", async () => {
    const current = state.tasks.find((task) => task.id === state.taskId);
    const title = await promptDialog({
      title: "Rename task", label: "What should this task be called?",
      value: current?.title || "", confirm: "Rename",
    });
    if (!title) return;
    await api.rename(state.taskId, title);
    $("conv-title").textContent = title;
    loadTasks();
  });

  $("worklog-task").addEventListener("click", async () => {
    try {
      const result = await api.worklog(state.taskId);
      if (!result.rebuilt) { toast(result.message); return; }
      toast(`Work log rebuilt: ${result.path}`);
      await loadTaskFiles();
      openPreview(result.link.root, result.link.rel);
    } catch (error) { toast(error.message, "bad"); }
  });

  $("delete-task").addEventListener("click", async () => {
    const current = state.tasks.find((task) => task.id === state.taskId);
    const name = current?.title || state.taskId;
    // The task's files are not the conversation: delete_conversation drops the
    // messages, and whatever the agent wrote stays where the lab can read it.
    const sure = await confirmDialog({
      title: "Delete this task?",
      body: [`"${name}" and its ${current?.message_count ?? 0} messages are removed from the `
             + "database. This cannot be undone.",
             "Files the agent wrote stay in Agent output; delete them there if you want "
             + "them gone."],
      confirm: "Delete the task",
    });
    if (!sure) return;
    try {
      await api.remove(state.taskId);
      toast("Task deleted.");
      const rest = state.tasks.filter((task) => task.id !== state.taskId);
      await loadTasks();
      if (rest.length) goTask(rest[0].id);
      else startNewTask();
    } catch (error) { toast(error.message, "bad"); }
  });

  $("files-upload-btn").addEventListener("click", () => $("files-input").click());
  $("files-input").addEventListener("change", (event) => {
    uploadFiles(event.target.files);
    event.target.value = "";
  });

  $("setup-btn").addEventListener("click", openSetup);
  $("sb-thinking").addEventListener("change", (event) => chooseThinking(event.target.value));
  $("theme-btn").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("otto-theme", next);
    $("theme-btn").textContent = next === "dark" ? "Light" : "Dark";
  });

  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "o") {
      event.preventDefault();
      $("toggle-output").click();
    }
  });

  // Dropping a file anywhere in the two small panes puts it in the open folder.
  const pane = $("side");
  pane.addEventListener("dragover", (event) => { event.preventDefault(); });
  pane.addEventListener("drop", (event) => {
    event.preventDefault();
    if (event.dataTransfer?.files?.length) uploadFiles(event.dataTransfer.files);
  });

  window.addEventListener("hashchange", () => route().catch((e) => toast(e.message, "bad")));
}

async function boot() {
  const saved = localStorage.getItem("otto-theme");
  const theme = saved || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  document.documentElement.dataset.theme = theme;
  $("theme-btn").textContent = theme === "dark" ? "Light" : "Dark";

  wire();
  state.app = await api.state().catch(() => null);
  await loadTasks().catch(() => {});
  await route().catch((error) => toast(error.message, "bad"));
  if (state.app && !state.app.api_key_set) {
    toast("No OPENLLM_API_KEY in .env — browsing works, running the agent will not.", "bad");
  }
}

boot();
