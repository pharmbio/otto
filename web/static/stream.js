/* The work stream: what was asked, every step the agent took, what came back.
 *
 * The terminal app prints a task as a log; so does this. A tool call is one row
 * in a numbered ledger — index, tool, arguments, outcome — that unfolds to show
 * the code it ran and the output it got. Prose is prose. A decision the human
 * owns is a block in the same column, in its place in time, because that is
 * where it happened. */

import { el, clear, plural } from "./dom.js";

/** append(), minus the falsy children a conditional expression leaves behind. */
function put(host, ...children) {
  for (const child of children) if (child) host.append(child);
  return host;
}

const MARK = { wait: "▸", ok: "✓", bad: "✕", held: "⊘" };
const NEAR_BOTTOM = 140;

/** "done" / "human" → what the panel's corner says about the exit line. */
function exitTag(handoff) {
  if (handoff === "done") return { text: "finished", cls: "exit" };
  if (handoff === "human") return { text: "needs your answer", cls: "exit ask" };
  if (handoff) return { text: `hands off to ${handoff}`, cls: "exit" };
  return null;
}

const KIND_LABEL = {
  request: "You",
  answer: "You · answer",
  revision: "You · revision",
};

const GATE_TITLE = {
  tool_approval: "Permission",
  human_approval: "Approval",
  question: "Question",
  platform_wait: "Lab platform",
};

export class Stream {
  constructor(host, handlers = {}) {
    this.host = host;
    this.scroller = host.parentElement;
    this.handlers = handlers;
    this.reset();
  }

  reset() {
    clear(this.host);
    this.steps = new Map();
    this.stepNo = 0;
    this.openGate = null;
    this.gateNode = null;
  }

  atBottom() {
    const box = this.scroller;
    return box.scrollHeight - box.scrollTop - box.clientHeight < NEAR_BOTTOM;
  }

  /** Shown while a task has nothing in it; the first event takes it away. */
  setPlaceholder(node) {
    this.host.querySelector(".placeholder")?.remove();
    node.classList.add("placeholder");
    this.host.append(node);
    // Nothing has happened yet: stand the invitation in the middle of the
    // empty space instead of leaving a screen of white under it.
    this.scroller.classList.add("waiting-to-start");
  }

  append(node, { force = false } = {}) {
    this.scroller.classList.remove("waiting-to-start");
    this.host.querySelector(".placeholder")?.remove();
    const stick = force || this.atBottom();
    this.host.append(node);
    if (stick) this.scroller.scrollTop = this.scroller.scrollHeight;
    return node;
  }

  setExpandAll(flag) {
    this.expandAll = flag;
    for (const step of this.steps.values()) this.toggleStep(step, flag);
    this.host.querySelectorAll(".step[data-orphan]").forEach((node) => {
      node.querySelector(".step-detail").hidden = !flag;
    });
  }

  /* ------------------------------------------------------------ events -- */
  add(event) {
    switch (event.type) {
      case "user": return this.addRequest(event);
      case "narration": return this.addProse(event, true);
      case "final": return this.addAnswer(event);
      case "tool_call": return this.addCall(event);
      case "tool_result": return this.addResult(event);
      case "platform": return this.addPlatform(event);
      case "nudge": return this.addNote("The agent stopped without saying whether it was "
        + "finished, so it was reminded to say which.");
      case "notice": return this.addNote(event.text);
      case "error": return this.addFailure(event);
      case "gate": return this.showGate(event.gate);
      case "gate_closed": return this.closeGate(event);
      default: return null;
    }
  }

  addRequest(event) {
    return this.append(el("div", { class: "block request" }, [
      el("div", { class: "block-label", text: KIND_LABEL[event.kind] || "You" }),
      el("div", { class: "body", text: event.text || "" }),
    ]), { force: true });
  }

  addProse(event, quiet) {
    const parts = [el("div", { class: `prose${quiet ? " quiet" : ""}`, html: event.html })];
    if (event.handoff_ignored) {
      parts.push(el("div", {
        class: "note",
        text: `The exit line (${event.handoff_ignored}) did not apply: the same message `
          + "called tools, so the agent carried on.",
      }));
    }
    return this.append(el("div", { class: "block" }, parts));
  }

  addAnswer(event) {
    const tag = exitTag(event.handoff);
    return this.append(el("div", { class: "block answer" }, [
      el("div", { class: "block-label" }, [
        el("span", { text: event.stage_label || "Agent" }),
        tag && el("span", { text: "·" }),
        tag && el("span", { class: tag.cls, text: tag.text }),
      ]),
      el("div", { class: "prose", html: event.html }),
    ]));
  }

  addNote(text) {
    return this.append(el("div", { class: "block" }, el("div", { class: "note", text })));
  }

  addPlatform(event) {
    const rows = (event.fields || []).map((field) =>
      el("tr", {}, [
        el("th", { text: field.name ? `${field.name}:` : "" }),
        el("td", { text: field.value }),
      ]));
    return this.append(el("div", { class: "block" }, [
      el("div", { class: "block-label", text: "Lab platform" }),
      el("div", { class: "platform" }, el("table", {}, el("tbody", {}, rows))),
    ]));
  }

  addFailure(event) {
    const parts = [
      el("h3", { text: event.title || "The task stopped" }),
      el("p", { text: event.message || "" }),
    ];
    if ((event.hints || []).length) {
      parts.push(el("ul", {}, event.hints.map((hint) => el("li", { text: hint }))));
    }
    if (event.detail) {
      parts.push(el("details", {}, [
        el("summary", { text: "Technical detail" }),
        el("pre", { class: "out", text: event.detail }),
      ]));
    }
    return this.append(el("div", { class: "block" }, el("div", { class: "failure" }, parts)));
  }

  /* ------------------------------------------------------------- steps -- */
  addCall(event) {
    this.stepNo += 1;
    const detail = el("div", { class: "step-detail", hidden: !this.expandAll });
    if (event.body) {
      detail.append(
        el("div", { class: "cap", text: event.name === "python_executor" ? "Code" : "Arguments" }),
        el("div", { html: event.body }),
      );
    }
    const row = el("button", { class: "step-row wait", type: "button" }, [
      el("span", { class: "n", text: String(this.stepNo) }),
      el("span", { class: "mark", text: MARK.wait }),
      el("span", { class: "tool", text: event.name || "tool" }),
      el("span", { class: "args", text: event.summary ? `(${event.summary})` : "()" }),
      el("span", { class: "result", text: "running" }),
    ]);
    const node = el("div", { class: "step" }, [row, detail]);
    const step = { node, row, detail, hasOutput: Boolean(event.body) };
    row.addEventListener("click", () => this.toggleStep(step, detail.hidden));
    if (event.id) this.steps.set(event.id, step);
    else node.dataset.orphan = "1";
    return this.append(node);
  }

  toggleStep(step, open) {
    step.detail.hidden = !open;
  }

  addResult(event) {
    const step = event.id ? this.steps.get(event.id) : null;
    if (!step) return this.addOrphanResult(event);
    const bad = event.status === "error";
    const held = event.declined;
    step.row.classList.remove("wait");
    step.row.classList.add(held ? "held" : bad ? "bad" : "ok");
    step.row.querySelector(".mark").textContent = held ? MARK.held : bad ? MARK.bad : MARK.ok;

    const text = event.text || "";
    const summary = !text.trim()
      ? "no output"
      : held
        ? "declined"
        : plural(event.lines || 1, "line", "lines");
    step.row.querySelector(".result").textContent = summary;
    if (text.trim()) {
      put(
        step.detail,
        el("div", { class: "cap", text: "Output" }),
        el("pre", { class: `out${bad ? " bad" : held ? " held" : ""}`, text }),
        event.clipped && el("div", { class: "note", text: "Output cut short here. The whole "
          + "thing is in this task's work_log.ipynb." }),
      );
      step.hasOutput = true;
    }
    if (this.expandAll) step.detail.hidden = false;
    if (this.atBottom()) this.scroller.scrollTop = this.scroller.scrollHeight;
    return step.node;
  }

  addOrphanResult(event) {
    const detail = el("div", { class: "step-detail", hidden: !this.expandAll }, [
      el("div", { class: "cap", text: "Output" }),
      el("pre", { class: "out", text: event.text || "" }),
    ]);
    const row = el("button", { class: "step-row ok", type: "button" }, [
      el("span", { class: "n", text: "·" }),
      el("span", { class: "mark", text: MARK.ok }),
      el("span", { class: "tool", text: event.name || "result" }),
      el("span", { class: "args", text: "" }),
      el("span", { class: "result", text: plural(event.lines || 1, "line", "lines") }),
    ]);
    const node = el("div", { class: "step", dataset: { orphan: "1" } }, [row, detail]);
    row.addEventListener("click", () => { detail.hidden = !detail.hidden; });
    return this.append(node);
  }

  /* ------------------------------------------------------------- gates -- */
  showGate(gate) {
    if (this.gateNode) this.gateNode.remove();
    this.openGate = gate;
    const parts = [
      el("span", { class: "kind", text: GATE_TITLE[gate.kind] || "Decision" }),
      el("h3", { text: gate.question }),
    ];

    if (gate.kind === "tool_approval") {
      parts.push(el("div", { class: "step" }, el("div", { class: "step-row", style: "cursor:default" }, [
        el("span", { class: "mark", text: "▸" }),
        el("span", { class: "tool", text: gate.tool }),
        el("span", { class: "args", text: gate.summary ? `(${gate.summary})` : "()" }),
      ])));
      if (gate.body) parts.push(el("div", { html: gate.body }));
    }

    for (const file of gate.files || []) {
      parts.push(el("div", { class: "file" }, [
        el("div", { class: "path" }, [
          el("span", { class: "badge", text: (file.kind || "file").slice(0, 7).toUpperCase() }),
          el("strong", { text: file.path }),
          file.link && el("button", {
            class: "icon-btn",
            text: "Open",
            onclick: () => this.handlers.onOpenFile?.(file.link),
          }),
        ]),
        (file.checks || []).length && el("div", { class: "checks" }, file.checks.map((check) =>
          el("div", { class: `check ${check.verdict || ""}`.trim() }, [
            el("span", { class: "g", text: check.verdict === "pass" ? "✓"
              : check.verdict === "fail" ? "✕" : check.verdict === "warn" ? "!" : "·" }),
            el("span", { class: "t", text: check.text }),
          ]))),
      ]));
    }

    if (gate.platform) parts.push(el("div", { class: "platform-note", text: gate.platform }));

    // The box is on screen from the start only when writing something *is* the
    // answer (a question the agent asked). Where the main action is a click —
    // approve this program, run this tool — the text is a second step, so the
    // first option stays one click away.
    const options = gate.options || [];
    const upfront = Boolean(options[0]?.message);
    const label = gate.kind === "question" ? "Your answer"
      : gate.kind === "human_approval" ? "What should the agent change?"
      : "What should it do instead?";
    const box = options.some((option) => option.message)
      ? el("textarea", { rows: "3", "aria-label": label }) : null;
    const boxLabel = box ? el("div", { class: "block-label", text: label }) : null;
    const row = el("div", { class: "options" });

    const send = (option) => {
      row.querySelectorAll("button").forEach((button) => { button.disabled = true; });
      this.handlers.onAnswer?.(gate.id, option.key, option.message && box ? box.value.trim() : "");
    };

    const paintOptions = () => {
      clear(row);
      options.forEach((option, index) => row.append(el("button", {
        class: `btn${index === 0 ? " primary" : ""}`,
        text: option.label,
        onclick: () => {
          if (option.message && box && !upfront && boxLabel.hidden) {
            boxLabel.hidden = false;
            box.hidden = false;
            box.focus();
            clear(row).append(
              el("button", { class: "btn primary", text: option.label, onclick: () => send(option) }),
              el("button", { class: "btn", text: "Back", onclick: () => {
                boxLabel.hidden = true;
                box.hidden = true;
                paintOptions();
              } }),
            );
            return;
          }
          send(option);
        },
      })));
    };

    if (box) {
      box.hidden = !upfront;
      boxLabel.hidden = !upfront;
      parts.push(boxLabel, box);
    }
    paintOptions();
    parts.push(row);

    this.gateNode = this.append(el("div", { class: "gate" }, parts), { force: true });
    if (box && upfront) box.focus();
    return this.gateNode;
  }

  /** The question is answered: keep what was decided, drop the controls. */
  closeGate(event) {
    const gate = this.openGate;
    this.openGate = null;
    if (!this.gateNode) return null;
    const option = (gate?.options || []).find((item) => item.key === event.answer?.choice);
    const label = option ? option.label : (event.answer?.choice || "ended");
    const message = (event.answer?.message || "").trim();
    const node = el("div", { class: "block" }, [
      el("div", { class: "note", text: `You chose: ${label}` }),
      message && el("div", { class: "block request" }, [
        el("div", { class: "block-label", text: "You" }),
        el("div", { class: "body", text: message }),
      ]),
    ]);
    this.gateNode.replaceWith(node);
    this.gateNode = null;
    return node;
  }

  jumpToGate() {
    this.gateNode?.scrollIntoView({ block: "center" });
  }
}
