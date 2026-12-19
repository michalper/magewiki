"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "next-themes";
import { useState } from "react";
import { OnboardingProvider } from "@/components/onboarding-wizard";

// staleTime 0 (the default) refetched every query on every tab focus and
// remount, which on Stats, Repos and module pages re-downloaded the whole
// fleet each time. 30 s keeps data fresh enough for a catalog that only
// changes on a scan, and a scan already invalidates what it changes.
export function makeQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { staleTime: 30_000 } } });
}

export function Providers({ children }: { children: React.ReactNode }) {
  const [queryClient] = useState(makeQueryClient);

  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider attribute="class" defaultTheme="dark">
        <OnboardingProvider>{children}</OnboardingProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}
