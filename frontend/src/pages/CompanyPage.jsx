import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

function useSavedAnnouncements() {
  const [result, setResult] = useState({
    items: [],
    loading: true,
    error: "",
    lastUpdated: null,
  });

  useEffect(() => {
    const controller = new AbortController();

    fetch("/api/dividends", { signal: controller.signal })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error("Company history is temporarily unavailable. Please try again later.");
        }
        return data;
      })
      .then((data) => {
        setResult({
          items: Array.isArray(data.items) ? data.items : [],
          loading: false,
          error: "",
          lastUpdated: data.last_updated || null,
        });
      })
      .catch((error) => {
        if (error.name === "AbortError") return;
        setResult({
          items: [],
          loading: false,
          error: "Company history is temporarily unavailable. Please try again later.",
          lastUpdated: null,
        });
      });

    return () => controller.abort();
  }, []);

  return result;
}

function eventTime(item) {
  const date = item.announcement_date || item.book_close_date || "";
  const time = item.announcement_time || "00:00";
  const parsed = Date.parse(`${date}T${time}`);
  return Number.isFinite(parsed) ? parsed : 0;
}

function formatNepaliNumber(value, decimals = 2) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "0.00";
  const sign = num < 0 ? "-" : "";
  const absFixed = Math.abs(num).toFixed(decimals);
  const [intPart, decPart] = absFixed.split(".");

  if (intPart.length <= 3) {
    return `${sign}${intPart}${decimals > 0 ? "." + decPart : ""}`;
  }

  const lastThree = intPart.slice(-3);
  const remaining = intPart.slice(0, -3);
  const grouped = remaining.replace(/\B(?=(\d{2})+(?!\d))/g, ",");
  return `${sign}${grouped},${lastThree}${decimals > 0 ? "." + decPart : ""}`;
}

function formatPrice(value) {
  const price = Number(value);
  if (!Number.isFinite(price) || price <= 0) return "—";
  return `Rs ${formatNepaliNumber(price, 2)}`;
}

function formatDividendPct(value) {
  const num = Number(value);
  if (!Number.isFinite(num) || num <= 0) return "-";
  return `${num.toFixed(2)}%`;
}

function formatCashDisplay(item) {
  const num = Number(item.cash_percent);
  if (!Number.isFinite(num) || num <= 0) return "-";
  if (item.cash_is_per_share) {
    return `Rs ${formatNepaliNumber(num, 2)}/sh`;
  }
  return `${num.toFixed(2)}%`;
}

function formatTotalDividend(item) {
  const bonus = Number(item.bonus_percent) || 0;
  const cash = Number(item.cash_percent) || 0;
  if (item.cash_is_per_share && cash > 0) {
    if (bonus > 0) {
      return `${bonus.toFixed(2)}% + Rs ${formatNepaliNumber(cash, 2)}/sh`;
    }
    return `Rs ${formatNepaliNumber(cash, 2)}/sh`;
  }
  const total = (bonus > 0 ? bonus : 0) + (cash > 0 ? cash : 0);
  if (!Number.isFinite(total) || total <= 0) return "-";
  return `${total.toFixed(2)}%`;
}

function formatFyShort(fy) {
  if (!fy) return "";
  const cleaned = String(fy).trim().replace(/-/g, "/");
  const match = cleaned.match(/^(\d{4})\/(\d{4})$/);
  if (match) return `FY ${match[1]}/${match[2].slice(-2)}`;
  return `FY ${cleaned}`;
}

function getNepalTodayYmd() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kathmandu",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const map = {};
  for (const part of parts) map[part.type] = part.value;
  return `${map.year}-${map.month}-${map.day}`;
}

function daysUntilYmd(ymd) {
  if (!ymd) return null;
  const today = getNepalTodayYmd();
  const targetMs = Date.parse(`${ymd}T00:00:00Z`);
  const todayMs = Date.parse(`${today}T00:00:00Z`);
  if (Number.isNaN(targetMs) || Number.isNaN(todayMs)) return null;
  return Math.round((targetMs - todayMs) / 86400000);
}

function LastDayBadge({ lastDayYmd }) {
  const diff = daysUntilYmd(lastDayYmd);
  if (diff === null) return null;
  if (diff === 0) return <span className="status-tag today">TODAY</span>;
  if (diff === 1) return <span className="status-tag soon">Tomorrow</span>;
  if (diff > 1 && diff <= 14) return <span className="status-tag soon">in {diff}d</span>;
  if (diff > 14) return <span className="status-tag">in {diff}d</span>;
  return null;
}

function statusTagClass(status) {
  if (status === "approved") return "approved";
  if (status === "agm_notice") return "agm";
  return "";
}

function LoadingOrError({ loading, error }) {
  if (loading) return <div className="company-state" role="status">Loading saved company history…</div>;
  if (error) return <div className="banner-error company-error" role="alert">{error}</div>;
  return null;
}

function summarizeAction(item) {
  if (Number(item.right_percent) > 0 && (Number(item.bonus_percent) > 0 || Number(item.cash_percent) > 0)) {
    return "Dividend + right share";
  }
  if (Number(item.right_percent) > 0) return "Right share";
  if (Number(item.bonus_percent) > 0 && Number(item.cash_percent) > 0) return "Bonus + cash dividend";
  if (Number(item.bonus_percent) > 0) return "Bonus dividend";
  if (Number(item.cash_percent) > 0) return "Cash dividend";
  return "Corporate action";
}

function companyHistory(items) {
  return [...items].sort((left, right) => {
    const fiscalYearOrder = String(right.fiscal_year || "").localeCompare(String(left.fiscal_year || ""));
    return fiscalYearOrder || eventTime(right) - eventTime(left);
  });
}

function formatAnnouncedText(item) {
  if (!item?.announcement_date) return "—";
  return item.announcement_time
    ? `${item.announcement_date} ${item.announcement_time}`
    : item.announcement_date;
}

function CashCell({ item, kind }) {
  const bonus = Number(item.bonus_percent) || 0;
  const cash = Number(item.cash_percent) || 0;
  if (item.cash_is_per_share && cash > 0) {
    if (kind === "cash" || (kind === "total" && bonus <= 0)) {
      return (
        <div className="date-stack">
          <span className="per-share-num">Rs {formatNepaliNumber(cash, 2)}</span>
          <span className="date-sub">per share</span>
        </div>
      );
    }
  }
  return kind === "cash" ? formatCashDisplay(item) : formatTotalDividend(item);
}

function resolveFaceValue(value) {
  const num = Number(value);
  return Number.isFinite(num) && num > 0 ? num : 100;
}

function formatFaceValueLabel(value) {
  const num = Number(value);
  if (!Number.isFinite(num) || num <= 0) return "";
  return Number.isInteger(num) ? `Rs ${num}` : `Rs ${num.toFixed(2)}`;
}

function resolveDividendCashPercent(item, faceValue) {
  const cash = Number(item?.cash_percent) || 0;
  if (item?.cash_is_per_share && cash > 0) {
    return Number(((cash * 100) / resolveFaceValue(faceValue)).toFixed(4));
  }
  return cash;
}

function RowMenu({ menuState, onClose }) {
  const menuRef = useRef(null);
  const [coords, setCoords] = useState({ left: 0, top: 0, ready: false });

  useLayoutEffect(() => {
    if (!menuState) {
      setCoords({ left: 0, top: 0, ready: false });
      return;
    }
    const rect = menuState.trigger?.getBoundingClientRect();
    const menuEl = menuRef.current;
    if (!rect || !menuEl) return;
    const menuW = menuEl.offsetWidth || 210;
    const menuH = menuEl.offsetHeight || 140;
    const left = Math.max(12, Math.min(rect.right - menuW, window.innerWidth - menuW - 12));
    const fitsBelow = rect.bottom + 6 + menuH <= window.innerHeight - 12;
    const top = fitsBelow ? rect.bottom + 6 : Math.max(12, rect.top - menuH - 6);
    setCoords({ left, top, ready: true });
  }, [menuState]);

  useEffect(() => {
    if (!menuState) return;
    const handleDocClick = (event) => {
      if (menuRef.current?.contains(event.target)) return;
      if (event.target.closest?.("[data-company-row-menu]")) return;
      onClose();
    };
    const handleKeyDown = (event) => {
      if (event.key === "Escape") onClose();
    };
    const handleViewportChange = () => onClose();

    document.addEventListener("click", handleDocClick);
    document.addEventListener("keydown", handleKeyDown);
    window.addEventListener("scroll", handleViewportChange, { passive: true, capture: true });
    window.addEventListener("resize", handleViewportChange, { passive: true });
    return () => {
      document.removeEventListener("click", handleDocClick);
      document.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("scroll", handleViewportChange, true);
      window.removeEventListener("resize", handleViewportChange);
    };
  }, [menuState, onClose]);

  if (!menuState) return null;

  const { item } = menuState;
  const bonus = Number(item.bonus_percent) || 0;
  const faceValue = resolveFaceValue(item.face_value);
  const cash = resolveDividendCashPercent(item, faceValue);
  const right = Number(item.right_percent) || 0;
  const ltp = Number(item.ltp) || 0;
  const fyShort = formatFyShort(item.fiscal_year);
  const headText = fyShort ? `${item.symbol} - ${fyShort}` : String(item.symbol || "");

  return (
    <div
      ref={menuRef}
      className="row-menu"
      role="menu"
      style={{
        left: `${coords.left}px`,
        top: `${coords.top}px`,
        visibility: coords.ready ? "visible" : "hidden",
      }}
    >
      <div className="row-menu-head">{headText}</div>
      {(bonus > 0 || cash > 0 || right <= 0) && (
        <Link
          className="row-menu-item primary"
          role="menuitem"
          to={`/calculator/dividend?bonus=${encodeURIComponent(bonus)}&cash=${encodeURIComponent(cash)}&ltp=${encodeURIComponent(ltp)}&face_value=${encodeURIComponent(faceValue)}`}
          onClick={onClose}
        >
          <span>Calculate Dividend</span>
        </Link>
      )}
      {bonus > 0 && (
        <Link
          className="row-menu-item"
          role="menuitem"
          to={`/calculator/adjustment?type=bonus&percent=${encodeURIComponent(bonus)}&ltp=${encodeURIComponent(ltp)}&paid_up=${encodeURIComponent(faceValue)}`}
          onClick={onClose}
        >
          <span>Adjust Bonus Price</span>
          <span className="menu-pct">{bonus.toFixed(2)}%</span>
        </Link>
      )}
      {right > 0 && (
        <Link
          className={`row-menu-item${bonus <= 0 && cash <= 0 ? " primary" : ""}`}
          role="menuitem"
          to={`/calculator/adjustment?type=right&percent=${encodeURIComponent(right)}&ltp=${encodeURIComponent(ltp)}&paid_up=${encodeURIComponent(faceValue)}`}
          onClick={onClose}
        >
          <span>Adjust Right Price</span>
          <span className="menu-pct">{right.toFixed(2)}%</span>
        </Link>
      )}
    </div>
  );
}

export function CompanyPage({ symbol }) {
  const normalizedSymbol = String(symbol || "").toUpperCase();
  const { items, loading, error, lastUpdated } = useSavedAnnouncements();
  const [filterType, setFilterType] = useState("all");
  const [openMenu, setOpenMenu] = useState(null);

  const records = useMemo(
    () => items.filter((item) => String(item.symbol || "").toUpperCase() === normalizedSymbol),
    [items, normalizedSymbol]
  );
  const history = useMemo(() => companyHistory(records), [records]);
  const hasDividends = useMemo(
    () => history.some((item) => Number(item.bonus_percent) > 0 || Number(item.cash_percent) > 0),
    [history]
  );
  const hasRights = useMemo(
    () => history.some((item) => Number(item.right_percent) > 0),
    [history]
  );
  const visibleHistory = useMemo(() => {
    if (filterType === "dividends") {
      return history.filter((item) => Number(item.bonus_percent) > 0 || Number(item.cash_percent) > 0);
    }
    if (filterType === "right") {
      return history.filter((item) => Number(item.right_percent) > 0);
    }
    return history;
  }, [history, filterType]);

  const latest = useMemo(
    () => [...records].sort((left, right) => eventTime(right) - eventTime(left))[0],
    [records]
  );
  const companyFaceValue = useMemo(
    () => records.map((item) => Number(item.face_value)).find((v) => Number.isFinite(v) && v > 0) || null,
    [records]
  );
  const name = records.find((item) => item.company_name)?.company_name || normalizedSymbol;

  useEffect(() => {
    setFilterType("all");
    setOpenMenu(null);
  }, [normalizedSymbol]);

  const closeMenu = useCallback(() => setOpenMenu(null), []);

  const toggleMenu = (key, item, event) => {
    event.stopPropagation();
    const trigger = event.currentTarget;
    setOpenMenu((prev) => (prev && prev.key === key ? null : { key, item, trigger }));
  };

  return (
    <section className="page-section company-page" aria-label={`${name} company profile`}>
      <div className="panel company-profile">
        <div className="company-top-nav">
          <Link className="company-back-link" to="/announcements">← Announcements</Link>
          <Link className="btn-secondary company-all-announcements" to="/announcements">
            All announcements
          </Link>
        </div>

        <LoadingOrError loading={loading} error={error} />

        {!loading && !error && records.length === 0 && (
          <div className="company-state" role="status">
            No saved corporate-action history was found for {normalizedSymbol}.
          </div>
        )}

        {!loading && !error && records.length > 0 && (
          <>
            <div className="company-hero">
              <div className="company-heading-copy">
                <div className="company-badge-row">
                  <span className="company-ticker-badge">{normalizedSymbol}</span>
                  <span className="home-eyebrow">Company profile</span>
                  {companyFaceValue && (
                    <span className="fy-pill">Face {formatFaceValueLabel(companyFaceValue)}</span>
                  )}
                  {latest?.status && (
                    <span className={`status-tag ${statusTagClass(latest.status)}`}>
                      {latest.status_label || latest.status}
                    </span>
                  )}
                </div>
                <h2 className="company-page-title">{name}</h2>
                {latest?.headline && <p className="company-hero-sub">{latest.headline}</p>}
              </div>

              <div className="company-ltp-box">
                <span className="company-ltp-label">Latest LTP</span>
                <strong className={`company-ltp-value${Number(latest?.ltp) > 0 ? " has-price" : ""}`}>
                  {formatPrice(latest?.ltp)}
                </strong>
              </div>
            </div>

            <div className="company-profile-stats">
              <div className="panel company-stat">
                <span>Saved records</span>
                <strong>{records.length}</strong>
              </div>
              <div className="panel company-stat">
                <span>Latest fiscal year</span>
                <strong>{latest?.fiscal_year ? formatFyShort(latest.fiscal_year) : "—"}</strong>
              </div>
              <div className="panel company-stat">
                <span>Latest book close</span>
                <strong>{latest?.book_close_date || "—"}</strong>
              </div>
              <div className="panel company-stat">
                <span>Latest announced</span>
                <strong>{latest?.announcement_date || "—"}</strong>
                {latest?.announcement_time && (
                  <small className="company-stat-sub">{latest.announcement_time}</small>
                )}
              </div>
            </div>

            <div className="company-history-heading">
              <div>
                <h3>Dividend &amp; right-share history</h3>
                <p>Newest announcements first. Use &#8942; to open pre-filled calculators.</p>
              </div>
              {hasDividends && hasRights && (
                <div className="seg-switch company-filter-switch" role="group" aria-label="Filter company history">
                  <button
                    type="button"
                    className={`seg-btn${filterType === "all" ? " active" : ""}`}
                    onClick={() => {
                      setFilterType("all");
                      setOpenMenu(null);
                    }}
                  >
                    All
                  </button>
                  <button
                    type="button"
                    className={`seg-btn${filterType === "dividends" ? " active" : ""}`}
                    onClick={() => {
                      setFilterType("dividends");
                      setOpenMenu(null);
                    }}
                  >
                    Dividend
                  </button>
                  <button
                    type="button"
                    className={`seg-btn${filterType === "right" ? " active" : ""}`}
                    onClick={() => {
                      setFilterType("right");
                      setOpenMenu(null);
                    }}
                  >
                    Right
                  </button>
                </div>
              )}
            </div>

            <div className="company-history-wrap">
              <table className="dividends-table company-history-table">
                <thead>
                  <tr>
                    <th className="sym-col">Fiscal Year</th>
                    <th className="num pct-col">Bonus</th>
                    <th className="num pct-col cash-col">Cash</th>
                    <th className="num pct-col total-col">Total</th>
                    <th className="num pct-col">Right</th>
                    <th className="num bc-col">Book Close</th>
                    <th className="num ann-col">Announced</th>
                    <th className="act-col"></th>
                  </tr>
                </thead>
                <tbody>
                  {visibleHistory.map((item, index) => {
                    const rowKey = `${item.fiscal_year || "unknown"}-${item.source_kind || "action"}-${index}`;
                    const menuKey = `table-${rowKey}`;
                    const isMenuOpen = openMenu?.key === menuKey;

                    return (
                      <tr key={rowKey}>
                        <td>
                          <div className="sym-cell">
                            <div className="sym-top">
                              <span className="fy-pill">
                                {item.fiscal_year ? formatFyShort(item.fiscal_year) : "FY —"}
                              </span>
                              <span className={`status-tag ${statusTagClass(item.status)}`}>
                                {item.status_label || item.status || "Proposed"}
                              </span>
                            </div>
                            <span className="sym-name" title={item.headline || summarizeAction(item)}>
                              {item.headline || summarizeAction(item)}
                            </span>
                          </div>
                        </td>
                        <td className="num pct-col">{formatDividendPct(item.bonus_percent)}</td>
                        <td className="num pct-col cash-col"><CashCell item={item} kind="cash" /></td>
                        <td className="num pct-col total-col"><CashCell item={item} kind="total" /></td>
                        <td className="num pct-col">{formatDividendPct(item.right_percent)}</td>
                        <td className="num">
                          <div className="date-stack">
                            <span>{item.book_close_date || "-"}</span>
                            {item.last_trading_day && (
                              <span className="date-sub">
                                Last: {item.last_trading_day} <LastDayBadge lastDayYmd={item.last_trading_day} />
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="num">
                          <div className="date-stack">
                            <span>{item.announcement_date || "-"}</span>
                            {item.announcement_time && (
                              <span className="date-sub">{item.announcement_time}</span>
                            )}
                          </div>
                        </td>
                        <td>
                          <div className="row-actions">
                            <button
                              type="button"
                              data-company-row-menu="true"
                              className={`btn-row-menu${isMenuOpen ? " open" : ""}`}
                              aria-haspopup="menu"
                              aria-expanded={isMenuOpen}
                              aria-label={`Calculation options for ${normalizedSymbol} ${item.fiscal_year || ""}`.trim()}
                              title="Calculation options"
                              onClick={(e) => toggleMenu(menuKey, item, e)}
                            >
                              &#8942;
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="company-history-cards">
              {visibleHistory.map((item, index) => {
                const rowKey = `${item.fiscal_year || "unknown"}-${item.source_kind || "action"}-${index}`;
                const menuKey = `card-${rowKey}`;
                const isMenuOpen = openMenu?.key === menuKey;
                const rightNum = Number(item.right_percent) || 0;
                const bonusNum = Number(item.bonus_percent) || 0;
                const cashNum = Number(item.cash_percent) || 0;
                const isRightOnly = rightNum > 0 && bonusNum <= 0 && cashNum <= 0;

                return (
                  <article className="div-card company-history-card" key={`card-${rowKey}`}>
                    <div className="div-card-head">
                      <div className="sym-cell">
                        <div className="sym-top">
                          <span className="fy-pill">
                            {item.fiscal_year ? formatFyShort(item.fiscal_year) : "FY —"}
                          </span>
                          {!isRightOnly && rightNum > 0 && (
                            <span className="status-tag agm">Right {rightNum.toFixed(2)}%</span>
                          )}
                          <span className={`status-tag ${statusTagClass(item.status)}`}>
                            {item.status_label || item.status || "Proposed"}
                          </span>
                        </div>
                        <span className="company-card-action-title">{summarizeAction(item)}</span>
                        {item.headline && (
                          <span className="company-card-headline">{item.headline}</span>
                        )}
                      </div>
                      <div className="row-actions">
                        <button
                          type="button"
                          data-company-row-menu="true"
                          className={`btn-row-menu${isMenuOpen ? " open" : ""}`}
                          aria-haspopup="menu"
                          aria-expanded={isMenuOpen}
                          aria-label={`Calculation options for ${normalizedSymbol} ${item.fiscal_year || ""}`.trim()}
                          title="Calculation options"
                          onClick={(e) => toggleMenu(menuKey, item, e)}
                        >
                          &#8942;
                        </button>
                      </div>
                    </div>

                    {isRightOnly ? (
                      <div className="div-card-stats cols-1">
                        <div>
                          <span className="div-stat-label">Right Share</span>
                          <span className="div-stat-val total-val">{formatDividendPct(rightNum)}</span>
                        </div>
                      </div>
                    ) : (
                      <div className="div-card-stats">
                        <div>
                          <span className="div-stat-label">Bonus</span>
                          <span className="div-stat-val">{formatDividendPct(bonusNum)}</span>
                        </div>
                        <div>
                          <span className="div-stat-label">Cash</span>
                          <span className="div-stat-val">{formatCashDisplay(item)}</span>
                        </div>
                        <div>
                          <span className="div-stat-label">Total</span>
                          <span className="div-stat-val total-val">{formatTotalDividend(item)}</span>
                        </div>
                      </div>
                    )}

                    <div className="div-card-foot company-card-foot">
                      <span>Book Close: {item.book_close_date || "-"}</span>
                      {item.last_trading_day && (
                        <span>
                          Last Day: {item.last_trading_day} <LastDayBadge lastDayYmd={item.last_trading_day} />
                        </span>
                      )}
                      <span>Announced: {formatAnnouncedText(item)}</span>
                    </div>
                  </article>
                );
              })}
            </div>

            <RowMenu menuState={openMenu} onClose={closeMenu} />

            <p className="company-data-note">
              Profile data reflects saved NEPSE prices and corporate actions currently in the announcements feed.
              {lastUpdated ? ` Feed updated ${new Date(lastUpdated).toLocaleString()}.` : ""}
            </p>
          </>
        )}
      </div>
    </section>
  );
}
