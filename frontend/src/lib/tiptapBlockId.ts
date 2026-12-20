import { Extension } from "@tiptap/core";
import { Plugin, PluginKey } from "@tiptap/pm/state";
import type { Editor } from "@tiptap/core";
import type { Node as ProseMirrorNode } from "@tiptap/pm/model";
import { MAX_BLOCK_ID_LENGTH, generateBlockId } from "./tiptapAdapter.ts";

export const BLOCK_ID_SKIP_META = "vaidh:skipBlockIdCheck";
export const BLOCK_ID_PLUGIN_KEY = new PluginKey("vaidhBlockId");

const ID_BEARING_TOP_LEVEL_TYPES = new Set(["paragraph", "heading"]);

function isValidBlockId(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.trim().length > 0 &&
    value.trim().length <= MAX_BLOCK_ID_LENGTH
  );
}

/**
 * Determine whether a ProseMirror node at `pos` should carry a persistent VAIDH `blockId`.
 * - Top-level `paragraph` and `heading` nodes carry `blockId`.
 * - `listItem` nodes carry `blockId` (their inner `paragraph` does NOT, matching VAIDH's flat model).
 */
function shouldCarryBlockId(node: ProseMirrorNode, parentTypeName: string | undefined): boolean {
  if (node.type.name === "listItem") return true;
  if (ID_BEARING_TOP_LEVEL_TYPES.has(node.type.name) && parentTypeName === "doc") {
    return true;
  }
  return false;
}

export interface VaidhBlockIdOptions {
  /** Optional deterministic ID generator (primarily for unit tests). */
  idGenerator?: () => string;
}

/**
 * Custom Tiptap extension that enforces stable, unique VAIDH `block_id` values
 * directly inside ProseMirror transactions during live editing.
 *
 * Guarantees:
 * - Existing IDs survive normal typing, inline formatting, and conversions.
 * - Splitting a block (`Enter`) keeps the original ID on the leading block and
 *   assigns a new unique ID to the trailing block (document-order first-seen wins).
 * - Merging blocks (`Backspace`) naturally keeps the leading block's ID.
 * - Copy/paste duplicate IDs are deduplicated immediately in `appendTransaction`
 *   with `addToHistory: false` so Undo remains single-step.
 */
export const VaidhBlockId = Extension.create<VaidhBlockIdOptions>({
  name: "vaidhBlockId",

  addOptions() {
    return {
      idGenerator: undefined,
    };
  },

  addGlobalAttributes() {
    return [
      {
        types: ["paragraph", "heading", "listItem"],
        attributes: {
          blockId: {
            default: null,
            parseHTML: (element) => element.getAttribute("data-block-id") || null,
            renderHTML: (attributes) => {
              if (!attributes.blockId) return {};
              return { "data-block-id": attributes.blockId };
            },
          },
        },
      },
    ];
  },

  addProseMirrorPlugins() {
    const idGenerator = this.options.idGenerator;

    return [
      new Plugin({
        key: BLOCK_ID_PLUGIN_KEY,
        appendTransaction(transactions, _oldState, newState) {
          const docChanged = transactions.some(
            (tr) => tr.docChanged && !tr.getMeta(BLOCK_ID_SKIP_META),
          );
          if (!docChanged) return null;

          const seen = new Set<string>();
          const updates: Array<{ pos: number; node: ProseMirrorNode; nextId: string }> = [];

          // First pass: collect valid first-seen IDs so newly minted IDs never collide
          // with valid IDs appearing later in the same document.
          newState.doc.descendants((node, pos, parent) => {
            if (!shouldCarryBlockId(node, parent?.type.name)) {
              return true;
            }
            const raw = node.attrs?.blockId;
            if (isValidBlockId(raw)) {
              const trimmed = raw.trim();
              if (!seen.has(trimmed)) {
                seen.add(trimmed);
              }
            }
            return true;
          });

          // Second pass: assign unique IDs only to missing, invalid, or duplicate nodes.
          const assigned = new Set<string>();
          newState.doc.descendants((node, pos, parent) => {
            if (!shouldCarryBlockId(node, parent?.type.name)) {
              return true;
            }
            const raw = node.attrs?.blockId;
            if (isValidBlockId(raw)) {
              const trimmed = raw.trim();
              if (!assigned.has(trimmed)) {
                assigned.add(trimmed);
                if (raw !== trimmed) {
                  updates.push({ pos, node, nextId: trimmed });
                }
                return true;
              }
            }
            // Missing, invalid, or duplicate (split / paste) -> mint new unique ID.
            const nextId = generateBlockId(seen, idGenerator);
            seen.add(nextId);
            assigned.add(nextId);
            updates.push({ pos, node, nextId });
            return true;
          });

          if (updates.length === 0) return null;

          const tr = newState.tr;
          tr.setMeta("addToHistory", false);
          tr.setMeta(BLOCK_ID_SKIP_META, true);
          for (const { pos, node, nextId } of updates) {
            tr.setNodeMarkup(pos, undefined, { ...node.attrs, blockId: nextId });
          }
          return tr;
        },
      }),
    ];
  },
});

/**
 * Resolve the VAIDH `block_id` corresponding to the user's current ProseMirror selection.
 */
export function getFocusedBlockIdFromSelection(editor: Editor | null): string | null {
  if (!editor) return null;
  const { $from } = editor.state.selection;
  for (let depth = $from.depth; depth >= 1; depth -= 1) {
    const node = $from.node(depth);
    if (node.type.name === "listItem" && isValidBlockId(node.attrs?.blockId)) {
      return node.attrs.blockId.trim();
    }
    if (
      ID_BEARING_TOP_LEVEL_TYPES.has(node.type.name) &&
      depth === 1 &&
      isValidBlockId(node.attrs?.blockId)
    ) {
      return node.attrs.blockId.trim();
    }
  }
  return null;
}
