import type { Metadata } from "next";
import "./globals.css";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "JobHunter",
  description: "Personal agentic job-application autofill assistant",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  const config = JSON.stringify({
    apiBase: process.env.JOBHUNTER_API_BASE || process.env.NEXT_PUBLIC_API_BASE || "",
    uiToken: process.env.JOBHUNTER_UI_TOKEN || process.env.NEXT_PUBLIC_UI_TOKEN || "",
  }).replace(/</g, "\\u003c");
  return (
    <html lang="en">
      <head>
        <script dangerouslySetInnerHTML={{ __html: `window.__JOBHUNTER_CONFIG__=${config};` }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
