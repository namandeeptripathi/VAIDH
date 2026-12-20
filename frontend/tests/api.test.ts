import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { ApiError, api } from "../src/lib/api.ts";

describe("API client HTTP 204, JSON, and error handling (H-1)", () => {
  it("handles 204 No Content without throwing a JSON parse error", async () => {
    const originalFetch = globalThis.fetch;
    globalThis.fetch = async () =>
      new Response(null, {
        status: 204,
        headers: { "Cache-Control": "no-store" },
      });

    try {
      const result = await api.deleteAIInstruction("A-ACQ-001", "ains_test123");
      assert.equal(result, undefined);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("preserves JSON parsing for normal 200 responses", async () => {
    const originalFetch = globalThis.fetch;
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ id: "U-1", email: "a@b.test", full_name: "Test User", firms: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });

    try {
      const me = await api.me();
      assert.equal(me.id, "U-1");
      assert.equal(me.email, "a@b.test");
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("preserves ApiError code and message on non-OK JSON responses", async () => {
    const originalFetch = globalThis.fetch;
    globalThis.fetch = async () =>
      new Response(
        JSON.stringify({
          error: { code: "idempotency_key_mismatch", message: "Key reused with different payload." },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      );

    try {
      await assert.rejects(
        () => api.deleteAIInstruction("A-ACQ-001", "ains_conflict"),
        (err: unknown) => {
          assert.ok(err instanceof ApiError);
          assert.equal(err.status, 409);
          assert.equal(err.code, "idempotency_key_mismatch");
          assert.equal(err.message, "Key reused with different payload.");
          return true;
        },
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
