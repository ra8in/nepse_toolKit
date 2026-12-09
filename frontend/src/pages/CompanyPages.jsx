import { useEffect, useMemo, useState } from "react";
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
        const data = await response.json();
        if (!response.ok) {
          throw new Error(data.detail || data.message || "Could not load company history.");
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
        setResult({ items: [], loading: false, error: error.message, lastUpdated: null });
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

function formatPrice(value) {
  const price = Number(value);
  if (!Number.isFinite(price) || price <= 0) return "—";
  return `Rs ${price.toLocaleString("en-NP", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function formatPercent(value) {
  const percent = Number(value) || 0;
  return `${Number.isInteger(percent) ? percent : percent.toFixed(2)}%`;
}

function groupCompanies(items) {
  const companies = new Map();

  for (const item of items) {
    const symbol = String(item.symbol || "").trim().toUpperCase();
    if (!/^[A-Z0-9-]+$/.test(symbol)) continue;

    const company = companies.get(symbol) || {
      symbol,
      name: item.company_name || symbol,
      items: [],
      latest: null,
    };
    company.items.push(item);
    if (!company.name || company.name === symbol) company.name = item.company_name || symbol;
    if (!company.latest || eventTime(item) > eventTime(company.latest)) company.latest = item;
    companies.set(symbol, company);
  }

  return [...companies.values()].sort((left, right) => left.symbol.localeCompare(right.symbol));
}

function LoadingOrError({ loading, error }) {
  if (loading) return <div className="company-state" role="status">Loading saved company history…</div>;
  if (error) return <div className="banner-error company-error" role="alert">{error}</div>;
  return null;
}

export function CompaniesPage() {
  const { items, loading, error, lastUpdated } = useSavedAnnouncements();
  const [query, setQuery] = useState("");
  const companies = useMemo(() => groupCompanies(items), [items]);
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return companies;
    const exactSymbol = needle.toUpperCase();
    return companies
      .filter((company) =>
        `${company.symbol} ${company.name}`.toLowerCase().includes(needle)
      )
      .sort((left, right) => {
        const leftExact = left.symbol.toUpperCase() === exactSymbol;
        const rightExact = right.symbol.toUpperCase() === exactSymbol;
        if (leftExact !== rightExact) return leftExact ? -1 : 1;
        return left.symbol.localeCompare(right.symbol);
      });
  }, [companies, query]);

  return (
    <section className="page-section company-page" aria-label="Company directory">
      <div className="panel company-directory">
        <div className="company-page-heading">
          <div>
            <span className="home-eyebrow">NEPSE directory</span>
            <h2 className="company-page-title">Companies</h2>
            <p className="company-page-description">
              Search companies with saved dividend and right-share history.
            </p>
          </div>
          <span className="meta-pill">{companies.length} companies</span>
        </div>

        <label className="company-search-label" htmlFor="company-search">
          Search by symbol or company name
        </label>
        <input
          id="company-search"
          className="company-search"
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="e.g. NABIL, GVL, bank…"
        />

        <LoadingOrError loading={loading} error={error} />
        {!loading && !error && filtered.length === 0 && (
          <div className="company-state">
            {companies.length ? "No companies match that search." : "No saved company history is available yet."}
          </div>
        )}

        {!loading && !error && filtered.length > 0 && (
          <div className="company-grid">
            {filtered.map((company) => (
              <Link
                className="panel company-card"
                key={company.symbol}
                to={`/company/${encodeURIComponent(company.symbol)}`}
              >
                <span className="company-card-symbol">{company.symbol}</span>
                <span className="company-card-name">{company.name}</span>
                <span className="company-card-meta">
                  <span>{formatPrice(company.latest?.ltp)}</span>
                  <span>{company.items.length} records</span>
                </span>
              </Link>
            ))}
          </div>
        )}

        <p className="company-data-note">
          Company listings here are based on the saved corporate-action feed
          {lastUpdated ? `, last updated ${new Date(lastUpdated).toLocaleString()}` : ""}.
        </p>
      </div>
    </section>
  );
}

function summarizeAction(item) {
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

export function CompanyPage({ symbol }) {
  const normalizedSymbol = String(symbol || "").toUpperCase();
  const { items, loading, error, lastUpdated } = useSavedAnnouncements();
  const records = useMemo(
    () => items.filter((item) => String(item.symbol || "").toUpperCase() === normalizedSymbol),
    [items, normalizedSymbol]
  );
  const history = useMemo(() => companyHistory(records), [records]);
  const latest = useMemo(
    () => [...records].sort((left, right) => eventTime(right) - eventTime(left))[0],
    [records]
  );
  const name = records.find((item) => item.company_name)?.company_name || normalizedSymbol;

  return (
    <section className="page-section company-page" aria-label={`${name} company profile`}>
      <div className="panel company-profile">
        <Link className="company-back-link" to="/companies">← All companies</Link>
        <LoadingOrError loading={loading} error={error} />

        {!loading && !error && records.length === 0 && (
          <div className="company-state" role="status">
            No saved corporate-action history was found for {normalizedSymbol}.
          </div>
        )}

        {!loading && !error && records.length > 0 && (
          <>
            <div className="company-profile-heading">
              <div>
                <span className="home-eyebrow">Company profile</span>
                <h2 className="company-page-title">{name}</h2>
                <p className="company-profile-symbol">{normalizedSymbol}</p>
              </div>
              <span className="meta-pill live">Latest LTP&nbsp; {formatPrice(latest?.ltp)}</span>
            </div>

            <div className="company-profile-stats">
              <div className="panel company-stat">
                <span>Saved records</span>
                <strong>{records.length}</strong>
              </div>
              <div className="panel company-stat">
                <span>Most recent fiscal year</span>
                <strong>{latest?.fiscal_year || "—"}</strong>
              </div>
              <div className="panel company-stat">
                <span>Latest announcement</span>
                <strong>{latest?.announcement_date || "—"}</strong>
              </div>
            </div>

            <div className="company-history-heading">
              <div>
                <h3>Dividend &amp; right-share history</h3>
                <p>Saved NEPSE corporate-action records, newest fiscal year first.</p>
              </div>
              <Link className="btn-secondary company-all-announcements" to="/announcements">
                All announcements
              </Link>
            </div>

            <div className="company-history-wrap">
              <table className="company-history-table">
                <thead>
                  <tr>
                    <th>Fiscal year</th>
                    <th>Action</th>
                    <th>Bonus</th>
                    <th>Cash</th>
                    <th>Right</th>
                    <th>Book close</th>
                    <th>Status</th>
                    <th>Calculator</th>
                  </tr>
                </thead>
                <tbody>
                  {history.map((item, index) => {
                    const bonus = Number(item.bonus_percent) || 0;
                    const cash = Number(item.cash_percent) || 0;
                    const right = Number(item.right_percent) || 0;
                    const ltp = Number(item.ltp) || 0;
                    const key = `${item.fiscal_year || "unknown"}-${item.source_kind || "action"}-${index}`;
                    return (
                      <tr key={key}>
                        <td>{item.fiscal_year || "—"}</td>
                        <td>{summarizeAction(item)}</td>
                        <td>{formatPercent(bonus)}</td>
                        <td>{formatPercent(cash)}</td>
                        <td>{formatPercent(right)}</td>
                        <td>{item.book_close_date || "—"}</td>
                        <td><span className="meta-pill">{item.status_label || item.status || "—"}</span></td>
                        <td className="company-calculator-links">
                          {right > 0 && (
                            <Link to={`/calculator/adjustment?type=right&percent=${encodeURIComponent(right)}&ltp=${encodeURIComponent(ltp)}`}>
                              Adjust right
                            </Link>
                          )}
                          {(bonus > 0 || cash > 0) && (
                            <Link to={`/calculator/dividend?bonus=${encodeURIComponent(bonus)}&cash=${encodeURIComponent(cash)}&ltp=${encodeURIComponent(ltp)}`}>
                              Dividend
                            </Link>
                          )}
                          {right <= 0 && bonus <= 0 && cash <= 0 && "—"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="company-data-note">
              Profile data is limited to company names, latest saved prices, and corporate actions currently available in the announcements feed.
              {lastUpdated ? ` Feed updated ${new Date(lastUpdated).toLocaleString()}.` : ""}
            </p>
          </>
        )}
      </div>
    </section>
  );
}
