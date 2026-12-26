/* The boundaries between the panes, draggable.
 *
 * The two column widths and the split inside the file column are CSS custom
 * properties on <html>, so a drag is one style write and the grid does the
 * rest: no layout arithmetic per frame, nothing re-created, and every pane
 * keeps the scroll position it had while you drag past it.
 *
 * The limits are worked out against the window on each drag rather than
 * written down, because a fixed maximum that is fine on a 27" bench monitor
 * squeezes the transcript off a laptop. The stream keeps STREAM_FLOOR
 * whatever the other two are doing, so no drag can leave you with nowhere to
 * read.
 *
 * Sizes live in localStorage: where someone puts the boundaries is personal,
 * it is cheap to store, and it would be irritating to redo after every
 * reload. A bad or stale value is ignored, never trusted into the layout.
 */

const STORE = "otto.panes";
const STREAM_FLOOR = 320; /* the transcript never goes below this */
const SEAM = 1;           /* each boundary is its own 1px grid track */

/* Each boundary: the property it drives, where it is measured from, and the
 * floor for the pane it is resizing. The ceiling is computed per drag. */
const BOUNDS = {
  "--rail-w": { min: 170, fallback: 252 },
  "--side-w": { min: 260, fallback: 392 },
  "--side-top-h": { min: 80, fallback: null },
};

const clamp = (value, min, max) => Math.min(Math.max(value, min), max);
const px = (value) => `${Math.round(value)}px`;

function load() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORE) || "{}");
    return saved && typeof saved === "object" ? saved : {};
  } catch {
    return {};
  }
}

function save(sizes) {
  try {
    localStorage.setItem(STORE, JSON.stringify(sizes));
  } catch {
    /* a full or blocked store is not a reason to stop resizing */
  }
}

let sizes = load();

function apply(name, value) {
  sizes[name] = Math.round(value);
  document.documentElement.style.setProperty(name, px(value));
}

/* The widest the rail may get right now: whatever is left once the file
 * column and the transcript have had their share. */
function ceilingFor(name, workbench) {
  /* The columns do not add up to the window on their own: the two boundaries
   * are grid tracks of their own and take a pixel each. */
  const across = workbench.clientWidth - SEAM * 2;
  if (name === "--rail-w") return Math.max(BOUNDS[name].min, across - currentWidth("--side-w") - STREAM_FLOOR);
  if (name === "--side-w") return Math.max(BOUNDS[name].min, across - currentWidth("--rail-w") - STREAM_FLOOR);
  const side = document.getElementById("side");
  return Math.max(BOUNDS[name].min, side.clientHeight - SEAM - 120);
}

function currentWidth(name) {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name);
  return parseFloat(raw) || BOUNDS[name].fallback;
}

/* What the pointer position means for this boundary, in pixels of the pane
 * being sized. The rail grows rightwards, the file column leftwards. */
function measure(name, event, workbench) {
  const box = workbench.getBoundingClientRect();
  if (name === "--rail-w") return event.clientX - box.left;
  if (name === "--side-w") return box.right - event.clientX;
  return event.clientY - document.getElementById("side").getBoundingClientRect().top;
}

function announce(handle, name, value) {
  handle.setAttribute("aria-valuenow", String(Math.round(value)));
  if (BOUNDS[name].min !== undefined) handle.setAttribute("aria-valuemin", String(BOUNDS[name].min));
}

function connect(handle, name) {
  const workbench = document.querySelector(".workbench");
  if (!handle || !workbench) return;

  const set = (raw) => {
    const value = clamp(raw, BOUNDS[name].min, ceilingFor(name, workbench));
    apply(name, value);
    announce(handle, name, value);
    return value;
  };

  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    handle.setPointerCapture(event.pointerId);
    handle.dataset.dragging = "true";
    /* while a boundary is moving, the pointer belongs to it and nothing
     * underneath should select text or light up under the cursor */
    document.body.classList.add("resizing");

    const move = (moveEvent) => set(measure(name, moveEvent, workbench));
    const stop = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", stop);
      handle.removeEventListener("pointercancel", stop);
      delete handle.dataset.dragging;
      document.body.classList.remove("resizing");
      save(sizes);
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", stop);
    handle.addEventListener("pointercancel", stop);
  });

  /* A boundary is a control, so the keyboard moves it too: 16px a press,
   * 64 with shift, and Home puts it back where it started. */
  handle.addEventListener("keydown", (event) => {
    const forward = name === "--side-top-h" ? "ArrowDown" : "ArrowRight";
    const back = name === "--side-top-h" ? "ArrowUp" : "ArrowLeft";
    const sign = name === "--side-w" ? -1 : 1;
    const step = event.shiftKey ? 64 : 16;
    let next = null;
    if (event.key === forward) next = currentOf(name) + step * sign;
    else if (event.key === back) next = currentOf(name) - step * sign;
    else if (event.key === "Home") { reset(name, handle); return; }
    if (next === null) return;
    event.preventDefault();
    set(next);
    save(sizes);
  });

  /* the usual way to say "forget what I did to this one" */
  handle.addEventListener("dblclick", () => reset(name, handle));

  if (sizes[name]) set(sizes[name]);
  else announce(handle, name, currentOf(name));
}

function currentOf(name) {
  if (name === "--side-top-h") {
    const top = document.getElementById("side-top");
    return top ? top.getBoundingClientRect().height : 0;
  }
  return currentWidth(name);
}

function reset(name, handle) {
  delete sizes[name];
  document.documentElement.style.removeProperty(name);
  save(sizes);
  announce(handle, name, currentOf(name));
}

/** Make the three boundaries draggable. Safe to call once, after the DOM. */
export function wirePanes() {
  connect(document.getElementById("split-rail"), "--rail-w");
  connect(document.getElementById("split-side"), "--side-w");
  connect(document.getElementById("split-files"), "--side-top-h");

  /* A window that shrinks can invalidate a width that was fine before: the
   * clamp is re-applied so the transcript keeps its floor. */
  window.addEventListener("resize", () => {
    const workbench = document.querySelector(".workbench");
    if (!workbench) return;
    for (const name of ["--rail-w", "--side-w"]) {
      if (!sizes[name]) continue;
      apply(name, clamp(sizes[name], BOUNDS[name].min, ceilingFor(name, workbench)));
    }
  });
}
