import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { ApiError, api, getCsrfToken, resolveApiBaseUrl, setCsrfToken } from "../src/lib/api.ts";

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

  it("captures X-CSRF-Token in memory, attaches on mutations, and clears on logout/401", async () => {
    const originalFetch = globalThis.fetch;
    const seenHeaders: Array<{ method: string; csrf: string | null }> = [];
    setCsrfToken(null);

    globalThis.fetch = async (_url, init) => {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      seenHeaders.push({
        method: init?.method ?? "GET",
        csrf: headers["X-CSRF-Token"] ?? null,
      });
      if (init?.method === "POST" && String(_url).endsWith("/auth/register")) {
        return new Response(
          JSON.stringify({
            user: {
              id: "U-2",
              email: "new@firm.example",
              full_name: "New User",
              firms: [],
              needs_onboarding: true,
            },
            csrf_token: "csrf-tok-123",
          }),
          {
            status: 201,
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": "csrf-tok-123",
            },
          },
        );
      }
      if (String(_url).endsWith("/workspaces")) {
        return new Response(
          JSON.stringify({
            firm: { id: "firm-1", name: "My Firm", role: "partner" },
            user: {
              id: "U-2",
              email: "new@firm.example",
              full_name: "New User",
              firms: [{ id: "firm-1", name: "My Firm", role: "partner" }],
              needs_onboarding: false,
            },
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ status: "logged_out" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    try {
      await api.register({
        full_name: "New User",
        email: "new@firm.example",
        password: "StrongPassword123",
        password_confirm: "StrongPassword123",
      });
      assert.equal(getCsrfToken(), "csrf-tok-123");

      await api.createWorkspace({ name: "My Firm" });
      assert.equal(seenHeaders[1]?.method, "POST");
      assert.equal(seenHeaders[1]?.csrf, "csrf-tok-123");

      await api.logout();
      assert.equal(getCsrfToken(), null);
    } finally {
      setCsrfToken(null);
      globalThis.fetch = originalFetch;
    }
  });

  it("D-05 resolveApiBaseUrl enforces NEXT_PUBLIC_API_BASE_URL in production only", () => {
    assert.equal(resolveApiBaseUrl(undefined, "development"), "http://localhost:8000");
    assert.equal(resolveApiBaseUrl("   ", "test"), "http://localhost:8000");
    assert.equal(
      resolveApiBaseUrl("https://vaidh.onrender.com///", "production"),
      "https://vaidh.onrender.com",
    );
    assert.throws(
      () => resolveApiBaseUrl(undefined, "production"),
      /NEXT_PUBLIC_API_BASE_URL must be configured for production builds/,
    );
    assert.throws(
      () => resolveApiBaseUrl("   ", "production"),
      /NEXT_PUBLIC_API_BASE_URL must be configured for production builds/,
    );
  });
});
