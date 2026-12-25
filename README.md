# NEPSE Toolkit

An open-source, fast web app for tracking **Nepal Stock Exchange (NEPSE)** dividend and right-share announcements alongside everyday NEPSE trade calculators.

Announcements are synced into PostgreSQL and served with HTTP caching and client-side filtering, so visitors get fast page loads without hitting NEPSE or the database on every request.

## Highlights

- **Fast announcement feed** — Browse saved dividend and right-share disclosures instantly with client-side search, filtering, sorting, and pagination (50 rows on desktop, 10 on mobile).
- **Accurate notice parsing** — Handles bonus, cash (including per-share cash payouts), right shares, and explicit 0% dividend declarations. Converts Bikram Sambat (BS) book-close dates to AD and computes the last NEPSE trading day (Sun–Thu).
- **Smart filtering & sorting** — Filter by **Dividend** or **Right**, announcement date (**Today** / **This Week** in Nepal time), or symbol/company name, and sort by upcoming or open **Book Close** dates.
- **Company history pages** — Dedicated `/company/:symbol` pages with latest LTP, face value, status tags, and saved corporate-action history.
- **Calculator handoff** — Open **Calculate Dividend**, **Adjust Bonus Price**, or **Adjust Right Price** pre-filled straight from any row's action menu (`⋮`), including the company's synced face value.
- **Controlled live refreshes** — Visitors can trigger cooldown-protected **Check Updates** (`180s` shared cooldown, global feed or single symbol), while scheduled batch syncs keep records and face values up to date.

## Pages & Features

- **Home (`/`)** — Overview and quick links to announcements and calculators.
- **Announcements (`/announcements`)** — Dividend & right-share tracker with FY badges, status tags (`Proposed`, `AGM Notice`, `Approved`), book-close countdowns, LTP, date filters, and **Check Updates**.
- **Company Profile (`/company/:symbol`)** — Saved LTP, face value, full stored dividend/right history, and calculator shortcuts.
- **Calculators (`/calculator`)**
  - **Buy / Sell (`/calculator`)** — Net payable/receivable, tiered broker commission (`0.36%` down to `0.24%`, min Rs 10), `0.015%` SEBON fee, `Rs 25` CDSC DP charge, CGT (`5%`, `3.75%`, `10%`), and exact break-even sell price.
  - **Price Adjustment (`/calculator/adjustment`)** — Post-book-close adjustment for **Bonus** and **Right** shares.
  - **Dividend (`/calculator/dividend`)** — Bonus units, gross cash dividend, 5% dividend tax on bonus & cash shares, and net cash or tax shortfall payable.
  - **Share Averaging (`/calculator/averaging`)** — Multi-lot WACC calculator across secondary buy lots and par-value bonus, right, and IPO lots.

## How It Stays Fast

- **PostgreSQL + optional Upstash Redis** — PostgreSQL is the source of truth; when `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN` (or `KV_REST_API_URL` / `KV_REST_API_TOKEN`) are configured, public reads serve the JSON snapshot from Upstash Redis over HTTP without waking an idle database.
- **Client-side filtering** — Search, tab switches, date filters, and sorting run in the browser so cached API responses aren't fragmented into extra cache keys.
- **Adaptive CDN caching & tag purging** — Without Redis, read endpoints use short CDN TTLs (`60s` / `2m` SWR for `/api/dividends`, `5m` / `15m` SWR for company histories). With Redis and no CDN purge token, reads return `no-store` so every new visitor immediately gets fresh Redis data right after an update. When `VERCEL_TOKEN` + `VERCEL_PROJECT_ID` are also set, longer CDN caching (`15m` / `1d` SWR and `1h` / `1d` SWR) is paired with automatic `Vercel-Cache-Tag` purging on updates.
- **Fresh UI after updates** — Clicking **Check Updates** saves new disclosures, company profiles, and updated LTPs to PostgreSQL (and refreshes Upstash Redis) immediately, updates the open page from the uncached `POST` response (and keeps it across quick reloads via `sessionStorage`), purges CDN cache tags if configured, and uses `cooldown_until` timestamps so cached reads don't show stale countdowns.

## Tech Stack

- **Frontend:** React 19, Vite, React Router
- **Backend:** FastAPI, Pydantic, Uvicorn
- **Database & Cache:** PostgreSQL (`psycopg` 3), optional Upstash Redis (REST API)
- **NEPSE data:** `nepse-data-api`, `nepalify` (BS → AD date conversion)

## API Overview

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Service liveness check |
| `GET` | `/api/rates` | Current NEPSE commission slabs, fees, and CGT rules |
| `POST` | `/api/buy-sell` | Buy/Sell trade calculation |
| `POST` | `/api/adjustment` | Bonus or Right price adjustment calculation |
| `POST` | `/api/dividend` | Dividend tax and bonus unit calculation |
| `POST` | `/api/averaging` | Multi-lot WACC calculation |
| `GET` | `/api/dividends` | Saved announcements from PostgreSQL/Redis (`no-store` with Redis alone, or CDN-cached) |
| `GET` | `/api/company/:symbol` | Saved history for one company (`no-store` with Redis alone, or CDN-cached) |
| `POST` | `/api/dividends/reload` | Cooldown-protected live NEPSE update (`{"symbol": "..."}` optional, `no-store`) |
| `GET\|POST` | `/api/dividends/cron` | Batch NEPSE sync protected by `Authorization: Bearer <CRON_SECRET>` (`no-store`) |

## Quick Start

### Prerequisites

- Python `3.10+`
- Node.js `20.19+` or `22.12+`
- A PostgreSQL database (local Postgres, Neon, Supabase, etc.)

### 1. Clone and install dependencies

```bash
git clone https://github.com/ra8in/nepse_toolKit.git
cd nepse_toolKit

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

npm --prefix frontend install
```

### 2. Configure environment

Copy the example file and set `DATABASE_URL` (`.env` is ignored by git):

```bash
cp .env.example .env
```

`CRON_SECRET` is optional for local development — it is only needed if you want to trigger scheduled syncs on `/api/dividends/cron`. The API loads `.env.local` and `.env` automatically in local development.

### 3. Initialize and sync the database

```bash
.venv/bin/python -m api.db migrate
.venv/bin/python -m api.db sync
```

`sync` fetches recent disclosures and backfills active equity companies in rotating batches, including each company's face value (from NEPSE's `security.faceValue`, falling back to `paidUpCapital / stockListedShares`). Useful options:

- `--batch-size 50` — Companies checked per batch (default: `50`)
- `--batches N` — Limit how many batches run (default: one full pass)
- `--migrate` — Apply schema migrations before syncing

### 4. Run locally

Start the FastAPI backend and Vite frontend in separate terminals:

```bash
.venv/bin/uvicorn api.index:app --reload --reload-dir api
```

```bash
npm --prefix frontend run dev
```

Open the local URL printed by Vite. Requests to `/api/*` are proxied to FastAPI on port `8000`.

### 5. Run tests

```bash
.venv/bin/pytest -v
```

To create a production frontend bundle:

```bash
npm --prefix frontend run build
```

## Self-Hosting & Scheduled Syncs

Any host that can run a FastAPI backend, serve the static `frontend/dist` build, and connect to PostgreSQL can run NEPSE Toolkit:

1. Set `DATABASE_URL` (and `DATABASE_URL_UNPOOLED` if your provider separates direct migration URLs) and `CRON_SECRET`.
2. Optionally add Upstash Redis (`UPSTASH_REDIS_REST_URL` + `UPSTASH_REDIS_REST_TOKEN`, or `KV_REST_API_URL` + `KV_REST_API_TOKEN` from Vercel Marketplace) for fast cold-start reads without waking Postgres.
3. Optionally set `VERCEL_TOKEN` (plus `VERCEL_PROJECT_ID` / `VERCEL_TEAM_ID` if not auto-exposed) if deploying on Vercel and you want long CDN caching with immediate cache-tag purging on **Check Updates** and scheduled syncs.
4. Run `python -m api.db migrate` and an initial `python -m api.db sync`.
5. Schedule a periodic `POST /api/dividends/cron` request with `Authorization: Bearer <CRON_SECRET>` to keep announcements and face values fresh.

A ready-to-use `vercel.json` is included if you prefer deploying on Vercel (it schedules `/api/dividends/cron` twice daily at `04:15` and `12:15` UTC). Keep database URLs and secrets out of git.

## Project Structure

```text
api/
  index.py        FastAPI app, routes, error handling, and cache headers
  cache.py        Upstash Redis REST snapshot and cooldown cache helper
  dividends.py    NEPSE fetcher, notice parser, merge logic, and cooldown service
  calculator.py   NEPSE fee, tax, adjustment, dividend, and WACC calculators
  db.py           PostgreSQL persistence and migrate/sync CLI
  schema.sql      Database schema
frontend/
  src/            React app, routes, controller, styles, and CompanyPage
tests/            Pytest suite for calculators, database sync, parsing, and caching
```

## Contributing

Issues and pull requests are welcome! Feel free to report parsing edge cases (especially unusual NEPSE notice wording), UI improvements, or calculator bugs.

Before opening a PR, please run:

```bash
.venv/bin/pytest -v
npm --prefix frontend run build
```

## Data Credit

Corporate announcement and market data comes from **NEPSE** through [`nepse-data-api`](https://pypi.org/project/nepse-data-api/), for non-commercial, educational use.

## Disclaimer

Calculations are estimates only, not financial, investment, or tax advice. Broker commissions, regulatory fees, and tax rates may be out of date — verify against current NEPSE, SEBON, and CDSC rules before making any financial decision.

## License

Released under the [MIT License](LICENSE).
