"use client";

import { useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";
import type { DocxBlock, DocxPreviewResponse } from "@/lib/types";

interface PreviewTarget {
  id: string;
  display_name: string;
  detected_file_type: string;
}

interface DocumentPreviewModalProps {
  target: PreviewTarget;
  onClose: () => void;
}

function renderRuns(block: DocxBlock) {
  if (!block.runs || block.runs.length === 0) {
    return block.text;
  }
  return block.runs.map((run, idx) => {
    let node: React.ReactNode = run.text;
    if (run.bold && run.italic) {
      node = (
        <strong key={idx}>
          <em>{node}</em>
        </strong>
      );
    } else if (run.bold) {
      node = <strong key={idx}>{node}</strong>;
    } else if (run.italic) {
      node = <em key={idx}>{node}</em>;
    } else {
      node = <span key={idx}>{node}</span>;
    }
    return node;
  });
}

export function DocumentPreviewModal({ target, onClose }: DocumentPreviewModalProps) {
  const [docx, setDocx] = useState<DocxPreviewResponse | null>(null);
  const [loading, setLoading] = useState(target.detected_file_type === "docx");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (target.detected_file_type !== "docx") {
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    api
      .previewDocx(target.id)
      .then((data) => {
        if (active) setDocx(data);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof ApiError ? err.message : "Unable to load preview.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [target.id, target.detected_file_type]);

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose]);

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="preview-modal-title"
    >
      <div className="modal-panel">
        <div className="modal-header">
          <div className="modal-title-wrap">
            <h2 id="preview-modal-title" className="modal-title">
              {target.display_name}
            </h2>
            <span className="muted-sm">
              Authorized preview &middot; {target.detected_file_type.toUpperCase()}
            </span>
          </div>
          <div className="modal-actions">
            <a
              className="btn btn-secondary btn-sm"
              href={api.downloadUrl(target.id)}
              target="_blank"
              rel="noreferrer"
            >
              Download
            </a>
            <button type="button" className="btn btn-secondary btn-sm" onClick={onClose}>
              Close
            </button>
          </div>
        </div>

        <div className="modal-body">
          {target.detected_file_type === "pdf" ? (
            <iframe
              title={`Preview ${target.display_name}`}
              src={api.previewUrl(target.id)}
              className="pdf-frame"
            />
          ) : loading ? (
            <p className="muted-sm">Decrypting and preparing DOCX preview...</p>
          ) : error ? (
            <div className="alert-error">{error}</div>
          ) : docx ? (
            <article className="docx-preview">
              {docx.blocks.length === 0 ? (
                <p className="muted-sm">No readable text content found.</p>
              ) : (
                docx.blocks.map((block, idx) => {
                  if (block.kind === "heading") {
                    const Tag = block.level === 1 ? "h2" : block.level === 3 ? "h4" : "h3";
                    return <Tag key={idx}>{renderRuns(block)}</Tag>;
                  }
                  if (block.kind === "bullet_item") {
                    return (
                      <p key={idx} className="preview-list-item">
                        &bull; {renderRuns(block)}
                      </p>
                    );
                  }
                  if (block.kind === "numbered_item") {
                    return (
                      <p key={idx} className="preview-list-item">
                        &#9656; {renderRuns(block)}
                      </p>
                    );
                  }
                  if (block.kind === "table" && block.rows) {
                    return (
                      <table key={idx} className="table" style={{ margin: "0.75rem 0" }}>
                        <tbody>
                          {block.rows.map((row, rIdx) => (
                            <tr key={rIdx}>
                              {row.map((cell, cIdx) => (
                                <td key={cIdx}>{cell}</td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    );
                  }
                  return <p key={idx}>{renderRuns(block)}</p>;
                })
              )}
            </article>
          ) : null}
        </div>
      </div>
    </div>
  );
}
