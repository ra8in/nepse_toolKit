import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";

const CATEGORY_TABS = [
  { id: "general", label: "General" },
  { id: "foreign", label: "Foreign" },
  { id: "local", label: "Local" },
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

function formatDistrictOnly(location) {
  if (!location) return "—";
  const text = String(location).trim();
  const distMatch = text.match(/^(.*?District)\b/i);
  if (distMatch) return distMatch[1].trim();
  return text.split(",")[0].trim() || "—";
}

function formatNumber(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return Number(val).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function formatPrice(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const num = Number(val);
  return `Rs. ${Number.isInteger(num) ? num : num.toFixed(2)}`;
}

function renderDateValue(bsVal, adVal) {
  if (!bsVal) {
    return <span className="pi-not-announced">Not announced</span>;
  }
  return (
    <span className="pi-date-stack">
      <span className="pi-date-bs">{bsVal}</span>
      {adVal ? <span className="pi-date-ad">{adVal} AD</span> : null}
    </span>
  );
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
  const [activeTab, setActiveTab] = useState("general");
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

    fetch("/api/public-issues?issue_type=ipo")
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
  }, [reloadTick]);

  const handleCheckUpdates = async () => {
    if (checking) return;
    setChecking(true);
    setCheckMsg("");
    try {
      const res = await fetch("/api/public-issues/check-updates?issue_type=ipo", {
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
        setCheckMsg("Updated IPO opening dates.");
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
    const list = data?.categories?.[activeTab] || [];
    const q = search.trim().toLowerCase();
    if (!q) return list;
    return list.filter((item) => {
      const hay = `${item.company_name || ""} ${item.sector || ""} ${item.issue_manager || ""} ${item.location || ""}`.toLowerCase();
      return hay.includes(q);
    });
  }, [data, activeTab, search]);

  const openDetail = (item) => {
    if (item.symbol) {
      navigate(`/public-issues/${encodeURIComponent(item.symbol)}`);
    }
  };

  return (
    <section id="page-public-issues" className="page-section sebon-page" aria-label="Public Issues">
      <div className="panel sebon-header-panel">
        <div className="sebon-header-top">
          <div>
            <span className="home-eyebrow">Primary Market</span>
            <h2 className="sebon-title">Public Issue</h2>
            <p className="sebon-sub">
              Upcoming and announced IPO opening dates by investor category.
            </p>
          </div>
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
        </div>

        {checkMsg && (
          <div className={`sebon-check-msg ${checkTone}`} role="status">
            {checkMsg}
          </div>
        )}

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
      </div>

      <div className="panel pi-search-panel">
        <input
          type="search"
          className="sebon-input"
          placeholder={
            activeTab === "local"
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
                    <tr
                      key={`${item.company_key}-${activeTab}`}
                      className={`sebon-row ${item.symbol ? "clickable" : ""}`}
                      onClick={() => openDetail(item)}
                    >
                      <td>
                        <div className="sebon-company-cell">
                          <span className="sebon-company-name">
                            {cleanCompanyName(item.company_name)}
                          </span>
                          {activeTab === "local" && item.location ? (
                            <span className="pi-company-loc">
                              {formatDistrictOnly(item.location)}
                            </span>
                          ) : null}
                        </div>
                      </td>
                      <td>{item.sector || "Others"}</td>
                      <td className="mono">{renderDateValue(item.opening_date, item.opening_date_ad)}</td>
                      <td className="mono">{renderDateValue(item.closing_date, item.closing_date_ad)}</td>
                      <td>{renderStatusBadge(item.status)}</td>
                      <td className="num mono">{formatNumber(item.units)}</td>
                      <td className="num mono">{formatPrice(item.rate)}</td>
                      <td>{item.issue_manager || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="sebon-mobile-list">
              {rows.map((item) => (
                <article
                  key={`${item.company_key}-${activeTab}-card`}
                  className={`sebon-card ${item.symbol ? "clickable" : ""}`}
                  onClick={() => openDetail(item)}
                >
                  <div className="sebon-card-head">
                    <h3 className="sebon-card-name">
                      {cleanCompanyName(item.company_name)}
                    </h3>
                    {renderStatusBadge(item.status)}
                  </div>

                  <div className="sebon-card-meta">
                    <span>{item.sector || "Others"}</span>
                    <span className="sebon-dot">•</span>
                    <span className="mono">{formatPrice(item.rate)}</span>
                    {item.issue_manager && (
                      <>
                        <span className="sebon-dot">•</span>
                        <span>{item.issue_manager}</span>
                      </>
                    )}
                  </div>

                  <div className="sebon-card-metrics two-col">
                    <div>
                      <span className="sebon-metric-label">Opening Date</span>
                      <span className="sebon-metric-val mono">
                        {renderDateValue(item.opening_date, item.opening_date_ad)}
                      </span>
                    </div>
                    <div>
                      <span className="sebon-metric-label">Closing Date</span>
                      <span className="sebon-metric-val mono">
                        {renderDateValue(item.closing_date, item.closing_date_ad)}
                      </span>
                    </div>
                  </div>

                  {(item.units || (activeTab === "local" && item.location)) && (
                    <div className="sebon-card-foot">
                      {item.units ? (
                        <span className="mono">Units: {formatNumber(item.units)}</span>
                      ) : (
                        <span />
                      )}
                      {activeTab === "local" && item.location ? (
                        <span>{formatDistrictOnly(item.location)}</span>
                      ) : null}
                    </div>
                  )}
                </article>
              ))}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
