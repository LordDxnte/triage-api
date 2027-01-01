import { createApi } from "./api.js";
import { createDemoApi } from "./demo.js";

const PAGE_SIZE = 50;
const REFRESH_MS = 5000;
const REFRESH_WHILE_TRIAGING_MS = 800;
const KEY_STORAGE = "triage-api-key";

const IN_PROGRESS = ["queued", "processing"];
const VIEWS = {
  inbox: [...IN_PROGRESS, "triaged", "failed"],
  done: ["resolved", "archived"],
};
const GROUPS = [
  ["Important", (event) => ["urgent", "high"].includes(event.priority)],
  ["Waiting to be sorted", (event) => IN_PROGRESS.includes(event.status)],
  ["Could not be sorted", (event) => event.status === "failed"],
  ["When you have time", (event) => event.priority === "medium"],
  ["Not important", () => true],
];
// Where the user can move an event, and the priority that stands for it.
const MOVES = [
  ["Important", "high", ["urgent", "high"]],
  ["When you have time", "medium", ["medium"]],
  ["Not important", "low", ["low"]],
];
const UNDO_MS = 10_000;
const NO_REPLY = "No reply needed.";

const PRESETS = {
  outage: {
    sender: "dana@example.com",
    subject: "Checkout is down",
    body: "Customers get a 500 error when they pay. Please help ASAP.",
  },
  refund: {
    sender: "sam@example.com",
    subject: "Refund for order 5531",
    body: "I was charged twice for the same order. Please refund one payment.",
  },
  question: {
    sender: "lee@example.com",
    subject: "Exporting my data",
    body: "How do I export my reports to CSV?",
  },
};

// GitHub Pages has no backend, so the dashboard runs on sample data there. Add ?demo to try it
// locally.
const isDemo =
  location.hostname.endsWith(".github.io") || new URLSearchParams(location.search).has("demo");

// Below this width style.css shows either the list or the open event, not both.
const isNarrow = () => matchMedia("(max-width: 800px)").matches;

const $ = (id) => document.getElementById(id);
const state = {
  view: "inbox",
  category: "",
  offset: 0,
  page: null,
  stats: null,
  selectedId: null,
  selected: null,
};
const noteDrafts = new Map(); // event id -> unsaved notes
let apiKey = sessionStorage.getItem(KEY_STORAGE) ?? "";
let api;
let timer;
let latestRefresh = 0;
let composeId;
let undoTimer;

// Helpers

/** Build an element. Text is always added as text nodes, never parsed as HTML. */
function el(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (value === true) element.setAttribute(name, "");
    else if (value !== false && value != null) element.setAttribute(name, value);
  }
  element.append(...children.filter((child) => child != null));
  return element;
}

const capitalise = (word) => word[0].toUpperCase() + word.slice(1);

const relativeTime = new Intl.RelativeTimeFormat("en", { numeric: "auto", style: "short" });

function timeAgo(iso) {
  const minutes = Math.round((Date.now() - new Date(iso)) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return relativeTime.format(-minutes, "minute");
  if (minutes < 60 * 24) return relativeTime.format(-Math.round(minutes / 60), "hour");
  return relativeTime.format(-Math.round(minutes / 60 / 24), "day");
}

/** `"Ana Ruiz" <ana@example.com>` -> `Ana Ruiz` */
function senderName(sender) {
  return sender.replace(/\s*<[^>]*>$/, "").replace(/^"|"$/g, "") || sender;
}

/** Replace the content only if it would change, and keep the keyboard focus where it was. */
function update(container, signature, build) {
  const key = JSON.stringify(signature);
  if (container.dataset.signature === key) return;
  container.dataset.signature = key;

  const active = container.contains(document.activeElement) ? document.activeElement : null;
  const focus = active?.dataset.focus;
  const caret = active?.selectionStart;
  container.replaceChildren(...build());
  if (!focus) return;
  const target = [...container.querySelectorAll("[data-focus]")].find(
    (element) => element.dataset.focus === focus,
  );
  target?.focus({ preventScroll: true });
  if (caret != null) target?.setSelectionRange?.(caret, caret);
}

function showProblem(message) {
  $("problem").textContent = message;
  $("problem").hidden = !message;
}

// Loading

async function refresh() {
  clearTimeout(timer);
  const run = ++latestRefresh;
  const { selectedId } = state;
  try {
    const [page, stats, selected] = await Promise.all([
      api.listEvents({
        status: VIEWS[state.view],
        category: state.category,
        limit: PAGE_SIZE,
        offset: state.offset,
      }),
      api.getStats(),
      selectedId ? api.getEvent(selectedId) : null,
    ]);
    if (run !== latestRefresh) return; // a newer refresh has taken over
    Object.assign(state, { page, stats, selected });
    if (page.items.length === 0 && state.offset > 0) {
      state.offset = 0;
      return refresh();
    }
    showProblem("");
    render();
  } catch (error) {
    if (run !== latestRefresh) return;
    if (handleRejectedKey(error)) return;
    showProblem(error.message);
  }
  const busy = state.selected && IN_PROGRESS.includes(state.selected.status);
  timer = setTimeout(
    () => document.hidden || refresh(),
    busy ? REFRESH_WHILE_TRIAGING_MS : REFRESH_MS,
  );
}

function handleRejectedKey(error) {
  if (error.status !== 401) return false;
  clearTimeout(timer);
  apiKey = "";
  sessionStorage.removeItem(KEY_STORAGE);
  Object.assign(state, { page: null, stats: null, selectedId: null, selected: null });
  render();
  $("compose-dialog").close();
  $("about-dialog").close();
  askForKey("That key was not accepted.");
  return true;
}

function select(id) {
  state.selectedId = id;
  state.selected = null;
  render();
  refresh();
  $("detail").scrollTop = 0;
  if (id) $("detail").scrollIntoView({ block: "nearest" });
}

function show(changes) {
  Object.assign(state, changes, { offset: 0, page: null });
  if (isNarrow()) Object.assign(state, { selectedId: null, selected: null }); // show the results
  render();
  refresh();
}

async function saveChanges(changes) {
  const id = state.selectedId;
  try {
    const event = await api.updateEvent(id, changes);
    if ("notes" in changes) noteDrafts.delete(id);
    if (state.selectedId === id) {
      const leavesList = !VIEWS[state.view].includes(event.status);
      state.selected = leavesList ? null : event;
      if (leavesList) state.selectedId = null;
    }
    render();
    await refresh();
  } catch (error) {
    if (!handleRejectedKey(error)) showProblem(error.message);
  }
}

/** The event to open once those with these ids have left the list. */
function nextAfter(ids) {
  const visible = [...document.querySelectorAll("#list .row")].map((row) => row.dataset.focus);
  const rest = visible.slice(visible.indexOf(state.selectedId)).filter((id) => !ids.includes(id));
  return rest[0] ?? visible.findLast((id) => !ids.includes(id)) ?? null;
}

async function closeEvents(ids) {
  try {
    const closed = (await api.closeEvents(ids)).ids;
    if (ids.includes(state.selectedId)) {
      state.selectedId = isNarrow() ? null : nextAfter(ids);
      state.selected = null;
      $("detail").scrollTop = 0;
    }
    if (closed.length) offerUndo(closed);
    await refresh();
  } catch (error) {
    if (!handleRejectedKey(error)) showProblem(error.message);
  }
}

async function reopenEvents(ids) {
  hideUndo();
  try {
    await api.reopenEvents(ids);
    if (state.view === "done" && ids.includes(state.selectedId)) {
      Object.assign(state, { selectedId: null, selected: null });
    }
    await refresh();
  } catch (error) {
    if (!handleRejectedKey(error)) showProblem(error.message);
  }
}

function offerUndo(ids) {
  clearTimeout(undoTimer);
  const text = ids.length === 1 ? "Marked as done" : `${ids.length} marked as done`;
  const undo = el("button", { type: "button", onclick: () => reopenEvents(ids) }, "Undo");
  $("undo").replaceChildren(el("span", {}, text), undo);
  $("undo").hidden = false;
  undoTimer = setTimeout(hideUndo, UNDO_MS);
}

function hideUndo() {
  clearTimeout(undoTimer);
  $("undo").hidden = true;
}

// Rendering

function render() {
  renderControls();
  renderList();
  renderDetail();
}

function renderControls() {
  for (const view of Object.keys(VIEWS)) {
    $(`view-${view}`).setAttribute("aria-pressed", String(state.view === view));
  }
  // Which categories are in use depends on the server's triage profile.
  const categories = Object.keys(state.stats?.by_category ?? {});
  update($("category"), categories, () => [
    el("option", { value: "" }, "Everything"),
    ...categories.map((name) => el("option", { value: name }, capitalise(name))),
  ]);
  $("category").value = state.category;
}

function renderList() {
  const { page, selectedId, view, category } = state;
  const items = page?.items ?? [];
  const ages = items.map((item) => timeAgo(item.created_at));
  const needsKey = !isDemo && !apiKey;

  update($("list"), [Boolean(page), items, ages, selectedId, view, category, needsKey], () => {
    if (!page) return [hint(needsKey ? "Enter your API key to see messages." : "Loading…")];
    if (!items.length) {
      if (category) return [hint("Nothing here in this category.")];
      return [hint(view === "done" ? "Nothing marked as done yet." : "All clear. Nothing to read.")];
    }
    if (view === "done") return items.map(row);

    const remaining = new Set(items);
    return GROUPS.flatMap(([title, belongs]) => {
      const members = [...remaining].filter(belongs);
      members.forEach((item) => remaining.delete(item));
      if (!members.length) return [];
      return [groupHeading(title, members), ...members.map(row)];
    });
  });

  const total = page?.total ?? 0;
  $("pager").hidden = total <= PAGE_SIZE;
  $("page-label").textContent =
    `${state.offset + 1}–${state.offset + items.length} of ${total}`;
  $("previous").disabled = state.offset === 0;
  $("next").disabled = state.offset + PAGE_SIZE >= total;
}

const hint = (text) => el("p", { class: "empty" }, text);

function groupHeading(title, members) {
  const clear = el(
    "button",
    {
      type: "button",
      "aria-label": `Mark all as done: ${title}`,
      onclick: () => {
        clear.disabled = true;
        closeEvents(members.map((item) => item.id)).then(() => (clear.disabled = false));
      },
    },
    "All done",
  );
  return el(
    "div",
    { class: "group" },
    el("h2", {}, title, " ", el("span", {}, members.length)),
    clear,
  );
}

function row(item) {
  const isDone = VIEWS.done.includes(item.status);
  const label = isDone ? "Move back to inbox" : "Mark as done";
  const toggle = el(
    "button",
    {
      type: "button",
      class: "toggle",
      title: label,
      "aria-label": `${label}: ${item.subject || "(no subject)"}`,
      onclick: () => (isDone ? reopenEvents : closeEvents)([item.id]),
    },
    isDone ? "\u21a9" : "\u2713",
  );
  return el("div", { class: "item" }, openButton(item), toggle);
}

function openButton(item) {
  return el(
    "button",
    {
      type: "button",
      class: `row ${item.priority ?? ""}`,
      "aria-current": String(item.id === state.selectedId),
      "data-focus": item.id,
      onclick: () => select(item.id),
    },
    el("span", { class: "from" }, senderName(item.sender)),
    el("time", { datetime: item.created_at }, timeAgo(item.created_at)),
    el("span", { class: "subject" }, item.subject || "(no subject)"),
    item.summary && el("span", { class: "summary" }, item.summary),
  );
}

function renderDetail() {
  const { selected: event, selectedId } = state;
  document.querySelector(".workspace").classList.toggle("has-selection", Boolean(selectedId));
  update($("detail"), [selectedId, event], () => {
    const back = el(
      "button",
      { type: "button", class: "back", onclick: () => select(null) },
      "Back",
    );
    if (!selectedId) return [hint("Pick a message to read it.")];
    if (!event) return [back, hint("Loading…")];
    return [back, ...detail(event)];
  });
}

function detail(event) {
  const { triage } = event;
  const received = new Date(event.created_at).toLocaleString([], {
    dateStyle: "medium",
    timeStyle: "short",
  });
  const done = VIEWS.done.includes(event.status);
  const close = el(
    "button",
    {
      type: "button",
      class: done ? "" : "primary",
      "data-focus": "done",
      onclick: () => {
        close.disabled = true;
        (done ? reopenEvents : closeEvents)([event.id]).then(() => (close.disabled = false));
      },
    },
    done ? "Move back to inbox" : "Mark as done",
  );

  return [
    el("h2", {}, event.subject || "(no subject)"),
    el("p", { class: "muted" }, event.sender, el("br"), received),
    summaryBox(event),
    el("p", { class: "done" }, close),
    triage && moveBox(event),
    triage && triage.suggested_reply !== NO_REPLY && replyBox(triage.suggested_reply),
    el(
      "section",
      {},
      el("h3", {}, "Original message"),
      el("p", { class: "text" }, event.body),
    ),
    notesBox(event),
  ].filter(Boolean);
}

function summaryBox({ status, triage, error_message }) {
  if (triage) {
    const label = `${capitalise(triage.priority)} priority, ${triage.category}`;
    const sure = `AI summary, ${Math.round(triage.confidence * 100)}% sure`;
    return el(
      "section",
      { class: `callout ${triage.priority}` },
      el("h3", {}, label),
      el("p", { class: "text" }, triage.summary),
      el("p", { class: "fine" }, sure),
    );
  }
  if (error_message) {
    return el(
      "section",
      { class: "callout" },
      el("h3", {}, "The AI could not sort this one"),
      el("p", { class: "fine" }, error_message),
    );
  }
  const waiting = IN_PROGRESS.includes(status) ? "Waiting to be sorted" : "Closed before it was sorted";
  return el("section", { class: "callout" }, el("h3", {}, waiting));
}

function moveBox({ triage, corrected_at }) {
  const buttons = MOVES.map(([label, priority, covers]) =>
    el(
      "button",
      {
        type: "button",
        "data-focus": `move-${priority}`,
        "aria-pressed": String(covers.includes(triage.priority)),
        onclick: () => covers.includes(triage.priority) || saveChanges({ priority }),
      },
      label,
    ),
  );
  const note = corrected_at
    ? "You moved this one. Similar messages will be sorted the same way."
    : "Move it, and similar messages will be sorted that way too.";
  return el(
    "section",
    { class: "move" },
    el("h3", {}, "In the wrong group?"),
    el("div", { class: "choices" }, ...buttons),
    el("p", { class: "fine" }, note),
  );
}

function replyBox(reply) {
  const copy = el("button", { type: "button", "data-focus": "copy" }, "Copy reply");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(reply);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Copy failed";
    }
    setTimeout(() => (copy.textContent = "Copy reply"), 2000);
  });
  return el(
    "section",
    {},
    el("h3", {}, "Suggested reply"),
    el("p", { class: "text reply" }, reply),
    copy,
  );
}

function notesBox(event) {
  const draft = noteDrafts.get(event.id);
  const save = el(
    "button",
    {
      type: "button",
      "data-focus": "save-notes",
      disabled: draft === undefined,
      onclick: () => {
        save.disabled = true;
        saveChanges({ notes: noteDrafts.get(event.id) || null }).then(
          () => (save.disabled = !noteDrafts.has(event.id)),
        );
      },
    },
    "Save note",
  );
  const notes = el("textarea", {
    rows: 3,
    maxlength: 10000,
    "aria-label": "Note",
    "data-focus": "notes",
    oninput: () => {
      noteDrafts.set(event.id, notes.value);
      save.disabled = false;
    },
  });
  notes.value = draft ?? event.notes ?? "";
  return el(
    "details",
    { open: Boolean(notes.value) },
    el("summary", {}, event.notes ? "Your note" : "Add a note"),
    notes,
    save,
  );
}

// Dialogs

function askForKey(problem = "") {
  $("key-error").textContent = problem;
  $("key-input").value = "";
  if (!$("key-dialog").open) $("key-dialog").showModal();
}

async function openAbout() {
  $("about-error").textContent = "";
  try {
    $("about-input").value = (await api.getPreferences()).about;
    $("about-dialog").showModal();
  } catch (error) {
    if (!handleRejectedKey(error)) showProblem(error.message);
  }
}

async function saveAbout(submit) {
  submit.preventDefault();
  $("about-save").disabled = true;
  try {
    await api.setPreferences({ about: $("about-input").value });
    if ($("about-resort").checked) {
      const page = await api.listEvents({ status: ["triaged", "failed"], limit: 100, offset: 0 });
      const ids = page.items.map((item) => item.id);
      if (ids.length) await api.retriageEvents(ids);
    }
    $("about-dialog").close();
    await refresh();
  } catch (error) {
    if (!handleRejectedKey(error)) $("about-error").textContent = error.message;
  } finally {
    $("about-save").disabled = false;
  }
}

function openCompose() {
  // Chosen once per dialog, so sending again after a lost response cannot create a duplicate.
  composeId = `test-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  $("compose-form").reset();
  $("compose-error").textContent = "";
  $("compose-dialog").showModal();
}

async function sendTestEvent(submit) {
  submit.preventDefault();
  const fields = Object.fromEntries(new FormData($("compose-form")));
  $("compose-send").disabled = true;
  $("compose-error").textContent = "";
  try {
    const event = await api.ingest({ source: "dashboard", external_id: composeId, ...fields });
    $("compose-dialog").close();
    Object.assign(state, { view: "inbox", category: "", offset: 0 });
    select(event.id);
  } catch (error) {
    if (!handleRejectedKey(error)) $("compose-error").textContent = error.message;
  } finally {
    $("compose-send").disabled = false;
  }
}

// Start

function connectControls() {
  for (const view of Object.keys(VIEWS)) {
    $(`view-${view}`).addEventListener("click", () =>
      show({ view, selectedId: null, selected: null }),
    );
  }
  $("category").addEventListener("change", () => show({ category: $("category").value }));
  const turnPage = (step) => () => {
    state.offset = Math.max(0, state.offset + step * PAGE_SIZE);
    refresh();
  };
  $("previous").addEventListener("click", turnPage(-1));
  $("next").addEventListener("click", turnPage(1));

  $("open-compose").addEventListener("click", openCompose);
  $("compose-cancel").addEventListener("click", () => $("compose-dialog").close());
  $("compose-form").addEventListener("submit", sendTestEvent);
  for (const button of document.querySelectorAll("[data-preset]")) {
    button.addEventListener("click", () => {
      for (const [name, value] of Object.entries(PRESETS[button.dataset.preset])) {
        $("compose-form").elements[name].value = value;
      }
    });
  }

  $("open-about").addEventListener("click", openAbout);
  $("about-cancel").addEventListener("click", () => $("about-dialog").close());
  $("about-form").addEventListener("submit", saveAbout);

  $("open-key").addEventListener("click", () => askForKey());
  $("key-form").addEventListener("submit", (submit) => {
    submit.preventDefault();
    apiKey = $("key-input").value.trim();
    sessionStorage.setItem(KEY_STORAGE, apiKey);
    $("key-dialog").close();
    render();
    refresh();
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && (isDemo || apiKey)) refresh();
  });
}

async function start() {
  connectControls();
  render();
  if (isDemo) {
    $("demo-banner").hidden = false;
    $("open-key").hidden = true;
    $("open-about").hidden = true;
    api = await createDemoApi();
    // Open an event straight away where there is room for it; phones start with the list.
    if (!isNarrow()) state.selectedId = "demo-0";
  } else {
    api = createApi(() => apiKey);
    if (!apiKey) return askForKey();
  }
  refresh();
}

start();
