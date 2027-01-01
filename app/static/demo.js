/** An in-memory stand-in for the backend, so the dashboard can run as a static page. */

import { ApiError } from "./api.js";

const TRIAGE_DELAY_MS = 1500;
const CLOSED = ["resolved", "archived"];

// The same rules as the support profile in app/services/profiles.py. First match wins.
const RULES = [
  [["unsubscribe", "lottery", "crypto giveaway"], "spam", "low"],
  [["breach", "hacked", "phishing"], "security", "urgent"],
  [["outage", "is down", "500 error"], "bug", "urgent"],
  [["refund", "invoice", "charged"], "billing", "high"],
  [["error", "crash", "broken"], "bug", "high"],
  [["pricing", "quote", "demo"], "sales", "medium"],
  [["help", "how do i", "question"], "support", "medium"],
];

export async function createDemoApi() {
  const response = await fetch(new URL("sample-events.json", import.meta.url));
  const samples = await response.json();
  const events = samples.map(({ minutes_ago, event, triage, ...rest }, index) => {
    const created = new Date(Date.now() - minutes_ago * 60_000).toISOString();
    return {
      id: `demo-${index}`,
      ...event,
      ...rest,
      triage: triage && { ...triage, triaged_at: created },
      created_at: created,
      updated_at: created,
    };
  });

  function find(id) {
    const event = events.find((candidate) => candidate.id === id);
    if (!event) throw new ApiError(404, "Event not found");
    return event;
  }

  function change(event, values) {
    Object.assign(event, values, { updated_at: new Date().toISOString() });
  }

  function triage(event) {
    if (event.status !== "queued") return; // closed in the meantime
    const text = `${event.subject}\n${event.body}`.toLowerCase();
    const rule = RULES.find(([keywords]) => keywords.some((keyword) => text.includes(keyword)));
    const [, category, priority] = rule ?? [[], "other", "low"];
    change(event, {
      status: "triaged",
      triage: {
        priority,
        category,
        summary: `Sorted by this demo's keyword rules. The real service has an LLM write this summary.`,
        suggested_reply: "Thanks for getting in touch. Could you share a few more details?",
        confidence: rule ? 0.9 : 0.5,
        latency_ms: TRIAGE_DELAY_MS,
        triaged_at: new Date().toISOString(),
      },
    });
  }

  const count = (names, pick) =>
    Object.fromEntries(names.map((n) => [n, events.filter((e) => pick(e) === n).length]));

  return {
    async listEvents({ status, category, limit, offset }) {
      const matches = events.filter(
        (event) =>
          status.includes(event.status) &&
          (!category || event.triage?.category === category),
      );
      const items = matches.slice(offset, offset + limit).map((event) => ({
        ...event,
        priority: event.triage?.priority ?? null,
        category: event.triage?.category ?? null,
        summary: event.triage?.summary ?? null,
      }));
      return { items, total: matches.length, limit, offset };
    },
    async getEvent(id) {
      return structuredClone(find(id));
    },
    async getStats() {
      return {
        by_category: count(
          ["support", "billing", "sales", "bug", "security", "spam", "other"],
          (event) => event.triage?.category,
        ),
      };
    },
    async updateEvent(id, { priority, ...changes }) {
      const event = find(id);
      if (priority) {
        changes.triage = { ...event.triage, priority };
        changes.corrected_at = new Date().toISOString();
      }
      change(event, changes);
      return structuredClone(event);
    },
    async closeEvents(ids) {
      const open = ids.filter((id) => !CLOSED.includes(find(id).status));
      for (const id of open) change(find(id), { status: "resolved" });
      return { ids: open };
    },
    async reopenEvents(ids) {
      const closed = ids.filter((id) => CLOSED.includes(find(id).status));
      for (const event of closed.map(find)) {
        change(event, { status: event.triage ? "triaged" : "queued", error_message: null });
        if (!event.triage) setTimeout(() => triage(event), TRIAGE_DELAY_MS);
      }
      return { ids: closed };
    },
    async ingest(payload) {
      const now = new Date().toISOString();
      const event = {
        id: `demo-${events.length}`,
        ...payload,
        status: "queued",
        notes: null,
        error_message: null,
        triage: null,
        created_at: now,
        updated_at: now,
      };
      events.unshift(event);
      setTimeout(() => triage(event), TRIAGE_DELAY_MS);
      return structuredClone(event);
    },
  };
}
