"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import {
  DEFAULT_DOCUMENT_LAYOUT,
  PAGE_DIMENSIONS_MM,
  PAGE_DIMENSIONS_PX,
  buildDynamicPagePrintCss,
  computeVisualPageGuides,
  normalizeDocumentLayout,
  type DocumentLayoutConfig,
} from "@/lib/documentLayout";
import {
  blocksToTiptapDoc,
  tiptapDocToBlocksDetailed,
  type AdapterWarning,
} from "@/lib/tiptapAdapter";
import { VaidhBlockId, getFocusedBlockIdFromSelection } from "@/lib/tiptapBlockId";
import type { EditorBlock } from "@/lib/types";

export interface DocumentEditorCanvasProps {
  /** Authoritative VAIDH blocks to display initially and on external sync key changes. */
  blocks: EditorBlock[];
  /**
   * Monotonic/composite key identifying the loaded authoritative snapshot
   * (e.g. docId + branchId + baseRevisionId + reloadCounter).
   * When this key changes, Tiptap content is replaced with `emitUpdate: false`
   * so remote reloads and branch switches are never mistaken for local edits.
   */
  externalSyncKey: string;
  /** Whether the user can edit (false for invited reviewers and revision inspection). */
  editable: boolean;
  /** Optional presentation-only layout configuration (never persisted inside EditorBlock[]). */
  layout?: DocumentLayoutConfig;
  /** Print-header document title (metadata only). */
  documentTitle?: string;
  /** Print-header matter reference (metadata only). */
  matterReference?: string;
  /** Print-footer firm name (metadata only). */
  firmName?: string;
  /** Called on genuine local edits with VAIDH-canonical EditorBlock[] output. */
  onChange: (blocks: EditorBlock[], warnings: AdapterWarning[]) => void;
  /** Called whenever the focused block_id changes (drives WS presence & anchor hints). */
  onFocusBlockChange?: (blockId: string | null) => void;
  /** Called when the user presses Cmd/Ctrl+S inside the editor. */
  onSaveShortcut?: () => void;
}

type BlockStyleValue =
  | "paragraph"
  | "heading-1"
  | "heading-2"
  | "heading-3"
  | "heading-4"
  | "heading-5"
  | "heading-6";

interface FloatingToolbarPos {
  top: number;
  left: number;
}

export function DocumentEditorCanvas({
  blocks,
  externalSyncKey,
  editable,
  layout,
  documentTitle,
  matterReference,
  firmName,
  onChange,
  onFocusBlockChange,
  onSaveShortcut,
}: DocumentEditorCanvasProps) {
  const safeLayout = useMemo(
    () => normalizeDocumentLayout(layout ?? DEFAULT_DOCUMENT_LAYOUT),
    [layout],
  );
  const sheetRef = useRef<HTMLDivElement>(null);
  const lastSyncKeyRef = useRef<string>(externalSyncKey);
  const lastFocusedBlockRef = useRef<string | null>(null);
  const onChangeRef = useRef(onChange);
  const onFocusBlockChangeRef = useRef(onFocusBlockChange);
  const onSaveShortcutRef = useRef(onSaveShortcut);
  const editableRef = useRef(editable);

  const [floatingPos, setFloatingPos] = useState<FloatingToolbarPos | null>(null);
  const [pageGuides, setPageGuides] = useState<{ pageCount: number; breakOffsetsPx: number[] }>({
    pageCount: 1,
    breakOffsetsPx: [],
  });
  const [, setSelectionTick] = useState(0);

  useEffect(() => {
    onChangeRef.current = onChange;
    onFocusBlockChangeRef.current = onFocusBlockChange;
    onSaveShortcutRef.current = onSaveShortcut;
    editableRef.current = editable;
  }, [onChange, onFocusBlockChange, onSaveShortcut, editable]);

  const editor = useEditor({
    immediatelyRender: false,
    editable,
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
      VaidhBlockId,
    ],
    content: blocks.length > 0 ? blocksToTiptapDoc(blocks) : undefined,
    editorProps: {
      attributes: {
        class: "vaidh-tiptap-content",
        role: "textbox",
        "aria-multiline": "true",
        "aria-label": "Document content",
        spellcheck: "true",
      },
      handleKeyDown: (view, event) => {
        // Never intercept keyboard events during active IME composition (e.g., Hindi/Devanagari).
        if (event.isComposing || view.composing) {
          return false;
        }
        if (
          (event.metaKey || event.ctrlKey) &&
          !event.altKey &&
          (event.key.toLowerCase() === "s" || event.code === "KeyS")
        ) {
          event.preventDefault();
          if (editableRef.current) {
            onSaveShortcutRef.current?.();
          }
          return true;
        }
        return false;
      },
    },
    onUpdate: ({ editor: ed }) => {
      try {
        const result = tiptapDocToBlocksDetailed(ed.getJSON());
        onChangeRef.current(result.blocks, result.warnings);
      } catch {
        // Keep last valid parent state if an intermediate ProseMirror state is empty.
      }
      const nextFocused = getFocusedBlockIdFromSelection(ed);
      if (nextFocused !== lastFocusedBlockRef.current) {
        lastFocusedBlockRef.current = nextFocused;
        onFocusBlockChangeRef.current?.(nextFocused);
      }
      setSelectionTick((t) => t + 1);
    },
    onSelectionUpdate: ({ editor: ed }) => {
      const nextFocused = getFocusedBlockIdFromSelection(ed);
      if (nextFocused !== lastFocusedBlockRef.current) {
        lastFocusedBlockRef.current = nextFocused;
        onFocusBlockChangeRef.current?.(nextFocused);
      }
      setSelectionTick((t) => t + 1);
      updateFloatingToolbar(ed);
    },
    onFocus: ({ editor: ed }) => {
      const nextFocused = getFocusedBlockIdFromSelection(ed);
      if (nextFocused !== lastFocusedBlockRef.current) {
        lastFocusedBlockRef.current = nextFocused;
        onFocusBlockChangeRef.current?.(nextFocused);
      }
      updateFloatingToolbar(ed);
    },
    onBlur: () => {
      setFloatingPos(null);
      if (lastFocusedBlockRef.current !== null) {
        lastFocusedBlockRef.current = null;
        onFocusBlockChangeRef.current?.(null);
      }
    },
  });

  function updateFloatingToolbar(ed: typeof editor) {
    if (!ed || !editableRef.current || !sheetRef.current) {
      setFloatingPos(null);
      return;
    }
    const { from, to, empty } = ed.state.selection;
    if (empty || from === to) {
      setFloatingPos(null);
      return;
    }
    try {
      const startCoords = ed.view.coordsAtPos(from);
      const endCoords = ed.view.coordsAtPos(to);
      const sheetRect = sheetRef.current.getBoundingClientRect();
      const midX = (startCoords.left + endCoords.right) / 2 - sheetRect.left;
      const topY = Math.min(startCoords.top, endCoords.top) - sheetRect.top - 42;
      setFloatingPos({
        top: Math.max(8, topY),
        left: Math.min(Math.max(48, midX), Math.max(48, sheetRect.width - 48)),
      });
    } catch {
      setFloatingPos(null);
    }
  }

  // Keep read-only / editable state synchronized.
  useEffect(() => {
    if (!editor) return;
    if (editor.isEditable !== editable) {
      editor.setEditable(editable, false);
    }
    if (!editable) {
      setFloatingPos(null);
    }
  }, [editor, editable]);

  // Synchronize external authoritative document updates (branch switch, reload, revision inspect)
  // without triggering onChange or corrupting unsaved-edit state.
  useEffect(() => {
    if (!editor) return;
    if (lastSyncKeyRef.current === externalSyncKey) return;
    lastSyncKeyRef.current = externalSyncKey;
    if (blocks.length === 0) return;
    const nextDoc = blocksToTiptapDoc(blocks);
    editor.commands.setContent(nextDoc, { emitUpdate: false });
    setFloatingPos(null);
    setSelectionTick((t) => t + 1);
  }, [editor, externalSyncKey, blocks]);

  // Measure sheet height via ResizeObserver (rAF-throttled) to draw non-destructive
  // visual page-break guides without adding page nodes to ProseMirror.
  useEffect(() => {
    const el = sheetRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;

    let rafId: number | null = null;
    const measure = () => {
      rafId = null;
      const next = computeVisualPageGuides(el.scrollHeight, safeLayout.pageSize);
      setPageGuides((prev) => {
        if (
          prev.pageCount === next.pageCount &&
          prev.breakOffsetsPx.length === next.breakOffsetsPx.length &&
          prev.breakOffsetsPx.every((v, i) => v === next.breakOffsetsPx[i])
        ) {
          return prev;
        }
        return next;
      });
    };

    const schedule = () => {
      if (rafId !== null) return;
      rafId = window.requestAnimationFrame(measure);
    };

    measure();
    const observer = new ResizeObserver(schedule);
    observer.observe(el);
    return () => {
      observer.disconnect();
      if (rafId !== null) window.cancelAnimationFrame(rafId);
    };
  }, [safeLayout.pageSize, safeLayout.marginsMm, safeLayout.fontSizePt, safeLayout.lineHeight, safeLayout.paragraphSpacingEm]);

  // Inject dynamic @page print CSS matching the user's selected layout configuration.
  useEffect(() => {
    if (typeof document === "undefined") return;
    const styleId = "vaidh-dynamic-print-page";
    let styleEl = document.getElementById(styleId) as HTMLStyleElement | null;
    if (!styleEl) {
      styleEl = document.createElement("style");
      styleEl.id = styleId;
      document.head.appendChild(styleEl);
    }
    styleEl.textContent = buildDynamicPagePrintCss(safeLayout, {
      documentTitle,
      matterReference,
      firmName,
    });
    return () => {
      const existing = document.getElementById(styleId);
      if (existing) existing.remove();
    };
  }, [safeLayout, documentTitle, matterReference, firmName]);

  const pageDimsPx = PAGE_DIMENSIONS_PX[safeLayout.pageSize];
  const pageDimsMm = PAGE_DIMENSIONS_MM[safeLayout.pageSize];
  const sheetStyle = {
    ["--doc-page-width" as string]: `${pageDimsPx.widthPx}px`,
    ["--doc-page-min-height" as string]: `${pageDimsPx.heightPx}px`,
    ["--doc-page-width-mm" as string]: `${pageDimsMm.widthMm}mm`,
    ["--doc-pad-top" as string]: `${safeLayout.marginsMm.top}mm`,
    ["--doc-pad-right" as string]: `${safeLayout.marginsMm.right}mm`,
    ["--doc-pad-bottom" as string]: `${safeLayout.marginsMm.bottom}mm`,
    ["--doc-pad-left" as string]: `${safeLayout.marginsMm.left}mm`,
    ["--doc-font-family" as string]:
      safeLayout.fontFamily === "serif"
        ? 'var(--vd-serif), "Noto Serif Devanagari", Georgia, serif'
        : 'var(--font-sans), "Noto Sans Devanagari", system-ui, sans-serif',
    ["--doc-font-size" as string]: `${safeLayout.fontSizePt}pt`,
    ["--doc-line-height" as string]: String(safeLayout.lineHeight),
    ["--doc-para-spacing" as string]: `${safeLayout.paragraphSpacingEm}em`,
  } as React.CSSProperties;

  function getActiveBlockStyle(): BlockStyleValue {
    if (!editor) return "paragraph";
    for (let level = 1; level <= 6; level += 1) {
      if (editor.isActive("heading", { level })) {
        return `heading-${level}` as BlockStyleValue;
      }
    }
    return "paragraph";
  }

  function applyBlockStyle(value: BlockStyleValue) {
    if (!editor || !editable) return;
    if (value === "paragraph") {
      editor.chain().focus().setParagraph().run();
      return;
    }
    const level = Number(value.replace("heading-", "")) as 1 | 2 | 3 | 4 | 5 | 6;
    editor.chain().focus().setHeading({ level }).run();
  }

  const activeStyle = getActiveBlockStyle();
  const canUndo = Boolean(editor?.can().undo());
  const canRedo = Boolean(editor?.can().redo());

  return (
    <div className="ed-tiptap-wrap">
      {editable && (
        <div className="ed-format-toolbar" role="toolbar" aria-label="Text formatting">
          <select
            aria-label="Paragraph style"
            value={activeStyle}
            disabled={!editor}
            onChange={(e) => applyBlockStyle(e.target.value as BlockStyleValue)}
            className="ed-fmt-select"
          >
            <option value="paragraph">Paragraph</option>
            <option value="heading-1">Heading 1</option>
            <option value="heading-2">Heading 2</option>
            <option value="heading-3">Heading 3</option>
            <option value="heading-4">Heading 4</option>
            <option value="heading-5">Heading 5</option>
            <option value="heading-6">Heading 6</option>
          </select>

          <span className="ed-fmt-divider" aria-hidden="true" />

          <button
            type="button"
            className={`ed-fmt-btn${editor?.isActive("bold") ? " is-active" : ""}`}
            aria-pressed={Boolean(editor?.isActive("bold"))}
            aria-label="Bold"
            title="Bold (Cmd/Ctrl+B)"
            disabled={!editor || !editor.can().chain().focus().toggleBold().run()}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor?.chain().focus().toggleBold().run()}
          >
            <strong>B</strong>
          </button>

          <button
            type="button"
            className={`ed-fmt-btn${editor?.isActive("italic") ? " is-active" : ""}`}
            aria-pressed={Boolean(editor?.isActive("italic"))}
            aria-label="Italic"
            title="Italic (Cmd/Ctrl+I)"
            disabled={!editor || !editor.can().chain().focus().toggleItalic().run()}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor?.chain().focus().toggleItalic().run()}
          >
            <em>I</em>
          </button>

          <span className="ed-fmt-divider" aria-hidden="true" />

          <button
            type="button"
            className={`ed-fmt-btn${editor?.isActive("bulletList") ? " is-active" : ""}`}
            aria-pressed={Boolean(editor?.isActive("bulletList"))}
            aria-label="Bullet list"
            title="Bullet list"
            disabled={!editor}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor?.chain().focus().toggleBulletList().run()}
          >
            &bull; List
          </button>

          <button
            type="button"
            className={`ed-fmt-btn${editor?.isActive("orderedList") ? " is-active" : ""}`}
            aria-pressed={Boolean(editor?.isActive("orderedList"))}
            aria-label="Numbered list"
            title="Numbered list"
            disabled={!editor}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor?.chain().focus().toggleOrderedList().run()}
          >
            1. List
          </button>

          <span className="ed-fmt-divider" aria-hidden="true" />

          <button
            type="button"
            className="ed-fmt-btn"
            aria-label="Undo"
            title="Undo (Cmd/Ctrl+Z)"
            disabled={!canUndo}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor?.chain().focus().undo().run()}
          >
            Undo
          </button>

          <button
            type="button"
            className="ed-fmt-btn"
            aria-label="Redo"
            title="Redo (Cmd/Ctrl+Shift+Z)"
            disabled={!canRedo}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => editor?.chain().focus().redo().run()}
          >
            Redo
          </button>

          <span className="ed-page-count-badge" title="Approximate visual page count for selected page size">
            {safeLayout.pageSize} &middot; {pageGuides.pageCount}{" "}
            {pageGuides.pageCount === 1 ? "page" : "pages"}
          </span>
        </div>
      )}

      <article
        ref={sheetRef}
        className="ed-paper-sheet ed-paper-sheet--tiptap ed-paper-sheet--paged"
        style={sheetStyle}
        aria-label="Document content"
      >
        {pageGuides.breakOffsetsPx.length > 0 && (
          <div className="ed-page-guides" aria-hidden="true">
            {pageGuides.breakOffsetsPx.map((offsetY, i) => (
              <div
                key={offsetY}
                className="ed-page-guide-line"
                style={{ top: `${offsetY}px` }}
              >
                <span className="ed-page-guide-label">Page {i + 2}</span>
              </div>
            ))}
          </div>
        )}
        {editable && floatingPos && editor && (
          <div
            className="ed-bubble-toolbar"
            role="toolbar"
            aria-label="Selection formatting"
            style={{
              top: `${floatingPos.top}px`,
              left: `${floatingPos.left}px`,
            }}
          >
            <button
              type="button"
              className={`ed-fmt-btn${editor.isActive("bold") ? " is-active" : ""}`}
              aria-pressed={editor.isActive("bold")}
              aria-label="Bold selection"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => editor.chain().focus().toggleBold().run()}
            >
              <strong>B</strong>
            </button>
            <button
              type="button"
              className={`ed-fmt-btn${editor.isActive("italic") ? " is-active" : ""}`}
              aria-pressed={editor.isActive("italic")}
              aria-label="Italic selection"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => editor.chain().focus().toggleItalic().run()}
            >
              <em>I</em>
            </button>
          </div>
        )}

        <EditorContent editor={editor} />
      </article>
    </div>
  );
}
