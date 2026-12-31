import { useEffect, useState } from "react";
import { useNavigate } from "react-router";

const CRORE = 10_000_000;

const DEFAULT_STAGES = [
  { stage_number: 1, stage_name: "Preliminary Review" },
  { stage_number: 2, stage_name: "Under Review" },
  { stage_number: 3, stage_name: "Comment Sent" },
  { stage_number: 4, stage_name: "Replied and Under Review" },
  { stage_number: 5, stage_name: "Committee Review" },
  { stage_number: 6, stage_name: "Final Review" },
];

function cleanCompanyName(name) {
  if (!name) return "";
  return String(name)
    .replace(/\s*\([^)]*\)/g, "")
    .replace(/\s*\[[^\]]*\]/g, "")
    .replace(/\s+the\s+price\s+range\b.*$/i, "")
    .replace(/\s*\(.*$/, "")
    .replace(/\s+/g, " ")
    .trim();
}

function formatNumber(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  return Number(val).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function formatCrore(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const cr = Number(val) / CRORE;
  if (cr >= 1) {
    return `Rs. ${cr.toLocaleString("en-US", {
      minimumFractionDigits: cr >= 100 ? 0 : 2,
      maximumFractionDigits: 2,
    })} Cr`;
  }
  return `Rs. ${Number(val).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function formatPrice(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const num = Number(val);
  return `Rs. ${Number.isInteger(num) ? num : num.toFixed(2)}`;
}

function getStageTone(stageNum) {
  if (stageNum === 6) return "stage-final";
  if (stageNum === 5 || stageNum === 4) return "stage-mid";
  if (stageNum === 3 || stageNum === 2) return "stage-review";
  return "stage-early";
}

function getChangeBadge(type) {
  if (type === "stage_moved") return { label: "Moved", cls: "change-moved" };
  if (type === "added") return { label: "Added", cls: "change-added" };
  if (type === "removed") return { label: "Removed", cls: "change-removed" };
  return { label: "Updated", cls: "change-updated" };
}

export function SebonPipelineDetailPage({ category = "ipo", symbol = "" }) {
  const navigate = useNavigate();
  const activeCategory = String(category || "ipo").toLowerCase();
  const cleanSymbol = String(symbol || "").toUpperCase();

  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");

    fetch(`/api/sebon/${activeCategory}/pipeline/${encodeURIComponent(cleanSymbol)}`)
      .then(async (res) => {
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(body.message || "Could not load pipeline company details.");
        }
        return body;
      })
      .then((payload) => {
        if (!cancelled) {
          setData(payload);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err.message || "Could not load pipeline company details.");
          setData(null);
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [activeCategory, cleanSymbol]);

  const stageNum = data?.stage_number ? Number(data.stage_number) : null;
  const stageList =
    data?.stages && data.stages.length > 0 ? data.stages : DEFAULT_STAGES;
  const hasNotes = Boolean(data?.remarks || data?.circular_notes);
  const changes = data?.recent_changes || [];

  return (
    <section
      id="page-sebon-pipeline-detail"
      className="page-section sebon-page"
      aria-label="Pipeline Company Details"
    >
      <div className="sebon-detail-back-row">
        <button
          type="button"
          className="sebon-back-btn"
          onClick={() => navigate(`/sebon/${activeCategory}/pipeline`)}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M15 18l-6-6 6-6"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
          Back to {activeCategory.toUpperCase()} Pipeline
        </button>
      </div>

      {loading ? (
        <div className="panel sebon-state-box">Loading {cleanSymbol} details...</div>
      ) : error || !data ? (
        <div className="panel sebon-state-box sebon-error">
          {error || `Pipeline company '${cleanSymbol}' not found.`}
        </div>
      ) : (
        <>
          <div className="panel sebon-hero-panel">
            <div className="sebon-hero-top">
              <div>
                <div className="sebon-hero-badges">
                  <span className="sebon-symbol-pill">{data.symbol || cleanSymbol}</span>
                  {stageNum ? (
                    <span className={`sebon-stage-badge ${getStageTone(stageNum)}`}>
                      Stage {stageNum}
                    </span>
                  ) : null}
                  {data.sector ? (
                    <span className="sebon-sector-pill">{data.sector}</span>
                  ) : null}
                </div>
                <h2 className="sebon-hero-title">{cleanCompanyName(data.company_name)}</h2>
                <p className="sebon-sub">
                  {data.issue_manager ? `Issue Manager: ${data.issue_manager}` : ""}
                  {data.issue_manager && data.as_on ? " · " : ""}
                  {data.as_on ? `As on ${data.as_on}` : ""}
                  {data.fiscal_year ? ` · FY ${data.fiscal_year}` : ""}
                </p>
              </div>
              <div className="sebon-hero-rate">
                <span className="sebon-stat-label">Issue Price</span>
                <strong className="sebon-hero-rate-val mono">{formatPrice(data.price)}</strong>
              </div>
            </div>
          </div>

          <div className="sebon-stats-grid">
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Share Quantity</span>
              <strong className="sebon-stat-value">{formatNumber(data.share_quantity)}</strong>
            </div>
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Issue Capital</span>
              <strong className="sebon-stat-value">{formatCrore(data.issue_amount)}</strong>
            </div>
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Issue Price</span>
              <strong className="sebon-stat-value">{formatPrice(data.price)}</strong>
            </div>
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Net Worth / Share</span>
              <strong className="sebon-stat-value">
                {data.net_worth_per_share ? formatPrice(data.net_worth_per_share) : "-"}
              </strong>
            </div>
          </div>

          {stageNum ? (
            <div className="panel sebon-info-card">
              <h3 className="sebon-section-heading">Review Progress</h3>
              <ol className="sebon-progress-track">
                {stageList.map((st) => {
                  const num = Number(st.stage_number);
                  const state =
                    num < stageNum ? "done" : num === stageNum ? "current" : "pending";
                  return (
                    <li key={num} className={`sebon-progress-step is-${state}`}>
                      <span className="sebon-progress-node">{num}</span>
                      <span className="sebon-progress-label">{st.stage_name}</span>
                    </li>
                  );
                })}
              </ol>
            </div>
          ) : null}

          <div className="sebon-detail-columns">
            <div className="panel sebon-info-card">
              <h3 className="sebon-section-heading">Issue Details</h3>
              <dl className="sebon-kv-list">
                <div>
                  <dt>Current Stage</dt>
                  <dd>
                    {stageNum
                      ? `Stage ${stageNum}${data.stage_name ? `: ${data.stage_name}` : ""}`
                      : "-"}
                  </dd>
                </div>
                <div>
                  <dt>Issue Type</dt>
                  <dd>{data.issue_type || "-"}</dd>
                </div>
                <div>
                  <dt>Sector</dt>
                  <dd>{data.sector || "Others"}</dd>
                </div>
                <div>
                  <dt>Issue Manager</dt>
                  <dd>{data.issue_manager || "-"}</dd>
                </div>
              </dl>
            </div>

            <div className="panel sebon-info-card">
              <h3 className="sebon-section-heading">Review Timeline</h3>
              <dl className="sebon-kv-list">
                <div>
                  <dt>Application Date</dt>
                  <dd className="mono">{data.application_date || "-"}</dd>
                </div>
                <div>
                  <dt>Comment Date</dt>
                  <dd className="mono">{data.comment_date || "-"}</dd>
                </div>
                <div>
                  <dt>Reply Date</dt>
                  <dd className="mono">{data.reply_date || "-"}</dd>
                </div>
                <div>
                  <dt>Commercial Operation Date</dt>
                  <dd className="mono">{data.cod || "-"}</dd>
                </div>
              </dl>
            </div>
          </div>

          {hasNotes ? (
            <div className="panel sebon-info-card">
              <h3 className="sebon-section-heading">Remarks &amp; Notes</h3>
              {data.remarks ? (
                <div className="sebon-note-block">
                  <span className="sebon-detail-label">Remarks</span>
                  <p className="sebon-note-text">{data.remarks}</p>
                </div>
              ) : null}
              {data.circular_notes ? (
                <div className="sebon-note-block">
                  <span className="sebon-detail-label">Circular Notes</span>
                  <p className="sebon-note-text">{data.circular_notes}</p>
                </div>
              ) : null}
            </div>
          ) : null}

          {changes.length > 0 ? (
            <div className="panel sebon-info-card">
              <h3 className="sebon-section-heading">Recent Updates</h3>
              <div className="sebon-changes-list">
                {changes.map((ch, idx) => {
                  const badge = getChangeBadge(ch.change_type);
                  return (
                    <div key={`${ch.change_type}-${idx}`} className="sebon-change-row">
                      <span className={`sebon-change-badge ${badge.cls}`}>{badge.label}</span>
                      {ch.change_type === "stage_moved" ? (
                        <span className="sebon-change-detail">
                          Stage {ch.old_stage_number} to Stage {ch.new_stage_number}
                          {ch.new_stage_name ? ` (${ch.new_stage_name})` : ""}
                        </span>
                      ) : (
                        <span className="sebon-change-detail">
                          {ch.detected_at
                            ? new Date(ch.detected_at).toLocaleDateString()
                            : "Updated"}
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
