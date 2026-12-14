import axios from "axios";

// API base URL comes ONLY from NEXT_PUBLIC_API_URL (see frontend/.env.example).
// Empty string = same-origin (Next.js rewrites proxy /api/* and /health to the
// backend via API_URL server-side — see next.config.js). Never hardcode localhost.
const API_BASE = (process.env.NEXT_PUBLIC_API_URL || "").replace(/\/+$/, "");
const BACKEND_CONNECTED_EVENT = "healthtech:backend-connected";

function markBackendConnected() {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(BACKEND_CONNECTED_EVENT));
  }
}

export const apiClient = axios.create({
  baseURL: API_BASE || undefined,
  headers: { "Content-Type": "application/json" },
});

apiClient.interceptors.request.use((config) => {
  if (typeof window !== "undefined") {
    const token = localStorage.getItem("access_token");
    if (token) config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

apiClient.interceptors.response.use(
  (response) => {
    if (response.status >= 200 && response.status < 300) {
      markBackendConnected();
    }
    return response;
  },
  (error) => {
    const requestUrl = error?.config?.url || "";
    const isAuthEndpoint =
      requestUrl.includes("/api/v1/login") || requestUrl.includes("/api/v1/signup");
    if (
      typeof window !== "undefined" &&
      error?.response?.status === 401 &&
      !isAuthEndpoint
    ) {
      localStorage.removeItem("access_token");
      localStorage.removeItem("user_email");
      window.location.href = "/login";
    }
    return Promise.reject(error);
  },
);

export type ApiErrorKind = "network" | "auth" | "rate_limited" | "server" | "timeout" | "unknown";

/** Classify an error for friendly UI messaging. */
export function classifyError(err: unknown): { kind: ApiErrorKind; message: string; status?: number } {
  if (axios.isAxiosError(err)) {
    const status = err.response?.status;
    const detail = err.response?.data?.detail;
    const detailStr = typeof detail === "string" ? detail : "";
    if (!err.response) {
      if (err.code === "ECONNABORTED" || err.message?.includes("timeout")) {
        return { kind: "timeout", message: "The request timed out. The server may be waking up — please try again." };
      }
      return { kind: "network", message: "Can't reach the server, please try again in a moment." };
    }
    if (status === 401) return { kind: "auth", message: "Your session has expired. Please sign in again.", status };
    if (status === 429) return { kind: "rate_limited", message: "Too many requests. Please wait a moment and try again.", status };
    if (status && status >= 500) return { kind: "server", message: detailStr || "The server had a problem. Please try again in a moment.", status };
    if (status === 409) return { kind: "server", message: detailStr || "That email is already registered. Try signing in.", status };
    if (detailStr) return { kind: "unknown", message: detailStr, status };
    return { kind: "unknown", message: `Request failed (${status}).`, status };
  }
  if (err instanceof Error) {
    if (err.name === "AbortError") return { kind: "timeout", message: "The request timed out. Please try again." };
    if (/timed out|timeout/i.test(err.message)) return { kind: "timeout", message: "The response timed out. The server may be waking up — please try again." };
    if (/failed to fetch|network/i.test(err.message)) return { kind: "network", message: "Can't reach the server, please try again in a moment." };
    if (/session expired|unauthorized/i.test(err.message)) return { kind: "auth", message: "Your session has expired. Please sign in again." };
    return { kind: "unknown", message: err.message };
  }
  return { kind: "unknown", message: "Something went wrong. Please try again." };
}

export function getApiErrorMessage(err: unknown, fallback: string): string {
  // Prefer a friendly classified message; fall back to server detail for 4xx validation.
  const { message, kind } = classifyError(err);
  if (kind === "network" || kind === "timeout" || kind === "server" || kind === "rate_limited" || kind === "auth") {
    return message;
  }
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  }
  return message || fallback;
}

export const authApi = {
  login: async (email: string, password: string) => {
    const response = await apiClient.post("/api/v1/login", { email, password }, { timeout: 60000 });
    if (typeof window !== "undefined") {
      localStorage.setItem("access_token", response.data.access_token);
      localStorage.setItem("user_email", email);
    }
    return response.data;
  },
  signup: async (email: string, password: string) => {
    const response = await apiClient.post("/api/v1/signup", { email, password }, { timeout: 60000 });
    return response.data;
  },
  logout: () => {
    if (typeof window !== "undefined") {
      localStorage.removeItem("access_token");
      localStorage.removeItem("user_email");
    }
  },
  getEmail: () => (typeof window !== "undefined" ? localStorage.getItem("user_email") : null),
  isAuthenticated: () =>
    typeof window !== "undefined" ? !!localStorage.getItem("access_token") : false,
};

export interface StreamCallbacks {
  onToken: (content: string) => void;
  onMetadata: (data: { request_id: string; sources: any[] }) => void;
  onDone: (data: { answer: string; confidence: number; latency_ms: number; request_id: string; guardrail_meta: any }) => void;
  onError: (error: string) => void;
  onWaking?: () => void;
}

export const chatApi = {
  sendMessage: async (
    query: string,
    conversationHistory: Array<{ role: string; content: string }> = [],
    strategy = "none",
  ) => {
    const response = await apiClient.post(
      "/api/v1/chat",
      { query, conversation_history: conversationHistory, query_rewrite_strategy: strategy },
      { timeout: 120000 },
    );
    return response.data;
  },

  /**
   * Stream a chat answer. Returns an AbortController so the UI can offer a
   * stop-generation button. `signal` may also be supplied by the caller.
   */
  streamMessage: (
    query: string,
    conversationHistory: Array<{ role: string; content: string }> = [],
    strategy = "none",
    callbacks: StreamCallbacks = { onToken: () => {}, onMetadata: () => {}, onDone: () => {}, onError: () => {} },
    externalSignal?: AbortSignal,
  ): AbortController => {
    const controller = new AbortController();
    if (externalSignal) {
      if (externalSignal.aborted) controller.abort();
      else externalSignal.addEventListener("abort", () => controller.abort(), { once: true });
    }
    let wakeTimer: ReturnType<typeof setTimeout> | undefined;
    let gotFirstByte = false;
    const armWakeTimer = () => {
      wakeTimer = setTimeout(() => { if (!gotFirstByte) callbacks.onWaking?.(); }, 3000);
    };
    armWakeTimer();
    let timeoutId = setTimeout(() => controller.abort(), 120_000);
    const resetTimeout = () => {
      clearTimeout(timeoutId);
      timeoutId = setTimeout(() => controller.abort(), 120_000);
    };

    (async () => {
      try {
        const url = API_BASE ? `${API_BASE}/api/v1/chat/stream` : "/api/v1/chat/stream";
        const response = await fetch(url, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${typeof window !== "undefined" ? localStorage.getItem("access_token") : ""}`,
          },
          body: JSON.stringify({ query, conversation_history: conversationHistory, query_rewrite_strategy: strategy }),
          signal: controller.signal,
        });
        if (response.ok) markBackendConnected();
        gotFirstByte = true;
        if (wakeTimer) clearTimeout(wakeTimer);

        if (!response.ok) {
          if (response.status === 401) {
            if (typeof window !== "undefined") {
              localStorage.removeItem("access_token");
              localStorage.removeItem("user_email");
              window.location.href = "/login";
            }
            throw new Error("Session expired or unauthorized");
          }
          const errorData = await response.json().catch(() => ({}));
          if (response.status === 429) throw new Error("Too many requests. Please wait a moment and try again.");
          throw new Error(errorData.detail || `HTTP ${response.status}: ${response.statusText}`);
        }
        if (!response.body) throw new Error("No response body");

        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          resetTimeout();
          buffer += decoder.decode(value, { stream: true });
          const events = buffer.split("\n\n");
          buffer = events.pop() || "";
          for (const eventText of events) {
            if (!eventText.trim()) continue;
            const lines = eventText.split("\n");
            let eventType = "";
            let eventData = "";
            for (const line of lines) {
              if (line.startsWith("event: ")) eventType = line.slice(7).trim();
              else if (line.startsWith("data: ")) eventData = line.slice(6);
            }
            if (eventType && eventData) {
              try {
                const data = JSON.parse(eventData);
                if (eventType === "metadata") callbacks.onMetadata(data);
                else if (eventType === "token" && data.content) callbacks.onToken(data.content);
                else if (eventType === "done") callbacks.onDone(data);
                else if (eventType === "error") callbacks.onError(data.detail || "An error occurred");
              } catch (parseError) {
                console.error("Failed to parse SSE data:", parseError, eventData);
              }
            }
          }
        }
      } catch (error) {
        if (wakeTimer) clearTimeout(wakeTimer);
        if (controller.signal.aborted && !(error instanceof DOMException && error.name === "AbortError" && externalSignal?.aborted)) {
          // Distinguish user-stop (externalSignal) from timeout: if caller aborted, stay silent.
          if (!externalSignal?.aborted) {
            callbacks.onError("The response timed out. The server may be waking up — please try again.");
            return;
          }
          return; // user pressed Stop
        }
        // Re-throw as friendly error via onError for the chat page to render + Retry.
        callbacks.onError(getApiErrorMessage(error, "Can't reach the server, please try again in a moment."));
      } finally {
        clearTimeout(timeoutId);
        if (wakeTimer) clearTimeout(wakeTimer);
      }
    })();

    return controller;
  },

  /** Log thumbs up/down feedback (best-effort; backend may persist or no-op). */
  sendFeedback: async (requestId: string, rating: "up" | "down") => {
    try {
      await apiClient.post("/api/v1/feedback", { request_id: requestId, rating }, { timeout: 5000 }).catch(() => null);
    } catch {
      /* best-effort logging only */
    }
  },
};

export const ingestApi = {
  uploadFile: async (file: File, accessTags: string, piiFlags: string) => {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("access_tags", accessTags);
    formData.append("pii_flags", piiFlags);
    const response = await apiClient.post("/api/v1/ingest/file", formData, {
      headers: { "Content-Type": "multipart/form-data" },
      timeout: 120000,
    });
    return response.data;
  },
};

export interface HealthData {
  status: string;
  service?: string;
  version?: string;
  components?: Record<string, { status: string }>;
  ready?: boolean;
}

export const healthApi = {
  check: async (): Promise<HealthData> => {
    const response = await apiClient.get("/health", { timeout: 10000 });
    return response.data;
  },
  /** Lightweight readiness probe used for the "waking up server" state. */
  ready: async (): Promise<boolean> => {
    try {
      const response = await apiClient.get("/ready", { timeout: 8000, validateStatus: () => true });
      const ready = response.status === 200 && response.data?.ready === true;
      if (ready) markBackendConnected();
      return ready;
    } catch {
      return false;
    }
  },
};
