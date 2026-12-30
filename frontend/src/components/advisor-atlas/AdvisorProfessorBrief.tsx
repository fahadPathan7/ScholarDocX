import {
  ArrowUpRight,
  BookOpenCheck,
  CircleDollarSign,
  FlaskConical,
  GraduationCap,
  Mail,
  Radar,
  ShieldCheck,
  UserCheck,
  UsersRound,
} from "lucide-react";
import { AdvisorCandidate } from "../../lib/advisorAtlasApi";

type Props = {
  candidate: AdvisorCandidate;
  onOpen: () => void;
  onRefresh: () => void;
  refreshing: boolean;
};

function isWebUrl(value?: string) {
  return Boolean(value && /^https?:\/\//i.test(value));
}

function cleanSummary(value?: string) {
  return String(value || "")
    .replace(/<!--[\s\S]*?-->/g, " ")
    .replace(/^here we go\s*-\s*(instagram|facebook|linkedin)\s*/i, "")
    .replace(/#{1,6}\s*/g, "")
    .replace(/\s+/g, " ")
    .replace(/\s+([,.;:!?])/g, "$1")
    .trim();
}

function trimFact(value: string, maxLength = 220) {
  const cleaned = cleanSummary(value);
  if (cleaned.length <= maxLength) return cleaned;
  const clipped = cleaned.slice(0, maxLength - 1);
  const boundary = clipped.lastIndexOf(" ");
  return `${clipped.slice(0, boundary > 100 ? boundary : clipped.length).trim()}...`;
}

function firstSentence(value: string | undefined, fallback: string) {
  const cleaned = cleanSummary(value);
  if (!cleaned) return fallback;
  const parts = cleaned.split(/(?<=[.!?])\s+/).filter(Boolean);
  return trimFact(parts.slice(0, 2).join(" ") || cleaned, 230);
}

function stringItems(value: unknown) {
  if (!Array.isArray(value)) return [];
  return value
    .filter((item): item is string => typeof item === "string")
    .map(cleanSummary)
    .filter(Boolean);
}

function backgroundSummary(background: Record<string, any>) {
  const positions = stringItems(background.positions);
  const education = stringItems(background.education);
  const position = positions.find((item) => /\bprofessor\b/i.test(item)) || positions[0];
  const degree = education.find((item) => /\b(ph\.?d|doctor)/i.test(item)) || education[0];
  const facts = [position, degree].filter(Boolean).map((item) => (
    /[.!?]$/.test(item!) ? item : `${item}.`
  ));
  return facts.length
    ? trimFact(facts.join(" "), 220)
    : firstSentence(
      background.summary,
      "Open the full dossier to review verified appointment and education details.",
    );
}

const RECRUITMENT_LABELS: Record<string, string> = {
  confirmed_open: "Confirmed open",
  strong_signal: "Strong signal",
  possible_opportunity: "Possible opportunity",
  no_current_evidence: "No current evidence",
  unknown: "Not verified",
};

export function AdvisorProfessorBrief({ candidate, onOpen, onRefresh, refreshing }: Props) {
  const intelligence = candidate.intelligence || {};
  const outlook = intelligence.opportunity_outlook || {};
  const background = intelligence.background || {};
  const funding = intelligence.funding || {};
  const members = intelligence.lab_members || {};
  const eligibility = intelligence.advising_eligibility;
  const institution = isWebUrl(candidate.institution) ? undefined : candidate.institution;
  const profileUrl = candidate.official_profile_url || intelligence.academic_profiles?.official_profile_url;
  const identityLine = [candidate.title, candidate.department, institution].filter(Boolean).join(" · ");
  const research = intelligence.research_interests || {};
  const researchSummary = firstSentence(
    research.summary || candidate.research_summary || "",
    "Open the full dossier to review verified research areas and recent publications.",
  );
  const researchThemes = (research.themes || []).slice(0, 6);
  const fundingSummary = firstSentence(
    funding.summary,
    "No recent grants or funded projects were verified from public pages.",
  );
  const memberSummary = firstSentence(
    members.summary,
    "No public lab-member roster was verified.",
  );
  const recruitmentLabel =
    RECRUITMENT_LABELS[candidate.recruitment_state] || candidate.recruitment_state.replace(/_/g, " ");
  const strongAreas = Object.values(candidate.coverage || {}).filter((value) => value === "Strong").length;
  const verifiedEmail = candidate.email || intelligence.contact?.email;

  return (
    <div className="atlas-professor-brief">
      <section className="atlas-professor-spotlight">
        <div>
          <span className="atlas-eyebrow">Professor profile summary</span>
          <h2>{candidate.display_name}</h2>
          <p>{identityLine || "Academic identity requires further verification."}</p>
          <div className="atlas-professor-links">
            <span><ShieldCheck size={15} /> {candidate.evidence_confidence}% source confidence</span>
            {eligibility && (
              <span>
                <UserCheck size={15} />{" "}
                {eligibility.can_supervise === false ? "Supervision restricted" : "Eligible to supervise"}
              </span>
            )}
            {verifiedEmail && (
              <a href={`mailto:${verifiedEmail}`}><Mail size={14} /> {verifiedEmail}</a>
            )}
            {profileUrl && (
              <a href={profileUrl} target="_blank" rel="noreferrer">
                Official profile <ArrowUpRight size={14} />
              </a>
            )}
          </div>
        </div>
        <div className="atlas-professor-cta">
          <button onClick={onRefresh} disabled={refreshing}>{refreshing ? "Refreshing..." : "Refresh"}</button>
          <button className="primary" onClick={onOpen}>Open full dossier <ArrowUpRight size={16} /></button>
        </div>
      </section>

      <section className="atlas-brief-metrics">
        <div><FlaskConical size={20} /><span>Recruitment status</span><strong>{recruitmentLabel}</strong></div>
        <div><ShieldCheck size={20} /><span>Source confidence</span><strong>{candidate.evidence_confidence}%</strong></div>
        <div><BookOpenCheck size={20} /><span>Verified coverage</span><strong>{strongAreas} strong areas</strong></div>
      </section>

      <section className="atlas-brief-grid">
        <article>
          <header><FlaskConical size={19} /><h3>Research focus</h3></header>
          <p className="atlas-brief-summary">{researchSummary}</p>
          {researchThemes.length > 0 && (
            <div className="atlas-brief-topics">
              {researchThemes.map((theme) => <span key={theme}>{theme}</span>)}
            </div>
          )}
        </article>
        <article>
          <header><GraduationCap size={19} /><h3>Background & career</h3></header>
          <p>{backgroundSummary(background)}</p>
        </article>
        <article>
          <header><CircleDollarSign size={19} /><h3>Funding & grants</h3></header>
          <p>{fundingSummary}</p>
        </article>
        <article>
          <header><UsersRound size={19} /><h3>Lab & students</h3></header>
          <p>{memberSummary}</p>
        </article>
      </section>

      {Array.isArray(outlook.likely_semesters) && outlook.likely_semesters.length > 0 && (
        <section className="atlas-outlook-strip">
          <div><Radar size={21} /><div><span className="atlas-eyebrow">Recruitment outlook</span><h3>Upcoming semesters</h3></div></div>
          <div className="atlas-outlook-timeline" aria-label="Upcoming semesters">
            {outlook.likely_semesters.map((semester, index) => (
              <div key={semester} className="atlas-outlook-term">
                <span>{index + 1}</span>
                <div><small>{index === 0 ? "Nearest" : "Upcoming"}</small><strong>{semester}</strong></div>
              </div>
            ))}
          </div>
          <p>{outlook.limitation || "Verify current openings directly on the professor's official page."}</p>
        </section>
      )}
    </div>
  );
}
