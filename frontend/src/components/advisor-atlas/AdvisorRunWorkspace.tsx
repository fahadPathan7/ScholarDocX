import { useEffect, useState } from "react";
import {
  Activity,
  Check,
  CircleStop,
  Clock3,
  Loader2,
  RefreshCw,
  RotateCcw,
  X,
} from "lucide-react";
import { AdvisorCandidate, AdvisorRun } from "../../lib/advisorAtlasApi";
import { AdvisorDiscoveryFunnel } from "./AdvisorDiscoveryFunnel";
import { AdvisorProfessorBrief } from "./AdvisorProfessorBrief";

const STAGE_LABELS: Record<string, string> = {
  queued: "Queued for research",
  resolving: "Resolving institution & search scope",
  mapping: "Mapping related academic units",
  profiles: "Preparing professor dossier",
  searching: "Searching public web sources",
  crawling: "Reading official & lab pages",
  analyzing: "Extracting research, funding & lab details",
  synthesizing: "Synthesizing structured dossier",
  publications: "Verifying facts & publications",
  matching: "Scoring advisor candidates",
  deep_research: "Deep researching top matches",
};

const PROFESSOR_STEPS = [
  { key: "searching", label: "Search sources", order: 1 },
  { key: "crawling", label: "Read pages", order: 2 },
  { key: "analyzing", label: "Extract details", order: 3 },
  { key: "synthesizing", label: "Synthesize", order: 4 },
  { key: "publications", label: "Verify & publish", order: 5 },
] as const;

function formatElapsed(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

function stageOrder(stage: string): number {
  const found = PROFESSOR_STEPS.find((item) => item.key === stage);
  return found ? found.order : 0;
}

type Props = {
  run: AdvisorRun;
  refreshingCandidateId: string | null;
  onOpenCandidate: (id: string) => void;
  onRefreshCandidate: (id: string) => void;
  onShortlist: (candidate: AdvisorCandidate) => void;
  onCancel: () => void;
  onResume: () => void;
  onReload: () => void;
};

export function AdvisorRunWorkspace({
  run,
  refreshingCandidateId,
  onOpenCandidate,
  onRefreshCandidate,
  onShortlist,
  onCancel,
  onResume,
  onReload,
}: Props) {
  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [showCompare, setShowCompare] = useState(false);
  const isRunning = ["queued", "running"].includes(run.status);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  useEffect(() => {
    if (!isRunning) return;
    const startMs = run.started_at ? Date.parse(run.started_at) : Date.now();
    const anchor = Number.isFinite(startMs) ? startMs : Date.now();
    const tick = () => setElapsedSeconds(Math.max(0, Math.floor((Date.now() - anchor) / 1000)));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [isRunning, run.id, run.started_at]);

  const candidates = run.candidates || [];
  const compared = candidates.filter((candidate) => compareIds.includes(candidate.id));
  const progress = (run.progress || {}) as Record<string, any>;
  const completedCount = Number(progress.completed || 0);
  const totalCount = typeof progress.total === "number" ? progress.total : 0;
  const determinate = totalCount > 0 && completedCount > 0;
  const progressValue = determinate ? Math.min(100, Math.round((completedCount / totalCount) * 100)) : 0;
  const stageLabel = STAGE_LABELS[run.current_stage] || run.current_stage.replace(/_/g, " ");
  const currentStepOrder = stageOrder(run.current_stage);
  const sourcesFound = typeof progress.sources_found === "number" ? progress.sources_found : 0;
  const pagesCrawled = typeof progress.pages_crawled === "number" ? progress.pages_crawled : 0;

  const toggleCompare = (candidate: AdvisorCandidate) => {
    setCompareIds((current) => {
      if (current.includes(candidate.id)) return current.filter((id) => id !== candidate.id);
      if (current.length >= 4) return current;
      return [...current, candidate.id];
    });
  };

  return (
    <div className="atlas-run-workspace">
      <section className="atlas-run-header">
        <div>
          <span className="atlas-eyebrow">{run.mode === "professor" ? "Individual Professor search" : "Broad Discovery search"} · {run.status}</span>
          <h2>{run.professor_name || `${run.university_name} · ${run.department}`}</h2>
          <p>{progress.message || "Review the evidence-backed advisor landscape."}</p>
        </div>
        <div className="atlas-run-actions">
          <button onClick={onReload}><RefreshCw size={16} /> Refresh view</button>
          {["queued", "running"].includes(run.status) && <button className="danger" onClick={onCancel}><CircleStop size={16} /> Stop run</button>}
          {["failed", "cancelled"].includes(run.status) && <button onClick={onResume}><RotateCcw size={16} /> Resume</button>}
        </div>
      </section>

      {isRunning && (
        <>
          <section className="atlas-progress-panel" aria-live="polite">
            <div className="atlas-progress-icon is-pulsing"><Activity size={22} /></div>
            <div className="atlas-progress-body">
              <div className="atlas-progress-header">
                <strong>{stageLabel}</strong>
                <div className="atlas-live-pill">
                  <span className="atlas-live-dot" aria-hidden="true" />
                  <Clock3 size={13} />
                  <span>{formatElapsed(elapsedSeconds)}</span>
                </div>
              </div>
              <span className="atlas-progress-message">
                {progress.message || "Researching public academic sources..."}
              </span>
              <div className={determinate ? "atlas-progress-track" : "atlas-progress-track indeterminate"}>
                <i style={determinate ? { width: `${progressValue}%` } : undefined} />
              </div>
              {run.mode === "professor" && (
                <div className="atlas-stage-steps" aria-label="Research stages">
                  {PROFESSOR_STEPS.map((step) => {
                    const done = currentStepOrder > step.order;
                    const active = currentStepOrder === step.order || (currentStepOrder === 0 && step.order === 1);
                    return (
                      <span
                        key={step.key}
                        className={`atlas-stage-chip ${done ? "is-done" : active ? "is-active" : ""}`}
                      >
                        {done ? <Check size={12} /> : active ? <Loader2 size={12} className="atlas-spin" /> : null}
                        {step.label}
                      </span>
                    );
                  })}
                </div>
              )}
              <small>
                {run.mode === "professor"
                  ? [
                      sourcesFound > 0 ? `${sourcesFound} sources found` : "Gathering public sources",
                      pagesCrawled > 0 ? `${pagesCrawled} pages read` : null,
                      "This typically takes 30–90 seconds",
                    ]
                      .filter(Boolean)
                      .join(" · ")
                  : determinate
                  ? `${completedCount} of ${totalCount} dossiers completed`
                  : "Mapping source coverage and faculty directories..."}
              </small>
            </div>
          </section>

          {candidates.length === 0 && (
            <div className="atlas-loading-skeleton" aria-hidden="true">
              <div className="atlas-skeleton-card atlas-skeleton-hero">
                <div className="atlas-skeleton-line w-40" />
                <div className="atlas-skeleton-line w-75" />
                <div className="atlas-skeleton-line w-60" />
              </div>
              <div className="atlas-skeleton-grid">
                <div className="atlas-skeleton-card">
                  <div className="atlas-skeleton-line w-45" />
                  <div className="atlas-skeleton-line w-90" />
                  <div className="atlas-skeleton-line w-70" />
                </div>
                <div className="atlas-skeleton-card">
                  <div className="atlas-skeleton-line w-50" />
                  <div className="atlas-skeleton-line w-85" />
                  <div className="atlas-skeleton-line w-65" />
                </div>
              </div>
            </div>
          )}
        </>
      )}

      {run.status === "failed" && (
        <div className="atlas-run-error" role="alert">
          <strong>The run stopped before completion.</strong>
          <span>{run.error_message}</span>
        </div>
      )}

      {candidates.length > 0 && run.mode === "department" && (
        <>
          <AdvisorDiscoveryFunnel
            candidates={candidates}
            summary={run.action_center?.discovery}
            compareIds={compareIds}
            refreshingCandidateId={refreshingCandidateId}
            onOpenCandidate={onOpenCandidate}
            onRefreshCandidate={onRefreshCandidate}
            onShortlist={onShortlist}
            onCompare={toggleCompare}
            onOpenComparison={() => setShowCompare(true)}
            onClearComparison={() => setCompareIds([])}
          />
        </>
      )}

      {candidates.length > 0 && run.mode === "professor" && (
        <AdvisorProfessorBrief
          candidate={candidates[0]}
          onOpen={() => onOpenCandidate(candidates[0].id)}
          onRefresh={() => onRefreshCandidate(candidates[0].id)}
          refreshing={refreshingCandidateId === candidates[0].id}
        />
      )}

      {run.status === "completed" && candidates.length === 0 && (
        <div className="atlas-empty-results"><h3>No professor profiles were verified.</h3><p>Add an official university or faculty URL, or try the Professor tab for one named person.</p></div>
      )}

      {showCompare && (
        <div className="atlas-compare-backdrop" onMouseDown={(event) => event.target === event.currentTarget && setShowCompare(false)}>
          <section className="atlas-compare-panel" role="dialog" aria-modal="true" aria-label="Compare professors">
            <header>
              <div>
                <span className="atlas-eyebrow">Evidence comparison</span>
                <h2>Who should you write to first?</h2>
              </div>
              <button className="atlas-icon-button" onClick={() => setShowCompare(false)} aria-label="Close comparison"><X size={20} /></button>
            </header>
            <div
              className="atlas-compare-table"
              style={{ ["--compare-columns" as string]: compared.length }}
            >
              <div className="atlas-compare-row heading">
                <span>Dimension</span>
                {compared.map((candidate) => (
                  <strong key={candidate.id}>
                    {candidate.display_name}
                    <small>{candidate.title || candidate.department}</small>
                  </strong>
                ))}
              </div>

              {/* Ordered as the decision is actually made: can they take you,
                  do they work on your thing, are they funded, are they active,
                  when could you start, and can you reach them. */}
              <CompareRow
                label="Can supervise"
                hint="A lab manager, emeritus or teaching-only rank cannot take a doctoral student."
                candidates={compared}
                render={(candidate) => {
                  const eligibility = candidate.intelligence?.advising_eligibility;
                  if (eligibility?.can_supervise === false) {
                    return <Flag tone="bad" label={eligibility.status === "ineligible" ? "No" : "Unclear"} note={eligibility.reason} />;
                  }
                  return <Flag tone="good" label="Yes" />;
                }}
              />
              <CompareRow
                label="Your interests they match"
                hint="Which of your stated research interests have a defensible bridge to their work."
                candidates={compared}
                render={(candidate) => {
                  const matched = candidate.intelligence?.matched_interests || [];
                  if (!matched.length) return <span className="atlas-compare-empty">No interest overlap found</span>;
                  return (
                    <div className="atlas-compare-tags">
                      {matched.slice(0, 4).map((interest) => <span key={interest}>{interest}</span>)}
                    </div>
                  );
                }}
              />
              <CompareRow
                label="Research alignment"
                candidates={compared}
                render={(candidate) => <Meter value={candidate.match_score} />}
              />
              <CompareRow
                label="Funding"
                hint="Documented grants. Funding never proves an opening, but its absence usually rules one out."
                candidates={compared}
                render={(candidate) => {
                  const items = candidate.intelligence?.funding?.items || [];
                  if (!items.length) return <span className="atlas-compare-empty">None documented</span>;
                  const latest = items[0] || {};
                  return (
                    <div>
                      <strong>{items.length} recorded</strong>
                      {(latest.funder || latest.project) && (
                        <small>{[latest.funder, latest.period].filter(Boolean).join(" · ")}</small>
                      )}
                    </div>
                  );
                }}
              />
              <CompareRow
                label="Publishing activity"
                hint="From the scholarly index — whether the lab is publishing right now."
                candidates={compared}
                render={(candidate) => {
                  const record = candidate.intelligence?.scholarly_record;
                  if (!record) return <span className="atlas-compare-empty">Not resolved</span>;
                  const cadence = record.publication_cadence || [];
                  const recent = cadence.slice(0, 3);
                  return (
                    <div>
                      <strong>
                        {typeof record.h_index === "number" ? `h-index ${record.h_index}` : "Indexed"}
                      </strong>
                      {!!recent.length && (
                        <small>{recent.map((entry: any) => `${entry.year}: ${entry.works ?? 0}`).join(" · ")}</small>
                      )}
                    </div>
                  );
                }}
              />
              <CompareRow
                label="Next likely intake"
                hint="Forecast semesters, shown with the confidence behind the forecast."
                candidates={compared}
                render={(candidate) => {
                  const outlook = candidate.intelligence?.opportunity_outlook;
                  const semesters = outlook?.likely_semesters || [];
                  return (
                    <div>
                      <strong>{candidate.recruitment_state.replace(/_/g, " ")}</strong>
                      {!!semesters.length && <small>{semesters.slice(0, 2).join(", ")}</small>}
                      {typeof outlook?.confidence === "number" && (
                        <small>{outlook.confidence}% confidence</small>
                      )}
                    </div>
                  );
                }}
              />
              <CompareRow
                label="Contact readiness"
                hint="Whether you have a verified address and profile to write from."
                candidates={compared}
                render={(candidate) => {
                  const email = candidate.email || candidate.intelligence?.contact?.email;
                  if (!email) return <Flag tone="warn" label="No verified address" />;
                  return (
                    <div>
                      <a href={`mailto:${email}`}>{email}</a>
                      {candidate.official_profile_url && (
                        <small><a href={candidate.official_profile_url} target="_blank" rel="noreferrer">Official profile</a></small>
                      )}
                    </div>
                  );
                }}
              />
              <CompareRow
                label="Evidence behind this"
                hint="How many independent public sources actually name this professor."
                candidates={compared}
                render={(candidate) => {
                  const basis = candidate.intelligence?.evidence_basis;
                  const naming = basis?.naming_sources;
                  return (
                    <div>
                      <strong>{candidate.evidence_confidence}% confidence</strong>
                      {typeof naming === "number" && (
                        <small>{naming} source{naming === 1 ? "" : "s"} name them</small>
                      )}
                    </div>
                  );
                }}
              />
              <CompareRow
                label="Watch out for"
                candidates={compared}
                render={(candidate) => {
                  const flags = candidate.risk_flags || [];
                  if (!flags.length) return <span className="atlas-compare-empty">Nothing flagged</span>;
                  return (
                    <ul className="atlas-compare-risks">
                      {flags.slice(0, 3).map((flag) => <li key={flag}>{flag.replace(/_/g, " ")}</li>)}
                    </ul>
                  );
                }}
              />
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

function CompareRow({
  label,
  hint,
  candidates,
  render,
}: {
  label: string;
  hint?: string;
  candidates: AdvisorCandidate[];
  render: (candidate: AdvisorCandidate) => React.ReactNode;
}) {
  return (
    <div className="atlas-compare-row">
      <span>
        {label}
        {hint && <small>{hint}</small>}
      </span>
      {candidates.map((candidate) => <div key={candidate.id}>{render(candidate)}</div>)}
    </div>
  );
}

function Meter({ value }: { value: number }) {
  return (
    <div className="atlas-compare-meter">
      <strong>{value}%</strong>
      <i style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  );
}

function Flag({ tone, label, note }: { tone: "good" | "warn" | "bad"; label: string; note?: string }) {
  return (
    <div className={`atlas-compare-flag ${tone}`}>
      <strong>{label}</strong>
      {note && <small>{note}</small>}
    </div>
  );
}
