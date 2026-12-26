/* Every call the page makes. Errors come back from the server as
 * {"error": …} or FastAPI's {"detail": …}; both become an Error with that
 * sentence, so the caller can show what actually went wrong instead of
 * "something went wrong". */

async function request(url, options = {}) {
  const response = await fetch(url, options);
  const type = response.headers.get("content-type") || "";
  const data = type.includes("application/json") ? await response.json() : null;
  if (!response.ok) {
    const message = (data && (data.error || data.detail)) || `${response.status} ${response.statusText}`;
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }
  return data;
}

const json = (method, body) => ({
  method,
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  state: () => request("/api/state"),
  setReasoning: (choice) => request("/api/reasoning", json("POST", { choice })),

  conversations: () => request("/api/conversations"),
  conversation: (id) => request(`/api/conversations/${encodeURIComponent(id)}`),
  newConversation: (title = null) => request("/api/conversations", json("POST", { title })),
  rename: (id, title) => request(`/api/conversations/${encodeURIComponent(id)}`, json("PATCH", { title })),
  remove: (id) => request(`/api/conversations/${encodeURIComponent(id)}`, { method: "DELETE" }),
  send: (id, text) => request(`/api/conversations/${encodeURIComponent(id)}/message`, json("POST", { text })),
  answer: (id, gate_id, choice, message = "") =>
    request(`/api/conversations/${encodeURIComponent(id)}/answer`, json("POST", { gate_id, choice, message })),
  stop: (id) => request(`/api/conversations/${encodeURIComponent(id)}/stop`, { method: "POST" }),
  worklog: (id) => request(`/api/conversations/${encodeURIComponent(id)}/worklog`, { method: "POST" }),

  files: (root, path = "") =>
    request(`/api/files?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`),
  preview: (root, path) =>
    request(`/api/files/preview?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`),
  countFiles: (root, path) =>
    request(`/api/files/count?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`),
  deleteFile: (root, path) =>
    request(`/api/files?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`, { method: "DELETE" }),
  renameFile: (root, path, name) => request("/api/files/rename", json("POST", { root, path, name })),
  fileSource: (root, path) =>
    request(`/api/files/source?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`),
  saveFile: (root, path, text, modified) =>
    request("/api/files/save", json("POST", { root, path, text, modified })),
  validate: (root, path) => request("/api/validate", json("POST", { root, path })),

  upload: (root, path, file) => {
    const form = new FormData();
    form.append("root", root);
    form.append("path", path);
    form.append("file", file);
    return request("/api/files/upload", { method: "POST", body: form });
  },

  rawUrl: (root, path, download = false) =>
    `/api/files/raw?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}${download ? "&download=1" : ""}`,
  imageUrl: (root, path) =>
    `/api/files/image?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`,
};
