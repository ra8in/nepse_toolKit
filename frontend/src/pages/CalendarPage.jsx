import { useEffect, useMemo, useState } from "react";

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

const BS_YEAR_OPTIONS = Array.from({ length: 16 }, (_, idx) => 2075 + idx);
const AD_YEAR_OPTIONS = Array.from({ length: 18 }, (_, idx) => 2018 + idx);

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

function withCurrentYearOption(baseOptions, currentYear) {
  if (!currentYear || baseOptions.includes(currentYear)) return baseOptions;
  return [...baseOptions, currentYear].sort((a, b) => a - b);
}

export function CalendarPage() {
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
    const base = isAdMode ? AD_YEAR_OPTIONS : BS_YEAR_OPTIONS;
    return withCurrentYearOption(base, data?.year);
  }, [isAdMode, data?.year]);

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
      setQuery({
        mode: nextMode,
        year: nextMode === "ad" ? anchor.year_ad : anchor.year_bs,
        month: nextMode === "ad" ? anchor.month_ad : anchor.month_bs,
      });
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
                  disabled={!data || state.loading}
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
                  disabled={!data || state.loading}
                  aria-label={isAdMode ? "Next AD month" : "Next BS month"}
                  title={isAdMode ? "Next month" : "Next month"}
                >
                  →
                </button>
              </div>
            </div>

            {data && (
              <div className="cal-select-group" role="group" aria-label="Jump to month">
                <select
                  className="cal-select"
                  aria-label={isAdMode ? "Select AD month" : "Select BS month"}
                  value={data.month}
                  onChange={(e) => goToMonth(data.year, Number(e.target.value))}
                >
                  {monthOptions.map((name, idx) => (
                    <option key={name} value={idx + 1}>
                      {name}
                    </option>
                  ))}
                </select>

                <select
                  className="cal-select cal-select-year"
                  aria-label={isAdMode ? "Select AD year" : "Select BS year"}
                  value={data.year}
                  onChange={(e) => goToMonth(Number(e.target.value), data.month)}
                >
                  {yearOptions.map((yr) => (
                    <option key={yr} value={yr}>
                      {yr} {isAdMode ? "AD" : "BS"}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
        </div>

        <div className="cal-legend-row">
          <div className="cal-legend">
            <span className="cal-legend-item">
              <i className="cal-dot cal-dot-open" aria-hidden="true" />
              Trading Open (Mon–Fri)
            </span>
            <span className="cal-legend-item">
              <i className="cal-dot cal-dot-holiday" aria-hidden="true" />
              NEPSE Holiday
            </span>
            <span className="cal-legend-item">
              <i className="cal-dot cal-dot-weekend" aria-hidden="true" />
              Weekend (Sat/Sun)
            </span>
            <span className="cal-legend-item">
              <i className="cal-dot cal-dot-today" aria-hidden="true" />
              Today
            </span>
          </div>

          {data?.summary && (
            <div className="cal-stats">
              <span className="cal-stat-pill cal-stat-open">
                {data.summary.trading_days} Trading Days
              </span>
              <span className="cal-stat-pill cal-stat-holiday">
                {data.summary.public_holidays} Public Holidays
              </span>
              <span className="cal-stat-pill">
                {data.summary.weekend_days} Weekends
              </span>
            </div>
          )}
        </div>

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
              const statusClass = day.holiday_name
                ? "is-holiday"
                : day.is_weekend
                  ? "is-weekend"
                  : "is-open";

              const primaryDay = isAdMode ? day.day_ad : day.day_bs;
              const secondary = getSecondaryDateParts(day, dayIndex, isAdMode);
              const cellAriaLabel = isAdMode
                ? `${day.month_ad_name} ${day.day_ad}, ${day.year_ad} AD (${day.month_bs_name_en} ${day.day_bs}, ${day.year_bs} BS) - ${getDayStatusLabel(day)}${day.holiday_name ? `: ${day.holiday_name}` : ""}`
                : `${day.month_bs_name_en} ${day.day_bs}, ${day.year_bs} BS (${day.ad_date}) - ${getDayStatusLabel(day)}${day.holiday_name ? `: ${day.holiday_name}` : ""}`;

              return (
                <button
                  key={day.ad_date}
                  type="button"
                  onClick={() => setSelectedAdDate(day.ad_date)}
                  className={[
                    "cal-cell",
                    statusClass,
                    day.is_today ? "is-today" : "",
                    day.is_past ? "is-past" : "",
                    isSelected ? "is-selected" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  aria-label={cellAriaLabel}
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

                  <div className="cal-cell-foot">
                    {day.holiday_name ? (
                      <span className="cal-badge cal-badge-holiday" title={day.holiday_name}>
                        <span className="cal-badge-dot" aria-hidden="true" />
                        <span className="cal-badge-text">{day.holiday_name}</span>
                      </span>
                    ) : day.is_weekend ? (
                      <span className="cal-badge cal-badge-weekend">
                        <span className="cal-badge-dot" aria-hidden="true" />
                        <span className="cal-badge-text">Closed</span>
                      </span>
                    ) : (
                      <span className="cal-badge cal-badge-open">
                        <span className="cal-badge-dot" aria-hidden="true" />
                        <span className="cal-badge-text">Open</span>
                      </span>
                    )}
                  </div>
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
                    ? "Closed · NEPSE Weekend"
                    : "NEPSE Market Open (11:00 AM – 3:00 PM)"}
              </span>
            </div>
          </div>
        )}
      </div>

      {data && (
        <div className="panel cal-holidays-card">
          <div className="cal-holidays-head">
            <h3>
              NEPSE Public Holidays in {data.month_name_en} {data.year}
            </h3>
            <span className="cal-holidays-count">
              {data.holidays.length}{" "}
              {data.holidays.length === 1 ? "holiday" : "holidays"}
            </span>
          </div>

          {data.holidays.length === 0 ? (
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
          )}
        </div>
      )}
    </section>
  );
}
