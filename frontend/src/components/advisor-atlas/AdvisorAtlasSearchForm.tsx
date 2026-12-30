import { FormEvent, useState } from "react";
import { Compass, Search, UserRoundSearch } from "lucide-react";
import { CreateAdvisorRun, SearchMode } from "../../lib/advisorAtlasApi";

type Props = {
  submitting: boolean;
  onSubmit: (payload: CreateAdvisorRun) => Promise<void>;
};

export function AdvisorAtlasSearchForm({ submitting, onSubmit }: Props) {
  const [mode, setMode] = useState<SearchMode>("department");
  const [form, setForm] = useState({
    universityName: "",
    universityUrl: "",
    department: "",
    professorName: "",
  });
  const [error, setError] = useState("");

  const update = (key: keyof typeof form, value: string) => {
    setForm((current) => ({ ...current, [key]: value }));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    const universityName = form.universityName.trim();
    const department = form.department.trim();
    const professorName = form.professorName.trim();
    const universityUrl = form.universityUrl.trim();

    if (!universityName || !department) {
      setError("University name and research field are required.");
      return;
    }
    if (mode === "professor") {
      if (!professorName) {
        setError("Professor full name is required.");
        return;
      }
      if (professorName.split(/\s+/).length < 2) {
        setError("Enter the professor's full name (first and last name).");
        return;
      }
    }
    if (universityUrl) {
      try {
        const parsed = new URL(universityUrl);
        if (!["http:", "https:"].includes(parsed.protocol)) throw new Error();
      } catch {
        setError("Official URL must be a valid HTTP or HTTPS web address.");
        return;
      }
    }

    await onSubmit({
      mode,
      university_name: universityName,
      university_url: universityUrl || undefined,
      department,
      professor_name: mode === "professor" ? professorName : undefined,
      approved_domains: universityUrl ? [universityUrl] : [],
      research_profile: {
        interests: [],
      },
    });
  };

  return (
    <form className="atlas-search-card" onSubmit={submit}>
      <div className="atlas-search-heading">
        <div>
          <span className="atlas-eyebrow">Advisor Atlas</span>
          <h2>
            {mode === "department"
              ? "Find faculty across a university & related departments."
              : "Build a complete profile of one professor."}
          </h2>
          <p>
            {mode === "department"
              ? "Enter a university and research field. We map related departments and compile verified profiles so you can decide who fits your goals."
              : "Enter a professor, university, and research field. We gather verified background, research focus, publications, funding, and recruitment signals."}
          </p>
        </div>
        <div className="atlas-mode-toggle" role="group" aria-label="Search mode">
          <button
            type="button"
            className={mode === "department" ? "active" : ""}
            onClick={() => {
              setMode("department");
              setError("");
            }}
          >
            <Compass size={17} /> University
          </button>
          <button
            type="button"
            className={mode === "professor" ? "active" : ""}
            onClick={() => {
              setMode("professor");
              setError("");
            }}
          >
            <UserRoundSearch size={17} /> Professor
          </button>
        </div>
      </div>

      <div className="atlas-form-grid">
        {mode === "professor" && (
          <label className="wide">
            <span>Professor full name *</span>
            <input
              id="atlas-professor-name"
              required
              value={form.professorName}
              onChange={(e) => update("professorName", e.target.value)}
              placeholder="e.g. Sebastien Lafond"
            />
          </label>
        )}
        <label className="wide">
          <span>University name *</span>
          <input
            id="atlas-university-name"
            required
            value={form.universityName}
            onChange={(e) => update("universityName", e.target.value)}
            placeholder="e.g. Åbo Akademi University"
          />
        </label>
        <label>
          <span>Research field or department *</span>
          <input
            id="atlas-department"
            required
            value={form.department}
            onChange={(e) => update("department", e.target.value)}
            placeholder="e.g. Computer Science"
          />
        </label>
        <label>
          <span>{mode === "department" ? "Official university URL (optional)" : "Official professor URL (optional)"}</span>
          <input
            id="atlas-official-url"
            type="url"
            value={form.universityUrl}
            onChange={(e) => update("universityUrl", e.target.value)}
            placeholder={
              mode === "department"
                ? "https://www.university.edu/cs"
                : "https://research.university.edu/persons/..."
            }
          />
        </label>
      </div>

      <div className="atlas-search-footer">
        <div className="atlas-privacy-note">
          Public academic sources only · verified links & publications · private to your account
        </div>
        {error && <div className="atlas-inline-error" role="alert">{error}</div>}
        <button className="atlas-primary-button" disabled={submitting}>
          {submitting ? <span className="atlas-spinner" /> : <Search size={18} />}
          {submitting ? "Starting..." : "Start search"}
        </button>
      </div>
    </form>
  );
}
