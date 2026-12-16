import { classifyError } from "./api";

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
