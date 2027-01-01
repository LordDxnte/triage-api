/** The real backend. demo.js offers the same methods on sample data. */

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export function createApi(getKey) {
  async function request(path, { method = "GET", body } = {}) {
    let response;
    try {
      response = await fetch(path, {
        method,
        headers: {
          "X-API-Key": getKey(),
          ...(body && { "Content-Type": "application/json" }),
        },
        body: body && JSON.stringify(body),
      });
    } catch {
      throw new ApiError(0, "Cannot reach the API. Is the server running?");
    }
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new ApiError(response.status, describe(response.status, data));
    return data;
  }

  return {
    listEvents(params) {
      const query = new URLSearchParams();
      for (const [name, value] of Object.entries(params)) {
        if (value !== "") for (const one of [value].flat()) query.append(name, one);
      }
      return request(`v1/events?${query}`);
    },
    getEvent: (id) => request(`v1/events/${id}`),
    getStats: () => request("v1/stats"),
    updateEvent: (id, changes) => request(`v1/events/${id}`, { method: "PATCH", body: changes }),
    ingest: (event) => request("v1/events/ingest", { method: "POST", body: event }),
  };
}

function describe(status, data) {
  if (Array.isArray(data?.detail)) {
    return data.detail.map((problem) => `${problem.loc.at(-1)}: ${problem.msg}`).join("; ");
  }
  return data?.detail ?? `The API returned an error (HTTP ${status}).`;
}
