import { Fragment, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";

const CRORE = 10_000_000;
const DESKTOP_PAGE_SIZE = 30;
const MOBILE_PAGE_SIZE = 10;

const PRICE_FILTERS = [
  { id: "all", label: "All Prices" },
  { id: "par", label: "Par (Rs. 100)" },
  { id: "premium", label: "Premium (> Rs. 100)" },
  { id: "other", label: "Below Rs. 100" },
];

const SORT_OPTIONS = [
  { id: "default", label: "Default Order" },
  { id: "amount_desc", label: "Issue Capital: High → Low" },
  { id: "amount_asc", label: "Issue Capital: Low → High" },
  { id: "shares_desc", label: "Shares: High → Low" },
  { id: "price_desc", label: "Issue Price: High → Low" },
  { id: "date_desc", label: "Date: Newest First" },
];

function formatNumber(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return Number(val).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function formatCrore(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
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
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const num = Number(val);
  return `Rs. ${Number.isInteger(num) ? num : num.toFixed(2)}`;
}

function formatPercent(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "";
  const num = Number(val);
  const pct = num <= 1 ? num * 100 : num;
  return `${pct.toFixed(2).replace(/\.00$/, "")}%`;
}

function formatUnitsWithPercent(units, pctVal) {
  const formattedUnits = formatNumber(units);
  const pct = formatPercent(pctVal);
  if (formattedUnits === "—") return "—";
  return pct ? `${formattedUnits} (${pct})` : formattedUnits;
}

function matchesPriceFilter(priceVal, filterId) {
  if (filterId === "all") return true;
  const p = Number(priceVal);
  if (!Number.isFinite(p) || p <= 0) return false;
  if (filterId === "par") return Math.abs(p - 100) < 0.01;
  if (filterId === "premium") return p > 100.01;
  if (filterId === "other") return p < 99.99;
  return true;
}

function getPageSize() {
  if (typeof window === "undefined") return DESKTOP_PAGE_SIZE;
  return window.matchMedia("(max-width: 760px)").matches
    ? MOBILE_PAGE_SIZE
    : DESKTOP_PAGE_SIZE;
}

function buildPageList(current, total) {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const pages = [1];
  if (current > 3) pages.push("…");
  const start = Math.max(2, current - 1);
  const end = Math.min(total - 1, current + 1);
  for (let i = start; i <= end; i += 1) pages.push(i);
  if (current < total - 2) pages.push("…");
  pages.push(total);
  return pages;
}

function cleanCompanyName(name) {
  if (!name) return "";
  return String(name)
    .replace(/\s*\([^)]*\)/g, "")
    .replace(/\s*\[[^\]]*\]/g, "")
    .replace(/\s+/g, " ")
    .trim();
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

export function SebonPage({ category = "ipo", feed = "pipeline" }) {
  const navigate = useNavigate();
  const activeCategory = String(category || "ipo").toLowerCase();
  const activeFeed = feed === "approved" ? "approved" : "pipeline";

  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [search, setSearch] = useState("");
  const [stageFilter, setStageFilter] = useState("all");
  const [sectorFilter, setSectorFilter] = useState("all");
  const [priceFilter, setPriceFilter] = useState("all");
  const [sortBy, setSortBy] = useState("default");
  const [currentPage, setCurrentPage] = useState(1);
  const [pageSize, setPageSize] = useState(getPageSize);
  const [expandedKey, setExpandedKey] = useState(null);
  const [showChanges, setShowChanges] = useState(false);
  const [checking, setChecking] = useState(false);
  const [checkMsg, setCheckMsg] = useState("");
  const [checkTone, setCheckTone] = useState("info");
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    const mq = window.matchMedia("(max-width: 760px)");
    const handleChange = () => setPageSize(mq.matches ? MOBILE_PAGE_SIZE : DESKTOP_PAGE_SIZE);
    mq.addEventListener("change", handleChange);
    return () => mq.removeEventListener("change", handleChange);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    setExpandedKey(null);
    setStageFilter("all");
    setSectorFilter("all");
    setPriceFilter("all");
    setSortBy("default");
    setCurrentPage(1);

    fetch(`/api/sebon/${activeCategory}/${activeFeed}`)
      .then(async (res) => {
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(body.message || "Could not load SEBON Pipeline data.");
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
          setError(err.message || "Could not load SEBON Pipeline data.");
          setData(null);
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [activeCategory, activeFeed, reloadTick]);

  const handleCheckUpdates = async () => {
    if (checking) return;
    setChecking(true);
    setCheckMsg("");
    try {
      const res = await fetch(`/api/sebon/${activeCategory}/check-updates`, {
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
        setCheckMsg(body.message || "Could not check SEBON for updates right now.");
        return;
      }
      if (body.synced_any) {
        setCheckTone("success");
        const parts = [];
        if (body.pipeline?.status === "updated") {
          parts.push(`Pipeline (${body.pipeline.row_count})`);
        }
        if (body.approved?.status === "updated") {
          parts.push(`Approved (${body.approved.row_count})`);
        }
        setCheckMsg(`Updated: ${parts.join(", ") || "New SEBON data loaded"}.`);
        setReloadTick((t) => t + 1);
      } else {
        setCheckTone("info");
        setCheckMsg("No new updates.");
      }
    } catch {
      setCheckTone("error");
      setCheckMsg("Network error while checking SEBON for updates.");
    } finally {
      setChecking(false);
    }
  };

  const items = data?.items || [];
  const stages = data?.stages || [];
  const recentChanges = data?.recent_changes || [];

  const sectorOptions = useMemo(() => {
    const set = new Set();
    items.forEach((item) => {
      if (item.sector) set.add(item.sector);
    });
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [items]);

  const stageOptions = useMemo(() => {
    if (activeFeed !== "pipeline") return [];
    const byNum = new Map();
    stages.forEach((s) => {
      if (s?.stage_number !== undefined && s?.stage_number !== null) {
        byNum.set(Number(s.stage_number), s.stage_name || `Stage ${s.stage_number}`);
      }
    });
    items.forEach((item) => {
      if (item.stage_number !== null && item.stage_number !== undefined) {
        const n = Number(item.stage_number);
        if (!byNum.has(n)) {
          byNum.set(n, item.stage_name || `Stage ${n}`);
        }
      }
    });
    return Array.from(byNum.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([num, name]) => ({ num, name }));
  }, [activeFeed, stages, items]);

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = items.filter((item) => {
      if (q) {
        const hay = `${item.company_name || ""} ${item.symbol || ""} ${item.issue_manager || ""} ${item.sector || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (activeFeed === "pipeline" && stageFilter !== "all") {
        if (String(item.stage_number ?? "") !== stageFilter) return false;
      }
      if (sectorFilter !== "all" && (item.sector || "") !== sectorFilter) {
        return false;
      }
      const priceVal = activeFeed === "approved" ? item.rate : item.price;
      if (!matchesPriceFilter(priceVal, priceFilter)) return false;

      return true;
    });

    if (sortBy === "default") return list;

    return [...list].sort((a, b) => {
      const amtA = Number(
        activeFeed === "approved" ? a.public_issue_amount || a.amount_registered || 0 : a.issue_amount || 0
      );
      const amtB = Number(
        activeFeed === "approved" ? b.public_issue_amount || b.amount_registered || 0 : b.issue_amount || 0
      );
      const shA = Number(activeFeed === "approved" ? a.public_issue_size || 0 : a.share_quantity || 0);
      const shB = Number(activeFeed === "approved" ? b.public_issue_size || 0 : b.share_quantity || 0);
      const prA = Number(activeFeed === "approved" ? a.rate || 0 : a.price || 0);
      const prB = Number(activeFeed === "approved" ? b.rate || 0 : b.price || 0);
      const dtA = String(activeFeed === "approved" ? a.approval_date || "" : a.application_date || "");
      const dtB = String(activeFeed === "approved" ? b.approval_date || "" : b.application_date || "");

      if (sortBy === "amount_desc") return amtB - amtA;
      if (sortBy === "amount_asc") return amtA - amtB;
      if (sortBy === "shares_desc") return shB - shA;
      if (sortBy === "price_desc") return prB - prA;
      if (sortBy === "date_desc") return dtB.localeCompare(dtA);
      return 0;
    });
  }, [items, search, activeFeed, stageFilter, sectorFilter, priceFilter, sortBy]);

  const totalPages = Math.max(1, Math.ceil(filteredItems.length / pageSize));
  const safePage = Math.min(currentPage, totalPages);
  const pagedItems = useMemo(() => {
    const start = (safePage - 1) * pageSize;
    return filteredItems.slice(start, start + pageSize);
  }, [filteredItems, safePage, pageSize]);

  useEffect(() => {
    setCurrentPage(1);
    setExpandedKey(null);
  }, [search, stageFilter, sectorFilter, priceFilter, sortBy, pageSize]);

  const stats = useMemo(() => {
    let totalUnits = 0;
    let totalAmount = 0;
    filteredItems.forEach((item) => {
      totalUnits += Number(
        activeFeed === "approved" ? item.public_issue_size || 0 : item.share_quantity || 0
      );
      totalAmount += Number(
        activeFeed === "approved"
          ? item.public_issue_amount || item.amount_registered || 0
          : item.issue_amount || 0
      );
    });
    return {
      count: filteredItems.length,
      totalUnits,
      totalAmount,
    };
  }, [filteredItems, activeFeed]);

  const stageCounts = useMemo(() => {
    const map = {};
    items.forEach((item) => {
      if (item.stage_number !== null && item.stage_number !== undefined) {
        const key = String(item.stage_number);
        map[key] = (map[key] || 0) + 1;
      }
    });
    return map;
  }, [items]);

  const hasActiveFilters =
    search.trim() !== "" ||
    stageFilter !== "all" ||
    sectorFilter !== "all" ||
    priceFilter !== "all" ||
    sortBy !== "default";

  const clearFilters = () => {
    setSearch("");
    setStageFilter("all");
    setSectorFilter("all");
    setPriceFilter("all");
    setSortBy("default");
    setCurrentPage(1);
  };

  return (
    <section id="page-sebon" className="page-section sebon-page" aria-label="SEBON Pipeline">
      <div className="panel sebon-header-panel">
        <div className="sebon-header-top">
          <div>
            <span className="home-eyebrow">SEBON Primary Market</span>
            <h2 className="sebon-title">SEBON {activeCategory.toUpperCase()} {activeFeed === "approved" ? "Approved" : "Pipeline"}</h2>
            <p className="sebon-sub">
              {data?.as_on ? `As on ${data.as_on}` : ""}
              {data?.as_on && data?.fiscal_year ? " · " : ""}
              {data?.fiscal_year ? `FY ${data.fiscal_year}` : ""}
              {!data?.as_on && data?.source_published_date
                ? `Published ${data.source_published_date}`
                : ""}
              {data?.last_checked_at
                ? ` · Last checked ${new Date(data.last_checked_at).toLocaleDateString()}`
                : ""}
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

            <div className="sebon-category-row" aria-label="Issue categories">
              <button
                type="button"
                className={`sebon-pill ${activeCategory === "ipo" ? "active" : ""}`}
                onClick={() => navigate(`/sebon/ipo/${activeFeed}`)}
              >
                IPO
              </button>
              <button type="button" className="sebon-pill disabled" disabled title="Coming soon">
                FPO
              </button>
              <button type="button" className="sebon-pill disabled" disabled title="Coming soon">
                Right
              </button>
            </div>
          </div>
        </div>

        {checkMsg && (
          <div className={`sebon-check-msg ${checkTone}`} role="status">
            {checkMsg}
          </div>
        )}

        <div className="sebon-feed-tabs" role="tablist" aria-label="SEBON IPO Views">
          <button
            type="button"
            role="tab"
            aria-selected={activeFeed === "pipeline"}
            className={`sebon-tab ${activeFeed === "pipeline" ? "active" : ""}`}
            onClick={() => navigate(`/sebon/${activeCategory}/pipeline`)}
          >
            Pipeline
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeFeed === "approved"}
            className={`sebon-tab ${activeFeed === "approved" ? "active" : ""}`}
            onClick={() => navigate(`/sebon/${activeCategory}/approved`)}
          >
            Approved
          </button>
        </div>
      </div>

      {/* Summary Cards (Pipeline only) */}
      {activeFeed === "pipeline" && (
        <div className="sebon-stats-grid">
          <div className="panel sebon-stat-card">
            <span className="sebon-stat-label">Companies in Pipeline</span>
            <strong className="sebon-stat-value">{formatNumber(stats.count)}</strong>
          </div>
          <div className="panel sebon-stat-card">
            <span className="sebon-stat-label">Total Units</span>
            <strong className="sebon-stat-value">{formatNumber(stats.totalUnits)}</strong>
          </div>
          <div className="panel sebon-stat-card">
            <span className="sebon-stat-label">Total Issue Capital</span>
            <strong className="sebon-stat-value">{formatCrore(stats.totalAmount)}</strong>
          </div>
          <div className="panel sebon-stat-card">
            <span className="sebon-stat-label">Recent Updates</span>
            <button
              type="button"
              className="sebon-changes-toggle"
              onClick={() => setShowChanges((v) => !v)}
              disabled={recentChanges.length === 0}
            >
              {recentChanges.length > 0
                ? `${recentChanges.length} change${recentChanges.length === 1 ? "" : "s"} ${showChanges ? "▲" : "▼"}`
                : "None yet"}
            </button>
          </div>
        </div>
      )}

      {showChanges && recentChanges.length > 0 && (
        <div className="panel sebon-changes-panel">
          <h3 className="sebon-section-heading">Recent Updates</h3>
          <div className="sebon-changes-list">
            {recentChanges.slice(0, 12).map((ch, idx) => {
              const badge = getChangeBadge(ch.change_type);
              return (
                <div key={`${ch.symbol}-${ch.change_type}-${idx}`} className="sebon-change-row">
                  <span className={`sebon-change-badge ${badge.cls}`}>{badge.label}</span>
                  <span className="sebon-change-company">
                    {cleanCompanyName(ch.company_name)}
                  </span>
                  {ch.change_type === "stage_moved" ? (
                    <span className="sebon-change-detail">
                      Stage {ch.old_stage_number} → Stage {ch.new_stage_number}
                      {ch.new_stage_name ? ` (${ch.new_stage_name})` : ""}
                    </span>
                  ) : null}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Stage Filter Chips (Pipeline only) */}
      {activeFeed === "pipeline" && stageOptions.length > 0 && (
        <div className="panel sebon-stage-bar" aria-label="Filter by stage">
          <button
            type="button"
            className={`sebon-stage-chip ${stageFilter === "all" ? "active" : ""}`}
            onClick={() => setStageFilter("all")}
          >
            <span>All Stages</span>
            <span className="sebon-stage-count">{items.length}</span>
          </button>
          {stageOptions.map((st) => {
            const key = String(st.num);
            const count = stageCounts[key] || 0;
            return (
              <button
                key={key}
                type="button"
                className={`sebon-stage-chip ${getStageTone(st.num)} ${stageFilter === key ? "active" : ""}`}
                onClick={() => setStageFilter(stageFilter === key ? "all" : key)}
              >
                <span>S{st.num}: {st.name}</span>
                <span className="sebon-stage-count">{count}</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Filter Toolbar */}
      <div className="panel sebon-filters-panel">
        <input
          type="search"
          className="sebon-input"
          placeholder="Search company, sector, or issue manager..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          aria-label="Search SEBON issues"
        />

        <select
          className="sebon-select"
          value={sectorFilter}
          onChange={(e) => setSectorFilter(e.target.value)}
          aria-label="Filter by sector"
        >
          <option value="all">All Sectors</option>
          {sectorOptions.map((sec) => (
            <option key={sec} value={sec}>
              {sec}
            </option>
          ))}
        </select>

        <select
          className="sebon-select"
          value={priceFilter}
          onChange={(e) => setPriceFilter(e.target.value)}
          aria-label="Filter by issue price"
        >
          {PRICE_FILTERS.map((opt) => (
            <option key={opt.id} value={opt.id}>
              {opt.label}
            </option>
          ))}
        </select>

        <select
          className="sebon-select"
          value={sortBy}
          onChange={(e) => setSortBy(e.target.value)}
          aria-label="Sort issues"
        >
          {SORT_OPTIONS.map((opt) => (
            <option key={opt.id} value={opt.id}>
              {opt.label}
            </option>
          ))}
        </select>

        {hasActiveFilters && (
          <button type="button" className="btn-secondary sebon-reset-btn" onClick={clearFilters}>
            Reset
          </button>
        )}
      </div>

      {/* Data Table (Desktop) + Card List (Mobile) */}
      <div className="panel sebon-table-panel">
        {loading ? (
          <div className="sebon-state-box">Loading SEBON {activeFeed} data...</div>
        ) : error ? (
          <div className="sebon-state-box sebon-error">{error}</div>
        ) : filteredItems.length === 0 ? (
          <div className="sebon-state-box">
            {items.length === 0
              ? `No ${activeCategory.toUpperCase()} ${activeFeed} records saved yet. Run /api/sebon/cron to fetch the latest SEBON PDF.`
              : "No companies match your current filters."}
          </div>
        ) : (
          <>
            <div className="sebon-table-wrap">
              {activeFeed === "pipeline" ? (
                <table className="sebon-table">
                  <thead>
                    <tr>
                      <th>Company</th>
                      <th>Sector</th>
                      <th>Stage</th>
                      <th className="num">Units</th>
                      <th className="num">Price</th>
                      <th>Issue Manager</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pagedItems.map((item) => {
                      const isOpen = expandedKey === item.company_key;
                      const hasExtra = Boolean(
                        item.comment_date ||
                          item.reply_date ||
                          item.net_worth_per_share ||
                          item.cod ||
                          item.remarks ||
                          item.circular_notes
                      );
                      return (
                        <Fragment key={item.company_key}>
                          <tr
                            className={`sebon-row ${hasExtra ? "clickable" : ""} ${isOpen ? "expanded" : ""}`}
                            onClick={() =>
                              hasExtra && setExpandedKey(isOpen ? null : item.company_key)
                            }
                          >
                            <td>
                              <div className="sebon-company-cell">
                                <span className="sebon-company-name">
                                  {cleanCompanyName(item.company_name)}
                                </span>
                              </div>
                            </td>
                            <td>{item.sector || "Others"}</td>
                            <td>
                              {item.stage_number ? (
                                <span className={`sebon-stage-badge ${getStageTone(item.stage_number)}`}>
                                  S{item.stage_number}
                                </span>
                              ) : (
                                "—"
                              )}
                            </td>
                            <td className="num mono">{formatNumber(item.share_quantity)}</td>
                            <td className="num mono">{formatPrice(item.price)}</td>
                            <td>{item.issue_manager || "—"}</td>
                          </tr>
                          {isOpen && (
                            <tr key={`${item.company_key}-detail`} className="sebon-detail-row">
                              <td colSpan={6}>
                                <div className="sebon-detail-grid">
                                  <div>
                                    <span className="sebon-detail-label">Stage</span>
                                    <span>
                                      {item.stage_number
                                        ? `Stage ${item.stage_number}: ${item.stage_name}`
                                        : "—"}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="sebon-detail-label">Issue Type</span>
                                    <span>{item.issue_type || "—"}</span>
                                  </div>
                                  <div>
                                    <span className="sebon-detail-label">Comment Date</span>
                                    <span className="mono">{item.comment_date || "—"}</span>
                                  </div>
                                  <div>
                                    <span className="sebon-detail-label">Reply Date</span>
                                    <span className="mono">{item.reply_date || "—"}</span>
                                  </div>
                                  <div>
                                    <span className="sebon-detail-label">Net Worth / Share</span>
                                    <span className="mono">
                                      {item.net_worth_per_share
                                        ? `Rs. ${item.net_worth_per_share}`
                                        : "—"}
                                    </span>
                                  </div>
                                  <div>
                                    <span className="sebon-detail-label">COD</span>
                                    <span className="mono">{item.cod || "—"}</span>
                                  </div>
                                  {item.remarks && (
                                    <div className="sebon-detail-wide">
                                      <span className="sebon-detail-label">Remarks</span>
                                      <span>{item.remarks}</span>
                                    </div>
                                  )}
                                  {item.circular_notes && (
                                    <div className="sebon-detail-wide">
                                      <span className="sebon-detail-label">Notes</span>
                                      <span>{item.circular_notes}</span>
                                    </div>
                                  )}
                                </div>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      );
                    })}
                  </tbody>
                </table>
              ) : (
                <table className="sebon-table">
                  <thead>
                    <tr>
                      <th>Company</th>
                      <th>Sector</th>
                      <th className="num">Public Units</th>
                      <th className="num">Rate</th>
                      <th>Issue Manager</th>
                      <th>Approved</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pagedItems.map((item) => {
                      const canOpen = Boolean(item.symbol);
                      const openDetail = () => {
                        if (canOpen) {
                          navigate(`/public-issues/${encodeURIComponent(item.symbol)}`);
                        }
                      };
                      return (
                        <tr
                          key={item.company_key}
                          className={`sebon-row ${canOpen ? "clickable" : ""}`}
                          onClick={openDetail}
                        >
                          <td>
                            <div className="sebon-company-cell">
                              <span className="sebon-company-name">
                                {cleanCompanyName(item.company_name)}
                              </span>
                            </div>
                          </td>
                          <td>{item.sector || "Others"}</td>
                          <td className="num mono">
                            {formatUnitsWithPercent(
                              item.public_issue_size,
                              item.public_issue_percent
                            )}
                          </td>
                          <td className="num mono">{formatPrice(item.rate)}</td>
                          <td>{item.issue_manager || "—"}</td>
                          <td className="mono">{item.approval_date || "—"}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>

            <div className="sebon-mobile-list">
              {pagedItems.map((item) => {
                const isOpen = expandedKey === item.company_key;
                const hasExtra =
                  activeFeed === "pipeline" &&
                  Boolean(
                    item.comment_date ||
                      item.reply_date ||
                      item.net_worth_per_share ||
                      item.cod ||
                      item.remarks ||
                      item.circular_notes
                  );

                const canOpenApproved = activeFeed === "approved" && Boolean(item.symbol);

                return (
                  <article
                    key={`${item.company_key}-card`}
                    className={`sebon-card ${hasExtra || canOpenApproved ? "clickable" : ""} ${isOpen ? "expanded" : ""}`}
                    onClick={() => {
                      if (canOpenApproved) {
                        navigate(`/public-issues/${encodeURIComponent(item.symbol)}`);
                      } else if (hasExtra) {
                        setExpandedKey(isOpen ? null : item.company_key);
                      }
                    }}
                  >
                    <div className="sebon-card-head">
                      <h3 className="sebon-card-name">
                        {cleanCompanyName(item.company_name)}
                      </h3>
                      {activeFeed === "pipeline" ? (
                        item.stage_number ? (
                          <span className={`sebon-stage-badge ${getStageTone(item.stage_number)}`}>
                            S{item.stage_number}
                          </span>
                        ) : null
                      ) : (
                        <span className="sebon-card-date mono">
                          {item.approval_date || "—"}
                        </span>
                      )}
                    </div>

                    <div className="sebon-card-meta">
                      <span>{item.sector || "Others"}</span>
                      {item.issue_manager && (
                        <>
                          <span className="sebon-dot">•</span>
                          <span>{item.issue_manager}</span>
                        </>
                      )}
                    </div>

                    <div className="sebon-card-metrics two-col">
                      <div>
                        <span className="sebon-metric-label">
                          {activeFeed === "approved" ? "Public Units" : "Units"}
                        </span>
                        <span className="sebon-metric-val mono">
                          {activeFeed === "approved"
                            ? formatUnitsWithPercent(
                                item.public_issue_size,
                                item.public_issue_percent
                              )
                            : formatNumber(item.share_quantity)}
                        </span>
                      </div>
                      <div>
                        <span className="sebon-metric-label">
                          {activeFeed === "approved" ? "Rate" : "Price"}
                        </span>
                        <span className="sebon-metric-val mono">
                          {formatPrice(activeFeed === "approved" ? item.rate : item.price)}
                        </span>
                      </div>
                    </div>

                    {activeFeed === "pipeline" && hasExtra && (
                      <div className="sebon-card-foot">
                        <span className="sebon-card-toggle">
                          {isOpen ? "Hide details ▲" : "Details ▼"}
                        </span>
                      </div>
                    )}

                    {isOpen && activeFeed === "pipeline" && (
                      <div className="sebon-card-details">
                        <div>
                          <span className="sebon-detail-label">Stage</span>
                          <span>
                            {item.stage_number
                              ? `Stage ${item.stage_number}: ${item.stage_name}`
                              : "—"}
                          </span>
                        </div>
                        <div>
                          <span className="sebon-detail-label">Issue Type</span>
                          <span>{item.issue_type || "—"}</span>
                        </div>
                        <div>
                          <span className="sebon-detail-label">Comment Date</span>
                          <span className="mono">{item.comment_date || "—"}</span>
                        </div>
                        <div>
                          <span className="sebon-detail-label">Reply Date</span>
                          <span className="mono">{item.reply_date || "—"}</span>
                        </div>
                        <div>
                          <span className="sebon-detail-label">Net Worth / Share</span>
                          <span className="mono">
                            {item.net_worth_per_share
                              ? `Rs. ${item.net_worth_per_share}`
                              : "—"}
                          </span>
                        </div>
                        <div>
                          <span className="sebon-detail-label">COD</span>
                          <span className="mono">{item.cod || "—"}</span>
                        </div>
                        {item.remarks && (
                          <div className="sebon-detail-wide">
                            <span className="sebon-detail-label">Remarks</span>
                            <span>{item.remarks}</span>
                          </div>
                        )}
                        {item.circular_notes && (
                          <div className="sebon-detail-wide">
                            <span className="sebon-detail-label">Notes</span>
                            <span>{item.circular_notes}</span>
                          </div>
                        )}
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
            <div className="dividends-pagination sebon-pagination">
              <span className="page-summary">
                Showing {Math.min((safePage - 1) * pageSize + 1, filteredItems.length)}–
                {Math.min(safePage * pageSize, filteredItems.length)} of {filteredItems.length}
              </span>
              {totalPages > 1 && (
                <div className="page-controls" role="navigation" aria-label="SEBON list pages">
                  <button
                    type="button"
                    className="page-btn"
                    disabled={safePage <= 1}
                    onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                  >
                    Prev
                  </button>
                  {buildPageList(safePage, totalPages).map((entry, idx) =>
                    entry === "…" ? (
                      <span key={`e-${idx}`} className="page-ellipsis" aria-hidden="true">
                        …
                      </span>
                    ) : (
                      <button
                        key={entry}
                        type="button"
                        className={`page-btn${entry === safePage ? " active" : ""}`}
                        aria-current={entry === safePage ? "page" : undefined}
                        onClick={() => setCurrentPage(entry)}
                      >
                        {entry}
                      </button>
                    )
                  )}
                  <button
                    type="button"
                    className="page-btn"
                    disabled={safePage >= totalPages}
                    onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                  >
                    Next
                  </button>
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
