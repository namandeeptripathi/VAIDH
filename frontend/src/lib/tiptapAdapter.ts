import type { EditorBlock, EditorTextRun } from "./types.ts";

/**
 * Maximum `block_id` length permitted by backend `DocumentBlockSchema`.
 */
export const MAX_BLOCK_ID_LENGTH = 64;

/**
 * Maximum block count permitted by backend `StructuredContentSchema`.
 */
export const MAX_BLOCKS_COUNT = 2000;

export interface TiptapMark {
  type: string;
  attrs?: Record<string, unknown>;
}

export interface TiptapNode {
  type: string;
  attrs?: Record<string, unknown>;
  content?: TiptapNode[];
  text?: string;
  marks?: TiptapMark[];
}

export interface TiptapDoc {
  type: "doc";
  content: TiptapNode[];
}

export type AdapterWarningCode =
  | "missing_block_id"
  | "invalid_block_id"
  | "duplicate_block_id"
  | "unsupported_mark"
  | "unsupported_node"
  | "nested_list_flattened"
  | "runs_text_mismatch"
  | "invalid_heading_level";

export interface AdapterWarning {
  code: AdapterWarningCode;
  message: string;
  blockId?: string;
}

export interface TiptapToBlocksOptions {
  /**
   * Optional deterministic ID generator used in tests or custom callers.
   * Returned value will be prefixed with `blk_` if not already formatted cleanly.
   */
  idGenerator?: () => string;
  /**
   * When true, keep `runs` on blocks even if all runs are plain (neither bold nor italic).
   * Defaults to false so plain-text blocks match VAIDH's canonical representation (`runs` omitted).
   */
  preservePlainRuns?: boolean;
}

export interface TiptapToBlocksResult {
  blocks: EditorBlock[];
  warnings: AdapterWarning[];
}

export class TiptapAdapterError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "TiptapAdapterError";
  }
}

function defaultIdFragment(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID().replace(/-/g, "").slice(0, 12);
  }
  return `${Date.now().toString(16)}${Math.random().toString(16).slice(2, 8)}`.slice(0, 12);
}

/**
 * Mint a new unique `block_id` compatible with backend `DocumentBlockSchema` (1..64 chars).
 */
export function generateBlockId(
  existingIds: ReadonlySet<string> = new Set(),
  idGenerator: () => string = defaultIdFragment,
): string {
  for (let attempt = 0; attempt < 32; attempt += 1) {
    const raw = idGenerator().trim().replace(/[^a-zA-Z0-9_-]/g, "");
    const core = raw.length > 0 ? raw : defaultIdFragment();
    const candidate = (core.startsWith("blk_") ? core : `blk_${core}`).slice(
      0,
      MAX_BLOCK_ID_LENGTH,
    );
    if (candidate.length > 0 && !existingIds.has(candidate)) {
      return candidate;
    }
  }
  throw new TiptapAdapterError("Unable to generate a unique block_id after 32 attempts.");
}

/**
 * Explicit split-block identity policy:
 * - The first (leading) block retains `originalId` so existing comments, references,
 *   and merge anchors attached to the block stay intact.
 * - The second (trailing) block receives a brand-new unique ID.
 */
export function resolveSplitBlockIds(
  originalId: string,
  existingIds: ReadonlySet<string>,
  idGenerator?: () => string,
): { firstId: string; secondId: string } {
  const cleaned = originalId.trim();
  if (!cleaned || cleaned.length > MAX_BLOCK_ID_LENGTH) {
    throw new TiptapAdapterError("Cannot split a block with an invalid original block_id.");
  }
  const taken = new Set(existingIds);
  taken.add(cleaned);
  return {
    firstId: cleaned,
    secondId: generateBlockId(taken, idGenerator),
  };
}

/**
 * Explicit merge-block identity policy:
 * - The surviving (leading/target) block retains its `block_id`.
 * - The absorbed (trailing/source) block ID is retired.
 */
export function resolveMergedBlockId(survivingId: string, absorbedId: string): string {
  const cleanedSurviving = survivingId.trim();
  const cleanedAbsorbed = absorbedId.trim();
  if (!cleanedSurviving || cleanedSurviving.length > MAX_BLOCK_ID_LENGTH) {
    throw new TiptapAdapterError("Invalid surviving block_id for merge.");
  }
  if (!cleanedAbsorbed || cleanedAbsorbed.length > MAX_BLOCK_ID_LENGTH) {
    throw new TiptapAdapterError("Invalid absorbed block_id for merge.");
  }
  return cleanedSurviving;
}

function clampHeadingLevel(raw: unknown): { level: number; adjusted: boolean } {
  if (typeof raw === "number" && Number.isInteger(raw) && raw >= 1 && raw <= 6) {
    return { level: raw, adjusted: false };
  }
  if (typeof raw === "number" && Number.isFinite(raw)) {
    const rounded = Math.round(raw);
    if (rounded >= 1 && rounded <= 6) {
      return { level: rounded, adjusted: true };
    }
    return { level: Math.min(6, Math.max(1, rounded)), adjusted: true };
  }
  return { level: 2, adjusted: raw !== undefined && raw !== null };
}

function mergeAdjacentRuns(runs: EditorTextRun[]): EditorTextRun[] {
  const merged: EditorTextRun[] = [];
  for (const run of runs) {
    if (!run.text) continue;
    const bold = Boolean(run.bold);
    const italic = Boolean(run.italic);
    const prev = merged[merged.length - 1];
    if (prev && prev.bold === bold && prev.italic === italic) {
      prev.text += run.text;
    } else {
      merged.push({ text: run.text, bold, italic });
    }
  }
  return merged;
}

function buildTextNodesFromBlock(block: EditorBlock): TiptapNode[] {
  const hasMatchingRuns =
    Array.isArray(block.runs) &&
    block.runs.length > 0 &&
    block.runs.map((r) => r.text).join("") === block.text;

  const runs: EditorTextRun[] = hasMatchingRuns
    ? mergeAdjacentRuns(block.runs!)
    : block.text
      ? [{ text: block.text, bold: false, italic: false }]
      : [];

  const nodes: TiptapNode[] = [];
  for (const run of runs) {
    if (!run.text) continue;
    const marks: TiptapMark[] = [];
    if (run.bold) marks.push({ type: "bold" });
    if (run.italic) marks.push({ type: "italic" });
    const textNode: TiptapNode = { type: "text", text: run.text };
    if (marks.length > 0) {
      textNode.marks = marks;
    }
    nodes.push(textNode);
  }
  return nodes;
}

/**
 * Convert VAIDH's authoritative `EditorBlock[]` model into a Tiptap-compatible JSON document.
 *
 * - Preserves every `block_id` verbatim on headings, paragraphs, and list items.
 * - Groups consecutive `bullet_item` blocks into a single `bulletList`.
 * - Groups consecutive `numbered_item` blocks into a single `orderedList`.
 * - Preserves `bold` and `italic` runs as canonical ProseMirror marks.
 * - Never regenerates existing IDs.
 */
export function blocksToTiptapDoc(blocks: EditorBlock[]): TiptapDoc {
  if (!Array.isArray(blocks) || blocks.length === 0) {
    throw new TiptapAdapterError("blocksToTiptapDoc requires a non-empty EditorBlock array.");
  }

  const content: TiptapNode[] = [];
  let i = 0;

  while (i < blocks.length) {
    const block = blocks[i];

    if (block.kind === "bullet_item" || block.kind === "numbered_item") {
      const listType = block.kind === "bullet_item" ? "bulletList" : "orderedList";
      const items: TiptapNode[] = [];
      const currentKind = block.kind;

      while (i < blocks.length && blocks[i].kind === currentKind) {
        const itemBlock = blocks[i];
        const textNodes = buildTextNodesFromBlock(itemBlock);
        const paragraphNode: TiptapNode =
          textNodes.length > 0
            ? { type: "paragraph", content: textNodes }
            : { type: "paragraph" };
        items.push({
          type: "listItem",
          attrs: { blockId: itemBlock.block_id },
          content: [paragraphNode],
        });
        i += 1;
      }

      content.push({ type: listType, content: items });
      continue;
    }

    if (block.kind === "heading") {
      const { level } = clampHeadingLevel(block.level);
      const textNodes = buildTextNodesFromBlock(block);
      const headingNode: TiptapNode = {
        type: "heading",
        attrs: { level, blockId: block.block_id },
      };
      if (textNodes.length > 0) {
        headingNode.content = textNodes;
      }
      content.push(headingNode);
      i += 1;
      continue;
    }

    // Default: paragraph
    const textNodes = buildTextNodesFromBlock(block);
    const paraNode: TiptapNode = {
      type: "paragraph",
      attrs: { blockId: block.block_id },
    };
    if (textNodes.length > 0) {
      paraNode.content = textNodes;
    }
    content.push(paraNode);
    i += 1;
  }

  return { type: "doc", content };
}

function normalizeBlockId(
  raw: unknown,
  seen: Set<string>,
  warnings: AdapterWarning[],
  idGenerator?: () => string,
): string {
  if (typeof raw !== "string" || !raw.trim()) {
    const generated = generateBlockId(seen, idGenerator);
    seen.add(generated);
    warnings.push({
      code: "missing_block_id",
      message: `Missing block_id; assigned new unique id "${generated}".`,
      blockId: generated,
    });
    return generated;
  }

  const trimmed = raw.trim();
  if (trimmed.length > MAX_BLOCK_ID_LENGTH) {
    const generated = generateBlockId(seen, idGenerator);
    seen.add(generated);
    warnings.push({
      code: "invalid_block_id",
      message: `block_id exceeded ${MAX_BLOCK_ID_LENGTH} chars; assigned new unique id "${generated}".`,
      blockId: generated,
    });
    return generated;
  }

  if (seen.has(trimmed)) {
    const generated = generateBlockId(seen, idGenerator);
    seen.add(generated);
    warnings.push({
      code: "duplicate_block_id",
      message: `Duplicate block_id "${trimmed}" detected; kept first occurrence and assigned "${generated}".`,
      blockId: generated,
    });
    return generated;
  }

  seen.add(trimmed);
  return trimmed;
}

function extractInlineRuns(
  nodes: TiptapNode[] | undefined,
  blockId: string,
  warnings: AdapterWarning[],
): EditorTextRun[] {
  if (!Array.isArray(nodes) || nodes.length === 0) return [];

  const rawRuns: EditorTextRun[] = [];
  for (const node of nodes) {
    if (!node || typeof node !== "object") continue;

    if (node.type === "hardBreak") {
      rawRuns.push({ text: "\n", bold: false, italic: false });
      continue;
    }

    if (node.type === "text" && typeof node.text === "string") {
      let bold = false;
      let italic = false;
      if (Array.isArray(node.marks)) {
        for (const mark of node.marks) {
          if (!mark || typeof mark !== "object") continue;
          if (mark.type === "bold") {
            bold = true;
          } else if (mark.type === "italic") {
            italic = true;
          } else {
            warnings.push({
              code: "unsupported_mark",
              message: `Unsupported mark "${String(mark.type)}" preserved as plain text.`,
              blockId,
            });
          }
        }
      }
      if (node.text.length > 0) {
        rawRuns.push({ text: node.text, bold, italic });
      }
      continue;
    }

    // Recurse defensively into any unknown inline container so text is never lost.
    if (Array.isArray(node.content)) {
      rawRuns.push(...extractInlineRuns(node.content, blockId, warnings));
    }
  }

  return mergeAdjacentRuns(rawRuns);
}

function finalizeBlock(
  blockId: string,
  kind: EditorBlock["kind"],
  level: number | null,
  runs: EditorTextRun[],
  preservePlainRuns: boolean,
): EditorBlock {
  const merged = mergeAdjacentRuns(runs);
  const text = merged.map((r) => r.text).join("");
  const hasFormatting = merged.some((r) => r.bold || r.italic);

  const block: EditorBlock = {
    block_id: blockId,
    kind,
    level: kind === "heading" ? level : null,
    text,
  };

  if (merged.length > 0 && (hasFormatting || preservePlainRuns)) {
    block.runs = merged;
  }

  return block;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Convert a Tiptap JSON document back into VAIDH's authoritative flat `EditorBlock[]` model,
 * returning both the converted blocks and any non-fatal warnings.
 *
 * Throws `TiptapAdapterError` for malformed root documents.
 */
export function tiptapDocToBlocksDetailed(
  doc: unknown,
  options: TiptapToBlocksOptions = {},
): TiptapToBlocksResult {
  if (!isRecord(doc) || doc.type !== "doc" || !Array.isArray(doc.content)) {
    throw new TiptapAdapterError(
      'Malformed Tiptap document: expected an object with type "doc" and a content array.',
    );
  }

  const preservePlainRuns = Boolean(options.preservePlainRuns);
  const seenIds = new Set<string>();
  const warnings: AdapterWarning[] = [];
  const blocks: EditorBlock[] = [];

  for (const rawNode of doc.content) {
    if (!isRecord(rawNode) || typeof rawNode.type !== "string") {
      throw new TiptapAdapterError(
        "Malformed Tiptap document: every top-level content entry must be a node object with a string type.",
      );
    }

    const node = rawNode as unknown as TiptapNode;

    if (node.type === "bulletList" || node.type === "orderedList") {
      const kind: EditorBlock["kind"] =
        node.type === "bulletList" ? "bullet_item" : "numbered_item";
      const listItems = Array.isArray(node.content) ? node.content : [];

      for (const item of listItems) {
        if (!item || item.type !== "listItem") continue;
        const innerNodes = Array.isArray(item.content) ? item.content : [];
        const firstPara = innerNodes.find((c) => c && c.type === "paragraph");
        const rawBlockId =
          item.attrs?.blockId ?? firstPara?.attrs?.blockId ?? undefined;
        const blockId = normalizeBlockId(rawBlockId, seenIds, warnings, options.idGenerator);

        const itemRuns: EditorTextRun[] = [];
        let paraCount = 0;
        for (const child of innerNodes) {
          if (!child) continue;
          if (child.type === "bulletList" || child.type === "orderedList") {
            warnings.push({
              code: "nested_list_flattened",
              message: "Nested list inside listItem was flattened into separate blocks.",
              blockId,
            });
            const nestedText = extractInlineRuns(child.content, blockId, warnings);
            if (nestedText.length > 0) {
              if (itemRuns.length > 0) {
                itemRuns.push({ text: "\n", bold: false, italic: false });
              }
              itemRuns.push(...nestedText);
            }
            continue;
          }
          if (paraCount > 0) {
            itemRuns.push({ text: "\n", bold: false, italic: false });
          }
          itemRuns.push(...extractInlineRuns(child.content, blockId, warnings));
          paraCount += 1;
        }

        blocks.push(finalizeBlock(blockId, kind, null, itemRuns, preservePlainRuns));
      }
      continue;
    }

    if (node.type === "heading") {
      const blockId = normalizeBlockId(
        node.attrs?.blockId,
        seenIds,
        warnings,
        options.idGenerator,
      );
      const { level, adjusted } = clampHeadingLevel(node.attrs?.level);
      if (adjusted) {
        warnings.push({
          code: "invalid_heading_level",
          message: `Heading level normalized to ${level}.`,
          blockId,
        });
      }
      const runs = extractInlineRuns(node.content, blockId, warnings);
      blocks.push(finalizeBlock(blockId, "heading", level, runs, preservePlainRuns));
      continue;
    }

    if (node.type === "paragraph") {
      const blockId = normalizeBlockId(
        node.attrs?.blockId,
        seenIds,
        warnings,
        options.idGenerator,
      );
      const runs = extractInlineRuns(node.content, blockId, warnings);
      blocks.push(finalizeBlock(blockId, "paragraph", null, runs, preservePlainRuns));
      continue;
    }

    // Unsupported top-level node: warn and preserve any nested text as a paragraph.
    const blockId = normalizeBlockId(
      node.attrs?.blockId,
      seenIds,
      warnings,
      options.idGenerator,
    );
    warnings.push({
      code: "unsupported_node",
      message: `Unsupported node type "${node.type}" converted to paragraph to preserve text.`,
      blockId,
    });
    const runs = extractInlineRuns(node.content, blockId, warnings);
    blocks.push(finalizeBlock(blockId, "paragraph", null, runs, preservePlainRuns));
  }

  if (blocks.length === 0) {
    throw new TiptapAdapterError(
      "Tiptap document produced zero blocks; VAIDH requires at least one block.",
    );
  }

  if (blocks.length > MAX_BLOCKS_COUNT) {
    throw new TiptapAdapterError(
      `Document exceeds VAIDH limit of ${MAX_BLOCKS_COUNT} blocks (got ${blocks.length}).`,
    );
  }

  return { blocks, warnings };
}

/**
 * Convenience wrapper returning only the converted `EditorBlock[]`.
 */
export function tiptapDocToBlocks(
  doc: unknown,
  options: TiptapToBlocksOptions = {},
): EditorBlock[] {
  return tiptapDocToBlocksDetailed(doc, options).blocks;
}

/**
 * Mirror of backend `canonical_content_json` (`exclude_none`, sorted keys, compact separators)
 * for deterministic round-trip and revision-hash verification in tests.
 */
export function serializeStructuredContentCanonical(blocks: EditorBlock[]): string {
  const normalized = blocks.map((block) => {
    const entry: Record<string, unknown> = {
      block_id: block.block_id,
      kind: block.kind,
    };
    if (block.level !== null && block.level !== undefined) {
      entry.level = block.level;
    }
    if (block.runs !== null && block.runs !== undefined) {
      entry.runs = block.runs.map((r) => ({
        bold: Boolean(r.bold),
        italic: Boolean(r.italic),
        text: r.text,
      }));
    }
    entry.text = block.text;
    return entry;
  });
  return JSON.stringify({ blocks: normalized });
}
