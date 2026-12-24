import { Info, Loader2 } from "lucide-react";
import { type ReactNode, useState } from "react";

import { AccessTokenPrompt } from "@/components/access-token-gate";
import { FindingMessage } from "@/components/finding-message";
import { SeverityBadge, SEVERITY_ORDER, type Severity } from "@/components/severity-badge";
import { AccessTokenRequiredError } from "@/lib/access-token";
import { apiFetch } from "@/lib/api";

type Finding = {
  check_type: string;
  severity: string;
  file_path: string | null;
  line: number | null;
  message: string;
};

async function fetchRemediation(moduleId: number | string, finding: Finding): Promise<string> {
  const response = await apiFetch<{ remediation: string }>(`/modules/${moduleId}/findings/remediation`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      check_type: finding.check_type,
      file_path: finding.file_path,
      line: finding.line,
      message: finding.message,
    }),
  });
  return response.remediation;
}

// Click-to-reveal, not hover-to-fetch -- this is a real, billable LLM call
// (see app/analyzer/remediation.py), and a hover tooltip risks firing one on
// incidental mouse movement. Fetched once per finding per page load; the
// backend's own cache makes a repeat click free, but there's no need to
// re-fetch/re-render past the first successful reveal.
type RemediationState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "done"; text: string }
  | { status: "error"; message: string }
  | { status: "needs-token" };

// Shown again after a failure, so a transient error (timeout, budget) can be
// retried without reloading the page.
function RemediationButton({ state, onClick }: { state: RemediationState; onClick: () => void }) {
  if (state.status !== "idle" && state.status !== "error") return null;

  return (
    <button
      type="button"
      className="inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground/70 hover:text-foreground"
      onClick={onClick}
    >
      <Info className="size-3" />
      Explain
    </button>
  );
}

function RemediationResult({ state, onUnlock }: { state: RemediationState; onUnlock: () => void }) {
  if (state.status === "loading") {
    return (
      <p className="flex items-center gap-1 text-xs text-muted-foreground mt-1">
        <Loader2 className="size-3 animate-spin" /> Loading...
      </p>
    );
  }
  if (state.status === "done") {
    return <p className="text-sm text-muted-foreground mt-1">{state.text}</p>;
  }
  if (state.status === "error") {
    return <p className="text-sm text-destructive mt-1">{state.message}</p>;
  }
  if (state.status === "needs-token") {
    return <AccessTokenPrompt onUnlock={onUnlock} />;
  }
  return null;
}

function FindingItem({ finding, moduleId }: { finding: Finding; moduleId?: number | string }) {
  const [remediationState, setRemediationState] = useState<RemediationState>({ status: "idle" });

  async function explain(id: number | string) {
    setRemediationState({ status: "loading" });
    try {
      const text = await fetchRemediation(id, finding);
      setRemediationState({ status: "done", text });
    } catch (err) {
      if (err instanceof AccessTokenRequiredError) {
        setRemediationState({ status: "needs-token" });
      } else {
        setRemediationState({ status: "error", message: err instanceof Error ? err.message : "Failed to load." });
      }
    }
  }

  return (
    <li className="space-y-0.5">
      <div className="flex items-center gap-2">
        <SeverityBadge severity={finding.severity as Severity}>{finding.severity}</SeverityBadge>
        <span className="min-w-0 font-mono text-muted-foreground wrap-anywhere">
          {finding.file_path}
          {finding.line ? `:${finding.line}` : ""}
        </span>
        {moduleId !== undefined && (
          <RemediationButton state={remediationState} onClick={() => void explain(moduleId)} />
        )}
      </div>
      <div>
        <FindingMessage message={finding.message} />
      </div>
      {moduleId !== undefined && (
        <RemediationResult state={remediationState} onUnlock={() => void explain(moduleId)} />
      )}
    </li>
  );
}

/**
 * Sorts findings by severity and renders the most severe `limit` of them --
 * shared by the modules list (expanded row, a short preview) and the module
 * detail page (a longer preview with a CSV export button). `footer` renders
 * only when there are more findings than `limit`, so each caller supplies
 * its own "see the rest" affordance (a link to the full detail page, or a
 * pointer to the detail page's own CSV export) without this component
 * needing to know which one makes sense where.
 *
 * `moduleId` is optional: pass it for real, already-scanned findings (the
 * modules list and the module detail page) to show an "Explain" button; omit
 * it for hypothetical findings that were never persisted as a real
 * ModuleQualityFinding row (e.g. the upgrade-impact page's predicted
 * findings, Phase 27 -- the backend endpoint always 404s for those, since it
 * verifies the finding against a real row first).
 */
export function FindingsPreviewList({
  findings,
  limit,
  footer,
  moduleId,
}: {
  findings: Finding[];
  limit: number;
  footer: ReactNode;
  moduleId?: number | string;
}) {
  const preview = [...findings]
    .sort((a, b) => SEVERITY_ORDER[a.severity as Severity] - SEVERITY_ORDER[b.severity as Severity])
    .slice(0, limit);
  return (
    <>
      <ul className="text-sm space-y-2">
        {preview.map((f, i) => (
          <FindingItem key={i} finding={f} moduleId={moduleId} />
        ))}
      </ul>
      {findings.length > limit && footer}
    </>
  );
}
