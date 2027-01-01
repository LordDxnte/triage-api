import { createApi } from "./api.js";
import { createDemoApi } from "./demo.js";

const PAGE_SIZE = 20;
const REFRESH_MS = 5000;
const REFRESH_WHILE_TRIAGING_MS = 800;
const KEY_STORAGE = "triage-api-key";

const STATUSES = ["queued", "processing", "triaged", "failed", "resolved", "archived"];
const PRIORITIES = ["urgent", "high", "medium", "low"];
const IN_PROGRESS = ["queued", "processing"];
const CLOSED = ["resolved", "archived"];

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
  filters: { status: "", priority: "", category: "" },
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
      api.listEvents({ ...state.filters, limit: PAGE_SIZE, offset: state.offset }),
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
  askForKey("That key was not accepted.");
  return true;
}

function select(id) {
  state.selectedId = id;
  state.selected = null;
  render();
  refresh();
  if (id) $("detail").scrollIntoView({ block: "nearest" });
}

function setFilters(filters) {
  Object.assign(state.filters, filters);
  state.offset = 0;
  if (isNarrow()) Object.assign(state, { selectedId: null, selected: null }); // show the results
  render();
  refresh();
}

async function saveChanges(changes) {
  const id = state.selectedId;
  try {
    const event = await api.updateEvent(id, changes);
    if ("notes" in changes) noteDrafts.delete(id);
    if (state.selectedId === id) state.selected = event;
    render();
    await refresh();
  } catch (error) {
    if (!handleRejectedKey(error)) showProblem(error.message);
  }
}

// Rendering

function render() {
  renderTiles();
  renderFilters();
  renderList();
  renderDetail();
}

function renderTiles() {
  const { stats, filters } = state;
  const tiles = [
    ...PRIORITIES.map((name) => ["priority", name, stats?.by_priority[name]]),
    ["status", "failed", stats?.by_status.failed],
  ];
  update($("tiles"), [tiles, filters], () =>
    tiles.map(([filter, name, count]) => {
      const pressed = filters[filter] === name;
      return el(
        "button",
        {
          type: "button",
          class: `tile ${name}`,
          "aria-pressed": String(pressed),
          "data-focus": name,
          onclick: () => setFilters({ [filter]: pressed ? "" : name }),
        },
        el("strong", {}, String(count ?? "–")),
        capitalise(name),
      );
    }),
  );
}

function options(values) {
  return [
    el("option", { value: "" }, "All"),
    ...values.map((value) => el("option", { value }, capitalise(value))),
  ];
}

function renderFilters() {
  // Which categories are in use depends on the server's triage profile.
  const categories = Object.keys(state.stats?.by_category ?? {});
  update($("filter-category"), categories, () => options(categories));
  for (const [name, value] of Object.entries(state.filters)) $(`filter-${name}`).value = value;
}

function badgeFor({ status, priority }) {
  if (IN_PROGRESS.includes(status)) return el("span", { class: "badge working" }, "Triaging");
  if (priority) return el("span", { class: `badge ${priority}` }, capitalise(priority));
  return el("span", { class: `badge ${status}` }, capitalise(status));
}

function renderList() {
  const { page, selectedId, filters } = state;
  const items = page?.items ?? [];
  const rows = items.map((item) => [item, timeAgo(item.created_at)]);
  const isFiltered = Object.values(filters).some(Boolean);

  const needsKey = !isDemo && !apiKey;
  update($("list"), [Boolean(page), rows, selectedId, isFiltered, needsKey], () => {
    if (!page) {
      const hint = needsKey ? "Enter your API key to see events." : "Loading events…";
      return [el("p", { class: "empty" }, hint)];
    }
    if (!items.length) {
      const hint = isFiltered
        ? "No events match these filters."
        : "No events yet. Send a test event to see triage in action.";
      return [el("p", { class: "empty" }, hint)];
    }
    return rows.map(([item, age]) => {
      const closed = CLOSED.includes(item.status);
      const meta = [closed && capitalise(item.status), item.category, item.sender, item.source];
      return el(
        "button",
        {
          type: "button",
          class: closed ? "row closed" : "row",
          "aria-current": String(item.id === selectedId),
          "data-focus": item.id,
          onclick: () => select(item.id),
        },
        badgeFor(item),
        el("span", { class: "subject" }, item.subject || "(no subject)"),
        el("time", { datetime: item.created_at }, age),
        el("span", { class: "meta" }, meta.filter(Boolean).join(" · ")),
      );
    });
  });

  const total = page?.total ?? 0;
  $("pager").hidden = total <= PAGE_SIZE;
  $("page-label").textContent =
    `${state.offset + 1}–${state.offset + items.length} of ${total}`;
  $("previous").disabled = state.offset === 0;
  $("next").disabled = state.offset + PAGE_SIZE >= total;
}

function renderDetail() {
  const { selected: event, selectedId } = state;
  document.querySelector(".workspace").classList.toggle("has-selection", Boolean(selectedId));
  update($("detail"), [selectedId, event], () => {
    const back = el(
      "button",
      { type: "button", class: "quiet back", onclick: () => select(null) },
      "Back to list",
    );
    if (!selectedId) return [el("p", { class: "empty" }, "Select an event to see its triage.")];
    if (!event) return [back, el("p", { class: "empty" }, "Loading…")];
    return [back, ...detailHeader(event), ...detailTriage(event), ...detailWorkflow(event)];
  });
}

function section(title, content, action) {
  return el("section", {}, el("div", { class: "heading" }, el("h3", {}, title), action), content);
}

function detailHeader(event) {
  const { triage } = event;
  return [
    el("h2", {}, event.subject || "(no subject)"),
    el(
      "p",
      { class: "muted" },
      `${event.sender} via ${event.source}, `,
      el(
        "time",
        { datetime: event.created_at },
        new Date(event.created_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }),
      ),
    ),
    el(
      "div",
      { class: "badges" },
      badgeFor({ status: event.status, priority: triage?.priority }),
      triage && el("span", { class: "badge" }, capitalise(triage.category)),
      CLOSED.includes(event.status)
        ? el("span", { class: "badge" }, capitalise(event.status))
        : null,
      triage &&
        el(
          "span",
          { class: "muted" },
          `${Math.round(triage.confidence * 100)}% confident, ` +
            `took ${(triage.latency_ms / 1000).toFixed(1)} s`,
        ),
    ),
  ];
}

function detailTriage(event) {
  const message = section("Message", el("p", { class: "text" }, event.body));
  if (event.triage) {
    const reply = event.triage.suggested_reply;
    const copy = el("button", { type: "button", class: "quiet", "data-focus": "copy" }, "Copy");
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(reply);
        copy.textContent = "Copied";
      } catch {
        copy.textContent = "Copy failed";
      }
      setTimeout(() => (copy.textContent = "Copy"), 2000);
    });
    return [
      section("Summary", el("p", { class: "text" }, event.triage.summary)),
      message,
      section("Draft reply", el("p", { class: "text reply" }, reply), copy),
    ];
  }
  if (event.error_message) {
    return [section("Triage failed", el("p", { class: "text" }, event.error_message)), message];
  }
  return [message];
}

function detailWorkflow(event) {
  const save = el(
    "button",
    {
      type: "button",
      class: "quiet",
      "data-focus": "save-notes",
      disabled: !noteDrafts.has(event.id),
      onclick: () => {
        save.disabled = true;
        saveChanges({ notes: noteDrafts.get(event.id) || null }).then(
          () => (save.disabled = !noteDrafts.has(event.id)),
        );
      },
    },
    "Save notes",
  );
  const notes = el("textarea", {
    rows: 3,
    maxlength: 10000,
    "aria-label": "Notes",
    "data-focus": "notes",
    placeholder: "Add a note for your team",
    oninput: () => {
      noteDrafts.set(event.id, notes.value);
      save.disabled = false;
    },
  });
  notes.value = noteDrafts.get(event.id) ?? event.notes ?? "";

  const close = (status, label, style) =>
    event.status === status
      ? null
      : el(
          "button",
          {
            type: "button",
            class: style,
            "data-focus": status,
            onclick: (click) => {
              const button = click.currentTarget;
              button.disabled = true;
              saveChanges({ status }).then(() => (button.disabled = false));
            },
          },
          label,
        );
  return [
    section("Notes", notes, save),
    el(
      "div",
      { class: "actions" },
      close("archived", "Archive", "quiet"),
      close("resolved", "Resolve", "primary"),
    ),
  ];
}

// Dialogs

function askForKey(problem = "") {
  $("key-error").textContent = problem;
  $("key-input").value = "";
  if (!$("key-dialog").open) $("key-dialog").showModal();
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
    Object.assign(state.filters, { status: "", priority: "", category: "" });
    state.offset = 0;
    select(event.id);
  } catch (error) {
    if (!handleRejectedKey(error)) $("compose-error").textContent = error.message;
  } finally {
    $("compose-send").disabled = false;
  }
}

// Start

function connectControls() {
  $("filter-status").append(...options(STATUSES));
  $("filter-priority").append(...options(PRIORITIES));
  for (const name of Object.keys(state.filters)) {
    const menu = $(`filter-${name}`);
    menu.addEventListener("change", () => setFilters({ [name]: menu.value }));
  }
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
