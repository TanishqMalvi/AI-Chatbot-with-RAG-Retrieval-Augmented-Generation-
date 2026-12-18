import { classifyError, resolveApiBaseUrl } from "./api";

describe("resolveApiBaseUrl", () => {
  it("normalizes an absolute backend URL", () => {
    expect(resolveApiBaseUrl("https://api.example.test///", true)).toEqual({
      baseUrl: "https://api.example.test",
    });
  });

  it("allows an unset URL only in local development", () => {
    expect(resolveApiBaseUrl(undefined, false)).toEqual({ baseUrl: "" });
    expect(resolveApiBaseUrl(undefined, true).error).toMatch(/NEXT_PUBLIC_API_URL is missing/);
  });

  it.each(["api.example.test", "http://api.example.test", "javascript:alert(1)"])(
    "rejects invalid production backend URL %s",
    (url) => {
      expect(resolveApiBaseUrl(url, true).error).toMatch(/Invalid NEXT_PUBLIC_API_URL/);
    },
  );
});

describe("classifyError", () => {
  it.each([
    ["plain string", "Provider is busy", "Provider is busy"],
    ["Error instance", new Error("Request timed out"), "Request timed out"],
    [
      "structured API error",
      { error: { code: "rate_limited", message: "Try again soon" } },
      "Try again soon",
    ],
    ["detail response", { detail: "Invalid request" }, "Invalid request"],
    [
      "axios error",
      Object.assign(new Error("Request failed"), {
        isAxiosError: true,
        response: {
          status: 429,
          data: { error: { code: "rate_limited", message: "Try again soon" } },
        },
      }),
      "Try again soon",
    ],
  ])("returns a safe string for %s", (_label, error, expected) => {
    const result = classifyError(error);

    expect(typeof result.message).toBe("string");
    expect(result.message).toBe(expected);
    expect(result.message).not.toBe("[object Object]");
  });

  it("uses a readable fallback for unrecognized objects", () => {
    const result = classifyError({ unexpected: { value: true } });

    expect(typeof result.message).toBe("string");
    expect(result.message).not.toBe("[object Object]");
  });
});
