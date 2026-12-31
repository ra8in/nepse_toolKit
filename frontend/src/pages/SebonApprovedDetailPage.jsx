import { useEffect, useState } from "react";
import { useNavigate } from "react-router";

const CRORE = 10_000_000;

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

function toPercentValue(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return null;
  const num = Number(val);
  return num <= 1 ? num * 100 : num;
}

function formatPercent(val) {
  const pct = toPercentValue(val);
  if (pct === null) return "-";
  return `${pct.toFixed(2).replace(/\.00$/, "")}%`;
}

export function SebonApprovedDetailPage({ category = "ipo", symbol = "" }) {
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

    fetch(`/api/sebon/${activeCategory}/approved/${encodeURIComponent(cleanSymbol)}`)
      .then(async (res) => {
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(body.message || "Could not load approved company details.");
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
          setError(err.message || "Could not load approved company details.");
          setData(null);
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [activeCategory, cleanSymbol]);

  const pubPct = toPercentValue(data?.public_issue_percent);
  const promPct = toPercentValue(data?.promoter_percent);
  const barTotal = (pubPct || 0) + (promPct || 0);
  const pubBarWidth = barTotal > 0 ? ((pubPct || 0) / barTotal) * 100 : 0;
  const promBarWidth = barTotal > 0 ? ((promPct || 0) / barTotal) * 100 : 0;

  return (
    <section
      id="page-sebon-approved-detail"
      className="page-section sebon-page"
      aria-label="Approved Company Details"
    >
      <div className="sebon-detail-back-row">
        <button
          type="button"
          className="sebon-back-btn"
          onClick={() => navigate("/public-issues")}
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
          Back to Public Issues
        </button>
      </div>

      {loading ? (
        <div className="panel sebon-state-box">Loading {cleanSymbol} details...</div>
      ) : error || !data ? (
        <div className="panel sebon-state-box sebon-error">
          {error || `Approved company '${cleanSymbol}' not found.`}
        </div>
      ) : (
        <>
          <div className="panel sebon-hero-panel">
            <div className="sebon-hero-top">
              <div>
                <div className="sebon-hero-badges">
                  <span className="sebon-symbol-pill">{data.symbol || cleanSymbol}</span>
                  <span className="sebon-approved-badge">SEBON Approved</span>
                  {data.sector && <span className="sebon-sector-pill">{data.sector}</span>}
                </div>
                <h2 className="sebon-hero-title">{cleanCompanyName(data.company_name)}</h2>
                <p className="sebon-sub">
                  Approved on <strong className="mono">{data.approval_date || "-"}</strong>
                  {data.issue_manager ? ` · Issue Manager: ${data.issue_manager}` : ""}
                </p>
              </div>
              <div className="sebon-hero-rate">
                <span className="sebon-stat-label">Issue Rate</span>
                <strong className="sebon-hero-rate-val mono">{formatPrice(data.rate)}</strong>
              </div>
            </div>
          </div>

          <div className="sebon-stats-grid">
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Public Issue Units</span>
              <strong className="sebon-stat-value">{formatNumber(data.public_issue_size)}</strong>
            </div>
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Public Share %</span>
              <strong className="sebon-stat-value">{formatPercent(data.public_issue_percent)}</strong>
            </div>
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Public Issue Amount</span>
              <strong className="sebon-stat-value">{formatCrore(data.public_issue_amount)}</strong>
            </div>
            <div className="panel sebon-stat-card">
              <span className="sebon-stat-label">Total Shares Registered</span>
              <strong className="sebon-stat-value">{formatNumber(data.shares_registered)}</strong>
            </div>
          </div>

          <div className="sebon-detail-columns">
            <div className="panel sebon-info-card">
              <h3 className="sebon-section-heading">Capital &amp; Ownership</h3>
              {barTotal > 0 && (
                <div className="sebon-ratio-wrap">
                  <div className="sebon-ratio-bar" aria-label="Ownership split">
                    <div
                      className="sebon-ratio-public"
                      style={{ width: `${pubBarWidth}%` }}
                      title={`Public: ${formatPercent(data.public_issue_percent)}`}
                    />
                    <div
                      className="sebon-ratio-promoter"
                      style={{ width: `${promBarWidth}%` }}
                      title={`Promoter: ${formatPercent(data.promoter_percent)}`}
                    />
                  </div>
                  <div className="sebon-ratio-legend">
                    <span>
                      <i className="dot-public" /> Public {formatPercent(data.public_issue_percent)}
                    </span>
                    <span>
                      <i className="dot-promoter" /> Promoter {formatPercent(data.promoter_percent)}
                    </span>
                  </div>
                </div>
              )}

              <dl className="sebon-kv-list">
                <div>
                  <dt>Registered Amount</dt>
                  <dd className="mono">{formatCrore(data.amount_registered)}</dd>
                </div>
                <div>
                  <dt>Promoter Shares</dt>
                  <dd className="mono">{formatNumber(data.promoter_shares)}</dd>
                </div>
                <div>
                  <dt>Promoter %</dt>
                  <dd className="mono">{formatPercent(data.promoter_percent)}</dd>
                </div>
                <div>
                  <dt>Public Issue %</dt>
                  <dd className="mono">{formatPercent(data.public_issue_percent)}</dd>
                </div>
              </dl>
            </div>

            <div className="panel sebon-info-card">
              <h3 className="sebon-section-heading">Issue Details</h3>
              <dl className="sebon-kv-list">
                <div>
                  <dt>Issue Manager</dt>
                  <dd>{data.issue_manager || "-"}</dd>
                </div>
                <div>
                  <dt>Sector</dt>
                  <dd>{data.sector || "Others"}</dd>
                </div>
                <div>
                  <dt>Approval Date</dt>
                  <dd className="mono">{data.approval_date || "-"}</dd>
                </div>
              </dl>
            </div>
          </div>

          <div className="panel sebon-info-card">
            <h3 className="sebon-section-heading">
              {activeCategory === "right" ? "Right Share Schedule" : "Issued for Public"}
            </h3>
            <div className="sebon-opening-list">
              {(activeCategory === "ipo"
                ? [
                    { key: "general", label: "General Public" },
                    { key: "foreign", label: "Foreign Employees" },
                    { key: "local", label: "Local / Project-Affected" },
                  ]
                : activeCategory === "fpo"
                  ? [{ key: "general", label: "General Public" }]
                  : [{ key: "shareholders", label: "Existing Shareholders" }]
              ).map(({ key, label }) => {
                const match = (data.public_issues || []).find(
                  (pi) => pi.issue_category === key
                );
                const status = match?.status || "not_announced";
                const statusLabel =
                  status === "closed"
                    ? "Closed"
                    : status === "open"
                      ? "Open"
                      : status === "upcoming"
                        ? "Upcoming"
                        : "Not announced";
                const statusClass =
                  status === "closed"
                    ? "pi-status-closed"
                    : status === "open"
                      ? "pi-status-open"
                      : status === "upcoming"
                        ? "pi-status-upcoming"
                        : "pi-status-tba";

                return (
                  <div key={key} className="sebon-opening-row">
                    <div className="sebon-opening-row-top">
                      <span className="sebon-opening-cat">{label}</span>
                      <span className={statusClass}>{statusLabel}</span>
                    </div>

                    {match ? (
                      <>
                        <div className="sebon-opening-schedule">
                          <div className="sebon-opening-date-box">
                            <span className="sebon-date-label">Open</span>
                            <span className="mono sebon-date-bs">
                              {match.opening_date || "-"}
                            </span>
                            {match.opening_date_ad ? (
                              <span className="mono sebon-date-ad">
                                {match.opening_date_ad} AD
                              </span>
                            ) : null}
                          </div>
                          <div className="sebon-opening-date-box">
                            <span className="sebon-date-label">Close</span>
                            <span className="mono sebon-date-bs">
                              {match.closing_date || "-"}
                            </span>
                            {match.closing_date_ad ? (
                              <span className="mono sebon-date-ad">
                                {match.closing_date_ad} AD
                              </span>
                            ) : null}
                          </div>
                        </div>

                        {match.units ? (
                          <div className="sebon-opening-units-row">
                            <span className="sebon-date-label">Offered Units</span>
                            <span className="mono sebon-opening-units">
                              {formatNumber(match.units)}
                            </span>
                          </div>
                        ) : null}

                        {match.location ? (
                          <div className="sebon-opening-loc-box">
                            <span className="sebon-date-label">Location</span>
                            <p className="sebon-opening-loc">{match.location}</p>
                          </div>
                        ) : null}
                      </>
                    ) : (
                      <p className="sebon-opening-empty">Dates have not been announced yet.</p>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
