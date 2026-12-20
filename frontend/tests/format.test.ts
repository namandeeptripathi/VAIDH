import assert from "node:assert/strict";
import test from "node:test";
import { formatLabel, getSearchTruncationMessage } from "../src/lib/format.ts";

test("formatLabel converts snake_case, kebab-case, and mixed whitespace into Title Case", () => {
  assert.equal(formatLabel("invited_reviewer"), "Invited Reviewer");
  assert.equal(formatLabel("in-progress"), "In Progress");
  assert.equal(formatLabel("ACTIVE_MATTER"), "Active Matter");
  assert.equal(formatLabel("  partner  "), "Partner");
  assert.equal(formatLabel("under   review__now"), "Under Review Now");
});

test("formatLabel returns empty string for empty or separator-only values", () => {
  assert.equal(formatLabel(""), "");
  assert.equal(formatLabel("   "), "");
  assert.equal(formatLabel("___---"), "");
});

test("getSearchTruncationMessage returns a clear notice only when truncated is true", () => {
  const msg = getSearchTruncationMessage(true);
  assert.ok(msg);
  assert.match(msg, /limited/i);
  assert.match(msg, /incomplete/i);

  assert.equal(getSearchTruncationMessage(false), null);
  assert.equal(getSearchTruncationMessage(undefined), null);
});
