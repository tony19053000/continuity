"use client";

/**
 * §3.12 Security — findings, and what the system can honestly claim.
 *
 * Two things this page must never do, both from `03_SECURITY_ACCESS.md`:
 *
 * - Show an agent's recommendation as though it were the decision. Both
 *   verdicts are displayed, and a disagreement is marked rather than smoothed
 *   over.
 * - Claim a security posture the backend has not demonstrated. The execution
 *   row reports the active provider's real behaviour, and attestation reports
 *   "Not Configured" because no attestation exists — §7's honesty rule.
 */

import { getSecurityPosture, listFindings, type PostureRow } from "../lib/api";
import { useApi } from "../lib/useApi";
import {
  Badge,
  Card,
  Empty,
  Failed,
  Loading,
  humanise,
  toneForSeverity,
} from "./ui/primitives";

export function SecurityPage({ projectId }: { projectId: string }) {
  const { data, loading, error } = useApi(
    () => listFindings(projectId),
    [projectId],
  );
  const posture = useApi(() => getSecurityPosture(), []);

  return (
    <div className="space-y-6">
      <Card title="Security posture">
        {/* Read from the backend, never written here. These rows used to be
            hardcoded strings that happened to be true — which meant the page
            could not be wrong, and a page that cannot be wrong is not
            reporting anything (03_SECURITY_ACCESS.md §11). */}
        {posture.loading ? (
          <Loading label="security posture" />
        ) : posture.error ? (
          <Failed error={posture.error} />
        ) : posture.data ? (
          <dl className="space-y-2 text-sm">
            {posture.data.rows.map((row) => (
              <Row key={row.label} row={row} />
            ))}
          </dl>
        ) : null}
      </Card>

      <Card title="Findings">
        {loading ? (
          <Loading label="findings" />
        ) : error ? (
          <Failed error={error} />
        ) : !data || data.length === 0 ? (
          <Empty>No security findings on this project.</Empty>
        ) : (
          <ul className="divide-y divide-neutral-200 dark:divide-neutral-800">
            {data.map((finding) => (
              <li
                key={finding.id}
                className={
                  finding.superseded ? "py-3 text-sm opacity-60" : "py-3 text-sm"
                }
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="font-medium">{humanise(finding.category)}</p>
                    <p className="text-neutral-600 dark:text-neutral-300">
                      {finding.summary}
                    </p>
                    <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
                      Reviewer advised{" "}
                      <strong>{finding.recommendation}</strong> · policy ruled{" "}
                      <strong>{finding.policy_decision}</strong>
                    </p>
                  </div>
                  <div className="flex shrink-0 flex-col items-end gap-1">
                    <Badge tone={toneForSeverity(finding.severity)}>
                      {finding.severity}
                    </Badge>
                    {finding.superseded ? (
                      <Badge
                        tone="neutral"
                        title="This finding is about a patch a later attempt replaced. It is kept as a record of why that attempt was rejected, and does not describe the code being delivered."
                      >
                        superseded
                      </Badge>
                    ) : null}
                    {finding.disagreed ? (
                      <Badge
                        tone="attention"
                        title="The Security Reviewer and the policy engine reached different answers. Policy is binding; the disagreement is recorded."
                      >
                        disagreement
                      </Badge>
                    ) : null}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

function Row({ row }: { row: PostureRow }) {
  return (
    <div className="border-b border-neutral-100 pb-2 last:border-0 dark:border-neutral-800">
      <div className="flex items-start justify-between gap-4">
        <dt className="text-neutral-500 dark:text-neutral-400">{row.label}</dt>
        <dd className="text-right">
          <Badge tone={toneFor(row.tone)}>{row.value}</Badge>
        </dd>
      </div>
      {row.detail ? (
        <p className="mt-1 text-xs text-neutral-500 dark:text-neutral-400">
          {row.detail}
        </p>
      ) : null}
      <p className="mt-0.5 font-mono text-[11px] text-neutral-400 dark:text-neutral-500">
        {row.source}
      </p>
    </div>
  );
}

/**
 * The backend decides the tone. This only maps its vocabulary onto the badge's.
 *
 * Anything unrecognised is `neutral`, never `success`: a tone this page did not
 * expect must not render as a green check.
 */
function toneFor(tone: string): "success" | "neutral" | "attention" {
  if (tone === "good") return "success";
  if (tone === "attention") return "attention";
  return "neutral";
}
