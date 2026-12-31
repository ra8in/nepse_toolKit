import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";

const BS_MONTHS = [
  "Baisakh",
  "Jestha",
  "Ashadh",
  "Shrawan",
  "Bhadra",
  "Ashwin",
  "Kartik",
  "Mangsir",
  "Poush",
  "Magh",
  "Falgun",
  "Chaitra",
];

const AD_MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

const WEEKDAYS = [
  { en: "Sun", np: "आइत", weekend: true },
  { en: "Mon", np: "सोम", weekend: false },
  { en: "Tue", np: "मङ्गल", weekend: false },
  { en: "Wed", np: "बुध", weekend: false },
  { en: "Thu", np: "बिहि", weekend: false },
  { en: "Fri", np: "शुक्र", weekend: false },
  { en: "Sat", np: "शनि", weekend: true },
];

const MIN_BS_YEAR = 2083;
const MIN_AD_YEAR = 2026;
const BS_YEAR_OPTIONS = Array.from({ length: 8 }, (_, idx) => MIN_BS_YEAR + idx);
const AD_YEAR_OPTIONS = Array.from({ length: 8 }, (_, idx) => MIN_AD_YEAR + idx);

function getSecondaryDateParts(day, index, isAdMode) {
  if (isAdMode) {
    return {
      num: String(day.day_bs),
      month: index === 0 || day.day_bs === 1 ? day.month_bs_short : "",
    };
  }
  return {
    num: String(day.day_ad),
    month: index === 0 || day.day_ad === 1 ? day.month_ad_short : "",
  };
}

function getDayStatusLabel(day) {
  if (day.holiday_name) return "NEPSE Holiday";
  if (day.is_weekend) return "Weekend Closed";
  return "Market Open";
}

function getNepseDirection(nepse) {
  if (!nepse) return null;
  const val = nepse.change ?? nepse.percent_change;
  if (val === null || val === undefined) return null;
  if (val > 0) return "up";
  if (val < 0) return "down";
  return "flat";
}

function formatSigned(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) {
    return null;
  }
  const num = Number(value);
  const prefix = num > 0 ? "+" : "";
  return `${prefix}${num.toFixed(digits)}`;
}

function formatNumber(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) {
    return "-";
  }
  return Number(value).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatCompactVolume(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) {
    return "-";
  }
  return Number(value).toLocaleString("en-US");
}

function CalDropdown({ label, value, options, onChange, align = "left", className = "" }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    function handlePointerDown(event) {
      if (rootRef.current && !rootRef.current.contains(event.target)) {
        setOpen(false);
      }
    }
    function handleKeyDown(event) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  const active = options.find((opt) => opt.value === value) || options[0];

  return (
    <div
      ref={rootRef}
      className={`cal-dd${open ? " is-open" : ""}${className ? ` ${className}` : ""}`}
    >
      <button
        type="button"
        className="cal-dd-trigger"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span className="cal-dd-value">{active?.label}</span>
        <svg
          className="cal-dd-chevron"
          width="14"
          height="14"
          viewBox="0 0 20 20"
          fill="none"
          aria-hidden="true"
        >
          <path
            d="M5.5 7.5L10 12L14.5 7.5"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </button>

      {open && (
        <div
          className={`cal-dd-menu${align === "right" ? " is-right" : ""}`}
          role="listbox"
          aria-label={label}
        >
          {options.map((opt) => {
            const isActive = opt.value === value;
            return (
              <button
                key={opt.value}
                type="button"
                role="option"
                aria-selected={isActive}
                className={`cal-dd-option${isActive ? " is-active" : ""}`}
                onClick={() => {
                  onChange(opt.value);
                  setOpen(false);
                }}
              >
                <span>{opt.label}</span>
                {isActive && (
                  <svg
                    className="cal-dd-check"
                    width="14"
                    height="14"
                    viewBox="0 0 20 20"
                    fill="none"
                    aria-hidden="true"
                  >
                    <path
                      d="M4.5 10.5L8.2 14.2L15.5 6.8"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                )}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function withCurrentYearOption(baseOptions, currentYear) {
  if (!currentYear || baseOptions.includes(currentYear)) return baseOptions;
  return [...baseOptions, currentYear].sort((a, b) => a - b);
}

export function CalendarPage() {
  const navigate = useNavigate();
  const [bottomTab, setBottomTab] = useState("holidays");
  const [query, setQuery] = useState({ mode: "bs", year: null, month: null });
  const [state, setState] = useState({
    data: null,
    loading: true,
    error: "",
  });
  const [selectedAdDate, setSelectedAdDate] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    setState((prev) => ({ ...prev, loading: true, error: "" }));

    const params = new URLSearchParams();
    if (query.mode && query.mode !== "bs") {
      params.set("mode", query.mode);
    }
    if (query.year && query.month) {
      params.set("year", String(query.year));
      params.set("month", String(query.month));
    }
    const qs = params.toString();
    const url = qs ? `/api/calendar?${qs}` : "/api/calendar";

    fetch(url, { signal: controller.signal })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(data.message || "Unable to load NEPSE calendar.");
        }
        return data;
      })
      .then((data) => {
        setState({ data, loading: false, error: "" });
        setSelectedAdDate((prevSelected) => {
          const days = data.days || [];
          if (prevSelected && days.some((d) => d.ad_date === prevSelected)) {
            return prevSelected;
          }
          const todayMatch = days.find((d) => d.is_today);
          return todayMatch?.ad_date || days[0]?.ad_date || null;
        });
      })
      .catch((err) => {
        if (err.name === "AbortError") return;
        setState((prev) => ({
          data: prev.data,
          loading: false,
          error: err.message || "Unable to load NEPSE calendar.",
        }));
      });

    return () => controller.abort();
  }, [query.mode, query.year, query.month]);

  const data = state.data;
  const activeMode = data?.mode || query.mode || "bs";
  const isAdMode = activeMode === "ad";

  const gridCells = useMemo(() => {
    if (!data?.days) return [];
    const leadingBlanks = Array.from({ length: data.start_weekday || 0 }, () => null);
    const total = leadingBlanks.length + data.days.length;
    const trailingCount = (7 - (total % 7)) % 7;
    const trailingBlanks = Array.from({ length: trailingCount }, () => null);
    return [...leadingBlanks, ...data.days, ...trailingBlanks];
  }, [data]);

  const selectedDay = useMemo(() => {
    if (!data?.days?.length) return null;
    return data.days.find((d) => d.ad_date === selectedAdDate) || data.days[0];
  }, [data, selectedAdDate]);

  const monthOptions = isAdMode ? AD_MONTHS : BS_MONTHS;
  const yearOptions = useMemo(() => {
    const bounds = data?.year_bounds;
    if (bounds) {
      const minY = isAdMode ? bounds.min_ad : bounds.min_bs;
      const maxY = isAdMode ? bounds.max_ad : bounds.max_bs;
      const dynamic = Array.from(
        { length: Math.max(1, maxY - minY + 1) },
        (_, idx) => minY + idx
      );
      return withCurrentYearOption(dynamic, data?.year);
    }
    const base = isAdMode ? AD_YEAR_OPTIONS : BS_YEAR_OPTIONS;
    return withCurrentYearOption(base, data?.year);
  }, [isAdMode, data?.year, data?.year_bounds]);

  function goToMonth(year, month) {
    setQuery((prev) => ({ mode: prev.mode, year, month }));
  }

  function goToToday() {
    setQuery((prev) => ({ mode: prev.mode, year: null, month: null }));
  }

  function switchMode(nextMode) {
    if (nextMode === query.mode) return;
    if (query.year === null || query.month === null) {
      setQuery({ mode: nextMode, year: null, month: null });
      return;
    }
    const anchor =
      selectedDay ||
      data?.days?.[Math.floor((data.days?.length || 0) / 2)] ||
      data?.days?.[0];
    if (anchor) {
      const bounds = data?.year_bounds;
      if (nextMode === "ad") {
        const minAd = bounds?.min_ad ?? MIN_AD_YEAR;
        const maxAd = bounds?.max_ad ?? anchor.year_ad;
        const nextYear = Math.min(maxAd, Math.max(minAd, anchor.year_ad));
        setQuery({
          mode: nextMode,
          year: nextYear,
          month: nextYear > anchor.year_ad ? 1 : nextYear < anchor.year_ad ? 12 : anchor.month_ad,
        });
      } else {
        const minBs = bounds?.min_bs ?? MIN_BS_YEAR;
        const maxBs = bounds?.max_bs ?? anchor.year_bs;
        const nextYear = Math.min(maxBs, Math.max(minBs, anchor.year_bs));
        setQuery({
          mode: nextMode,
          year: nextYear,
          month: nextYear > anchor.year_bs ? 1 : nextYear < anchor.year_bs ? 12 : anchor.month_bs,
        });
      }
    } else {
      setQuery({ mode: nextMode, year: null, month: null });
    }
  }

  return (
    <section id="page-calendar" className="page-section" aria-label="NEPSE Calendar">
      <div className="panel cal-shell">
        <div className="cal-topbar">
          <div className="cal-title-block">
            <span className="home-eyebrow">NEPSE Trading Calendar</span>
            <h2 className="cal-heading">
              {data ? (
                <>
                  <span>
                    {data.month_name_en} {data.year}
                  </span>
                  <span className="cal-heading-np">
                    {isAdMode ? data.bs_span_np : `${data.month_name_np} ${data.year_np}`}
                  </span>
                </>
              ) : (
                "Loading Calendar…"
              )}
            </h2>
            <p className="cal-sub">
              {data
                ? isAdMode
                  ? `${data.bs_span} BS · English (AD) primary · Nepali (BS) secondary`
                  : `${data.ad_span} · Nepali (BS) primary · English (AD) secondary`
                : "Fetching BS/AD dates and official NEPSE holidays"}
            </p>
          </div>

          <div className="cal-controls">
            <div className="cal-controls-row">
              <div className="seg-switch cal-mode-switch" role="group" aria-label="Calendar system">
                <button
                  type="button"
                  className={`seg-btn${!isAdMode ? " active" : ""}`}
                  aria-pressed={!isAdMode}
                  onClick={() => switchMode("bs")}
                  disabled={state.loading}
                >
                  BS
                </button>
                <button
                  type="button"
                  className={`seg-btn${isAdMode ? " active" : ""}`}
                  aria-pressed={isAdMode}
                  onClick={() => switchMode("ad")}
                  disabled={state.loading}
                >
                  AD
                </button>
              </div>

              <div className="cal-nav-group" role="group" aria-label="Month navigation">
                <button
                  type="button"
                  className="cal-nav-btn cal-nav-step"
                  onClick={() =>
                    data?.prev_month &&
                    goToMonth(data.prev_month.year, data.prev_month.month)
                  }
                  disabled={!data?.prev_month || state.loading}
                  aria-label={isAdMode ? "Previous AD month" : "Previous BS month"}
                  title={isAdMode ? "Previous month" : "Previous month"}
                >
                  ←
                </button>

                <button
                  type="button"
                  className="cal-nav-btn cal-nav-today"
                  onClick={goToToday}
                  disabled={state.loading}
                  aria-label="Go to current month"
                >
                  Today
                </button>

                <button
                  type="button"
                  className="cal-nav-btn cal-nav-step"
                  onClick={() =>
                    data?.next_month &&
                    goToMonth(data.next_month.year, data.next_month.month)
                  }
                  disabled={!data?.next_month || state.loading}
                  aria-label={isAdMode ? "Next AD month" : "Next BS month"}
                  title={isAdMode ? "Next month" : "Next month"}
                >
                  →
                </button>
              </div>
            </div>

            {data && (
              <div className="cal-select-group" role="group" aria-label="Jump to month">
                <CalDropdown
                  label={isAdMode ? "Select AD month" : "Select BS month"}
                  value={data.month}
                  options={monthOptions.map((name, idx) => ({
                    value: idx + 1,
                    label: name,
                  }))}
                  onChange={(nextMonth) => goToMonth(data.year, nextMonth)}
                />

                <CalDropdown
                  className="cal-dd-year"
                  align="right"
                  label={isAdMode ? "Select AD year" : "Select BS year"}
                  value={data.year}
                  options={yearOptions.map((yr) => ({
                    value: yr,
                    label: `${yr} ${isAdMode ? "AD" : "BS"}`,
                  }))}
                  onChange={(nextYear) => goToMonth(nextYear, data.month)}
                />
              </div>
            )}
          </div>
        </div>

        {data?.summary && (
          <div className="cal-month-summary-row">
            <span className="cal-stat-pill cal-stat-open">
              {data.summary.trading_days} Trading Days
            </span>
            <span className="cal-stat-pill cal-stat-holiday">
              {data.summary.public_holidays} Public Holidays
            </span>
            <span className="cal-stat-pill">
              {data.summary.weekend_days} Weekends
            </span>
            {data.summary.month_change !== null && (
              <span className="cal-stat-pill cal-month-change-pill">
                <span className="cal-month-change-label">NEPSE this month</span>{" "}
                <strong
                  className={
                    data.summary.month_change > 0
                      ? "is-up"
                      : data.summary.month_change < 0
                        ? "is-down"
                        : ""
                  }
                >
                  {formatSigned(data.summary.month_change, 2)}
                  {data.summary.month_percent_change !== null
                    ? ` (${formatSigned(data.summary.month_percent_change, 2)}%)`
                    : ""}
                </strong>
              </span>
            )}
            {(data.summary.up_days > 0 || data.summary.down_days > 0) && (
              <span className="cal-stat-pill cal-updown-pill">
                <span className="is-up">{data.summary.up_days} up</span>
                <span className="cal-detail-sep"> / </span>
                <span className="is-down">{data.summary.down_days} down</span>
              </span>
            )}
          </div>
        )}

        {state.error && (
          <div className="cal-banner cal-banner-error" role="alert">
            {state.error}
          </div>
        )}

        {data && !data.holidays_available && (
          <div className="cal-banner cal-banner-warn" role="status">
            Official NEPSE holiday feed is temporarily unreachable. Weekly Sat/Sun closures and BS/AD dates are still shown.
          </div>
        )}

        <div className={`cal-grid-wrap${state.loading ? " is-loading" : ""}`}>
          <div className="cal-weekdays" role="row">
            {WEEKDAYS.map((wd) => (
              <div
                key={wd.en}
                className={`cal-weekday${wd.weekend ? " is-weekend" : ""}`}
                role="columnheader"
              >
                <span className="cal-wd-np">{wd.np}</span>
                <span className="cal-wd-en">{wd.en}</span>
              </div>
            ))}
          </div>

          <div className="cal-grid" role="grid" aria-label="Monthly NEPSE calendar">
            {gridCells.map((day, idx) => {
              if (!day) {
                return <div key={`empty-${idx}`} className="cal-cell cal-cell-empty" aria-hidden="true" />;
              }

              const dayIndex = isAdMode ? day.day_ad - 1 : day.day_bs - 1;
              const isSelected = selectedDay?.ad_date === day.ad_date;
              const nepseDir = getNepseDirection(day.nepse);
              const isClosed = Boolean(day.holiday_name) || day.is_weekend;
              const statusClass =
                nepseDir === "up"
                  ? "is-nepse-up"
                  : nepseDir === "down"
                    ? "is-nepse-down"
                    : nepseDir === "flat"
                      ? "is-nepse-flat"
                      : isClosed
                        ? "is-closed"
                        : "is-neutral";

              const primaryDay = isAdMode ? day.day_ad : day.day_bs;
              const secondary = getSecondaryDateParts(day, dayIndex, isAdMode);
              const pctLabel =
                day.nepse?.percent_change !== null &&
                day.nepse?.percent_change !== undefined
                  ? `${formatSigned(day.nepse.percent_change, 2)}%`
                  : null;
              const cellAriaLabel = isAdMode
                ? `${day.month_ad_name} ${day.day_ad}, ${day.year_ad} AD (${day.month_bs_name_en} ${day.day_bs}, ${day.year_bs} BS) - ${getDayStatusLabel(day)}${day.holiday_name ? `: ${day.holiday_name}` : ""}${pctLabel ? `, NEPSE ${pctLabel}` : ""}`
                : `${day.month_bs_name_en} ${day.day_bs}, ${day.year_bs} BS (${day.ad_date}) - ${getDayStatusLabel(day)}${day.holiday_name ? `: ${day.holiday_name}` : ""}${pctLabel ? `, NEPSE ${pctLabel}` : ""}`;

              return (
                <button
                  key={day.ad_date}
                  type="button"
                  onClick={() => setSelectedAdDate(day.ad_date)}
                  className={[
                    "cal-cell",
                    statusClass,
                    day.is_today ? "is-today" : "",
                    isSelected ? "is-selected" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  aria-label={cellAriaLabel}
                  title={day.holiday_name || undefined}
                >
                  <div className="cal-cell-top">
                    <span className="cal-bs-np">{day.day_bs_np}</span>
                    <span className="cal-ad-date">
                      {secondary.num}
                      {secondary.month ? (
                        <span className="cal-sec-mon"> {secondary.month}</span>
                      ) : null}
                    </span>
                  </div>

                  <div className="cal-cell-mid">
                    <span className="cal-bs-day">{primaryDay}</span>
                  </div>

                  {pctLabel || day.issues?.length > 0 ? (
                    <div className="cal-cell-foot">
                      {day.issues?.length > 0 ? (
                        <span
                          className="cal-issue-dot-wrap"
                          aria-label={`${day.issues.length} public issue event${day.issues.length === 1 ? "" : "s"}`}
                        >
                          {day.issues.slice(0, 6).map((ev, dotIdx) => (
                            <i
                              key={`${ev.symbol}-${ev.issue_category}-${dotIdx}`}
                              className={`cal-issue-dot is-${ev.event}`}
                              aria-hidden="true"
                            />
                          ))}
                        </span>
                      ) : null}
                      {pctLabel ? (
                        <span className="cal-nepse-pct">{pctLabel}</span>
                      ) : null}
                    </div>
                  ) : null}
                </button>
              );
            })}
          </div>
        </div>

        {selectedDay && data && (
          <div className="cal-detail-bar" aria-live="polite">
            <div className="cal-detail-dates">
              {isAdMode ? (
                <>
                  <strong>
                    {selectedDay.month_ad_name} {selectedDay.day_ad}, {selectedDay.year_ad} (AD)
                  </strong>
                  <span className="cal-detail-sep">·</span>
                  <span>
                    {selectedDay.month_bs_name_en} {selectedDay.day_bs}, {selectedDay.year_bs} BS
                  </span>
                  <span className="cal-detail-sep">·</span>
                  <span>
                    {selectedDay.month_bs_name_np} {selectedDay.day_bs_np}, {selectedDay.year_bs_np}
                  </span>
                  <span className="cal-detail-sep">·</span>
                  <span className="cal-detail-ad">{selectedDay.weekday_en}</span>
                </>
              ) : (
                <>
                  <strong>
                    {selectedDay.month_bs_name_en} {selectedDay.day_bs}, {selectedDay.year_bs} BS
                  </strong>
                  <span className="cal-detail-sep">·</span>
                  <span>
                    {selectedDay.month_bs_name_np} {selectedDay.day_bs_np}, {selectedDay.year_bs_np}
                  </span>
                  <span className="cal-detail-sep">·</span>
                  <span className="cal-detail-ad">
                    {selectedDay.weekday_en}, {selectedDay.ad_date} (AD)
                  </span>
                </>
              )}
            </div>
            <div className="cal-detail-status">
              <span
                className={`cal-status-chip ${
                  selectedDay.is_market_open ? "is-open" : "is-closed"
                }`}
              >
                {selectedDay.holiday_name
                  ? `Closed · ${selectedDay.holiday_name}`
                  : selectedDay.is_weekend
                    ? "Closed · Weekend"
                    : "Market Open"}
              </span>
            </div>

            <div className="cal-detail-boxes">
              {selectedDay.nepse && (
                <div className="cal-detail-box">
                  <div className="cal-detail-box-head">
                    <span className="cal-detail-box-title">Market</span>
                    <span className="cal-detail-box-nepse">
                      NEPSE <strong>{formatNumber(selectedDay.nepse.close)}</strong>{" "}
                      <span
                        className={
                          (selectedDay.nepse.change ?? 0) > 0
                            ? "is-up"
                            : (selectedDay.nepse.change ?? 0) < 0
                              ? "is-down"
                              : ""
                        }
                      >
                        {formatSigned(selectedDay.nepse.change)} (
                        {formatSigned(selectedDay.nepse.percent_change)}%)
                      </span>
                    </span>
                  </div>
                  <div className="cal-ohlcv-grid">
                    <div className="cal-ohlcv-item">
                      <span className="cal-ohlcv-label">Open</span>
                      <span className="cal-ohlcv-val">{formatNumber(selectedDay.nepse.open)}</span>
                    </div>
                    <div className="cal-ohlcv-item">
                      <span className="cal-ohlcv-label">High</span>
                      <span className="cal-ohlcv-val">{formatNumber(selectedDay.nepse.high)}</span>
                    </div>
                    <div className="cal-ohlcv-item">
                      <span className="cal-ohlcv-label">Low</span>
                      <span className="cal-ohlcv-val">{formatNumber(selectedDay.nepse.low)}</span>
                    </div>
                    <div className="cal-ohlcv-item">
                      <span className="cal-ohlcv-label">Volume</span>
                      <span className="cal-ohlcv-val">
                        {formatCompactVolume(selectedDay.nepse.volume)}
                      </span>
                    </div>
                  </div>
                </div>
              )}

              {selectedDay.issues?.length > 0 && (
                <div className="cal-detail-box">
                  <div className="cal-detail-box-head">
                    <span className="cal-detail-box-title">Public Issues</span>
                    <span className="cal-holidays-count">
                      {selectedDay.issues.length}
                    </span>
                  </div>
                  <div className="cal-detail-issues">
                    {selectedDay.issues.map((ev, idx) => (
                      <button
                        key={`${ev.symbol}-${ev.issue_category}-${ev.event}-${idx}`}
                        type="button"
                        className={`cal-detail-issue-pill is-${ev.event}`}
                        onClick={() =>
                          navigate(
                            `/public-issues/${ev.issue_type || "ipo"}/${encodeURIComponent(ev.symbol)}`
                          )
                        }
                      >
                        <i className={`cal-issue-dot is-${ev.event}`} />
                        <span>
                          {ev.company_name} ({(ev.issue_type || "ipo").toUpperCase()}
                          {ev.issue_type === "ipo" ? ` · ${ev.issue_category}` : ""})
                        </span>
                        <span className="cal-issue-ev-label">
                          {ev.event === "close"
                            ? "Closes"
                            : ev.event === "ongoing"
                              ? "Active"
                              : "Opens"}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        <div className="cal-legend-footer">
          <span className="cal-legend-item">
            <i className="cal-swatch cal-swatch-up" aria-hidden="true" />
            NEPSE up
          </span>
          <span className="cal-legend-item">
            <i className="cal-swatch cal-swatch-down" aria-hidden="true" />
            NEPSE down
          </span>
          <span className="cal-legend-item">
            <i className="cal-swatch cal-swatch-closed" aria-hidden="true" />
            Market closed
          </span>
          <span className="cal-legend-item">
            <i className="cal-swatch cal-swatch-today" aria-hidden="true" />
            Today
          </span>
          <span className="cal-legend-item">
            <i className="cal-issue-dot is-open" aria-hidden="true" />
            Open
          </span>
          <span className="cal-legend-item">
            <i className="cal-issue-dot is-ongoing" aria-hidden="true" />
            Ongoing
          </span>
          <span className="cal-legend-item">
            <i className="cal-issue-dot is-close" aria-hidden="true" />
            Close
          </span>
        </div>
      </div>

      {data && (
        <div className="panel cal-holidays-card">
          <div className="cal-bottom-tabs" role="tablist" aria-label="Month details">
            <button
              type="button"
              role="tab"
              aria-selected={bottomTab === "holidays"}
              className={`cal-bottom-tab${bottomTab === "holidays" ? " active" : ""}`}
              onClick={() => setBottomTab("holidays")}
            >
              <span>Holidays</span>
              <span className="cal-bottom-tab-count">{data.holidays.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={bottomTab === "issues"}
              className={`cal-bottom-tab${bottomTab === "issues" ? " active" : ""}`}
              onClick={() => setBottomTab("issues")}
            >
              <span>Public Issues</span>
              <span className="cal-bottom-tab-count">{(data.issues || []).length}</span>
            </button>
          </div>

          {bottomTab === "holidays" ? (
            data.holidays.length === 0 ? (
              <p className="cal-holidays-empty">
                No official NEPSE public holidays listed for {data.month_name_en} {data.year} (excluding weekly Sat/Sun closures).
              </p>
            ) : (
              <div className="cal-holidays-list">
                {data.holidays.map((item) => (
                  <div key={`${item.ad_date}-${item.name}`} className="cal-holiday-row">
                    {isAdMode ? (
                      <>
                        <div className="cal-holiday-primary">
                          <span className="cal-holiday-day">{item.ad_label}</span>
                          <span className="cal-holiday-sub">{item.weekday_en}</span>
                        </div>
                        <div className="cal-holiday-secondary">
                          <span>{item.bs_label} BS</span>
                          <span className="cal-holiday-sub">{item.bs_label_np}</span>
                        </div>
                      </>
                    ) : (
                      <>
                        <div className="cal-holiday-primary">
                          <span className="cal-holiday-day">{item.bs_label}</span>
                          <span className="cal-holiday-sub">{item.bs_label_np}</span>
                        </div>
                        <div className="cal-holiday-secondary cal-holiday-mono">
                          <span>{item.ad_label}</span>
                          <span className="cal-holiday-sub">{item.weekday_en}</span>
                        </div>
                      </>
                    )}
                    <div className="cal-holiday-name">
                      {item.name}
                      {item.is_weekend ? (
                        <span className="cal-holiday-tag">Weekend</span>
                      ) : null}
                    </div>
                  </div>
                ))}
              </div>
            )
          ) : !(data.issues && data.issues.length > 0) ? (
            <p className="cal-holidays-empty">
              No public issues active in {data.month_name_en} {data.year}.
            </p>
          ) : (
            <div className="cal-holidays-list">
              {data.issues.map((item) => (
                <div
                  key={`${item.symbol}-${item.issue_type}-${item.issue_category}-${item.opening_date}`}
                  className="cal-holiday-row cal-issue-row"
                >
                  {isAdMode ? (
                    <>
                      <div className="cal-holiday-primary">
                        <span className="cal-issue-range">
                          <span className="cal-issue-range-val">{item.opening_label_ad || item.opening_date}</span>
                          {item.closing_label_ad ? (
                            <>
                              <span className="cal-issue-range-sep" aria-hidden="true">to</span>
                              <span className="cal-issue-range-val">{item.closing_label_ad}</span>
                            </>
                          ) : null}
                        </span>
                        <span className="cal-holiday-sub">AD</span>
                      </div>
                      <div className="cal-holiday-secondary">
                        <span className="cal-issue-range is-sub">
                          <span>{item.opening_label_bs}</span>
                          {item.closing_label_bs ? (
                            <>
                              <span className="cal-issue-range-sep" aria-hidden="true">–</span>
                              <span>{item.closing_label_bs}</span>
                            </>
                          ) : null}
                          <span className="cal-issue-range-unit">BS</span>
                        </span>
                        <span className="cal-holiday-sub">
                          {item.opening_label_bs_np}
                          {item.closing_label_bs_np ? ` – ${item.closing_label_bs_np}` : ""}
                        </span>
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="cal-holiday-primary">
                        <span className="cal-issue-range">
                          <span className="cal-issue-range-val">{item.opening_label_bs || item.opening_date}</span>
                          {item.closing_label_bs ? (
                            <>
                              <span className="cal-issue-range-sep" aria-hidden="true">to</span>
                              <span className="cal-issue-range-val">{item.closing_label_bs}</span>
                            </>
                          ) : null}
                        </span>
                        <span className="cal-holiday-sub">
                          {item.opening_label_bs_np}
                          {item.closing_label_bs_np ? ` – ${item.closing_label_bs_np}` : ""}
                        </span>
                      </div>
                      <div className="cal-holiday-secondary cal-holiday-mono">
                        <span className="cal-issue-range is-sub">
                          <span>{item.opening_label_ad}</span>
                          {item.closing_label_ad ? (
                            <>
                              <span className="cal-issue-range-sep" aria-hidden="true">–</span>
                              <span>{item.closing_label_ad}</span>
                            </>
                          ) : null}
                          <span className="cal-issue-range-unit">AD</span>
                        </span>
                      </div>
                    </>
                  )}
                  <div className="cal-holiday-name cal-issue-name-cell">
                    <button
                      type="button"
                      className="cal-issue-company-link"
                      onClick={() =>
                        navigate(
                          `/public-issues/${item.issue_type || "ipo"}/${encodeURIComponent(item.symbol)}`
                        )
                      }
                    >
                      {item.company_name}
                    </button>
                    <span className={`cal-issue-cat-tag is-${item.issue_category}`}>
                      {item.issue_type === "ipo"
                        ? `IPO · ${item.issue_category}`
                        : (item.issue_type || "ipo").toUpperCase()}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
