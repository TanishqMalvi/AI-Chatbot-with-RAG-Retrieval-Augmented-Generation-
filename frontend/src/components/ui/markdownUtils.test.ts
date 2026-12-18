import { describe, expect, it } from "@jest/globals";
import { normalizeMarkdownContent } from "./markdownUtils";

describe("normalizeMarkdownContent", () => {
  it("strips empty list items after removing source citations", () => {
    const content = normalizeMarkdownContent(
      "- First item\n-\n- [Source: policy.md]\n\n- Second item",
    );

    expect(content).toBe("- First item\n\n- Second item");
  });

  it("preserves empty-looking lines inside fenced code blocks", () => {
    const content = normalizeMarkdownContent(
      "```text\n-\n```\n\n- Keep this",
    );

    expect(content).toBe("```text\n-\n```\n\n- Keep this");
  });
});
