/* The file manager: the list, the breadcrumbs and the preview.
 *
 * The preview covers what this system reads and writes — design briefs (.md),
 * process files (.py), washer programs (.prog), transfer maps and results
 * (.csv), the submission journal (.jsonl), the work log (.ipynb), plate images
 * (.png/.tif) and plain configuration. Anything else says so in a sentence and
 * offers the download, which is the honest answer rather than a blank pane. */

import { api } from "./api.js";
import { el, clear, bytes, when, plural, toast } from "./dom.js";

export function renderCrumbs(host, listing, onNavigate) {
  clear(host);
  (listing.breadcrumbs || []).forEach((crumb, index, all) => {
    const last = index === all.length - 1;
    host.append(last
      ? el("span", { text: crumb.label })
      : el("button", { text: crumb.label, onclick: () => onNavigate(crumb.rel) }));
    if (!last) host.append(el("span", { text: "/" }));
  });
  if (listing.path) host.append(el("span", { class: "spacer" }), el("span", { text: "" }));
}

export function renderList(host, listing, { current, onOpenDir, onOpenFile }) {
  clear(host);
  const rows = [
    ...(listing.dirs || []).map((item) => el("button", {
      class: "file-row",
      type: "button",
      onclick: () => onOpenDir(item.rel),
    }, [
      el("span", { class: "badge dir", text: "DIR" }),
      el("span", { class: "name", text: item.name }),
      el("span", { class: "size", text: when(item.modified) }),
    ])),
    ...(listing.files || []).map((item) => el("button", {
      class: "file-row",
      type: "button",
      "aria-current": current === item.rel ? "true" : null,
      onclick: () => onOpenFile(item),
    }, [
      el("span", { class: "badge", text: item.badge || "—" }),
      el("span", { class: "name", text: item.name }),
      el("span", { class: "size", text: bytes(item.size) }),
    ])),
  ];
  if (!rows.length) {
    host.append(el("div", { class: "empty" }, [
      el("strong", { text: "Empty folder" }),
      el("div", { text: "Files the agent writes for this task appear here: design briefs, "
        + "washer programs, figures and the work log." }),
    ]));
    return;
  }
  rows.forEach((row) => host.append(row));
}

export function renderEmptyPreview(host, title, body) {
  clear(host);
  host.append(el("div", { class: "empty" }, [
    el("strong", { text: title }),
    el("div", { text: body }),
  ]));
}

/* ----------------------------------------------------------------- lint -- */
function lintBlock(lint) {
  if (!lint || !lint.status) return null;
  const parts = [el("h4", { text: `Washer linter: ${lint.status}` })];
  const facts = [];
  if (lint.command_count) facts.push(plural(lint.command_count, "command", "commands"));
  if (lint.estimated_seconds) facts.push(`about ${Math.round(lint.estimated_seconds)} s per plate`);
  if (facts.length) parts.push(el("div", { text: facts.join(" · ") }));
  const group = (items, caption) => {
    if (!items || !items.length) return;
    parts.push(el("div", { class: "cap", text: caption }));
    parts.push(el("ul", {}, items.slice(0, 20).map((item) => el("li", {
      text: `${item.line ? `line ${item.line}: ` : ""}${item.message || item.placeholder || ""}`,
    }))));
  };
  group(lint.errors, "Errors");
  group(lint.placeholders, "Still to fill in");
  group(lint.warnings, "Warnings");
  return el("div", { class: `lint ${lint.status}` }, parts);
}

/* -------------------------------------------------------------- bodies -- */
function tableBody(data) {
  const { header = [], rows = [], total_rows: total = 0, truncated } = data.table || {};
  const head = el("thead", {}, el("tr", {}, [
    el("th", { text: "#" }),
    ...header.map((name) => el("th", { text: name })),
  ]));
  const body = el("tbody", {}, rows.map((row, index) => el("tr", {}, [
    el("td", { class: "rownum", text: String(index + 1) }),
    ...row.map((cell) => el("td", { text: cell })),
  ])));
  return el("div", {}, [
    el("div", { class: "note", text: `${plural(total, "row", "rows")}${truncated
      ? `, showing the first ${rows.length}` : ""} · ${plural(header.length, "column", "columns")}` }),
    el("table", { class: "data-table" }, [head, body]),
  ]);
}

function notebookBody(data) {
  // Code cells are numbered as a notebook numbers them; a note is just a note.
  let number = 0;
  const cells = (data.cells || []).map((cell) => {
    if (cell.type === "markdown") {
      // A prose cell carries no label: it is the notebook talking, and a
      // column of "NOTE" over every paragraph is noise. Only code is numbered.
      return el("div", { class: "nb-cell prose-cell" }, [
        el("div", { class: "md prose", html: cell.html }),
      ]);
    }
    number += 1;
    return el("div", { class: "nb-cell" }, [
      el("div", { class: "cap", text: `Cell ${number}` }),
      el("div", { html: cell.html }),
      cell.output && el("div", { class: "nb-out", text: cell.output }),
    ]);
  });
  return el("div", {}, cells.length ? cells
    : [el("div", { class: "empty" }, "This notebook has no cells.")]);
}

function imageBody(data) {
  const wrap = el("div", { class: "img-wrap" },
    el("img", { src: api.imageUrl(data.root, data.rel), alt: data.name }));
  const note = data.converted
    ? el("div", { class: "note", text: "A scientific TIFF, shown the way the agent's "
      + "view_image tool shows it: contrast stretched to the 1st–99.8th percentile." })
    : null;
  return el("div", {}, [note, wrap]);
}

function recordsBody(data) {
  const records = data.records || [];
  if (!records.length) return el("div", { class: "empty" }, "No records in this file yet.");
  return el("div", {}, [
    el("div", { class: "note", text: plural(records.length, "record", "records") }),
    ...records.map((record, index) => el("div", { class: "nb-cell" }, [
      el("div", { class: "cap", text: `Record ${index + 1}` }),
      el("pre", { class: "out", text: record }),
    ])),
  ]);
}

/* ------------------------------------------------------------- preview -- */
export function renderPreview(host, data, handlers = {}) {
  clear(host);
  let showSource = false;

  const body = el("div", { class: "preview-body" });
  const acts = el("div", { class: "acts" });
  const head = el("div", { class: "preview-head" }, [
    el("div", { class: "name" }, [
      el("span", { class: "badge", text: data.badge || "—" }),
      el("span", { text: data.name }),
    ]),
    el("div", { class: "path", text: data.path }),
    el("div", { class: "note", text: `${bytes(data.size)} · changed ${when(data.modified)}` }),
    acts,
  ]);

  const paint = () => {
    clear(body);
    body.className = "preview-body";
    if (data.truncated) {
      body.append(el("div", { class: "note", text: "This file is long: the preview stops "
        + "part way. Download it to read all of it." }));
    }
    if (data.kind === "markdown") {
      body.append(showSource
        ? el("pre", { class: "out", text: data.source })
        : el("div", { class: "prose", html: data.html }));
    } else if (data.kind === "code") {
      const lint = lintBlock(data.lint);
      if (lint) body.append(lint);
      body.append(el("div", { html: data.html }));
    } else if (data.kind === "table") {
      body.append(showSource ? el("pre", { class: "out", text: data.source }) : tableBody(data));
    } else if (data.kind === "notebook") {
      body.append(notebookBody(data));
    } else if (data.kind === "records") {
      body.append(recordsBody(data));
    } else if (data.kind === "image") {
      body.className = "preview-body pad-0";
      body.append(imageBody(data));
    } else {
      body.append(el("div", { class: "empty" }, [
        el("strong", { text: "No preview for this file type" }),
        el("div", { text: data.message || "Download it to open it in another program." }),
      ]));
    }
  };

  acts.append(el("a", { href: api.rawUrl(data.root, data.rel, true), text: "Download",
    download: data.name }));
  if (data.kind === "markdown" || data.kind === "table") {
    const toggle = el("button", { text: "Show source", onclick: () => {
      showSource = !showSource;
      toggle.textContent = showSource ? "Show rendered" : "Show source";
      paint();
    } });
    acts.append(toggle);
  }
  // Any .py inside a processes/ folder: the lab's own library (root
  // "processes") and the process files a task writes (outputs/<task>/processes).
  if (data.suffix === ".py" && (data.root === "processes" || /(^|\/)processes\//.test(data.rel))) {
    acts.append(el("button", { text: "Run the validator", onclick: (event) =>
      handlers.onValidate?.(data, event.currentTarget) }));
  }
  acts.append(el("button", { text: "Copy path", onclick: async () => {
    try {
      await navigator.clipboard.writeText(data.path);
      toast("Path copied.");
    } catch { toast("The browser would not let the page copy.", "bad"); }
  } }));
  // A notebook is left out on purpose: work_log.ipynb is rewritten from the
  // stored messages whenever the agent stops, so an edit to it is work thrown
  // away at the next turn rather than a change to anything.
  const EDITABLE = new Set(["markdown", "code", "table", "records"]);
  if (data.writable && !data.truncated && EDITABLE.has(data.kind)) {
    acts.append(el("button", { text: "Edit", onclick: () => handlers.onEdit?.(data) }));
  }
  if (data.writable) {
    acts.append(el("button", { text: "Rename", onclick: () => handlers.onRename?.(data) }));
    acts.append(el("button", { class: "danger", text: "Delete",
      onclick: () => handlers.onDelete?.(data) }));
  }

  paint();
  host.append(head, body);
  return { head, body };
}


/* The same pane, in the other mode. A plain textarea rather than a syntax
 * editor: the lab machine has no npm and no CDN, the files are small, and the
 * thing that actually catches mistakes in a process file is the validator,
 * which is one button away once this is saved.
 *
 * Tab indents, because these are Python files and a four-space indent is the
 * difference between a process that parses and one that does not. That does
 * trap Tab inside the box, so Escape leaves — the hint line says so. */
export function renderEditor(host, src, { onSave, onCancel }) {
  clear(host);

  const area = el("textarea", {
    class: "editor",
    spellcheck: "false",
    autocapitalize: "off",
    autocomplete: "off",
    "aria-label": `Contents of ${src.name}`,
    text: src.text,
  });

  const status = el("span", { class: "note", text: "No changes yet" });
  const dirty = () => area.value !== src.text;
  const mark = () => {
    status.textContent = dirty() ? "Unsaved changes" : "No changes yet";
    status.classList.toggle("warn", dirty());
  };

  const save = async (button) => {
    if (!dirty()) { toast("Nothing to save."); return; }
    button.disabled = true;
    const original = button.textContent;
    button.textContent = "Saving…";
    try {
      await onSave(area.value);
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  };

  const cancel = async () => {
    if (dirty() && !(await onCancel.confirm())) return;
    onCancel.close();
  };

  const saveButton = el("button", { class: "btn primary", text: "Save",
    onclick: (event) => save(event.currentTarget) });

  const head = el("div", { class: "preview-head editing" }, [
    el("div", { class: "name" }, [
      el("span", { class: "badge", text: "edit" }),
      el("span", { text: src.name }),
    ]),
    el("div", { class: "path", text: src.rel }),
    el("div", { class: "acts" }, [
      status,
      el("button", { text: "Cancel", onclick: cancel }),
      saveButton,
    ]),
  ]);

  area.addEventListener("input", mark);
  area.addEventListener("keydown", (event) => {
    const meta = event.metaKey || event.ctrlKey;
    if (meta && event.key === "s") { event.preventDefault(); save(saveButton); return; }
    if (meta && event.key === "Enter") { event.preventDefault(); save(saveButton); return; }
    if (event.key === "Escape") { event.preventDefault(); cancel(); return; }
    if (event.key !== "Tab") return;
    /* indent the selected lines, or insert one level where the caret is */
    event.preventDefault();
    const { selectionStart: from, selectionEnd: to, value } = area;
    const startOfLine = value.lastIndexOf("\n", from - 1) + 1;
    if (from !== to || event.shiftKey) {
      const block = value.slice(startOfLine, to);
      const lines = block.split("\n");
      const next = event.shiftKey
        ? lines.map((line) => line.replace(/^ {1,4}/, ""))
        : lines.map((line) => `    ${line}`);
      const joined = next.join("\n");
      area.setRangeText(joined, startOfLine, to, "select");
    } else {
      area.setRangeText("    ", from, to, "end");
    }
    mark();
  });

  const foot = el("div", { class: "editor-hint" }, [
    el("span", { text: "Tab indents · Shift+Tab outdents · Cmd/Ctrl+S saves · Esc closes" }),
  ]);

  host.append(head, area, foot);
  area.focus();
  area.setSelectionRange(0, 0);
  return { area, markSaved: (text) => { src.text = text; mark(); } };
}
