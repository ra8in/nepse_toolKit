-- Neon PostgreSQL schema for company profiles and NEPSE corporate actions.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS fiscal_years (
    id BIGSERIAL PRIMARY KEY,
    nepse_fy_id INTEGER UNIQUE,
    fy_bs VARCHAR(9) NOT NULL UNIQUE,
    fy_ad VARCHAR(9),
    start_date DATE,
    end_date DATE,
    sort_order INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS companies (
    id BIGSERIAL PRIMARY KEY,
    nepse_security_id BIGINT UNIQUE,
    nepse_company_id BIGINT,
    symbol VARCHAR(20) NOT NULL UNIQUE,
    name TEXT NOT NULL,
    sector TEXT,
    regulatory_body TEXT,
    instrument_type VARCHAR(40),
    share_group VARCHAR(10),
    status CHAR(1),
    isin VARCHAR(20),
    face_value NUMERIC(10,2),
    listing_date DATE,
    listed_shares NUMERIC(18,2),
    paid_up_capital NUMERIC(20,2),
    public_percent NUMERIC(6,2),
    promoter_percent NUMERIC(6,2),
    email TEXT,
    website TEXT,
    contact_person TEXT,
    phone TEXT,
    address TEXT,
    town TEXT,
    description TEXT,
    logo_path TEXT,
    profile_updated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS company_directors (
    id BIGSERIAL PRIMARY KEY,
    company_id BIGINT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,
    designation TEXT,
    description TEXT,
    photo_path TEXT,
    is_active BOOLEAN NOT NULL DEFAULT true,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS company_directors_company_idx
    ON company_directors (company_id, is_active);

CREATE TABLE IF NOT EXISTS stock_prices (
    company_id BIGINT PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    ltp NUMERIC(12,2),
    close_price NUMERIC(12,2),
    previous_close NUMERIC(12,2),
    open_price NUMERIC(12,2),
    high_price NUMERIC(12,2),
    low_price NUMERIC(12,2),
    week_52_high NUMERIC(12,2),
    week_52_low NUMERIC(12,2),
    volume BIGINT,
    turnover NUMERIC(18,2),
    market_cap NUMERIC(20,2),
    business_date DATE,
    nepse_updated_at TIMESTAMPTZ,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS corporate_actions (
    id BIGSERIAL PRIMARY KEY,
    company_id BIGINT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    fiscal_year_id BIGINT REFERENCES fiscal_years(id),
    action_type VARCHAR(16) NOT NULL CHECK (action_type IN ('dividend', 'right')),
    sequence_no SMALLINT NOT NULL DEFAULT 1,
    bonus_percent NUMERIC(10,4),
    cash_percent NUMERIC(12,4),
    cash_is_per_share BOOLEAN NOT NULL DEFAULT false,
    right_percent NUMERIC(10,4),
    status VARCHAR(20) NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed', 'agm_notice', 'approved')),
    source_kind VARCHAR(24),
    announcement_date DATE,
    announcement_time VARCHAR(5),
    book_close_date DATE,
    last_trading_day DATE,
    agm_date DATE,
    headline TEXT,
    dedup_key TEXT NOT NULL,
    first_fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (company_id, dedup_key)
);

CREATE UNIQUE INDEX IF NOT EXISTS corporate_actions_fy_identity_idx
    ON corporate_actions (company_id, fiscal_year_id, action_type, sequence_no)
    WHERE fiscal_year_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS corporate_actions_announcement_idx
    ON corporate_actions (announcement_date DESC, announcement_time DESC);

CREATE INDEX IF NOT EXISTS corporate_actions_book_close_idx
    ON corporate_actions (book_close_date ASC)
    WHERE book_close_date IS NOT NULL;

CREATE INDEX IF NOT EXISTS corporate_actions_company_fy_idx
    ON corporate_actions (company_id, fiscal_year_id);

CREATE TABLE IF NOT EXISTS announcement_notices (
    id BIGSERIAL PRIMARY KEY,
    company_id BIGINT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    corporate_action_id BIGINT REFERENCES corporate_actions(id) ON DELETE SET NULL,
    fiscal_year_id BIGINT REFERENCES fiscal_years(id),
    source_kind VARCHAR(24) NOT NULL,
    nepse_notice_id BIGINT,
    nepse_application_id BIGINT,
    news_type TEXT,
    headline TEXT,
    news_body TEXT,
    pdf_path TEXT,
    agm_date DATE,
    agm_no INTEGER,
    agm_venue TEXT,
    published_at TIMESTAMPTZ,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS announcement_notices_nepse_identity_idx
    ON announcement_notices (source_kind, nepse_notice_id)
    WHERE nepse_notice_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS announcement_notices_company_published_idx
    ON announcement_notices (company_id, published_at DESC);

CREATE TABLE IF NOT EXISTS financial_reports (
    id BIGSERIAL PRIMARY KEY,
    company_id BIGINT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    fiscal_year_id BIGINT NOT NULL REFERENCES fiscal_years(id),
    nepse_report_id BIGINT UNIQUE,
    quarter VARCHAR(20) NOT NULL,
    report_type VARCHAR(30) NOT NULL,
    eps NUMERIC(10,2),
    pe_ratio NUMERIC(10,2),
    net_worth_per_share NUMERIC(12,2),
    profit_amount NUMERIC(20,2),
    paid_up_capital NUMERIC(20,2),
    submitted_date DATE,
    pdf_path TEXT,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (company_id, fiscal_year_id, quarter, report_type)
);

CREATE TABLE IF NOT EXISTS sync_state (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    batch_cursor INTEGER NOT NULL DEFAULT 0,
    total_companies INTEGER NOT NULL DEFAULT 0,
    last_reload_at TIMESTAMPTZ,
    last_price_sync_at TIMESTAMPTZ,
    last_profile_sync_at TIMESTAMPTZ,
    last_full_success_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO sync_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS sync_log (
    id BIGSERIAL PRIMARY KEY,
    source VARCHAR(24) NOT NULL,
    target_symbol VARCHAR(20),
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status VARCHAR(16) NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'success', 'partial', 'failed')),
    companies_checked INTEGER NOT NULL DEFAULT 0,
    rows_added INTEGER NOT NULL DEFAULT 0,
    rows_updated INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

CREATE TABLE IF NOT EXISTS nepse_holidays (
    id BIGSERIAL PRIMARY KEY,
    holiday_date DATE NOT NULL,
    ad_year INTEGER NOT NULL,
    description TEXT NOT NULL,
    source VARCHAR(24) NOT NULL DEFAULT 'nepse',
    nepse_holiday_id BIGINT,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (holiday_date, description)
);

CREATE INDEX IF NOT EXISTS nepse_holidays_year_idx
    ON nepse_holidays (ad_year, holiday_date);

CREATE TABLE IF NOT EXISTS nepse_holiday_years (
    ad_year INTEGER PRIMARY KEY,
    holiday_count INTEGER NOT NULL DEFAULT 0,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS market_indices (
    id BIGSERIAL PRIMARY KEY,
    nepse_index_id INTEGER NOT NULL UNIQUE,
    name TEXT NOT NULL,
    slug VARCHAR(64) NOT NULL UNIQUE,
    category VARCHAR(16) NOT NULL CHECK (category IN ('index', 'sub_index')),
    is_active BOOLEAN NOT NULL DEFAULT true,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS index_history (
    id BIGSERIAL PRIMARY KEY,
    index_id BIGINT NOT NULL REFERENCES market_indices(id) ON DELETE CASCADE,
    business_date DATE NOT NULL,
    open_index NUMERIC(14,4),
    high_index NUMERIC(14,4),
    low_index NUMERIC(14,4),
    close_index NUMERIC(14,4),
    abs_change NUMERIC(14,4),
    percent_change NUMERIC(10,4),
    turnover_value NUMERIC(22,2),
    turnover_volume BIGINT,
    total_transaction INTEGER,
    week_52_high NUMERIC(14,4),
    week_52_low NUMERIC(14,4),
    nepse_history_id BIGINT,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (index_id, business_date)
);

CREATE INDEX IF NOT EXISTS index_history_date_idx
    ON index_history (business_date DESC);

CREATE INDEX IF NOT EXISTS index_history_index_date_idx
    ON index_history (index_id, business_date DESC);
