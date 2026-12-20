interface StatusPanelProps {
  title: string;
  message: string;
  tone?: "neutral" | "error";
}

export function StatusPanel({ title, message, tone = "neutral" }: StatusPanelProps) {
  return (
    <section className={`panel status-panel ${tone === "error" ? "status-error" : ""}`}>
      <h2>{title}</h2>
      <p>{message}</p>
    </section>
  );
}
