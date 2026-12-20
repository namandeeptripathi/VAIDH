import assert from "node:assert/strict";
import test from "node:test";
import { Editor } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { EditorState } from "@tiptap/pm/state";
import {
  MAX_BLOCK_ID_LENGTH,
  blocksToTiptapDoc,
  serializeStructuredContentCanonical,
  tiptapDocToBlocks,
  tiptapDocToBlocksDetailed,
} from "../src/lib/tiptapAdapter.ts";
import { BLOCK_ID_PLUGIN_KEY, VaidhBlockId } from "../src/lib/tiptapBlockId.ts";
import type { EditorBlock } from "../src/lib/types.ts";

function makeIdGen(prefix = "h4") {
  let n = 0;
  return () => {
    n += 1;
    return `${prefix}_${String(n).padStart(4, "0")}`;
  };
}

function createPluginState(blocks: EditorBlock[], prefix = "h4") {
  const editor = new Editor({
    element: null,
    extensions: [
      StarterKit.configure({
        heading: { levels: [1, 2, 3, 4, 5, 6] },
        blockquote: false,
        code: false,
        codeBlock: false,
        horizontalRule: false,
        link: false,
        strike: false,
        underline: false,
      }),
      VaidhBlockId.configure({ idGenerator: makeIdGen(prefix) }),
    ],
    content: blocksToTiptapDoc(blocks),
  });

  const plugins = editor.extensionManager.plugins;
  assert.ok(plugins.some((p) => p.spec.key === BLOCK_ID_PLUGIN_KEY));
  const state = EditorState.create({
    doc: editor.state.doc,
    plugins,
  });
  return { editor, state };
}

test("two-pass blockId plugin never collides with valid IDs appearing later in the doc", () => {
  const { editor, state } = createPluginState(
    [
      { block_id: "blk_h4_0001", kind: "paragraph", level: null, text: "First" },
      { block_id: "blk_h4_0002", kind: "paragraph", level: null, text: "Second" },
    ],
    "h4",
  );
  try {
    // Insert a cloned copy of paragraph 1 (duplicate ID "blk_h4_0001") BEFORE paragraph 2.
    // The generator starts at h4_0001 -> h4_0002 (both already exist in the doc!),
    // so the plugin MUST skip both and assign "blk_h4_0003".
    const dup = state.doc.firstChild!.copy(state.doc.firstChild!.content);
    const nextState = state.apply(state.tr.insert(0, dup));

    const ids: string[] = [];
    nextState.doc.forEach((node) => ids.push(node.attrs.blockId));
    assert.equal(ids.length, 3);
    assert.equal(new Set(ids).size, 3);
    assert.ok(ids.includes("blk_h4_0001"));
    assert.ok(ids.includes("blk_h4_0002"));
    assert.ok(ids.every((id) => id.length > 0 && id.length <= MAX_BLOCK_ID_LENGTH));
  } finally {
    editor.destroy();
  }
});

test("pasting multiple paragraphs produces unique IDs while untouched trailing blocks keep theirs", () => {
  const { editor, state } = createPluginState([
    { block_id: "blk_a", kind: "paragraph", level: null, text: "Clause A" },
    { block_id: "blk_b", kind: "paragraph", level: null, text: "Clause B" },
    { block_id: "blk_tail", kind: "paragraph", level: null, text: "Governing Law" },
  ]);
  try {
    const pasted = state.doc.slice(0, state.doc.child(0).nodeSize + state.doc.child(1).nodeSize);
    const insertPos = state.doc.child(0).nodeSize + state.doc.child(1).nodeSize;
    const nextState = state.apply(state.tr.insert(insertPos, pasted.content));

    const blocks = tiptapDocToBlocks(nextState.doc.toJSON());
    assert.equal(blocks.length, 5);
    assert.equal(blocks[0].block_id, "blk_a");
    assert.equal(blocks[1].block_id, "blk_b");
    assert.equal(blocks[4].block_id, "blk_tail");
    assert.equal(new Set(blocks.map((b) => b.block_id)).size, 5);
  } finally {
    editor.destroy();
  }
});

test("empty paragraph and empty heading survive round-trip with valid IDs", () => {
  const input: EditorBlock[] = [
    { block_id: "blk_empty_h", kind: "heading", level: 2, text: "" },
    { block_id: "blk_empty_p", kind: "paragraph", level: null, text: "" },
  ];
  const { editor, state } = createPluginState(input);
  try {
    const { blocks, warnings } = tiptapDocToBlocksDetailed(state.doc.toJSON());
    assert.equal(warnings.length, 0);
    assert.deepEqual(blocks, input);
  } finally {
    editor.destroy();
  }
});

test("hardBreak (Shift+Enter) preserves blockId, formatting marks, and newline text", () => {
  const { editor, state } = createPluginState([
    {
      block_id: "blk_addr",
      kind: "paragraph",
      level: null,
      text: "Notice Address:",
      runs: [{ text: "Notice Address:", bold: true, italic: false }],
    },
  ]);
  try {
    const { schema } = state;
    const endOfText = 1 + "Notice Address:".length;
    let tr = state.tr.insert(endOfText, schema.nodes.hardBreak.create());
    tr = tr.insertText("Mumbai, India", endOfText + 1);
    const nextState = state.apply(tr);

    const blocks = tiptapDocToBlocks(nextState.doc.toJSON());
    assert.equal(blocks.length, 1);
    assert.equal(blocks[0].block_id, "blk_addr");
    assert.equal(blocks[0].text, "Notice Address:\nMumbai, India");
    assert.equal(blocks[0].runs?.[0].bold, true);
  } finally {
    editor.destroy();
  }
});

test("canonical JSON stays identical after edit + revert (guards against spurious revisions)", () => {
  const initial: EditorBlock[] = [
    {
      block_id: "blk_guard",
      kind: "paragraph",
      level: null,
      text: "Confidentiality survives termination for 3 years.",
      runs: [
        { text: "Confidentiality", bold: true, italic: false },
        { text: " survives termination for 3 years.", bold: false, italic: false },
      ],
    },
  ];
  const initialCanonical = serializeStructuredContentCanonical(initial);
  const { editor, state } = createPluginState(initial);
  try {
    // Type "X" and immediately delete it.
    const inserted = state.apply(state.tr.insertText("X", 1));
    assert.notEqual(
      serializeStructuredContentCanonical(tiptapDocToBlocks(inserted.doc.toJSON())),
      initialCanonical,
    );
    const reverted = inserted.apply(inserted.tr.delete(1, 2));
    assert.equal(
      serializeStructuredContentCanonical(tiptapDocToBlocks(reverted.doc.toJSON())),
      initialCanonical,
    );
  } finally {
    editor.destroy();
  }
});

test("editing adjacent to formatted run preserves sibling bold/italic marks intact", () => {
  const initial: EditorBlock[] = [
    {
      block_id: "blk_adj",
      kind: "paragraph",
      level: null,
      text: "Pay INR 10 lakh within 15 days.",
      runs: [
        { text: "Pay ", bold: false, italic: false },
        { text: "INR 10 lakh", bold: true, italic: false },
        { text: " within ", bold: false, italic: false },
        { text: "15 days", bold: false, italic: true },
        { text: ".", bold: false, italic: false },
      ],
    },
  ];
  const { editor, state } = createPluginState(initial);
  try {
    // Replace "15 days" -> keep "INR 10 lakh" bold untouched.
    const nextState = state.apply(state.tr.insertText("Please ", 1));
    const blocks = tiptapDocToBlocks(nextState.doc.toJSON());
    assert.equal(blocks[0].block_id, "blk_adj");
    assert.ok(blocks[0].runs?.some((r) => r.text === "INR 10 lakh" && r.bold && !r.italic));
    assert.ok(blocks[0].runs?.some((r) => r.text === "15 days" && !r.bold && r.italic));
  } finally {
    editor.destroy();
  }
});

test("rapid sequence of split, format, join, and duplicate insert keeps all blockIds unique", () => {
  const { editor, state } = createPluginState([
    { block_id: "blk_1", kind: "paragraph", level: null, text: "Section One. Section Two." },
    { block_id: "blk_2", kind: "paragraph", level: null, text: "Unchanged Clause." },
  ]);
  try {
    let s = state;
    // 1. Split first block
    s = s.apply(s.tr.split(1 + "Section One. ".length));
    // 2. Toggle bold on "Section"
    s = s.apply(s.tr.addMark(1, 8, s.schema.marks.bold.create()));
    // 3. Duplicate the untouched second clause right after it
    const last = s.doc.lastChild!;
    s = s.apply(s.tr.insert(s.doc.content.size, last.copy(last.content)));
    // 4. Join the two split halves back together
    const joinPos = s.doc.child(0).nodeSize;
    s = s.apply(s.tr.join(joinPos));

    const blocks = tiptapDocToBlocks(s.doc.toJSON());
    assert.equal(blocks.length, 3);
    assert.equal(blocks[0].block_id, "blk_1");
    assert.equal(blocks[1].block_id, "blk_2");
    assert.notEqual(blocks[2].block_id, "blk_2");
    assert.equal(new Set(blocks.map((b) => b.block_id)).size, 3);
    assert.ok(blocks.every((b) => b.block_id.length > 0 && b.block_id.length <= MAX_BLOCK_ID_LENGTH));
  } finally {
    editor.destroy();
  }
});

test("unsupported marks inside imported Tiptap JSON emit explicit warnings without dropping bold/text", () => {
  const { blocks, warnings } = tiptapDocToBlocksDetailed({
    type: "doc",
    content: [
      {
        type: "paragraph",
        attrs: { blockId: "blk_warn" },
        content: [
          {
            type: "text",
            text: "Important",
            marks: [{ type: "bold" }, { type: "underline" }, { type: "strike" }],
          },
          { type: "text", text: " clause." },
        ],
      },
    ],
  });
  assert.equal(blocks[0].text, "Important clause.");
  assert.deepEqual(blocks[0].runs, [
    { text: "Important", bold: true, italic: false },
    { text: " clause.", bold: false, italic: false },
  ]);
  assert.equal(warnings.filter((w) => w.code === "unsupported_mark").length, 2);
});
