# NEPSE Toolkit

A responsive **React** and **FastAPI** web application for Nepal Stock Exchange (NEPSE) trade calculations and corporate announcement tracking. The React migration keeps the existing visual design and interaction patterns.

## Pages & Routes

- **Home (`/`)** - Overview and direct navigation into announcements and calculators.
- **Announcements (`/announcements`)** - NEPSE Dividend and Right Share tracker:
  - Filter by **Dividend** (`Bonus`, `Cash`, `Total`) or **Right** (`Right Share %`), plus symbol/company search.
  - Sort and filter **Book Close** dates (`Sort`, `Soon` upcoming soonest-first, `All Open` not yet closed).
  - Paginated (50 entries per page) with FY badges, status tags (`Proposed`, `AGM Notice`, `Approved`), and live LTP display.
  - Per-row three-dot action menu (`⋮`) to pre-fill **Calculate Dividend**, **Adjust Bonus Price**, or **Adjust Right Price**.
  - Cooldown-protected **Reload** (`180s` cooldown, full feed or single symbol lookup) that merges and saves live NEPSE records into storage.
- **Company profile (`/company/:symbol`)** - Current saved LTP and dividend/right-share history, with links to prefilled calculators.
- **Calculators (`/calculator`)**:
  - **Buy / Sell (`/calculator`)** - Net payable/receivable, NEPSE tiered broker commission slabs (`0.36%` down to `0.24%`, min Rs 10), `0.015%` SEBON fee, `Rs 25` CDSC DP charge, Individual/Institutional CGT (`5%`, `3.75%`, `10%`), and exact break-even sell price.
  - **Price Adjustment (`/calculator/adjustment`)** - Separate **Bonus Share** and **Right Share** post-book-close price adjustments.
  - **Dividend (`/calculator/dividend`)** - Bonus units, gross cash dividend, 5% tax on bonus & cash shares, and net receivable or tax shortfall payable.
  - **Share Averaging (`/calculator/averaging`)** - Dynamic multi-lot WACC calculator supporting secondary buy lots and par-value bonus/right/IPO lots.

## API Endpoints

- `GET /api/health` - Service health check.
- `GET /api/rates` - Current NEPSE broker slabs, fees, and CGT rules.
- `POST /api/buy-sell` - Buy/Sell trade calculation.
- `POST /api/adjustment` - Bonus or Right price adjustment calculation.
- `POST /api/dividend` - Dividend tax and unit calculation.
- `POST /api/averaging` - Multi-lot WACC calculation.
- `GET /api/dividends` - Returns saved NEPSE announcements from Neon when `DATABASE_URL` is set, otherwise the existing Blob/bundled/local storage.
- `POST /api/dividends/reload` - Cooldown-protected live NEPSE fetch (`{"symbol": "..."}` optional).
- `GET|POST /api/dividends/cron` - Scheduled full/batch NEPSE sync protected by `Authorization: Bearer <CRON_SECRET>`.

> **Disclaimer:** Calculations are estimates based on standard NEPSE, SEBON, and CDSC fee rules and are not investment or tax advice. Corporate announcements are sourced from NEPSE for personal, non-commercial informational use.

## Production Configuration (Vercel)

1. Create a **Neon** PostgreSQL project—either via **Vercel Marketplace** (Dashboard → Project → **Storage** / **Integrations** → **Neon Postgres**, or `vercel install neon`), or directly in the [Neon Console](https://console.neon.tech). Keep its region close to the Vercel Function region; if Vercel uses `iad1`, pick `aws-us-east-1`.
2. Install the updated backend requirements into `.venv` and apply the schema + import `api/data/dividends.json` once from a local checkout using the **direct** (unpooled) connection URL:

   ```bash
   uv pip install --python .venv/bin/python -r requirements.txt
   read -rsp 'Paste Neon direct connection URL: ' DATABASE_URL
   printf '\n'
   export DATABASE_URL
   .venv/bin/python -m api.db migrate --seed
   unset DATABASE_URL
   ```

3. If you added Neon manually instead of via Vercel Marketplace, copy the **pooled** connection string from Neon’s **Connect** dialog (its hostname contains `-pooler`), add it as `DATABASE_URL` in Vercel **Project Settings → Environment Variables** for **Production**, and redeploy so new functions pick it up. (Vercel Marketplace Neon injects `DATABASE_URL` and `DATABASE_URL_UNPOOLED` automatically; if you pull them locally with `vercel env pull .env.local`, `python -m api.db migrate --seed` automatically prefers `DATABASE_URL_UNPOOLED`.)
4. Set `CRON_SECRET` in Vercel Environment Variables to authorize `/api/dividends/cron`.
5. `vercel.json` configures twice-daily Vercel Schedules (`15 4 * * *` and `15 12 * * *` UTC) targeting `POST /api/dividends/cron`.

Keep both connection URLs out of git and chat. When `DATABASE_URL` is configured, the API reads and writes announcements in Neon; without it, the existing Blob/bundled/local storage remains active.

## Local Development & Tests

Install the backend and frontend dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
npm --prefix frontend install
```

Run the API and frontend in separate terminals:

```bash
.venv/bin/uvicorn api.index:app --reload --reload-dir api
```

```bash
npm --prefix frontend run dev
```

Open the Vite URL printed in the frontend terminal. Its `/api/*` requests are proxied to FastAPI on port `8000`. The database schema includes company profile, director, and financial-report tables; their data sync and profile API are still future work.

Run tests with:

```bash
.venv/bin/pytest -v
```
