export const normalizeMarkdownContent = (content: string): string => {
  const lines = content.replace(/\[Source:[^\]]+\]/gi, "").split("\n");
  const normalizedLines: string[] = [];
  let activeFence: { character: string; length: number } | null = null;

  for (const line of lines) {
    const fenceMatch = line.match(/^\s{0,3}(`{3,}|~{3,})/);
    if (activeFence) {
      normalizedLines.push(line);
      const closingFence = line.match(/^\s{0,3}(`+|~+)\s*$/);
      if (
        closingFence &&
        closingFence[1][0] === activeFence.character &&
        closingFence[1].length >= activeFence.length
      ) {
        activeFence = null;
      }
      continue;
    }

    if (fenceMatch) {
      activeFence = {
        character: fenceMatch[1][0],
        length: fenceMatch[1].length,
      };
      normalizedLines.push(line);
      continue;
    }

    if (/^[ \t]*(?:[-+*]|\d+[.)])[ \t]*(?:\[[ xX]\])?[ \t]*$/.test(line)) {
      continue;
    }

    if (
      line.trim() === "" &&
      normalizedLines[normalizedLines.length - 1]?.trim() === ""
    ) {
      continue;
    }

    normalizedLines.push(line);
  }

  return normalizedLines.join("\n").trim();
};
