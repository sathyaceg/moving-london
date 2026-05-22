import "./globals.css";
import "maplibre-gl/dist/maplibre-gl.css";

import type { Metadata } from "next";
import { ReactNode } from "react";

export const metadata: Metadata = {
  title: "Moving London",
  description: "A geographic Metropolitan line map with historical station stories.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
