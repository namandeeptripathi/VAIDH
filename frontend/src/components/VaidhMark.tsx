/**
 * The VAIDH diamond monogram mark.
 * Adapted from the Lovable reference design without extra runtime dependencies.
 */
export function VaidhMark({
  className,
  tone = "light",
}: {
  className?: string;
  tone?: "light" | "dark";
}) {
  const mainStroke = tone === "dark" ? "var(--vl-ivory)" : "var(--vl-ink)";
  const accentStroke = tone === "dark" ? "var(--vl-gold)" : "var(--vl-gold-deep)";

  return (
    <svg
      viewBox="0 0 40 40"
      aria-hidden="true"
      className={className}
      fill="none"
    >
      <path d="M20 2.5 37.5 20 20 37.5 2.5 20Z" stroke={accentStroke} strokeWidth="1" />
      <path d="M13.5 13 20 28" stroke={mainStroke} strokeWidth="3.2" />
      <path d="M26.5 13 20 28" stroke={accentStroke} strokeWidth="1.4" />
    </svg>
  );
}
