import type { EditorBlock, EditorBlockKind, EditorTextRun } from "./types.ts";

export function blockKindLabel(kind: EditorBlockKind): string {
  switch (kind) {
    case "heading":
      return "Heading";
    case "bullet_item":
      return "Bullet item";
    case "numbered_item":
      return "Numbered item";
    default:
      return "Paragraph";
  }
}

/**
 * Compute sequential 1-based numbers for consecutive `numbered_item` blocks.
 * Resets to 1 whenever a non-numbered block interrupts the list.
 */
export function computeListSequenceNumbers(blocks: EditorBlock[]): Map<string, number> {
  const result = new Map<string, number>();
  let current = 0;
  for (const block of blocks) {
    if (block.kind === "numbered_item") {
      current += 1;
      result.set(block.block_id, current);
    } else {
      current = 0;
    }
  }
  return result;
}

/**
 * Human-readable block label without exposing internal `block_id` strings.
 */
export function getBlockDisplayLabel(
  block: EditorBlock,
  index: number,
  options?: { listNumber?: number; maxSnippet?: number },
): string {
  const maxSnippet = options?.maxSnippet ?? 42;
  let kindText = blockKindLabel(block.kind);
  if (block.kind === "heading") {
    kindText = `Heading ${block.level ?? 2}`;
  } else if (block.kind === "numbered_item" && options?.listNumber != null) {
    kindText = `List item ${options.listNumber}`;
  } else if (block.kind === "paragraph") {
    kindText = `Paragraph ${index + 1}`;
  }

  const trimmed = block.text.trim().replace(/\s+/g, " ");
  if (!trimmed) {
    return `${kindText} (empty)`;
  }
  const snippet =
    trimmed.length > maxSnippet ? `${trimmed.slice(0, maxSnippet).trimEnd()}…` : trimmed;
  return `${kindText} — “${snippet}”`;
}

/**
 * Resolve a `block_id` into a human-readable anchor label for comments,
 * references, and collaborator presence pills without exposing raw IDs.
 */
export function getBlockAnchorLabel(
  blockId: string | null | undefined,
  blocks: EditorBlock[],
  listNumbers?: Map<string, number>,
): string | null {
  if (!blockId) return null;
  const idx = blocks.findIndex((b) => b.block_id === blockId);
  if (idx === -1) return "Removed section";
  const block = blocks[idx];
  return getBlockDisplayLabel(block, idx, {
    listNumber: listNumbers?.get(blockId),
    maxSnippet: 32,
  });
}

function mergeAdjacentRuns(runs: EditorTextRun[]): EditorTextRun[] {
  const merged: EditorTextRun[] = [];
  for (const run of runs) {
    if (!run.text) continue;
    const prev = merged[merged.length - 1];
    if (prev && prev.bold === run.bold && prev.italic === run.italic) {
      prev.text += run.text;
    } else {
      merged.push({ text: run.text, bold: Boolean(run.bold), italic: Boolean(run.italic) });
    }
  }
  return merged;
}

/**
 * Preserve inline bold/italic runs across plain-textarea edits using minimal
 * common prefix/suffix reconciliation.
 *
 * Returns `undefined` when there were no prior runs, when `prevRuns` is out of
 * sync with `prevText`, or when `nextText` is empty.
 */
export function reconcileBlockRuns(
  prevText: string,
  nextText: string,
  prevRuns: EditorTextRun[] | null | undefined,
): EditorTextRun[] | undefined {
  if (!prevRuns || prevRuns.length === 0) return undefined;
  if (!nextText) return undefined;

  const joined = prevRuns.map((r) => r.text).join("");
  if (joined !== prevText) return undefined;

  if (prevText === nextText) {
    return prevRuns.map((r) => ({ text: r.text, bold: Boolean(r.bold), italic: Boolean(r.italic) }));
  }

  let prefixLen = 0;
  const minLen = Math.min(prevText.length, nextText.length);
  while (prefixLen < minLen && prevText[prefixLen] === nextText[prefixLen]) {
    prefixLen += 1;
  }

  let suffixLen = 0;
  const maxSuffix = minLen - prefixLen;
  while (
    suffixLen < maxSuffix &&
    prevText[prevText.length - 1 - suffixLen] === nextText[nextText.length - 1 - suffixLen]
  ) {
    suffixLen += 1;
  }

  const prevEditEnd = prevText.length - suffixLen;
  const insertedText = nextText.slice(prefixLen, nextText.length - suffixLen);

  // Determine style for newly inserted text from the character/run at edit start.
  let styleBold = false;
  let styleItalic = false;
  let cursor = 0;
  for (const run of prevRuns) {
    const start = cursor;
    const end = cursor + run.text.length;
    if (
      (prefixLen > 0 && prefixLen > start && prefixLen <= end) ||
      (prefixLen === 0 && start === 0 && end > 0)
    ) {
      styleBold = Boolean(run.bold);
      styleItalic = Boolean(run.italic);
      break;
    }
    cursor = end;
  }

  const result: EditorTextRun[] = [];
  let insertedAdded = false;
  cursor = 0;

  for (const run of prevRuns) {
    const start = cursor;
    const end = cursor + run.text.length;
    cursor = end;

    // Slice inside common prefix
    if (start < prefixLen) {
      const sliceEnd = Math.min(end, prefixLen);
      result.push({
        text: run.text.slice(0, sliceEnd - start),
        bold: Boolean(run.bold),
        italic: Boolean(run.italic),
      });
    }

    // Insert replacement text right after the prefix boundary
    if (!insertedAdded && end >= prefixLen) {
      if (insertedText) {
        result.push({ text: insertedText, bold: styleBold, italic: styleItalic });
      }
      insertedAdded = true;
    }

    // Slice inside common suffix
    if (end > prevEditEnd) {
      const sliceStart = Math.max(start, prevEditEnd);
      result.push({
        text: run.text.slice(sliceStart - start),
        bold: Boolean(run.bold),
        italic: Boolean(run.italic),
      });
    }
  }

  const merged = mergeAdjacentRuns(result);
  // Final safety invariant: never return runs that diverge from nextText.
  if (merged.map((r) => r.text).join("") !== nextText) {
    return undefined;
  }
  return merged.length > 0 ? merged : undefined;
}
