import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";

const ISSUE_TYPE_TABS = [
  { id: "ipo", label: "IPO" },
  { id: "fpo", label: "FPO" },
  { id: "right", label: "Right" },
];

const CATEGORY_TABS = [
  { id: "all", label: "All" },
  { id: "general", label: "General" },
  { id: "foreign", label: "Foreign" },
  { id: "local", label: "Local" },
];

const STATUS_RANK = { open: 0, upcoming: 1, not_announced: 2, closed: 3 };

function dateToInt(value) {
  const cleaned = String(value || "").replace(/-/g, "");
  return /^\d+$/.test(cleaned) ? Number(cleaned) : 0;
}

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

function formatDistrictOnly(location) {
  if (!location) return "-";
  const text = String(location).trim();
  const distMatch = text.match(/^(.*?District)\b/i);
  if (distMatch) return distMatch[1].trim();
  return text.split(",")[0].trim() || "-";
}

function formatNumber(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  return Number(val).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function formatPrice(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const num = Number(val);
  return `Rs. ${Number.isInteger(num) ? num : num.toFixed(2)}`;
}

function renderDateValue(bsVal, adVal, kind = "", status = "") {
  if (!bsVal) {
    return <span className="pi-not-announced">Not announced</span>;
  }
  const colorClass = status === "closed" ? " is-closed" : kind ? ` is-${kind}` : "";
  return (
    <span className="pi-date-stack">
      <span className={`pi-date-bs${colorClass}`}>{bsVal}</span>
      {adVal ? <span className="pi-date-ad">{adVal} AD</span> : null}
    </span>
  );
}

function renderUnitsValue(val) {
  if (val === null || val === undefined || val === "" || Number.isNaN(Number(val))) {
    return <span className="pi-not-announced">Not announced</span>;
  }
  return formatNumber(val);
}

function renderStatusBadge(status) {
  if (status === "closed") {
    return <span className="pi-status-closed">Closed</span>;
  }
  if (status === "open") {
    return <span className="pi-status-open">Open</span>;
  }
  if (status === "upcoming") {
    return <span className="pi-status-upcoming">Upcoming</span>;
  }
  return <span className="pi-status-tba">Not announced</span>;
}

export function PublicIssuesPage() {
  const navigate = useNavigate();
  const [issueType, setIssueType] = useState("ipo");
  const [activeTab, setActiveTab] = useState("all");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [checking, setChecking] = useState(false);
  const [checkMsg, setCheckMsg] = useState("");
  const [checkTone, setCheckTone] = useState("info");
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    setCheckMsg("");

    fetch(`/api/public-issues?issue_type=${issueType}`)
      .then(async (res) => {
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(body.message || "Could not load public issues.");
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
          setError(err.message || "Could not load public issues.");
          setData(null);
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [issueType, reloadTick]);

  const handleCheckUpdates = async () => {
    if (checking) return;
    setChecking(true);
    setCheckMsg("");
    try {
      const res = await fetch(`/api/public-issues/check-updates?issue_type=${issueType}`, {
        method: "POST",
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 429) {
        setCheckTone("info");
        setCheckMsg(body.message || "Please wait a moment before checking again.");
        return;
      }
      if (!res.ok) {
        setCheckTone("error");
        setCheckMsg(body.message || "Could not check for updates right now.");
        return;
      }
      if (body.all_complete) {
        setCheckTone("info");
        setCheckMsg("Already up to date.");
      } else if (body.records_saved > 0) {
        setCheckTone("success");
        setCheckMsg(`Updated ${issueType.toUpperCase()} opening dates.`);
        setReloadTick((t) => t + 1);
      } else {
        setCheckTone("info");
        setCheckMsg("No new updates.");
      }
    } catch {
      setCheckTone("error");
      setCheckMsg("Network error while checking for updates.");
    } finally {
      setChecking(false);
    }
  };

  const rows = useMemo(() => {
    let list;
    if (issueType !== "ipo") {
      list = data?.items || [];
    } else if (activeTab === "all") {
      const cats = data?.categories || {};
      list = [
        ...(cats.general || []),
        ...(cats.foreign || []),
        ...(cats.local || []),
      ].sort((a, b) => {
        const ra = STATUS_RANK[a.status] ?? 4;
        const rb = STATUS_RANK[b.status] ?? 4;
        if (ra !== rb) return ra - rb;
        const da = dateToInt(a.opening_date);
        const db = dateToInt(b.opening_date);
        if (a.status === "open" || a.status === "upcoming") {
          if (da !== db) return da - db;
        } else if (da !== db) {
          return db - da;
        }
        return String(a.company_name || "").localeCompare(String(b.company_name || ""));
      });
    } else {
      list = data?.categories?.[activeTab] || [];
    }
    const q = search.trim().toLowerCase();
    if (!q) return list;
    return list.filter((item) => {
      const hay = `${item.company_name || ""} ${item.sector || ""} ${item.issue_category || ""} ${item.issue_manager || ""} ${item.location || ""}`.toLowerCase();
      return hay.includes(q);
    });
  }, [data, issueType, activeTab, search]);

  const openDetail = (item) => {
    if (!item.symbol) return;
    navigate(`/public-issues/${issueType}/${encodeURIComponent(item.symbol)}`);
  };

  return (
    <section id="page-public-issues" className="page-section sebon-page" aria-label="Public Issues">
      <div className="panel sebon-header-panel">
        <div className="sebon-header-top">
          <div>
            <span className="home-eyebrow">Primary Market</span>
            <h2 className="sebon-title">Public Issue</h2>
            <p className="sebon-sub">
              {issueType === "ipo"
                ? "Upcoming and announced IPO opening dates by investor category."
                : issueType === "fpo"
                  ? "Approved FPO issues for the general public."
                  : "Approved right share issues for existing shareholders."}
            </p>
          </div>
          <div className="sebon-header-actions">
            <button
              type="button"
              className="sebon-check-btn"
              onClick={handleCheckUpdates}
              disabled={checking}
            >
              <svg
                className={checking ? "sebon-spin" : ""}
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                aria-hidden="true"
              >
                <path
                  d="M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
              {checking ? "Checking..." : "Check Updates"}
            </button>

            <div className="sebon-category-row" aria-label="Issue types">
              {ISSUE_TYPE_TABS.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`sebon-pill ${issueType === t.id ? "active" : ""}`}
                  onClick={() => {
                    setIssueType(t.id);
                    if (t.id === "ipo") setActiveTab("all");
                  }}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        {checkMsg && (
          <div className={`sebon-check-msg ${checkTone}`} role="status">
            {checkMsg}
          </div>
        )}

        {issueType === "ipo" && (
          <div className="sebon-feed-tabs" role="tablist" aria-label="Public issue categories">
            {CATEGORY_TABS.map((tab) => {
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className={`sebon-tab ${active ? "active" : ""}`}
                  onClick={() => setActiveTab(tab.id)}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>
        )}
      </div>

      <div className="panel pi-search-panel">
        <input
          type="search"
          className="sebon-input"
          placeholder={
            activeTab === "local" || activeTab === "all"
              ? "Search company, sector, district, or issue manager..."
              : "Search company, sector, or issue manager..."
          }
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          aria-label="Search public issues"
        />
      </div>

      <div className="panel sebon-table-panel">
        {loading ? (
          <div className="sebon-state-box">Loading public issues...</div>
        ) : error ? (
          <div className="sebon-state-box sebon-error">{error}</div>
        ) : rows.length === 0 ? (
          <div className="sebon-state-box">No public issues found.</div>
        ) : (
          <>
            <div className="sebon-table-wrap">
              <table className="sebon-table">
                <thead>
                  <tr>
                    <th>Company</th>
                    <th>Sector</th>
                    <th>Opening Date</th>
                    <th>Closing Date</th>
                    <th>Status</th>
                    <th className="num">Units</th>
                    <th className="num">Rate</th>
                    <th>Issue Manager</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((item) => (
                    <tr key={`${item.company_key}-${item.issue_category}`} className="sebon-row">
                      <td>
                        <div className="sebon-company-cell">
                          {item.symbol ? (
                            <button
                              type="button"
                              className="sebon-company-name sebon-company-link"
                              onClick={() => openDetail(item)}
                            >
                              {cleanCompanyName(item.company_name)}
                            </button>
                          ) : (
                            <span className="sebon-company-name">
                              {cleanCompanyName(item.company_name)}
                            </span>
                          )}
                          {issueType === "ipo" && (activeTab === "all" || (activeTab === "local" && item.location)) ? (
                            <span className="pi-company-meta-row">
                              {activeTab === "all" ? (
                                <span className={`cal-issue-cat-tag is-${item.issue_category}`}>
                                  {item.issue_category}
                                </span>
                              ) : null}
                              {activeTab === "local" && item.location ? (
                                <span className="pi-company-loc">
                                  {formatDistrictOnly(item.location)}
                                </span>
                              ) : null}
                            </span>
                          ) : null}
                        </div>
                      </td>
                      <td>{item.sector || "Others"}</td>
                      <td className="mono">{renderDateValue(item.opening_date, item.opening_date_ad, "open", item.status)}</td>
                      <td className="mono">{renderDateValue(item.closing_date, item.closing_date_ad, "close", item.status)}</td>
                      <td>{renderStatusBadge(item.status)}</td>
                      <td className="num mono">{renderUnitsValue(item.units)}</td>
                      <td className="num mono pi-rate-val">{formatPrice(item.rate)}</td>
                      <td>{item.issue_manager || "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="dividends-cards pi-mobile-cards">
              {rows.map((item) => (
                <article key={`${item.company_key}-${item.issue_category}-card`} className="div-card">
                  <div className="div-card-head">
                    <div className="sym-cell">
                      {item.symbol ? (
                        <button
                          type="button"
                          className="pi-card-company sebon-company-link"
                          onClick={() => openDetail(item)}
                        >
                          {cleanCompanyName(item.company_name)}
                        </button>
                      ) : (
                        <span className="pi-card-company">
                          {cleanCompanyName(item.company_name)}
                        </span>
                      )}
                      <span className="sym-name">
                        {item.sector || "Others"}
                        {activeTab === "local" && item.location
                          ? ` · ${formatDistrictOnly(item.location)}`
                          : ""}
                      </span>
                    </div>
                    <div className="pi-card-badges">
                      {renderStatusBadge(item.status)}
                      {issueType === "ipo" && activeTab === "all" ? (
                        <span className={`cal-issue-cat-tag is-${item.issue_category} pi-card-cat`}>
                          {item.issue_category}
                        </span>
                      ) : null}
                    </div>
                  </div>

                  <div className="div-card-stats">
                    <div>
                      <span className="div-stat-label">Open</span>
                      <span className="div-stat-val">
                        {renderDateValue(item.opening_date, item.opening_date_ad, "open", item.status)}
                      </span>
                    </div>
                    <div>
                      <span className="div-stat-label">Close</span>
                      <span className="div-stat-val">
                        {renderDateValue(item.closing_date, item.closing_date_ad, "close", item.status)}
                      </span>
                    </div>
                    <div>
                      <span className="div-stat-label">Rate</span>
                      <span className="div-stat-val pi-rate-val">{formatPrice(item.rate)}</span>
                    </div>
                  </div>

                  <div className="div-card-foot">
                    <span>Units: {renderUnitsValue(item.units)}</span>
                    {item.issue_manager ? <span>{item.issue_manager}</span> : null}
                  </div>
                </article>
              ))}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
