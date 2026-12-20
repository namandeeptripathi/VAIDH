import assert from "node:assert/strict";
import test from "node:test";
import { Editor } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { EditorState } from "@tiptap/pm/state";
import {
  blocksToTiptapDoc,
  serializeStructuredContentCanonical,
  tiptapDocToBlocks,
} from "../src/lib/tiptapAdapter.ts";
import { BLOCK_ID_PLUGIN_KEY, VaidhBlockId } from "../src/lib/tiptapBlockId.ts";
import type { EditorBlock } from "../src/lib/types.ts";

function makeDeterministicIdGen(prefix = "tx") {
  let seq = 0;
  return () => {
    seq += 1;
    return `${prefix}_${String(seq).padStart(4, "0")}`;
  };
}

/**
 * Headless ProseMirror EditorState harness using the exact production extensions
 * (`StarterKit` configured with unsupported extensions disabled + `VaidhBlockId`).
 */
function createHeadlessEditor(blocks: EditorBlock[], idPrefix = "tx") {
  return new Editor({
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
      VaidhBlockId.configure({ idGenerator: makeDeterministicIdGen(idPrefix) }),
    ],
    content: blocksToTiptapDoc(blocks),
  });
}

const SAMPLE_DOC: EditorBlock[] = [
  { block_id: "blk_title", kind: "heading", level: 1, text: "Services Agreement" },
  {
    block_id: "blk_clause_1",
    kind: "paragraph",
    level: null,
    text: "The Supplier shall deliver the goods within 30 days.",
    runs: [
      { text: "The ", bold: false, italic: false },
      { text: "Supplier", bold: true, italic: false },
      { text: " shall deliver the goods within 30 days.", bold: false, italic: false },
    ],
  },
  { block_id: "blk_item_1", kind: "bullet_item", level: null, text: "Invoice submitted" },
  { block_id: "blk_item_2", kind: "bullet_item", level: null, text: "Signed receipt" },
];

test("headless Tiptap renders initial VAIDH blocks and round-trips canonical hash identically", () => {
  const editor = createHeadlessEditor(SAMPLE_DOC);
  try {
    const out = tiptapDocToBlocks(editor.getJSON());
    assert.deepEqual(out, SAMPLE_DOC);
    assert.equal(
      serializeStructuredContentCanonical(out),
      serializeStructuredContentCanonical(SAMPLE_DOC),
    );
  } finally {
    editor.destroy();
  }
});

test("ordinary text edits preserve existing blockId and bold formatting", () => {
  const editor = createHeadlessEditor(SAMPLE_DOC);
  try {
    // Insert "promptly " right before "deliver" inside blk_clause_1.
    const textPos = editor.state.doc.textBetween(0, editor.state.doc.content.size, "\n").indexOf("deliver");
    assert.ok(textPos > 0);
    let insertPos = 0;
    editor.state.doc.descendants((node, pos) => {
      if (node.isText && node.text?.includes("deliver")) {
        insertPos = pos + node.text.indexOf("deliver");
        return false;
      }
      return true;
    });
    const tr = editor.state.tr.insertText("promptly ", insertPos);
    const nextState = editor.state.apply(tr);

    const out = tiptapDocToBlocks(nextState.doc.toJSON());
    assert.equal(out[1].block_id, "blk_clause_1");
    assert.equal(out[1].text, "The Supplier shall promptly deliver the goods within 30 days.");
    assert.deepEqual(out[1].runs, [
      { text: "The ", bold: false, italic: false },
      { text: "Supplier", bold: true, italic: false },
      { text: " shall promptly deliver the goods within 30 days.", bold: false, italic: false },
    ]);
  } finally {
    editor.destroy();
  }
});

test("splitting a block preserves original ID on leading block and assigns new ID to trailing block", () => {
  const editor = createHeadlessEditor([
    { block_id: "blk_lead", kind: "paragraph", level: null, text: "First half. Second half." },
  ]);
  try {
    const state = EditorState.create({
      doc: editor.state.doc,
      plugins: editor.extensionManager.plugins,
    });
    const splitPos = 1 + "First half. ".length;
    const tr = state.tr.split(splitPos);
    const nextState = state.apply(tr);

    const out = tiptapDocToBlocks(nextState.doc.toJSON());
    assert.equal(out.length, 2);
    assert.equal(out[0].block_id, "blk_lead");
    assert.equal(out[0].text, "First half. ");
    assert.notEqual(out[1].block_id, "blk_lead");
    assert.equal(out[1].text, "Second half.");
  } finally {
    editor.destroy();
  }
});

test("merging two blocks retains the leading surviving blockId", () => {
  const editor = createHeadlessEditor([
    { block_id: "blk_first", kind: "paragraph", level: null, text: "Alpha " },
    { block_id: "blk_second", kind: "paragraph", level: null, text: "Beta" },
  ]);
  try {
    // Boundary between the two paragraphs sits at doc pos `first.nodeSize`.
    const joinPos = editor.state.doc.firstChild!.nodeSize;
    const tr = editor.state.tr.join(joinPos);
    const nextState = editor.state.apply(tr);

    const out = tiptapDocToBlocks(nextState.doc.toJSON());
    assert.equal(out.length, 1);
    assert.equal(out[0].block_id, "blk_first");
    assert.equal(out[0].text, "Alpha Beta");
  } finally {
    editor.destroy();
  }
});

test("copy/paste duplicate blockId is deduplicated live by appendTransaction plugin", () => {
  const editor = createHeadlessEditor([
    { block_id: "blk_orig", kind: "paragraph", level: null, text: "Original clause" },
  ]);
  try {
    // Attach the real registered ProseMirror plugins (headless `element: null` omits them from Editor.state).
    const plugins = editor.extensionManager.plugins;
    assert.ok(plugins.some((p) => p.spec.key === BLOCK_ID_PLUGIN_KEY));
    const state = EditorState.create({
      doc: editor.state.doc,
      plugins,
    });

    // Simulate pasting a cloned node that carries the exact same blockId attribute.
    const dupNode = state.doc.firstChild!.copy(state.doc.firstChild!.content);
    const tr = state.tr.insert(state.doc.content.size, dupNode);
    const nextState = state.apply(tr);

    const ids: string[] = [];
    nextState.doc.forEach((node) => {
      ids.push(node.attrs.blockId);
    });
    assert.equal(ids.length, 2);
    assert.equal(ids[0], "blk_orig");
    assert.notEqual(ids[1], "blk_orig");
    assert.equal(new Set(ids).size, 2);
  } finally {
    editor.destroy();
  }
});

test("heading conversion and bold/italic marks work inside Tiptap schema while rejecting underline", () => {
  const editor = createHeadlessEditor([
    { block_id: "blk_fmt", kind: "paragraph", level: null, text: "Payment Terms" },
  ]);
  try {
    // Confirm StarterKit underline/link/strike/blockquote are NOT registered.
    const extNames = editor.extensionManager.extensions.map((e) => e.name);
    assert.ok(!extNames.includes("underline"));
    assert.ok(!extNames.includes("strike"));
    assert.ok(!extNames.includes("link"));
    assert.ok(!extNames.includes("blockquote"));

    // Convert to heading level 2 and apply bold + italic marks.
    const { schema } = editor.state;
    const boldMark = schema.marks.bold.create();
    const italicMark = schema.marks.italic.create();
    let tr = editor.state.tr.setNodeMarkup(0, schema.nodes.heading, {
      level: 2,
      blockId: "blk_fmt",
    });
    tr = tr.addMark(1, 1 + "Payment".length, boldMark);
    tr = tr.addMark(1 + "Payment ".length, 1 + "Payment Terms".length, italicMark);
    const nextState = editor.state.apply(tr);

    const out = tiptapDocToBlocks(nextState.doc.toJSON());
    assert.equal(out[0].block_id, "blk_fmt");
    assert.equal(out[0].kind, "heading");
    assert.equal(out[0].level, 2);
    assert.deepEqual(out[0].runs, [
      { text: "Payment", bold: true, italic: false },
      { text: " ", bold: false, italic: false },
      { text: "Terms", bold: false, italic: true },
    ]);
  } finally {
    editor.destroy();
  }
});

test("Hindi/Devanagari and Unicode punctuation survive live Tiptap edits and hashing", () => {
  const fixture: EditorBlock[] = [
    {
      block_id: "blk_hi_1",
      kind: "paragraph",
      level: null,
      text: "§ 5.1 — समझौते की अवधि: 12 माह (₹10,00,000) ⚖️",
      runs: [
        { text: "§ 5.1 — ", bold: true, italic: false },
        { text: "समझौते की अवधि: 12 माह (₹10,00,000) ⚖️", bold: false, italic: false },
      ],
    },
  ];
  const editor = createHeadlessEditor(fixture);
  try {
    const out = tiptapDocToBlocks(editor.getJSON());
    assert.deepEqual(out, fixture);
    assert.equal(
      serializeStructuredContentCanonical(out),
      serializeStructuredContentCanonical(fixture),
    );
  } finally {
    editor.destroy();
  }
});
