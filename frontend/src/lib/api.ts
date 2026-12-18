import axios from "axios";

export function resolveApiBaseUrl(
  value: string | undefined,
  isProduction: boolean,
): { baseUrl: string; error?: string } {
  const rawUrl = value?.trim() || "";
  if (!rawUrl) {
    return isProduction
      ? {
          baseUrl: "",
          error:
            "NEXT_PUBLIC_API_URL is missing. Set it to the HTTPS backend URL in Netlify and redeploy.",
        }
      : { baseUrl: "" };
  }

  try {
    const url = new URL(rawUrl);
    if (!["http:", "https:"].includes(url.protocol) || !url.host || url.username || url.password) {
      throw new Error("expected an absolute HTTP(S) URL without credentials");
    }
    if (url.search || url.hash) {
      throw new Error("query strings and fragments are not allowed");
    }
    if (isProduction && url.protocol !== "https:") {
      throw new Error("production backend URLs must use HTTPS");
    }
    return { baseUrl: rawUrl.replace(/\/+$/, "") };
  } catch (error) {
    const reason = error instanceof Error ? error.message : "invalid URL";
    return {
      baseUrl: "",
      error: `Invalid NEXT_PUBLIC_API_URL (${reason}). Set it to the HTTPS backend URL in Netlify and redeploy.`,
    };
  }
}

const apiConfiguration = resolveApiBaseUrl(
  process.env.NEXT_PUBLIC_API_URL,
  process.env.NODE_ENV === "production",
);
const API_BASE = apiConfiguration.baseUrl;
const BACKEND_CONNECTED_EVENT = "healthtech:backend-connected";

if (apiConfiguration.error && typeof window !== "undefined") {
  console.error(apiConfiguration.error);
}

export function getApiConfigurationError(): string | undefined {
  return apiConfiguration.error;
}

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
  if (apiConfiguration.error) {
    return Promise.reject(new Error(apiConfiguration.error));
  }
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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function cleanErrorMessage(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const message = value.trim();
  return message && message !== "[object Object]" ? message : undefined;
}

function extractErrorMessage(value: unknown, seen = new Set<object>()): string | undefined {
  if (axios.isAxiosError(value)) {
    if (seen.has(value)) return undefined;
    seen.add(value);
    const responseMessage = extractErrorMessage(value.response?.data, seen);
    if (responseMessage) return responseMessage;
    return cleanErrorMessage(value.message);
  }

  const directMessage = value instanceof Error ? cleanErrorMessage(value.message) : cleanErrorMessage(value);
  if (directMessage) return directMessage;
  if (!isRecord(value) || seen.has(value)) return undefined;
  seen.add(value);

  for (const key of ["error", "detail", "message", "response", "data"]) {
    const message = extractErrorMessage(value[key], seen);
    if (message) return message;
  }
  return undefined;
}

function extractErrorCode(value: unknown): string | undefined {
  if (!isRecord(value)) return undefined;
  if (typeof value.code === "string") return value.code.toLowerCase();
  return extractErrorCode(value.error);
}

function extractErrorStatus(value: unknown): number | undefined {
  if (!isRecord(value)) return undefined;
  if (axios.isAxiosError(value) && value.response?.status) return value.response.status;
  const response = isRecord(value.response) ? value.response : undefined;
  const status = value.status ?? value.status_code ?? response?.status;
  return typeof status === "number" ? status : undefined;
}

/** Classify an error for friendly UI messaging. */
export function classifyError(err: unknown): { kind: ApiErrorKind; message: string; status?: number } {
  const status = extractErrorStatus(err);
  const message = extractErrorMessage(err) || "Something went wrong. Please try again.";
  const code = extractErrorCode(err);
  const axiosError = axios.isAxiosError(err) ? err : undefined;

  if (status === 401 || code === "auth") {
    return { kind: "auth", message: "Your session has expired. Please sign in again.", status };
  }
  if (status === 429 || code === "rate_limited" || code === "rate_limit") {
    return { kind: "rate_limited", message, status };
  }
  if (
    status === 408 ||
    status === 504 ||
    code === "timeout" ||
    (axiosError && (axiosError.code === "ECONNABORTED" || /timeout/i.test(axiosError.message))) ||
    /timed out|timeout/i.test(message)
  ) {
    return { kind: "timeout", message, status };
  }
  if (status === 409) {
    return { kind: "server", message, status };
  }
  if (status !== undefined && status >= 500) {
    return { kind: "server", message, status };
  }
  if (
    (!axiosError || !axiosError.response) &&
    /failed to fetch|network|can't reach/i.test(message)
  ) {
    return { kind: "network", message, status };
  }
  if (/session expired|unauthorized/i.test(message)) {
    return { kind: "auth", message: "Your session has expired. Please sign in again.", status };
  }
  if (axiosError && !axiosError.response) {
    return { kind: "network", message: "Can't reach the server, please try again in a moment." };
  }
  return { kind: "unknown", message, status };
}

export function getApiErrorMessage(err: unknown, fallback: string): string {
  const { message, kind } = classifyError(err);
  if (kind === "network" || kind === "timeout" || kind === "server" || kind === "rate_limited" || kind === "auth") {
    return message;
  }
  return extractErrorMessage(err) || message || fallback;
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
  onError: (error: unknown) => void;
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
    if (apiConfiguration.error) {
      callbacks.onError(apiConfiguration.error);
      return controller;
    }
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
          callbacks.onError({
            status: response.status,
            response: { status: response.status, data: errorData },
          });
          return;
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
                else if (eventType === "error") callbacks.onError(data);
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
    const response = await apiClient.get("/health", {
      timeout: 10000,
      validateStatus: () => true,
    });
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
