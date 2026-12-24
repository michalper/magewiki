import type { Metadata } from "next";

// The page itself is a client component, which can't export its title.
export const metadata: Metadata = { title: { default: "Settings", template: "%s · MageWiki-AI" } };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
