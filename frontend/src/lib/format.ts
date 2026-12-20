/**
 * Format an enum/slug identifier into a human-readable Title Case label.
 * Preserves existing behavior for empty or separator-heavy strings.
 */
export function formatLabel(value: string): string {
  return value
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1).toLowerCase())
    .join(" ");
}

/**
 * Return a clear, non-alarming notice when backend search results were capped/truncated.
 */
export function getSearchTruncationMessage(truncated?: boolean): string | null {
  if (truncated !== true) {
    return null;
  }
  return "Note: Search was limited, so results may be incomplete. Try narrowing your query.";
}
