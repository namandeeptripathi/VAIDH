import assert from "node:assert/strict";
import test from "node:test";
import {
  MAX_BLOCK_ID_LENGTH,
  TiptapAdapterError,
  blocksToTiptapDoc,
  generateBlockId,
  resolveMergedBlockId,
  resolveSplitBlockIds,
  serializeStructuredContentCanonical,
  tiptapDocToBlocks,
  tiptapDocToBlocksDetailed,
} from "../src/lib/tiptapAdapter.ts";
import type { EditorBlock } from "../src/lib/types.ts";

function makeDeterministicIdGen(prefix = "gen") {
  let seq = 0;
  return () => {
    seq += 1;
    return `${prefix}_${String(seq).padStart(4, "0")}`;
  };
}

const LEGAL_FIXTURE: EditorBlock[] = [
  {
    block_id: "blk_001_title",
    kind: "heading",
    level: 1,
    text: "Share Purchase & Acquisition Agreement",
  },
  {
    block_id: "blk_002_h2",
    kind: "heading",
    level: 2,
    text: "1. Purchase Price and Closing Conditions",
  },
  {
    block_id: "blk_003_para_rich",
    kind: "paragraph",
    level: null,
    text: "The Purchaser shall pay INR 50,00,000 (Rupees Fifty Lakh Only) on or before the Closing Date, subject to Clause 4.2.",
    runs: [
      { text: "The ", bold: false, italic: false },
      { text: "Purchaser", bold: true, italic: false },
      { text: " shall pay ", bold: false, italic: false },
      { text: "INR 50,00,000", bold: true, italic: true },
      { text: " (Rupees Fifty Lakh Only) on or before the ", bold: false, italic: false },
      { text: "Closing Date", bold: false, italic: true },
      { text: ", subject to Clause 4.2.", bold: false, italic: false },
    ],
  },
  {
    block_id: "blk_004_b1",
    kind: "bullet_item",
    level: null,
    text: "Board resolution approving the transfer",
  },
  {
    block_id: "blk_005_b2",
    kind: "bullet_item",
    level: null,
    text: "Signed disclosure letter — updated as of Closing",
  },
  {
    block_id: "blk_006_h3",
    kind: "heading",
    level: 3,
    text: "1.2 Sequence of Closing Deliveries",
  },
  {
    block_id: "blk_007_n1",
    kind: "numbered_item",
    level: null,
    text: "Share certificates endorsed in favour of Purchaser.",
  },
  {
    block_id: "blk_008_n2",
    kind: "numbered_item",
    level: null,
    text: "Wire transfer confirmation for the escrow tranche.",
  },
  {
    block_id: "blk_009_empty",
    kind: "paragraph",
    level: null,
    text: "",
  },
  {
    block_id: "blk_010_hindi",
    kind: "paragraph",
    level: null,
    text: "पक्षकारों के बीच सहमति: अंतिम भुगतान राशि ₹50,00,000 समापन तिथि को देय होगी।",
    runs: [
      { text: "पक्षकारों के बीच सहमति: ", bold: true, italic: false },
      { text: "अंतिम भुगतान राशि ₹50,00,000 समापन तिथि को देय होगी।", bold: false, italic: false },
    ],
  },
];

test("1. full legal-document fixture round-trips identically with zero warnings", () => {
  const tiptapDoc = blocksToTiptapDoc(LEGAL_FIXTURE);
  const { blocks, warnings } = tiptapDocToBlocksDetailed(tiptapDoc);

  assert.equal(warnings.length, 0);
  assert.deepEqual(blocks, LEGAL_FIXTURE);
  assert.equal(
    serializeStructuredContentCanonical(blocks),
    serializeStructuredContentCanonical(LEGAL_FIXTURE),
  );
});

test("2. supports all existing block types (heading, paragraph, bullet_item, numbered_item)", () => {
  const input: EditorBlock[] = [
    { block_id: "h1", kind: "heading", level: 1, text: "Title" },
    { block_id: "p1", kind: "paragraph", level: null, text: "Body" },
    { block_id: "b1", kind: "bullet_item", level: null, text: "Bullet" },
    { block_id: "n1", kind: "numbered_item", level: null, text: "Numbered" },
  ];
  const doc = blocksToTiptapDoc(input);
  assert.deepEqual(
    doc.content.map((n) => n.type),
    ["heading", "paragraph", "bulletList", "orderedList"],
  );
  assert.deepEqual(tiptapDocToBlocks(doc), input);
});

test("3. preserves exact existing block IDs and never regenerates them during serialization", () => {
  const doc = blocksToTiptapDoc(LEGAL_FIXTURE);
  const firstPass = tiptapDocToBlocks(doc);
  const secondPass = tiptapDocToBlocks(blocksToTiptapDoc(firstPass));

  assert.deepEqual(
    firstPass.map((b) => b.block_id),
    LEGAL_FIXTURE.map((b) => b.block_id),
  );
  assert.deepEqual(
    secondPass.map((b) => b.block_id),
    LEGAL_FIXTURE.map((b) => b.block_id),
  );
});

test("4. preserves heading levels 1 through 6 and normalizes invalid levels with warning", () => {
  const headings: EditorBlock[] = [1, 2, 3, 4, 5, 6].map((level) => ({
    block_id: `blk_h${level}`,
    kind: "heading",
    level,
    text: `Heading ${level}`,
  }));
  const roundTripped = tiptapDocToBlocks(blocksToTiptapDoc(headings));
  assert.deepEqual(
    roundTripped.map((b) => b.level),
    [1, 2, 3, 4, 5, 6],
  );

  const { blocks, warnings } = tiptapDocToBlocksDetailed({
    type: "doc",
    content: [
      {
        type: "heading",
        attrs: { blockId: "blk_h_bad", level: 9 },
        content: [{ type: "text", text: "Clamped" }],
      },
    ],
  });
  assert.equal(blocks[0].level, 6);
  assert.equal(warnings[0].code, "invalid_heading_level");
});

test("5. groups consecutive bullet items into one bulletList and flattens back accurately", () => {
  const input: EditorBlock[] = [
    { block_id: "b1", kind: "bullet_item", level: null, text: "Alpha" },
    { block_id: "b2", kind: "bullet_item", level: null, text: "Beta" },
    { block_id: "p1", kind: "paragraph", level: null, text: "Break" },
    { block_id: "b3", kind: "bullet_item", level: null, text: "Gamma" },
  ];
  const doc = blocksToTiptapDoc(input);
  assert.equal(doc.content.length, 3);
  assert.equal(doc.content[0].type, "bulletList");
  assert.equal(doc.content[0].content?.length, 2);
  assert.equal(doc.content[1].type, "paragraph");
  assert.equal(doc.content[2].type, "bulletList");
  assert.equal(doc.content[2].content?.length, 1);
  assert.deepEqual(tiptapDocToBlocks(doc), input);
});

test("6. groups consecutive numbered items into one orderedList and flattens back accurately", () => {
  const input: EditorBlock[] = [
    { block_id: "n1", kind: "numbered_item", level: null, text: "First" },
    { block_id: "n2", kind: "numbered_item", level: null, text: "Second" },
    { block_id: "n3", kind: "numbered_item", level: null, text: "Third" },
  ];
  const doc = blocksToTiptapDoc(input);
  assert.equal(doc.content.length, 1);
  assert.equal(doc.content[0].type, "orderedList");
  assert.equal(doc.content[0].content?.length, 3);
  assert.deepEqual(tiptapDocToBlocks(doc), input);
});

test("7. preserves multiple consecutive formatting runs and merges identical adjacent runs", () => {
  const doc = {
    type: "doc",
    content: [
      {
        type: "paragraph",
        attrs: { blockId: "blk_runs" },
        content: [
          { type: "text", text: "Force ", marks: [{ type: "bold" }] },
          { type: "text", text: "Majeure", marks: [{ type: "bold" }] },
          { type: "text", text: " means " },
          { type: "text", text: "any event", marks: [{ type: "italic" }] },
        ],
      },
    ],
  };
  const blocks = tiptapDocToBlocks(doc);
  assert.deepEqual(blocks[0].runs, [
    { text: "Force Majeure", bold: true, italic: false },
    { text: " means ", bold: false, italic: false },
    { text: "any event", bold: false, italic: true },
  ]);
});

test("8. preserves mixed bold + italic mark ordering deterministically", () => {
  const input: EditorBlock[] = [
    {
      block_id: "blk_mix",
      kind: "paragraph",
      level: null,
      text: "Critical Obligation",
      runs: [{ text: "Critical Obligation", bold: true, italic: true }],
    },
  ];
  const doc = blocksToTiptapDoc(input);
  assert.deepEqual(doc.content[0].content?.[0].marks, [
    { type: "bold" },
    { type: "italic" },
  ]);
  assert.deepEqual(tiptapDocToBlocks(doc), input);
});

test("9. preserves Hindi and Devanagari UTF-8 text verbatim", () => {
  const hindiBlock: EditorBlock = {
    block_id: "blk_hi",
    kind: "paragraph",
    level: null,
    text: "विवाद समाधान: मध्यस्थता एवं सुलह अधिनियम, 1996 लागू होगा।",
    runs: [
      { text: "विवाद समाधान: ", bold: true, italic: false },
      { text: "मध्यस्थता एवं सुलह अधिनियम, 1996 लागू होगा।", bold: false, italic: true },
    ],
  };
  const roundTripped = tiptapDocToBlocks(blocksToTiptapDoc([hindiBlock]));
  assert.deepEqual(roundTripped[0], hindiBlock);
});

test("10. preserves emoji, currency symbols, and Unicode legal punctuation", () => {
  const input: EditorBlock[] = [
    {
      block_id: "blk_uni",
      kind: "paragraph",
      level: null,
      text: "§ 4.2 — “Indemnity” © 2026 • Cap: ₹10 Cr / €1.2M — Reviewed ⚖️",
    },
  ];
  assert.deepEqual(tiptapDocToBlocks(blocksToTiptapDoc(input)), input);
});

test("11. preserves empty paragraphs without spurious empty text nodes", () => {
  const input: EditorBlock[] = [
    { block_id: "blk_empty", kind: "paragraph", level: null, text: "" },
  ];
  const doc = blocksToTiptapDoc(input);
  assert.equal(doc.content[0].content, undefined);
  assert.deepEqual(tiptapDocToBlocks(doc), input);
});

test("12. generates unique valid block IDs <= 64 chars", () => {
  const existing = new Set(["blk_gen_0001"]);
  const idGen = makeDeterministicIdGen("gen");
  const newId = generateBlockId(existing, idGen);
  assert.notEqual(newId, "blk_gen_0001");
  assert.ok(newId.length > 0 && newId.length <= MAX_BLOCK_ID_LENGTH);
  assert.equal(newId, "blk_gen_0002");
});

test("13. split block identity keeps original ID on first block and assigns new ID to second", () => {
  const existing = new Set(["blk_a", "blk_b"]);
  const { firstId, secondId } = resolveSplitBlockIds("blk_a", existing, makeDeterministicIdGen("s"));
  assert.equal(firstId, "blk_a");
  assert.notEqual(secondId, "blk_a");
  assert.ok(!existing.has(secondId));
});

test("14. merge block identity deterministically preserves surviving block ID", () => {
  assert.equal(resolveMergedBlockId("blk_survive", "blk_absorb"), "blk_survive");
  assert.throws(() => resolveMergedBlockId("", "blk_absorb"), TiptapAdapterError);
});

test("15. rejects malformed Tiptap JSON and safely warns on unsupported marks/nodes/duplicate IDs", () => {
  assert.throws(() => tiptapDocToBlocks(null), TiptapAdapterError);
  assert.throws(() => tiptapDocToBlocks({ type: "paragraph", content: [] }), TiptapAdapterError);
  assert.throws(() => tiptapDocToBlocks({ type: "doc", content: [] }), TiptapAdapterError);
  assert.throws(() => blocksToTiptapDoc([]), TiptapAdapterError);

  const { blocks, warnings } = tiptapDocToBlocksDetailed(
    {
      type: "doc",
      content: [
        {
          type: "paragraph",
          attrs: { blockId: "blk_dup" },
          content: [{ type: "text", text: "First" }],
        },
        {
          type: "paragraph",
          attrs: { blockId: "blk_dup" },
          content: [
            { type: "text", text: "Underlined", marks: [{ type: "underline" }, { type: "bold" }] },
          ],
        },
        {
          type: "blockquote",
          attrs: { blockId: "blk_quote" },
          content: [
            {
              type: "paragraph",
              content: [{ type: "text", text: "Quoted text" }],
            },
          ],
        },
      ],
    },
    { idGenerator: makeDeterministicIdGen("fix") },
  );

  assert.equal(blocks.length, 3);
  assert.equal(blocks[0].block_id, "blk_dup");
  assert.notEqual(blocks[1].block_id, "blk_dup");
  assert.equal(blocks[1].text, "Underlined");
  assert.deepEqual(blocks[1].runs, [{ text: "Underlined", bold: true, italic: false }]);
  assert.equal(blocks[2].text, "Quoted text");
  assert.ok(warnings.some((w) => w.code === "duplicate_block_id"));
  assert.ok(warnings.some((w) => w.code === "unsupported_mark"));
  assert.ok(warnings.some((w) => w.code === "unsupported_node"));
});

test("16. produces byte-for-byte deterministic canonical serialization across repeated round-trips", () => {
  const firstJson = serializeStructuredContentCanonical(LEGAL_FIXTURE);
  const rt1 = tiptapDocToBlocks(blocksToTiptapDoc(LEGAL_FIXTURE));
  const rt2 = tiptapDocToBlocks(blocksToTiptapDoc(rt1));

  assert.equal(serializeStructuredContentCanonical(rt1), firstJson);
  assert.equal(serializeStructuredContentCanonical(rt2), firstJson);
  assert.equal(JSON.stringify(blocksToTiptapDoc(rt1)), JSON.stringify(blocksToTiptapDoc(rt2)));
});
