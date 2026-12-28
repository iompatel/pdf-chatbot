import type { Metadata } from "next";
import { AdminProviders } from "@/components/AdminProviders";
import "./globals.css";

export const metadata: Metadata = {
  title: "Admin Console",
  description: "Isolated staff administration console.",
  robots: {
    index: false,
    follow: false,
  },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="antialiased">
        <AdminProviders>{children}</AdminProviders>
      </body>
    </html>
  );
}
