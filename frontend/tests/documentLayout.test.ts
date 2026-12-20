import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_DOCUMENT_LAYOUT,
  PAGE_DIMENSIONS_MM,
  PAGE_DIMENSIONS_PX,
  buildDynamicPagePrintCss,
  computeVisualPageGuides,
  normalizeDocumentLayout,
} from "../src/lib/documentLayout.ts";

test("defaults use A4, 25 mm margins, serif, 11 pt, and 1.55 line height", () => {
  assert.equal(DEFAULT_DOCUMENT_LAYOUT.pageSize, "A4");
  assert.deepEqual(DEFAULT_DOCUMENT_LAYOUT.marginsMm, {
    top: 25,
    right: 25,
    bottom: 25,
    left: 25,
  });
  assert.equal(DEFAULT_DOCUMENT_LAYOUT.fontFamily, "serif");
  assert.equal(DEFAULT_DOCUMENT_LAYOUT.fontSizePt, 11);
  assert.equal(DEFAULT_DOCUMENT_LAYOUT.lineHeight, 1.55);
  assert.equal(PAGE_DIMENSIONS_MM.A4.widthMm, 210);
  assert.equal(PAGE_DIMENSIONS_MM.A4.heightMm, 297);
});

test("normalizeDocumentLayout clamps out-of-range values and strips control characters", () => {
  const normalized = normalizeDocumentLayout({
    pageSize: "Letter",
    marginsMm: { top: 2, right: 99, bottom: 25, left: Number.NaN },
    fontFamily: "sans",
    fontSizePt: 12,
    lineHeight: 5,
    paragraphSpacingEm: 0.01,
    header: {
      enabled: true,
      showDocumentTitle: true,
      showMatterReference: false,
      confidentialityLabel: "CONFIDENTIAL\nPRIVILEGED\tCOPY",
    },
  });

  assert.equal(normalized.pageSize, "Letter");
  assert.equal(normalized.marginsMm.top, 12);
  assert.equal(normalized.marginsMm.right, 45);
  assert.equal(normalized.marginsMm.bottom, 25);
  assert.equal(normalized.marginsMm.left, 25);
  assert.equal(normalized.fontFamily, "sans");
  assert.equal(normalized.fontSizePt, 12);
  assert.equal(normalized.lineHeight, 2.2);
  assert.equal(normalized.paragraphSpacingEm, 0.25);
  assert.equal(normalized.header.confidentialityLabel, "CONFIDENTIAL PRIVILEGED COPY");
});

test("normalizeDocumentLayout falls back safely on invalid or missing input", () => {
  const result = normalizeDocumentLayout(undefined);
  assert.deepEqual(result, DEFAULT_DOCUMENT_LAYOUT);
  // Returned copy must not share mutable nested references with DEFAULT_DOCUMENT_LAYOUT.
  result.marginsMm.top = 30;
  assert.equal(DEFAULT_DOCUMENT_LAYOUT.marginsMm.top, 25);
});

test("computeVisualPageGuides computes exact multi-page offsets for A4 and Letter", () => {
  const a4Height = PAGE_DIMENSIONS_PX.A4.heightPx;
  assert.deepEqual(computeVisualPageGuides(600, "A4"), {
    pageCount: 1,
    breakOffsetsPx: [],
  });
  assert.deepEqual(computeVisualPageGuides(a4Height * 2 + 120, "A4"), {
    pageCount: 3,
    breakOffsetsPx: [a4Height, a4Height * 2],
  });

  const letterHeight = PAGE_DIMENSIONS_PX.Letter.heightPx;
  const letterResult = computeVisualPageGuides(letterHeight * 2, "Letter");
  assert.equal(letterResult.pageCount, 2);
  assert.deepEqual(letterResult.breakOffsetsPx, [letterHeight]);
});

test("computeVisualPageGuides caps runaway heights safely", () => {
  const result = computeVisualPageGuides(10_000_000, "A4");
  assert.equal(result.pageCount, 200);
  assert.equal(result.breakOffsetsPx.length, 199);
});

test("buildDynamicPagePrintCss emits valid @page rules and escapes CSS strings safely", () => {
  const css = buildDynamicPagePrintCss(
    {
      ...DEFAULT_DOCUMENT_LAYOUT,
      header: {
        enabled: true,
        showDocumentTitle: true,
        showMatterReference: true,
        confidentialityLabel: 'CONFIDENTIAL "DRAFT"',
      },
    },
    {
      documentTitle: "Share Purchase Agreement",
      matterReference: "MAT-2026-01",
      firmName: "VAIDH Legal",
    },
  );

  assert.match(css, /size:\s*A4 portrait;/);
  assert.match(css, /margin:\s*25mm 25mm 25mm 25mm;/);
  assert.match(css, /Share Purchase Agreement · MAT-2026-01/);
  assert.match(css, /CONFIDENTIAL \\"DRAFT\\"/);
  assert.match(css, /counter\(page\)/);
  assert.match(css, /counter\(pages\)/);
});

test("buildDynamicPagePrintCss respects disabled header and footer flags", () => {
  const css = buildDynamicPagePrintCss(
    {
      ...DEFAULT_DOCUMENT_LAYOUT,
      header: {
        enabled: false,
        showDocumentTitle: true,
        showMatterReference: true,
        confidentialityLabel: "SECRET",
      },
      footer: {
        enabled: false,
        showFirmName: true,
        showPageNumbers: true,
      },
    },
    { documentTitle: "Hidden", matterReference: "M-1", firmName: "Firm" },
  );

  assert.ok(!css.includes("@top-left"));
  assert.ok(!css.includes("@top-right"));
  assert.ok(!css.includes("@bottom-left"));
  assert.ok(!css.includes("@bottom-right"));
});

test("buildDynamicPagePrintCss renders firmName in footer when configured and omits when absent", () => {
  const configured = buildDynamicPagePrintCss(
    {
      ...DEFAULT_DOCUMENT_LAYOUT,
      header: {
        enabled: true,
        showDocumentTitle: true,
        showMatterReference: true,
        confidentialityLabel: "PRIVILEGED & CONFIDENTIAL",
      },
      footer: {
        enabled: true,
        showFirmName: true,
        showPageNumbers: true,
      },
    },
    {
      documentTitle: "Facility Agreement",
      matterReference: "MAT-101",
      firmName: "Chambers & Partners LLP",
    },
  );
  assert.match(configured, /@bottom-left\s*\{\s*content:\s*"Chambers & Partners LLP";/);
  assert.match(configured, /@top-right\s*\{\s*content:\s*"PRIVILEGED & CONFIDENTIAL";/);
  assert.match(configured, /@bottom-right\s*\{\s*content:\s*"Page " counter\(page\) " of " counter\(pages\);/);

  for (const emptyFirm of [undefined, "", "   "]) {
    const omitted = buildDynamicPagePrintCss(
      {
        ...DEFAULT_DOCUMENT_LAYOUT,
        footer: {
          enabled: true,
          showFirmName: true,
          showPageNumbers: true,
        },
      },
      {
        documentTitle: "Facility Agreement",
        matterReference: "MAT-101",
        firmName: emptyFirm,
      },
    );
    assert.ok(!omitted.includes("@bottom-left"), `expected no @bottom-left for firmName=${JSON.stringify(emptyFirm)}`);
    assert.match(omitted, /@bottom-right\s*\{\s*content:\s*"Page " counter\(page\) " of " counter\(pages\);/);
  }
});
