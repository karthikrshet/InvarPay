import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";

import "@fontsource-variable/anek-latin/standard.css";
import "@fontsource/ibm-plex-mono/400.css";
import "@fontsource/ibm-plex-mono/600.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "InvarPay",
  description: "Finds out where the money is when a payment goes wrong, and proves it.",
  icons: {
    icon: "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230b4a33'/%3E%3Cpath d='M7 10h18M7 16h18M7 22h11' stroke='%23dcefdc' stroke-width='3'/%3E%3C/svg%3E",
  },
};
export const viewport: Viewport = { themeColor: "#0b4a33" };

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
