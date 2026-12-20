import assert from "node:assert/strict";
import test from "node:test";
import {
  computeListSequenceNumbers,
  getBlockAnchorLabel,
  getBlockDisplayLabel,
  reconcileBlockRuns,
} from "../src/lib/editorBlocks.ts";
import type { EditorBlock } from "../src/lib/types.ts";

test("reconcileBlockRuns preserves bold/italic when editing plain middle text", () => {
  const prevRuns = [
    { text: "Clause 1: ", bold: true, italic: false },
    { text: "The buyer pays ", bold: false, italic: false },
    { text: "INR 50 lakh", bold: false, italic: true },
    { text: ".", bold: false, italic: false },
  ];
  const prevText = prevRuns.map((r) => r.text).join("");
  const nextText = "Clause 1: The purchaser pays INR 50 lakh.";

  const reconciled = reconcileBlockRuns(prevText, nextText, prevRuns);
  assert.ok(reconciled);
  assert.equal(reconciled.map((r) => r.text).join(""), nextText);
  assert.deepEqual(reconciled, [
    { text: "Clause 1: ", bold: true, italic: false },
    { text: "The purchaser pays ", bold: false, italic: false },
    { text: "INR 50 lakh", bold: false, italic: true },
    { text: ".", bold: false, italic: false },
  ]);
});

test("reconcileBlockRuns inherits style when editing inside a bold run", () => {
  const prevRuns = [
    { text: "Notice", bold: true, italic: false },
    { text: " period is 30 days.", bold: false, italic: false },
  ];
  const prevText = "Notice period is 30 days.";
  const nextText = "Notices period is 30 days.";

  const reconciled = reconcileBlockRuns(prevText, nextText, prevRuns);
  assert.deepEqual(reconciled, [
    { text: "Notices", bold: true, italic: false },
    { text: " period is 30 days.", bold: false, italic: false },
  ]);
});

test("reconcileBlockRuns returns undefined when prevRuns is missing or cleared", () => {
  assert.equal(reconcileBlockRuns("abc", "abcd", undefined), undefined);
  assert.equal(reconcileBlockRuns("abc", "", [{ text: "abc", bold: true, italic: false }]), undefined);
});

test("reconcileBlockRuns preserves Hindi UTF-8 text and formatting", () => {
  const prevRuns = [
    { text: "अनुबंध: ", bold: true, italic: false },
    { text: "भुगतान राशि 10 लाख रुपये है।", bold: false, italic: false },
  ];
  const prevText = prevRuns.map((r) => r.text).join("");
  const nextText = "अनुबंध: भुगतान राशि 15 लाख रुपये है।";

  const reconciled = reconcileBlockRuns(prevText, nextText, prevRuns);
  assert.ok(reconciled);
  assert.equal(reconciled.map((r) => r.text).join(""), nextText);
  assert.equal(reconciled[0].bold, true);
  assert.equal(reconciled[1].bold, false);
});

test("computeListSequenceNumbers resets across non-numbered blocks", () => {
  const blocks: EditorBlock[] = [
    { block_id: "b1", kind: "heading", level: 1, text: "Terms" },
    { block_id: "b2", kind: "numbered_item", level: null, text: "First" },
    { block_id: "b3", kind: "numbered_item", level: null, text: "Second" },
    { block_id: "b4", kind: "paragraph", level: null, text: "Break" },
    { block_id: "b5", kind: "numbered_item", level: null, text: "Restart" },
  ];
  const nums = computeListSequenceNumbers(blocks);
  assert.equal(nums.get("b2"), 1);
  assert.equal(nums.get("b3"), 2);
  assert.equal(nums.get("b5"), 1);
  assert.equal(nums.get("b4"), undefined);
});

test("getBlockDisplayLabel and getBlockAnchorLabel hide raw block IDs", () => {
  const blocks: EditorBlock[] = [
    { block_id: "blk_001_deadbeef", kind: "heading", level: 1, text: "Master Agreement" },
    { block_id: "blk_002_cafebabe", kind: "paragraph", level: null, text: "Confidential terms apply." },
  ];
  const label = getBlockDisplayLabel(blocks[0], 0);
  assert.ok(!label.includes("blk_001"));
  assert.equal(label, "Heading 1 — “Master Agreement”");

  assert.equal(getBlockAnchorLabel("missing_id", blocks), "Removed section");
  assert.equal(getBlockAnchorLabel(null, blocks), null);
});
