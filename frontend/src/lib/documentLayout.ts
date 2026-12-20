export type PageSize = "A4" | "Letter";
export type DocumentFontFamily = "serif" | "sans";
export type DocumentFontSizePt = 10 | 11 | 12;

export interface PageMarginsMm {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

export interface DocumentLayoutConfig {
  pageSize: PageSize;
  marginsMm: PageMarginsMm;
  fontFamily: DocumentFontFamily;
  fontSizePt: DocumentFontSizePt;
  lineHeight: number;
  paragraphSpacingEm: number;
  header: {
    enabled: boolean;
    showDocumentTitle: boolean;
    showMatterReference: boolean;
    confidentialityLabel: string;
  };
  footer: {
    enabled: boolean;
    showFirmName: boolean;
    showPageNumbers: boolean;
  };
}

export const PAGE_DIMENSIONS_MM: Record<PageSize, { widthMm: number; heightMm: number }> = {
  A4: { widthMm: 210, heightMm: 297 },
  Letter: { widthMm: 215.9, heightMm: 279.4 },
};

const MM_TO_CSS_PX = 96 / 25.4;

export const PAGE_DIMENSIONS_PX: Record<PageSize, { widthPx: number; heightPx: number }> = {
  A4: {
    widthPx: Math.round(PAGE_DIMENSIONS_MM.A4.widthMm * MM_TO_CSS_PX),
    heightPx: Math.round(PAGE_DIMENSIONS_MM.A4.heightMm * MM_TO_CSS_PX),
  },
  Letter: {
    widthPx: Math.round(PAGE_DIMENSIONS_MM.Letter.widthMm * MM_TO_CSS_PX),
    heightPx: Math.round(PAGE_DIMENSIONS_MM.Letter.heightMm * MM_TO_CSS_PX),
  },
};

export const DEFAULT_DOCUMENT_LAYOUT: DocumentLayoutConfig = {
  pageSize: "A4",
  marginsMm: {
    top: 25,
    right: 25,
    bottom: 25,
    left: 25,
  },
  fontFamily: "serif",
  fontSizePt: 11,
  lineHeight: 1.55,
  paragraphSpacingEm: 0.72,
  header: {
    enabled: true,
    showDocumentTitle: true,
    showMatterReference: true,
    confidentialityLabel: "",
  },
  footer: {
    enabled: true,
    showFirmName: true,
    showPageNumbers: true,
  },
};

const MIN_MARGIN_MM = 12;
const MAX_MARGIN_MM = 45;
const MIN_LINE_HEIGHT = 1.2;
const MAX_LINE_HEIGHT = 2.2;
const MIN_PARA_SPACING_EM = 0.25;
const MAX_PARA_SPACING_EM = 1.75;
const MAX_CONFIDENTIALITY_LEN = 80;
const MAX_VISUAL_PAGES = 200;

function clampNumber(value: unknown, min: number, max: number, fallback: number): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(min, Math.round(value * 100) / 100));
}

function sanitizeLabel(value: unknown): string {
  if (typeof value !== "string") return "";
  return value.replace(/[\r\n\t]+/g, " ").trim().slice(0, MAX_CONFIDENTIALITY_LEN);
}

/**
 * Validate and normalize a partial or untrusted layout config against safe legal-document bounds.
 */
export function normalizeDocumentLayout(
  input?: Partial<DocumentLayoutConfig> | null,
): DocumentLayoutConfig {
  const d = DEFAULT_DOCUMENT_LAYOUT;
  if (!input || typeof input !== "object") {
    return {
      ...d,
      marginsMm: { ...d.marginsMm },
      header: { ...d.header },
      footer: { ...d.footer },
    };
  }

  const pageSize: PageSize =
    input.pageSize === "Letter" || input.pageSize === "A4" ? input.pageSize : d.pageSize;
  const fontFamily: DocumentFontFamily =
    input.fontFamily === "sans" || input.fontFamily === "serif"
      ? input.fontFamily
      : d.fontFamily;
  const fontSizePt: DocumentFontSizePt =
    input.fontSizePt === 10 || input.fontSizePt === 11 || input.fontSizePt === 12
      ? input.fontSizePt
      : d.fontSizePt;

  const margins = input.marginsMm ?? d.marginsMm;
  const header = input.header ?? d.header;
  const footer = input.footer ?? d.footer;

  return {
    pageSize,
    marginsMm: {
      top: clampNumber(margins.top, MIN_MARGIN_MM, MAX_MARGIN_MM, d.marginsMm.top),
      right: clampNumber(margins.right, MIN_MARGIN_MM, MAX_MARGIN_MM, d.marginsMm.right),
      bottom: clampNumber(margins.bottom, MIN_MARGIN_MM, MAX_MARGIN_MM, d.marginsMm.bottom),
      left: clampNumber(margins.left, MIN_MARGIN_MM, MAX_MARGIN_MM, d.marginsMm.left),
    },
    fontFamily,
    fontSizePt,
    lineHeight: clampNumber(input.lineHeight, MIN_LINE_HEIGHT, MAX_LINE_HEIGHT, d.lineHeight),
    paragraphSpacingEm: clampNumber(
      input.paragraphSpacingEm,
      MIN_PARA_SPACING_EM,
      MAX_PARA_SPACING_EM,
      d.paragraphSpacingEm,
    ),
    header: {
      enabled: typeof header.enabled === "boolean" ? header.enabled : d.header.enabled,
      showDocumentTitle:
        typeof header.showDocumentTitle === "boolean"
          ? header.showDocumentTitle
          : d.header.showDocumentTitle,
      showMatterReference:
        typeof header.showMatterReference === "boolean"
          ? header.showMatterReference
          : d.header.showMatterReference,
      confidentialityLabel: sanitizeLabel(header.confidentialityLabel),
    },
    footer: {
      enabled: typeof footer.enabled === "boolean" ? footer.enabled : d.footer.enabled,
      showFirmName:
        typeof footer.showFirmName === "boolean" ? footer.showFirmName : d.footer.showFirmName,
      showPageNumbers:
        typeof footer.showPageNumbers === "boolean"
          ? footer.showPageNumbers
          : d.footer.showPageNumbers,
    },
  };
}

/**
 * Compute approximate visual page-break Y offsets (in CSS px) inside a continuous
 * document sheet without modifying ProseMirror nodes or EditorBlock[].
 */
export function computeVisualPageGuides(
  scrollHeightPx: number,
  pageSize: PageSize,
): { pageCount: number; breakOffsetsPx: number[] } {
  const pageHeightPx = PAGE_DIMENSIONS_PX[pageSize].heightPx;
  if (!Number.isFinite(scrollHeightPx) || scrollHeightPx <= pageHeightPx + 12) {
    return { pageCount: 1, breakOffsetsPx: [] };
  }

  const rawCount = Math.ceil((scrollHeightPx - 4) / pageHeightPx);
  const pageCount = Math.min(MAX_VISUAL_PAGES, Math.max(1, rawCount));
  const breakOffsetsPx: number[] = [];
  for (let i = 1; i < pageCount; i += 1) {
    breakOffsetsPx.push(i * pageHeightPx);
  }
  return { pageCount, breakOffsetsPx };
}

/**
 * Escape a string for safe use inside a CSS quoted string literal (`content: "..."`).
 */
function escapeCssString(raw: string): string {
  return raw
    .replace(/\\/g, "\\\\")
    .replace(/"/g, '\\"')
    .replace(/[\r\n\f]+/g, " ");
}

/**
 * Build a scoped `@page` stylesheet matching the user's selected layout configuration.
 *
 * Note: `@page` margin boxes (`@top-left`, `@bottom-right`) are well supported in
 * Chromium/Chrome/Edge; Safari may omit or simplify margin boxes while still
 * honoring `@page { size; margin; }`.
 */
export function buildDynamicPagePrintCss(
  layout: DocumentLayoutConfig,
  context?: { documentTitle?: string; matterReference?: string; firmName?: string },
): string {
  const safe = normalizeDocumentLayout(layout);
  const size = safe.pageSize === "Letter" ? "Letter" : "A4";
  const { top, right, bottom, left } = safe.marginsMm;

  const headerLeftParts: string[] = [];
  if (safe.header.enabled && safe.header.showDocumentTitle && context?.documentTitle) {
    headerLeftParts.push(context.documentTitle);
  }
  if (safe.header.enabled && safe.header.showMatterReference && context?.matterReference) {
    headerLeftParts.push(context.matterReference);
  }
  const headerLeft = escapeCssString(headerLeftParts.join(" · ").slice(0, 120));
  const headerRight =
    safe.header.enabled && safe.header.confidentialityLabel
      ? escapeCssString(safe.header.confidentialityLabel)
      : "";

  const normalizedFirmName = context?.firmName?.trim() ?? "";
  const footerLeft =
    safe.footer.enabled && safe.footer.showFirmName && normalizedFirmName
      ? escapeCssString(normalizedFirmName.slice(0, 80))
      : "";
  const footerRight =
    safe.footer.enabled && safe.footer.showPageNumbers
      ? '"Page " counter(page) " of " counter(pages)'
      : '""';

  return [
    `@media print {`,
    `  @page {`,
    `    size: ${size} portrait;`,
    `    margin: ${top}mm ${right}mm ${bottom}mm ${left}mm;`,
    headerLeft ? `    @top-left { content: "${headerLeft}"; font-size: 8.5pt; color: #555; font-family: system-ui, sans-serif; }` : "",
    headerRight ? `    @top-right { content: "${headerRight}"; font-size: 8pt; font-weight: 600; color: #333; letter-spacing: 0.04em; font-family: system-ui, sans-serif; }` : "",
    footerLeft ? `    @bottom-left { content: "${footerLeft}"; font-size: 8.5pt; color: #555; font-family: system-ui, sans-serif; }` : "",
    safe.footer.enabled && safe.footer.showPageNumbers
      ? `    @bottom-right { content: ${footerRight}; font-size: 8.5pt; color: #555; font-family: system-ui, sans-serif; }`
      : "",
    `  }`,
    `}`,
  ]
    .filter(Boolean)
    .join("\n");
}
