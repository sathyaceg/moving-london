"use client";

import dynamic from "next/dynamic";

const HeroMode = dynamic(
  () => import("../../components/HeroMode").then((module) => module.HeroMode),
  { ssr: false }
);

export default function HeroModePage() {
  return (
    <main className="page-shell">
      <HeroMode />
    </main>
  );
}
