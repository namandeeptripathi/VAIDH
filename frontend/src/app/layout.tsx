import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "VAIDH — Legal Document Collaboration Workspace",
  description: "Authorized legal matter workspace with backend-enforced permissions.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
