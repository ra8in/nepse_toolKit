import { getRouteView, TAB_PATHS } from "./routes.js";
import {
  formatCashDisplay,
  formatDividendPct,
  formatNepaliNumber,
  formatTotalDividend,
  isDividendRow,
  isRightOnlyRow,
} from "./dividendFormat.js";

export function createToolkitController({ navigate }) {
  const PAGE_KEYS = ["home", "calculator", "announcements"];
  const TAB_KEYS = ["buysell", "adjustment", "dividend", "averaging"];
  const DIVIDENDS_DESKTOP_PAGE_SIZE = 50;
  const DIVIDENDS_MOBILE_PAGE_SIZE = 10;
  const RELOAD_SNAPSHOT_STORAGE_KEY = "nepse_dividends_reload_snapshot_v1";
  const RELOAD_SNAPSHOT_TTL_MS = 10 * 60 * 1000;

  const state = {
    page: "home",
    tab: "buysell",
    buysell: {
      mode: "buy",
      isWaccEntry: false,
      taxBracket: "short", // 'short' | 'long' | 'institutional'
    },
    adjustment: {
      type: "bonus",
    },
    dividend: {
      mode: "dividend", // 'dividend' | 'right'
    },
    avgRows: [{ id: 1, qty: "", price: "", lot_type: "buy" }],
    nextRowId: 2,
    dividends: {
      items: [],
      lastUpdated: null,
      reloadedAt: null,
      loadError: false,
      filterType: "dividends",
      bookCloseSort: "none", // 'none' | 'today' | 'soon' | 'open'
      announcedFilter: "none", // 'none' | 'today' | 'week'
      search: "",
      page: 1,
      cooldownUntilMs: 0,
      cooldownTimer: null,
      loading: false,
    },
  };

  const debounceTimers = {};
  let activeMenuTrigger = null;
  let dividendsPageSize = getDividendsPageSize();

  function getDividendsPageSize() {
    return window.matchMedia("(max-width: 759px)").matches
      ? DIVIDENDS_MOBILE_PAGE_SIZE
      : DIVIDENDS_DESKTOP_PAGE_SIZE;
  }

  function formatRs(value, { signed = false } = {}) {
    const num = Number(value);
    if (!Number.isFinite(num)) return "Rs 0.00";
    if (signed && num > 0) return `+Rs ${formatNepaliNumber(num, 2)}`;
    if (num < 0) return `-Rs ${formatNepaliNumber(Math.abs(num), 2)}`;
    return `Rs ${formatNepaliNumber(num, 2)}`;
  }

  function formatShares(value) {
    const num = Number(value);
    if (!Number.isFinite(num)) return "0";
    if (Number.isInteger(num)) return formatNepaliNumber(num, 0);
    return formatNepaliNumber(num, 2).replace(/\.?0+$/, "");
  }

  function formatPct(value, { signed = false } = {}) {
    const num = Number(value);
    if (!Number.isFinite(num)) return "0.00%";
    const prefix = signed && num > 0 ? "+" : "";
    return `${prefix}${num.toFixed(2)}%`;
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = String(text);
    return div.innerHTML;
  }

  function updateBrowserUrl(targetPath, { replace = false } = {}) {
    try {
      const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
      if (current === targetPath) return;
      navigate(targetPath, { replace });
    } catch {
      // ignore if history API restricted
    }
  }

  function getPagePath(pageKey) {
    if (pageKey === "home") return "/";
    if (pageKey === "announcements") return "/announcements";
    if (pageKey === "calendar") return "/calendar";
    if (pageKey === "public-issues") return "/public-issues";
    if (pageKey === "sebon") return "/sebon/ipo/pipeline";
    return TAB_PATHS[state.tab] || "/calculator";
  }

  function switchPage(pageKey, { updateUrl = true, replace = false } = {}) {
    const routedPages = [
      "company",
      "calendar",
      "public-issues",
      "sebon",
      "sebon-approved-detail",
      "sebon-pipeline-detail",
    ];
    if (!PAGE_KEYS.includes(pageKey) && !routedPages.includes(pageKey)) return;
    closeRowActionMenu();
    state.page = pageKey;
    for (const key of PAGE_KEYS) {
      const button = document.getElementById(`nav-${key}`);
      const section = document.getElementById(`page-${key}`);
      const active = key === pageKey;
      button?.classList.toggle("active", active);
      if (button && key !== "home") {
        button.setAttribute("aria-current", active ? "page" : "false");
      }
      if (section) section.hidden = !active;
    }
    if (updateUrl) {
      updateBrowserUrl(getPagePath(pageKey), { replace });
    }
  }

  function switchTab(tabKey, { updateUrl = true, replace = false } = {}) {
    if (!TAB_KEYS.includes(tabKey)) return;
    state.tab = tabKey;
    switchPage("calculator", { updateUrl: false });
    for (const key of TAB_KEYS) {
      const button = document.getElementById(`tab-${key}`);
      const panel = document.getElementById(`panel-${key}`);
      const active = key === tabKey;
      button?.setAttribute("aria-selected", active ? "true" : "false");
      if (panel) panel.hidden = !active;
    }
    if (updateUrl) {
      updateBrowserUrl(TAB_PATHS[tabKey] || "/calculator", { replace });
    }
  }

  function resolveFaceValue(raw) {
    const val = Number(raw);
    return Number.isFinite(val) && val > 0 ? val : 100;
  }

  function resolveDividendCashPercent(item, faceValue) {
    const cash = Number(item?.cash_percent) || 0;
    if (item?.cash_is_per_share && cash > 0) {
      return Number(((cash * 100) / resolveFaceValue(faceValue)).toFixed(4));
    }
    return cash;
  }

  function applyDividendPrefill({
    bonus = 0,
    cash = 0,
    ltp = 0,
    faceValue = 100,
    bonusForAdj = bonus,
    rightForAdj = 0,
  } = {}) {
    const form = document.getElementById("form-dividend");
    if (!form) return;
    const resolvedFace = resolveFaceValue(faceValue);
    form.querySelector('[name="bonus_percent"]').value = String(Number(bonus) || 0);
    form.querySelector('[name="cash_percent"]').value = String(Number(cash) || 0);
    const rightInput = form.querySelector('[name="right_percent"]');
    if (rightInput) rightInput.value = String(Number(rightForAdj) || 0);
    form.querySelector('[name="face_value"]').value = String(resolvedFace);
    clearErrors(form, document.getElementById("error-banner-dividend"));

    if (Number(bonusForAdj) > 0 || Number(rightForAdj) > 0) {
      const adjType = Number(bonusForAdj) > 0 ? "bonus" : "right";
      const pct = adjType === "bonus" ? bonusForAdj : rightForAdj;
      applyAdjustmentPrefill({ type: adjType, percent: pct, ltp, paidUp: resolvedFace, autoRun: true });
    }
  }

  function applyAdjustmentPrefill({
    type = "bonus",
    percent = 0,
    ltp = 0,
    paidUp = 100,
    autoRun = true,
  } = {}) {
    const adjType = type === "right" ? "right" : "bonus";
    state.adjustment.type = adjType;
    syncAdjustmentUI();
    const form = document.getElementById("form-adjustment");
    if (!form) return;
    form.querySelector('[name="percent"]').value = String(Number(percent) || 0);
    const paidInput = form.querySelector('[name="paid_up"]');
    if (paidInput) {
      paidInput.value = String(resolveFaceValue(paidUp));
    }
    if (Number(ltp) > 0) {
      form.querySelector('[name="ltp"]').value = String(ltp);
    }
    clearErrors(form, document.getElementById("error-banner-adjustment"));
    if (autoRun && Number(ltp) > 0 && Number(percent) > 0) {
      runAdjustment({ silentOnIncomplete: true });
    }
  }

  function applyRoute(routePath, queryString, { updateUrl = false, replace = false } = {}) {
    const { page, tab } = getRouteView(routePath);
    if (page === "home") {
      switchPage("home", { updateUrl, replace });
      return;
    }
    if (page === "announcements") {
      switchPage("announcements", { updateUrl, replace });
      return;
    }
    if (
      page === "company" ||
      page === "calendar" ||
      page === "public-issues" ||
      page === "sebon" ||
      page === "sebon-approved-detail" ||
      page === "sebon-pipeline-detail"
    ) {
      switchPage(page, { updateUrl, replace });
      return;
    }

    const targetTab = tab || "buysell";
    if (queryString) {
      const params = new URLSearchParams(queryString);
      if (targetTab === "dividend" && (params.has("bonus") || params.has("cash"))) {
        const bonus = Number(params.get("bonus") || 0);
        const cash = Number(params.get("cash") || 0);
        const ltp = Number(params.get("ltp") || 0);
        const faceValue = resolveFaceValue(params.get("face_value"));
        applyDividendPrefill({ bonus, cash, ltp, faceValue });
        switchTab("dividend", { updateUrl, replace });
        const qtyInput = document.querySelector('#form-dividend [name="qty"]');
        if (qtyInput && qtyInput.value.trim()) {
          runDividend({ silentOnIncomplete: true });
        } else {
          qtyInput?.focus();
        }
        return;
      }
      if (targetTab === "adjustment" && (params.has("type") || params.has("percent"))) {
        const adjType = params.get("type") === "right" ? "right" : "bonus";
        const percent = Number(params.get("percent") || 0);
        const ltp = Number(params.get("ltp") || 0);
        const paidUp = resolveFaceValue(params.get("paid_up"));
        applyAdjustmentPrefill({ type: adjType, percent, ltp, paidUp, autoRun: true });
        switchTab("adjustment", { updateUrl, replace });
        if (!(ltp > 0)) {
          document.querySelector('#form-adjustment [name="ltp"]')?.focus();
        }
        return;
      }
    }

    switchTab(targetTab, { updateUrl, replace });
  }

  function resolveRouteAndPrefill(
    pathname = window.location.pathname,
    search = window.location.search,
    hash = window.location.hash
  ) {
    const searchParams = new URLSearchParams(String(search).replace(/^\?/, ""));
    const redirectedPath = searchParams.get("p");
    if (redirectedPath) {
      searchParams.delete("p");
      const remainingQuery = searchParams.toString();
      const restoredUrl = remainingQuery ? `${redirectedPath}?${remainingQuery}` : redirectedPath;
      updateBrowserUrl(restoredUrl, { replace: true });
      applyRoute(redirectedPath, remainingQuery, { updateUrl: false });
      return;
    }

    const rawHash = String(hash).replace(/^#/, "");
    if (rawHash) {
      const [hashRoute, hashQuery = ""] = rawHash.split("?");
      const { page, tab, symbol } = getRouteView(hashRoute);
      const canonicalPath =
        page === "home"
          ? "/"
          : page === "announcements"
            ? "/announcements"
            : page === "company"
              ? `/company/${encodeURIComponent(symbol)}`
              : TAB_PATHS[tab || "buysell"];
      const canonicalUrl = hashQuery ? `${canonicalPath}?${hashQuery}` : canonicalPath;
      updateBrowserUrl(canonicalUrl, { replace: true });
      applyRoute(canonicalPath, hashQuery, { updateUrl: false });
      return;
    }

    applyRoute(pathname, String(search).replace(/^\?/, ""), { updateUrl: false });
  }

  function navigateToRoute(href) {
    const url = new URL(href, window.location.origin);
    navigate(`${url.pathname}${url.search}${url.hash}`);
  }

  function clearErrors(form, banner) {
    banner.hidden = true;
    banner.textContent = "";
    for (const input of form.querySelectorAll("input")) {
      input.classList.remove("input-error");
    }
    for (const errSpan of form.querySelectorAll(".field-error")) {
      errSpan.textContent = "";
    }
  }

  function showFieldErrors(form, banner, errors, fallbackMessage) {
    let matched = false;
    if (errors && typeof errors === "object") {
      for (const [field, msg] of Object.entries(errors)) {
        const input = form.querySelector(`[name="${field}"]`);
        const span = form.querySelector(`[data-error-for="${field}"]`);
        if (input) input.classList.add("input-error");
        if (span) {
          span.textContent = msg;
          matched = true;
        }
      }
    }
    if (!matched || fallbackMessage) {
      banner.textContent = fallbackMessage || "Check the highlighted inputs.";
      banner.hidden = false;
    }
  }

  function parseField(form, name, rule) {
    const input = form.querySelector(`[name="${name}"]`);
    const raw = (input?.value ?? "").trim().replace(/,/g, "");

    if (!raw) {
      return {
        error: rule.allowZero
          ? `${rule.label} is required (enter 0 if none).`
          : `${rule.label} is required.`,
      };
    }

    const num = Number(raw);
    if (!Number.isFinite(num)) {
      return { error: `${rule.label} must be a valid number.` };
    }
    if (rule.integer && !Number.isInteger(num)) {
      return { error: `${rule.label} must be a whole number.` };
    }
    if (rule.allowZero) {
      if (num < 0) return { error: `${rule.label} cannot be negative.` };
    } else if (num <= 0) {
      return { error: `${rule.label} must be greater than 0.` };
    }

    return { value: rule.integer ? num : raw };
  }

  async function postJson(endpoint, payload) {
    const response = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(
        (data && data.message) || "Unable to calculate with those inputs."
      );
      error.errors = data?.errors || null;
      throw error;
    }
    return data;
  }

  function scheduleAutoCalc(key, fn) {
    clearTimeout(debounceTimers[key]);
    debounceTimers[key] = setTimeout(fn, 260);
  }

  // --- 1. BUY / SELL ---
  function renderBuySellStandby() {
    const isSell = state.buysell.mode === "sell";
    document.getElementById("result-buysell").innerHTML = `
      <div class="standby">
        <div>
          <div class="standby-eyebrow">${isSell ? "Sell Settlement" : "Buy Settlement"}</div>
          <h2 class="standby-title">${
            isSell
              ? "Calculate net bank receivable &amp; break-even"
              : "Calculate total purchase cost"
          }</h2>
          <p class="standby-desc">${
            isSell
              ? "Accounts for buy &amp; sell commissions, SEBON fees, DP charges, and capital gains tax."
              : "Includes NEPSE tiered broker commission, 0.015% SEBON fee, and Rs 25 DP charge."
          }</p>
        </div>
        <div class="formula-box">
          <div class="formula-row"><span>Broker Commission</span><span>0.24% - 0.36% (min Rs 10)</span></div>
          <div class="formula-row"><span>SEBON Fee</span><span>0.015% per trade</span></div>
          <div class="formula-row"><span>DP Charge</span><span>Rs 25.00 per trade</span></div>
          ${
            isSell
              ? '<div class="formula-row"><span>CGT (on profit)</span><span>5% / 3.75% / 10%</span></div>'
              : ""
          }
        </div>
      </div>
    `;
  }

  function renderBuySellResult(data) {
    const container = document.getElementById("result-buysell");
    if (data.mode === "buy") {
      const minNote = data.min_commission_applied ? " · min Rs 10" : "";
      const feePct = ((data.total_charges / data.share_amount) * 100).toFixed(2);
      container.innerHTML = `
        <div class="kpi-head">
          <span class="kpi-eyebrow">Total Payable</span>
          <span class="kpi-tag">${data.commission_rate_pct}% slab${minNote}</span>
        </div>
        <div class="kpi-value">${formatRs(data.total_cost)}</div>

        <div class="kpi-strip">
          <div>
            <span class="strip-item-label">Effective Cost / Share</span>
            <span class="strip-item-val">${formatRs(data.effective_price)}</span>
          </div>
          <div>
            <span class="strip-item-label">Total Charges (${feePct}%)</span>
            <span class="strip-item-val">${formatRs(data.total_charges)}</span>
          </div>
        </div>

        <dl class="ledger">
          <div class="ledger-row">
            <dt>Share Value (${formatShares(data.qty)} × ${formatRs(data.price)})</dt>
            <dd>${formatRs(data.share_amount)}</dd>
          </div>
          <div class="ledger-row add">
            <dt>Broker Commission (${data.commission_rate_pct}%)</dt>
            <dd>+ ${formatRs(data.commission)}</dd>
          </div>
          <div class="ledger-row add">
            <dt>SEBON Regulatory Fee (0.015%)</dt>
            <dd>+ ${formatRs(data.sebon_fee)}</dd>
          </div>
          <div class="ledger-row add">
            <dt>DP Transfer Fee</dt>
            <dd>+ ${formatRs(data.dp_fee)}</dd>
          </div>
          <div class="ledger-row total pos">
            <dt>Total Buying Cost</dt>
            <dd>${formatRs(data.total_cost)}</dd>
          </div>
        </dl>
      `;
      return;
    }

    const minNote = data.min_commission_applied ? " · min Rs 10" : "";
    const profitClass = data.is_profit ? "positive" : "negative";
    const rowProfitClass = data.is_profit ? "pos" : "sub";
    const totalSellCharges = Number(data.total_charges) || 0;

    // Stacked composition bar relative to gross sell value (when profitable)
    let compBarHtml = "";
    if (data.share_amount > 0 && data.net_profit >= 0) {
      const denom = data.share_amount;
      const costW = Math.max(0, (data.total_cost_basis / denom) * 100);
      const feeW = Math.max(0, (totalSellCharges / denom) * 100);
      const taxW = Math.max(0, (data.cgt / denom) * 100);
      const profitW = Math.max(0, 100 - costW - feeW - taxW);
      compBarHtml = `
        <div class="comp-wrap">
          <div class="comp-bar" aria-label="Sell proceeds breakdown">
            <div class="comp-seg cost" style="width:${costW.toFixed(2)}%"></div>
            <div class="comp-seg fees" style="width:${feeW.toFixed(2)}%"></div>
            <div class="comp-seg tax" style="width:${taxW.toFixed(2)}%"></div>
            <div class="comp-seg profit" style="width:${profitW.toFixed(2)}%"></div>
          </div>
          <div class="comp-legend">
            <span class="legend-item"><span class="dot cost"></span>Cost basis</span>
            <span class="legend-item"><span class="dot fees"></span>Sell fees</span>
            <span class="legend-item"><span class="dot tax"></span>CGT</span>
            <span class="legend-item"><span class="dot profit"></span>Net profit</span>
          </div>
        </div>
      `;
    }

    container.innerHTML = `
      <div class="kpi-head">
        <span class="kpi-eyebrow">Net Bank Receivable</span>
        <span class="kpi-tag">${escapeHtml(data.holding_period)} · ${data.cgt_rate_pct}% CGT</span>
      </div>
      <div class="kpi-value ${profitClass}">${formatRs(data.net_receivable)}</div>

      <div class="kpi-strip">
        <div>
          <span class="strip-item-label">${data.is_profit ? "Net Profit" : "Net Loss"} (${formatPct(data.return_pct, { signed: true })})</span>
          <span class="strip-item-val ${profitClass}">${formatRs(data.net_profit, { signed: true })}</span>
        </div>
        <div>
          <span class="strip-item-label">Break-Even Price <button type="button" class="inline-action" data-set-sell="${data.break_even_price}">Test</button></span>
          <span class="strip-item-val">${formatRs(data.break_even_price)}</span>
        </div>
      </div>

      ${compBarHtml}

      <dl class="ledger">
        <div class="ledger-row">
          <dt>Gross Sell (${formatShares(data.qty)} × ${formatRs(data.price)})</dt>
          <dd>${formatRs(data.share_amount)}</dd>
        </div>
        <div class="ledger-row sub">
          <dt>Sell Commission (${data.commission_rate_pct}%${minNote})</dt>
          <dd>- ${formatRs(data.commission)}</dd>
        </div>
        <div class="ledger-row sub">
          <dt>Sell SEBON Fee (0.015%)</dt>
          <dd>- ${formatRs(data.sebon_fee)}</dd>
        </div>
        <div class="ledger-row sub">
          <dt>Sell DP Fee</dt>
          <dd>- ${formatRs(data.dp_fee)}</dd>
        </div>
        <div class="ledger-row sub">
          <dt>Capital Gains Tax (${data.cgt_rate_pct}%)</dt>
          <dd>- ${formatRs(data.cgt)}</dd>
        </div>
        <div class="ledger-row">
          <dt>${data.is_wacc_entry ? "WACC Cost Basis" : "Buy Cost Basis (incl. fees)"}</dt>
          <dd>${formatRs(data.total_cost_basis)}</dd>
        </div>
        <div class="ledger-row">
          <dt>Effective Return / Share</dt>
          <dd>${formatRs(data.return_per_share)}</dd>
        </div>
        <div class="ledger-row total ${rowProfitClass}">
          <dt>${data.is_profit ? "Net Profit" : "Net Loss"}</dt>
          <dd>${formatRs(data.net_profit, { signed: true })}</dd>
        </div>
      </dl>
    `;

    container.querySelector("[data-set-sell]")?.addEventListener("click", (e) => {
      const targetPrice = e.currentTarget.getAttribute("data-set-sell");
      const priceInput = document.getElementById("bs-price");
      priceInput.value = targetPrice;
      runBuySell({ silentOnIncomplete: false });
    });
  }

  function syncBuySellUI() {
    const isSell = state.buysell.mode === "sell";
    document.querySelectorAll("[data-buysell-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.buysellMode === state.buysell.mode);
    });
    document.getElementById("bs-price-label").textContent = isSell
      ? "Selling Price"
      : "Buying Price";
    document.getElementById("sell-options").hidden = !isSell;
    document.getElementById("bs-purchase-label").textContent = state.buysell.isWaccEntry
      ? "Your WACC"
      : "Original Buy Price";
    document.getElementById("submit-buysell").textContent = isSell
      ? "Calculate Net Proceeds"
      : "Calculate Buy Cost";

    document.querySelectorAll("[data-cost-mode]").forEach((btn) => {
      btn.classList.toggle(
        "active",
        (btn.dataset.costMode === "wacc") === state.buysell.isWaccEntry
      );
    });
    document.querySelectorAll("[data-tax-bracket]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.taxBracket === state.buysell.taxBracket);
    });
  }

  async function runBuySell({ silentOnIncomplete = false } = {}) {
    const form = document.getElementById("form-buysell");
    const banner = document.getElementById("error-banner-buysell");
    const submitBtn = document.getElementById("submit-buysell");

    const qtyRes = parseField(form, "qty", { label: "Quantity", integer: true, allowZero: false });
    const priceRes = parseField(form, "price", { label: "Price", integer: false, allowZero: false });
    const errors = {};
    if (qtyRes.error) errors.qty = qtyRes.error;
    if (priceRes.error) errors.price = priceRes.error;

    const bracket = state.buysell.taxBracket;
    const payload = {
      mode: state.buysell.mode,
      qty: qtyRes.value,
      price: priceRes.value,
      is_wacc_entry: state.buysell.isWaccEntry,
      investor_type: bracket === "institutional" ? "institutional" : "individual",
      holding_period: bracket === "long" ? "long" : "short",
    };

    if (state.buysell.mode === "sell") {
      const pRes = parseField(form, "purchase_price", {
        label: state.buysell.isWaccEntry ? "Your WACC" : "Original buy price",
        integer: false,
        allowZero: false,
      });
      if (pRes.error) errors.purchase_price = pRes.error;
      else payload.purchase_price = pRes.value;
    }

    if (Object.keys(errors).length > 0) {
      if (silentOnIncomplete && Object.values(errors).some((m) => m.includes("required"))) {
        renderBuySellStandby();
        return;
      }
      clearErrors(form, banner);
      showFieldErrors(form, banner, errors);
      return;
    }

    clearErrors(form, banner);
    submitBtn.disabled = true;
    try {
      const result = await postJson("/api/buy-sell", payload);
      renderBuySellResult(result);
    } catch (err) {
      showFieldErrors(form, banner, err.errors, err.message);
    } finally {
      submitBtn.disabled = false;
    }
  }

  // --- 2. PRICE ADJUSTMENT ---
  function renderAdjustmentStandby() {
    const isRight = state.adjustment.type === "right";
    document.getElementById("result-adjustment").innerHTML = `
      <div class="standby">
        <div>
          <div class="standby-eyebrow">${isRight ? "Right Share Adjustment" : "Bonus Share Adjustment"}</div>
          <h2 class="standby-title">Book-closure theoretical price</h2>
          <p class="standby-desc">${
            isRight
              ? "Computes the ex-right price factoring in the subscription paid-up value (usually Rs 100)."
              : "Computes the ex-bonus market price based on the declared bonus share percentage."
          }</p>
        </div>
        <div class="formula-box">
          <div class="formula-row">
            <span>Formula</span>
            <span>${
              isRight
                ? "(LTP + PaidUp × Right%) ÷ (1 + Right%)"
                : "LTP ÷ (1 + Bonus%)"
            }</span>
          </div>
          <div class="formula-row">
            <span>Scope</span>
            <span>Calculated independently</span>
          </div>
        </div>
      </div>
    `;
  }

  function renderAdjustmentResult(data) {
    const isRight = data.type === "right";
    const ratio = (data.percent / 100).toFixed(4).replace(/\.?0+$/, "");
    const formulaLine = isRight
      ? `(${formatRs(data.ltp)} + ${formatRs(data.paid_up)} × ${ratio}) ÷ ${(1 + data.percent / 100).toFixed(4).replace(/\.?0+$/, "")}`
      : `${formatRs(data.ltp)} ÷ ${(1 + data.percent / 100).toFixed(4).replace(/\.?0+$/, "")}`;

    document.getElementById("result-adjustment").innerHTML = `
      <div class="kpi-head">
        <span class="kpi-eyebrow">Adjusted Ex-${isRight ? "Right" : "Bonus"} Price</span>
        <span class="kpi-tag">${data.percent}% ${isRight ? "Right" : "Bonus"}</span>
      </div>
      <div class="kpi-value positive">${formatRs(data.adjusted_price)}</div>

      <div class="kpi-strip">
        <div>
          <span class="strip-item-label">Price Change vs LTP</span>
          <span class="strip-item-val">${formatRs(data.price_change, { signed: true })}</span>
        </div>
        <div>
          <span class="strip-item-label">Adjustment %</span>
          <span class="strip-item-val">${formatPct(data.price_change_pct, { signed: true })}</span>
        </div>
      </div>

      <dl class="ledger">
        <div class="ledger-row">
          <dt>Pre-Closure LTP</dt>
          <dd>${formatRs(data.ltp)}</dd>
        </div>
        <div class="ledger-row">
          <dt>${isRight ? "Right Share %" : "Bonus Share %"}</dt>
          <dd>${data.percent}%</dd>
        </div>
        ${
          isRight
            ? `<div class="ledger-row"><dt>Paid-Up Value</dt><dd>${formatRs(data.paid_up)}</dd></div>`
            : ""
        }
        <div class="ledger-row">
          <dt>Applied Formula</dt>
          <dd>${escapeHtml(formulaLine)}</dd>
        </div>
        <div class="ledger-row total pos">
          <dt>Adjusted Price / Share</dt>
          <dd>${formatRs(data.adjusted_price)}</dd>
        </div>
      </dl>
    `;
  }

  function syncAdjustmentUI() {
    const isRight = state.adjustment.type === "right";
    document.querySelectorAll("[data-adj-type]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.adjType === state.adjustment.type);
    });
    document.getElementById("adj-percent-label").textContent = isRight
      ? "Right Share %"
      : "Bonus Share %";
    document.getElementById("adj-paidup-wrap").hidden = !isRight;
  }

  async function runAdjustment({ silentOnIncomplete = false } = {}) {
    const form = document.getElementById("form-adjustment");
    const banner = document.getElementById("error-banner-adjustment");
    const submitBtn = document.getElementById("submit-adjustment");

    const ltpRes = parseField(form, "ltp", { label: "Pre-book-closure price (LTP)", integer: false, allowZero: false });
    const pctRes = parseField(form, "percent", {
      label: state.adjustment.type === "bonus" ? "Bonus share %" : "Right share %",
      integer: false,
      allowZero: true,
    });
    const errors = {};
    if (ltpRes.error) errors.ltp = ltpRes.error;
    if (pctRes.error) errors.percent = pctRes.error;

    const payload = {
      type: state.adjustment.type,
      ltp: ltpRes.value,
      percent: pctRes.value,
    };

    if (state.adjustment.type === "right") {
      const paidRes = parseField(form, "paid_up", { label: "Paid-up value", integer: false, allowZero: false });
      if (paidRes.error) errors.paid_up = paidRes.error;
      else payload.paid_up = paidRes.value;
    }

    if (Object.keys(errors).length > 0) {
      if (silentOnIncomplete && Object.values(errors).some((m) => m.includes("required"))) {
        renderAdjustmentStandby();
        return;
      }
      clearErrors(form, banner);
      showFieldErrors(form, banner, errors);
      return;
    }

    clearErrors(form, banner);
    submitBtn.disabled = true;
    try {
      const result = await postJson("/api/adjustment", payload);
      renderAdjustmentResult(result);
    } catch (err) {
      showFieldErrors(form, banner, err.errors, err.message);
    } finally {
      submitBtn.disabled = false;
    }
  }

  // --- 3. DIVIDEND & RIGHT ---
  function syncDividendModeUI() {
    const isRight = state.dividend.mode === "right";
    document.querySelectorAll("[data-div-calc-mode]").forEach((btn) => {
      const active = btn.dataset.divCalcMode === state.dividend.mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    const bonusCashWrap = document.getElementById("div-bonus-cash-wrap");
    const rightWrap = document.getElementById("div-right-wrap");
    const submitBtn = document.getElementById("submit-dividend");
    const faceLabel = document.querySelector('label[for="div-face"]');
    if (bonusCashWrap) bonusCashWrap.hidden = isRight;
    if (rightWrap) rightWrap.hidden = !isRight;
    if (faceLabel) {
      faceLabel.textContent = isRight ? "Issue Price" : "Par / Face Value";
    }
    if (submitBtn) {
      submitBtn.textContent = isRight ? "Calculate Right Shares" : "Calculate Dividend";
    }
  }

  function renderDividendStandby() {
    const isRight = state.dividend.mode === "right";
    document.getElementById("result-dividend").innerHTML = isRight
      ? `
      <div class="standby">
        <div>
          <div class="standby-eyebrow">Right Share Entitlement</div>
          <h2 class="standby-title">Eligible shares &amp; application cost</h2>
          <p class="standby-desc">Calculates whole right shares you can apply for, ineligible fractional remainder, and total cost at issue price (no tax or brokerage).</p>
        </div>
        <div class="formula-box">
          <div class="formula-row"><span>Eligible Shares</span><span>Floor(Held × Right%)</span></div>
          <div class="formula-row"><span>Cost to Apply</span><span>Eligible Shares × Issue Price</span></div>
          <div class="formula-row"><span>Tax / Fee</span><span>None (0%)</span></div>
        </div>
      </div>
    `
      : `
      <div class="standby">
        <div>
          <div class="standby-eyebrow">Dividend &amp; Withholding Tax</div>
          <h2 class="standby-title">Bonus shares &amp; net cash payout</h2>
          <p class="standby-desc">Calculates 5% withholding tax on both cash dividend and bonus shares valued at par / face value (default Rs 100).</p>
        </div>
        <div class="formula-box">
          <div class="formula-row"><span>Bonus Tax</span><span>5% × (Bonus Units × Par Value)</span></div>
          <div class="formula-row"><span>Cash Tax</span><span>5% × Gross Cash Dividend</span></div>
          <div class="formula-row"><span>Settlement</span><span>Tax deducted from cash payout</span></div>
        </div>
      </div>
    `;
  }

  function renderDividendResult(data) {
    if (state.dividend.mode === "right") {
      const rightFracNote =
        data.fractional_right_units > 0
          ? ` (${formatShares(data.fractional_right_units)} frac. ineligible)`
          : "";
      document.getElementById("result-dividend").innerHTML = `
        <div class="kpi-head">
          <span class="kpi-eyebrow">Eligible Right Shares</span>
          <span class="kpi-tag">No tax / brokerage</span>
        </div>
        <div class="kpi-value positive">${formatShares(data.whole_right_units)} kitta</div>

        <div class="kpi-strip">
          <div>
            <span class="strip-item-label">Amount Payable</span>
            <span class="strip-item-val">${formatRs(data.right_shares_cost)}</span>
          </div>
          <div>
            <span class="strip-item-label">Shares After Allotment</span>
            <span class="strip-item-val positive">${formatShares(data.qty + data.whole_right_units)} kitta</span>
          </div>
        </div>

        <dl class="ledger">
          <div class="ledger-row">
            <dt>Current Holding</dt>
            <dd>${formatShares(data.qty)} kitta</dd>
          </div>
          <div class="ledger-row">
            <dt>Right Ratio (${data.right_percent}%)</dt>
            <dd>${formatShares(data.right_units)}${escapeHtml(rightFracNote)}</dd>
          </div>
          <div class="ledger-row">
            <dt>Issue Price</dt>
            <dd>Rs ${Number(data.face_value).toFixed(2)}</dd>
          </div>
          <div class="ledger-row total pos">
            <dt>Total Payable for ${data.whole_right_units} Right Shares</dt>
            <dd>${formatRs(data.right_shares_cost)}</dd>
          </div>
        </dl>
        ${
          data.fractional_right_units > 0
            ? '<p class="ledger-note">NEPSE right shares are allotted in whole units only - fractional right shares cannot be applied for.</p>'
            : ""
        }
      `;
      return;
    }

    const hasShortfall = data.payable_by_user > 0;
    const bonusFracNote =
      data.fractional_bonus_units > 0
        ? ` (${data.whole_bonus_units} whole + ${formatShares(data.fractional_bonus_units)} frac.)`
        : "";

    document.getElementById("result-dividend").innerHTML = `
      <div class="kpi-head">
        <span class="kpi-eyebrow">${hasShortfall ? "Tax Payable Out of Pocket" : "Net Cash Receivable"}</span>
        <span class="kpi-tag ${hasShortfall ? "warn" : ""}">${hasShortfall ? "Cash shortfall" : "5% tax deducted"}</span>
      </div>
      <div class="kpi-value ${hasShortfall ? "negative" : "positive"}">
        ${formatRs(hasShortfall ? data.payable_by_user : data.net_cash_receivable)}
      </div>

      <div class="kpi-strip">
        <div>
          <span class="strip-item-label">Bonus Shares</span>
          <span class="strip-item-val positive">${formatShares(data.bonus_units)}${escapeHtml(bonusFracNote)}</span>
        </div>
        <div>
          <span class="strip-item-label">Total 5% Tax</span>
          <span class="strip-item-val">${formatRs(data.total_tax)}</span>
        </div>
      </div>

      <dl class="ledger">
        <div class="ledger-row">
          <dt>Gross Cash Dividend (${data.cash_percent}% × Rs ${data.face_value})</dt>
          <dd>${formatRs(data.gross_cash)}</dd>
        </div>
        <div class="ledger-row sub">
          <dt>Tax on Cash Dividend (5%)</dt>
          <dd>- ${formatRs(data.tax_on_cash)}</dd>
        </div>
        <div class="ledger-row sub">
          <dt>Tax on Bonus Shares (5% @ Rs ${data.face_value})</dt>
          <dd>- ${formatRs(data.tax_on_bonus)}</dd>
        </div>
        <div class="ledger-row total ${hasShortfall ? "sub" : "pos"}">
          <dt>${hasShortfall ? "Remaining Tax Payable by You" : "Net Cash Receivable"}</dt>
          <dd>${formatRs(hasShortfall ? data.payable_by_user : data.net_cash_receivable)}</dd>
        </div>
      </dl>
      ${
        hasShortfall
          ? '<p class="ledger-note warn">Cash dividend did not cover the 5% bonus share tax. Deposit this shortfall with the registrar before bonus share credit.</p>'
          : ""
      }
    `;
  }

  async function runDividend({ silentOnIncomplete = false } = {}) {
    const form = document.getElementById("form-dividend");
    const banner = document.getElementById("error-banner-dividend");
    const submitBtn = document.getElementById("submit-dividend");
    const isRight = state.dividend.mode === "right";

    const qtyRes = parseField(form, "qty", { label: "Quantity held", integer: true, allowZero: false });
    const faceRes = parseField(form, "face_value", { label: "Face value", integer: false, allowZero: false });

    const errors = {};
    if (qtyRes.error) errors.qty = qtyRes.error;
    if (faceRes.error) errors.face_value = faceRes.error;

    const payload = {
      qty: qtyRes.value,
      bonus_percent: 0,
      cash_percent: 0,
      right_percent: 0,
      face_value: faceRes.value,
    };

    if (isRight) {
      const rightRes = parseField(form, "right_percent", { label: "Right share %", integer: false, allowZero: true });
      if (rightRes.error) errors.right_percent = rightRes.error;
      payload.right_percent = rightRes.value;
    } else {
      const bonusRes = parseField(form, "bonus_percent", { label: "Bonus share %", integer: false, allowZero: true });
      const cashRes = parseField(form, "cash_percent", { label: "Cash dividend %", integer: false, allowZero: true });
      if (bonusRes.error) errors.bonus_percent = bonusRes.error;
      if (cashRes.error) errors.cash_percent = cashRes.error;
      payload.bonus_percent = bonusRes.value;
      payload.cash_percent = cashRes.value;
    }

    if (Object.keys(errors).length > 0) {
      if (silentOnIncomplete && Object.values(errors).some((m) => m.includes("required"))) {
        renderDividendStandby();
        return;
      }
      clearErrors(form, banner);
      showFieldErrors(form, banner, errors);
      return;
    }

    clearErrors(form, banner);
    submitBtn.disabled = true;
    try {
      const result = await postJson("/api/dividend", payload);
      renderDividendResult(result);
    } catch (err) {
      showFieldErrors(form, banner, err.errors, err.message);
    } finally {
      submitBtn.disabled = false;
    }
  }

  // --- 4. SHARE AVERAGING ---
  function renderAvgRows() {
    const container = document.getElementById("avg-rows");
    container.innerHTML = state.avgRows
      .map(
        (row, idx) => `
      <div class="lot-row" data-row-id="${row.id}">
        <select data-row-field="lot_type" aria-label="Lot #${idx + 1} type">
          <option value="buy" ${row.lot_type === "buy" ? "selected" : ""}>Buy (+ fees)</option>
          <option value="par" ${row.lot_type === "par" ? "selected" : ""}>Bonus / Right</option>
        </select>
        <input type="text" inputmode="numeric" data-row-field="qty" aria-label="Lot #${idx + 1} quantity" placeholder="Qty" value="${escapeHtml(row.qty)}">
        <input type="text" inputmode="decimal" data-row-field="price" aria-label="Lot #${idx + 1} price" placeholder="Price" value="${escapeHtml(row.price)}">
        ${
          state.avgRows.length > 1
            ? `<button type="button" class="btn-remove-lot" data-remove-row="${row.id}" aria-label="Remove lot ${idx + 1}">×</button>`
            : `<span></span>`
        }
      </div>`
      )
      .join("");
  }

  function renderAveragingStandby() {
    document.getElementById("result-averaging").innerHTML = `
      <div class="standby">
        <div>
          <div class="standby-eyebrow">Weighted Average Cost</div>
          <h2 class="standby-title">Combined WACC across lots</h2>
          <p class="standby-desc">Secondary buys automatically include broker, SEBON, and DP fees; bonus or right lots count at par with zero brokerage.</p>
        </div>
        <div class="formula-box">
          <div class="formula-row"><span>WACC</span><span>Total Cost ÷ Total Units</span></div>
          <div class="formula-row"><span>Buy Lot</span><span>(Qty × Price) + Fees</span></div>
          <div class="formula-row"><span>Bonus / Right</span><span>Qty × Rs 100 (or custom)</span></div>
        </div>
      </div>
    `;
  }

  function renderAveragingResult(data) {
    const totalFees = data.rows.reduce((sum, r) => sum + Number(r.fees || 0), 0);
    const lotRows = data.rows
      .map(
        (row, idx) => `
        <div class="ledger-row">
          <dt>Lot #${idx + 1} · ${formatShares(row.qty)} @ ${formatRs(row.price)} (${row.lot_type === "buy" ? "+ fees" : "par"})</dt>
          <dd>${formatRs(row.total_cost)}</dd>
        </div>`
      )
      .join("");

    document.getElementById("result-averaging").innerHTML = `
      <div class="kpi-head">
        <span class="kpi-eyebrow">Weighted Average Cost (WACC)</span>
        <span class="kpi-tag">${data.rows.length} Lot${data.rows.length > 1 ? "s" : ""}</span>
      </div>
      <div class="kpi-value positive">${formatRs(data.average_wacc)}</div>

      <div class="kpi-strip">
        <div>
          <span class="strip-item-label">Total Units</span>
          <span class="strip-item-val">${formatShares(data.total_qty)} kitta</span>
        </div>
        <div>
          <span class="strip-item-label">Total Investment (Fees: ${formatRs(totalFees)})</span>
          <span class="strip-item-val">${formatRs(data.total_investment)}</span>
        </div>
      </div>

      <dl class="ledger">
        ${lotRows}
        <div class="ledger-row total pos">
          <dt>New Average Cost / Share</dt>
          <dd>${formatRs(data.average_wacc)}</dd>
        </div>
      </dl>
    `;
  }

  async function runAveraging({ silentOnIncomplete = false } = {}) {
    const banner = document.getElementById("error-banner-averaging");
    const submitBtn = document.getElementById("submit-averaging");
    banner.hidden = true;
    banner.textContent = "";

    const parsedRows = [];
    for (let i = 0; i < state.avgRows.length; i++) {
      const row = state.avgRows[i];
      const qStr = String(row.qty).trim().replace(/,/g, "");
      const pStr = String(row.price).trim().replace(/,/g, "");

      if (!qStr && !pStr) {
        if (silentOnIncomplete) continue;
        banner.textContent = `Lot #${i + 1}: enter both Qty and Price (or remove empty rows).`;
        banner.hidden = false;
        return;
      }
      if (!qStr || !pStr) {
        if (silentOnIncomplete) {
          renderAveragingStandby();
          return;
        }
        banner.textContent = `Lot #${i + 1}: both Qty and Price are required.`;
        banner.hidden = false;
        return;
      }
      const qNum = Number(qStr);
      const pNum = Number(pStr);
      if (!Number.isInteger(qNum) || qNum < 1) {
        banner.textContent = `Lot #${i + 1}: Quantity must be a whole number (at least 1).`;
        banner.hidden = false;
        return;
      }
      if (!Number.isFinite(pNum) || pNum <= 0) {
        banner.textContent = `Lot #${i + 1}: Price must be greater than 0.`;
        banner.hidden = false;
        return;
      }
      parsedRows.push({ qty: qNum, price: pStr, lot_type: row.lot_type });
    }

    if (parsedRows.length === 0) {
      if (silentOnIncomplete) {
        renderAveragingStandby();
        return;
      }
      banner.textContent = "Enter at least one lot.";
      banner.hidden = false;
      return;
    }

    submitBtn.disabled = true;
    try {
      const result = await postJson("/api/averaging", { rows: parsedRows });
      renderAveragingResult(result);
    } catch (err) {
      banner.textContent = err.message;
      banner.hidden = false;
    } finally {
      submitBtn.disabled = false;
    }
  }

  // --- 5. LATEST DIVIDENDS ---
  function formatNptTime(iso) {
    if (!iso) return "Not synced yet";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return String(iso);
    return (
      new Intl.DateTimeFormat("en-US", {
        timeZone: "Asia/Kathmandu",
        month: "short",
        day: "numeric",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit",
      }).format(dt) + " NPT"
    );
  }

  function formatTableAmountHtml(item, kind) {
    const bonus = Number(item.bonus_percent) || 0;
    const cash = Number(item.cash_percent) || 0;
    if (item.cash_is_per_share && cash > 0) {
      const cashHtml = `<div class="date-stack"><span class="per-share-num">Rs ${escapeHtml(formatNepaliNumber(cash, 2))}</span><span class="date-sub">per share</span></div>`;
      if (kind === "cash") return cashHtml;
      if (kind === "total" && bonus <= 0) return cashHtml;
    }
    return escapeHtml(kind === "cash" ? formatCashDisplay(item) : formatTotalDividend(item));
  }

  function formatLtp(ltp) {
    const num = Number(ltp);
    if (!Number.isFinite(num) || num <= 0) return "-";
    return `Rs ${formatNepaliNumber(num, 2)}`;
  }

  function getNepalTodayYmd() {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Kathmandu",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(new Date());
    const map = {};
    for (const p of parts) map[p.type] = p.value;
    return `${map.year}-${map.month}-${map.day}`;
  }

  function getNepalWeekRangeYmd() {
    const today = new Date(`${getNepalTodayYmd()}T00:00:00Z`);
    const start = new Date(today);
    start.setUTCDate(start.getUTCDate() - start.getUTCDay());
    const end = new Date(start);
    end.setUTCDate(end.getUTCDate() + 6);
    return {
      start: start.toISOString().slice(0, 10),
      end: end.toISOString().slice(0, 10),
    };
  }

  function daysUntilYmd(ymd) {
    if (!ymd) return null;
    const today = getNepalTodayYmd();
    const targetMs = Date.parse(`${ymd}T00:00:00Z`);
    const todayMs = Date.parse(`${today}T00:00:00Z`);
    if (Number.isNaN(targetMs) || Number.isNaN(todayMs)) return null;
    return Math.round((targetMs - todayMs) / 86400000);
  }

  function formatLastDayBadge(lastDayYmd) {
    const diff = daysUntilYmd(lastDayYmd);
    if (diff === null) return "";
    if (diff === 0) return '<span class="status-tag today">TODAY</span>';
    if (diff === 1) return '<span class="status-tag soon">Tomorrow</span>';
    if (diff > 1 && diff <= 14) return `<span class="status-tag soon">in ${diff}d</span>`;
    if (diff > 14) return `<span class="status-tag">in ${diff}d</span>`;
    return "";
  }

  function formatSeconds(sec) {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return m > 0 ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
  }

  function updateReloadButtonState() {
    const btn = document.getElementById("btn-reload-dividends");
    if (!btn) return;
    if (state.dividends.loading) {
      btn.disabled = true;
      btn.textContent = "Checking...";
      return;
    }
    const remaining = Math.max(
      0,
      Math.ceil((state.dividends.cooldownUntilMs - Date.now()) / 1000)
    );
    if (remaining > 0) {
      btn.disabled = true;
      btn.textContent = `Wait ${formatSeconds(remaining)}`;
    } else {
      btn.disabled = false;
      btn.textContent = "Check Updates";
      if (state.dividends.cooldownTimer) {
        clearInterval(state.dividends.cooldownTimer);
        state.dividends.cooldownTimer = null;
      }
    }
  }

  function startCooldown(seconds) {
    if (!seconds || seconds <= 0) {
      state.dividends.cooldownUntilMs = 0;
      updateReloadButtonState();
      return;
    }
    state.dividends.cooldownUntilMs = Date.now() + seconds * 1000;
    updateReloadButtonState();
    if (!state.dividends.cooldownTimer) {
      state.dividends.cooldownTimer = setInterval(updateReloadButtonState, 1000);
    }
  }

  function applyServerCooldown(data) {
    const maxSeconds = Number(data?.cooldown_seconds) || 0;
    if (data?.cooldown_until) {
      const targetMs = Date.parse(data.cooldown_until);
      if (Number.isFinite(targetMs)) {
        let remainingSeconds = Math.ceil((targetMs - Date.now()) / 1000);
        if (maxSeconds > 0) {
          remainingSeconds = Math.min(remainingSeconds, maxSeconds);
        }
        startCooldown(remainingSeconds > 0 ? remainingSeconds : 0);
        return;
      }
    }
    if (data?.cooldown_remaining_seconds > 0) {
      startCooldown(data.cooldown_remaining_seconds);
    }
  }

  function saveReloadSnapshot() {
    try {
      const payload = {
        items: state.dividends.items,
        lastUpdated: state.dividends.lastUpdated,
        reloadedAt: state.dividends.reloadedAt,
        cooldownUntilMs: state.dividends.cooldownUntilMs,
        savedAtMs: Date.now(),
      };
      window.sessionStorage?.setItem(RELOAD_SNAPSHOT_STORAGE_KEY, JSON.stringify(payload));
    } catch {
      // ignore storage errors (private mode / quota)
    }
  }

  function clearReloadSnapshot() {
    try {
      window.sessionStorage?.removeItem(RELOAD_SNAPSHOT_STORAGE_KEY);
    } catch {
      // ignore storage errors
    }
  }

  function readFreshReloadSnapshot() {
    try {
      const raw = window.sessionStorage?.getItem(RELOAD_SNAPSHOT_STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (
        !parsed ||
        !Array.isArray(parsed.items) ||
        !Number.isFinite(parsed.savedAtMs) ||
        Date.now() - parsed.savedAtMs > RELOAD_SNAPSHOT_TTL_MS
      ) {
        clearReloadSnapshot();
        return null;
      }
      return parsed;
    } catch {
      clearReloadSnapshot();
      return null;
    }
  }

  function isIsoTimestampNewer(candidateIso, baselineIso) {
    if (!candidateIso) return false;
    const candidateMs = Date.parse(candidateIso);
    if (!Number.isFinite(candidateMs)) return false;
    if (!baselineIso) return true;
    const baselineMs = Date.parse(baselineIso);
    if (!Number.isFinite(baselineMs)) return true;
    return candidateMs > baselineMs;
  }

  function statusTagClass(status) {
    if (status === "approved") return "approved";
    if (status === "agm_notice") return "agm";
    return "";
  }

  function renderDividendsMeta() {
    const meta = document.getElementById("dividends-meta");
    if (!meta) return;
    if (state.dividends.loadError) {
      meta.innerHTML =
        '<span>Announcements temporarily unavailable</span>';
      return;
    }
    const sourceTag = state.dividends.lastUpdated ? "NEPSE Synced" : "Awaiting updates";
    const parts = [
      `<span>Last updated: ${escapeHtml(formatNptTime(state.dividends.lastUpdated))}</span>`,
      `<span class="meta-pill">${escapeHtml(sourceTag)}</span>`,
    ];
    if (state.dividends.reloadedAt) {
      parts.push(
        `<span class="meta-pill live">Live check: ${escapeHtml(formatNptTime(state.dividends.reloadedAt))}</span>`
      );
    }
    meta.innerHTML = parts.join("");
  }

  function getFilteredDividends() {
    const q = state.dividends.search.trim().toUpperCase();
    const f = state.dividends.filterType;
    const announcedFilter = state.dividends.announcedFilter;
    const today = announcedFilter === "today" ? getNepalTodayYmd() : null;
    const week = announcedFilter === "week" ? getNepalWeekRangeYmd() : null;
    const list = state.dividends.items.filter((item) => {
      if (f === "right") {
        if (!(Number(item.right_percent) > 0)) return false;
      } else if (!isDividendRow(item)) {
        return false;
      }
      const announcementDate = item.announcement_date || "";
      if (today && announcementDate !== today) return false;
      if (week && (announcementDate < week.start || announcementDate > week.end)) return false;
      if (q) {
        const sym = String(item.symbol || "").toUpperCase();
        const name = String(item.company_name || "").toUpperCase();
        if (!sym.includes(q) && !name.includes(q)) return false;
      }
      return true;
    });

    const prioritizeExactSymbol = (items) => {
      if (!q) return items;
      return [...items].sort((left, right) => {
        const leftExact = String(left.symbol || "").toUpperCase() === q;
        const rightExact = String(right.symbol || "").toUpperCase() === q;
        if (leftExact === rightExact) return 0;
        return leftExact ? -1 : 1;
      });
    };

    const sortMode = state.dividends.bookCloseSort;
    if (sortMode !== "none") {
      const today = getNepalTodayYmd();
      const activeList = list.filter((item) => {
        const bc = item.book_close_date || "";
        const ltd = item.last_trading_day || "";
        if (sortMode === "today") {
          return Boolean(bc && bc === today);
        }
        if (sortMode === "lastday") {
          return Boolean(ltd && ltd === today);
        }
        if (sortMode === "soon") {
          return Boolean(bc && bc >= today);
        }
        // "open": show all announcements that have not closed yet
        return !bc || bc >= today;
      });

      const sortedList = [...activeList].sort((a, b) => {
        const aBc = a.book_close_date || "";
        const bBc = b.book_close_date || "";
        if (aBc && !bBc) return -1;
        if (!aBc && bBc) return 1;
        if (aBc && bBc) {
          const cmp = aBc.localeCompare(bBc);
          if (cmp !== 0) return cmp;
        }
        return String(b.announcement_date || "").localeCompare(String(a.announcement_date || ""));
      });
      return prioritizeExactSymbol(sortedList);
    }
    return prioritizeExactSymbol(list);
  }

  function setDividendsFilter(filterType) {
    const next = filterType === "right" ? "right" : "dividends";
    state.dividends.filterType = next;
    state.dividends.page = 1;
    document.querySelectorAll("[data-div-filter]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.divFilter === next);
    });
  }

  function cycleBookCloseSort() {
    const order = ["none", "today", "lastday", "soon", "open"];
    const nextIdx = (order.indexOf(state.dividends.bookCloseSort) + 1) % order.length;
    state.dividends.bookCloseSort = order[nextIdx];
    state.dividends.page = 1;
    renderDividendsList();
  }

  function cycleAnnouncedFilter() {
    const order = ["none", "today", "week"];
    const nextIdx = (order.indexOf(state.dividends.announcedFilter) + 1) % order.length;
    state.dividends.announcedFilter = order[nextIdx];
    state.dividends.page = 1;
    renderDividendsList();
  }

  function getBookCloseSortUi() {
    const mode = state.dividends.bookCloseSort;
    if (mode === "today") {
      return {
        label: '<span>Book Close</span><span class="sort-pill">Today</span>',
        mobileLabel: "Book Close: Today",
        ariaSort: "ascending",
        active: true,
        title: "Book Close today only (click for Last Day)",
      };
    }
    if (mode === "lastday") {
      return {
        label: '<span>Book Close</span><span class="sort-pill">Last Day</span>',
        mobileLabel: "Book Close: Last Day",
        ariaSort: "ascending",
        active: true,
        title: "Last trading day today before Book Close (click for Soonest)",
      };
    }
    if (mode === "soon") {
      return {
        label: '<span>Book Close</span><span class="sort-pill">Soon &#8593;</span>',
        mobileLabel: "Book Close: Soon &#8593;",
        ariaSort: "ascending",
        active: true,
        title: "Upcoming Book Close soonest first (click for All Open)",
      };
    }
    if (mode === "open") {
      return {
        label: '<span>Book Close</span><span class="sort-pill">All Open</span>',
        mobileLabel: "Book Close: All Open",
        ariaSort: "ascending",
        active: true,
        title: "All announcements not closed yet (click to show all)",
      };
    }
    return {
      label: '<span>Book Close</span><span class="sort-pill">Sort &#8597;</span>',
      mobileLabel: "Book Close &#8597;",
      ariaSort: "none",
      active: false,
      title: "Filter Book Close (Today / Last Day / Soon / All Open)",
    };
  }

  function getAnnouncedFilterUi() {
    const mode = state.dividends.announcedFilter;
    if (mode === "today") {
      return {
        label: '<span>Announced</span><span class="sort-pill">Today</span>',
        mobileLabel: "Announced: Today",
        active: true,
        title: "Show announcements from today (Nepal time); click for This Week",
      };
    }
    if (mode === "week") {
      return {
        label: '<span>Announced</span><span class="sort-pill">This Week</span>',
        mobileLabel: "Announced: This Week",
        active: true,
        title: "Show announcements from this week (Sunday to Saturday); click to show all",
      };
    }
    return {
      label: '<span>Announced</span><span class="sort-pill">Sort &#8597;</span>',
      mobileLabel: "Announced: Sort &#8597;",
      active: false,
      title: "Filter announcements by date (Today / This Week)",
    };
  }

  function buildRowActionsHtml(item, idx) {
    const symbolLabel = escapeHtml(item.symbol || "stock");
    return `<button type="button" class="btn-row-menu" data-row-menu="${idx}" aria-haspopup="menu" aria-expanded="false" aria-label="Calculation options for ${symbolLabel}" title="Calculation options">&#8942;</button>`;
  }

  function ensureRowActionMenu() {
    let menu = document.getElementById("row-action-menu");
    if (!menu) {
      menu = document.createElement("div");
      menu.id = "row-action-menu";
      menu.className = "row-menu";
      menu.setAttribute("role", "menu");
      menu.hidden = true;
      document.body.appendChild(menu);
    }
    return menu;
  }

  function closeRowActionMenu() {
    const menu = document.getElementById("row-action-menu");
    if (menu) menu.hidden = true;
    if (activeMenuTrigger) {
      activeMenuTrigger.setAttribute("aria-expanded", "false");
      activeMenuTrigger.classList.remove("open");
      activeMenuTrigger = null;
    }
  }

  function openDividendCalculator(row, { mode = "dividend" } = {}) {
    const bonus = Number(row.bonus_percent) || 0;
    const faceValue = resolveFaceValue(row.face_value);
    const cash = resolveDividendCashPercent(row, faceValue);
    const right = Number(row.right_percent) || 0;
    const ltp = Number(row.ltp) || 0;
    state.dividend.mode = mode === "right" ? "right" : "dividend";
    syncDividendModeUI();
    applyDividendPrefill({ bonus, cash, ltp, faceValue, bonusForAdj: bonus, rightForAdj: right });
    switchTab("dividend");
    const qtyInput = document.querySelector('#form-dividend [name="qty"]');
    if (qtyInput && qtyInput.value.trim()) {
      runDividend({ silentOnIncomplete: true });
    } else {
      qtyInput?.focus();
    }
  }

  function openAdjustmentCalculator(row, adjType) {
    const ltp = Number(row.ltp) || 0;
    const percent = adjType === "right" ? Number(row.right_percent) || 0 : Number(row.bonus_percent) || 0;
    const paidUp = resolveFaceValue(row.face_value);
    applyAdjustmentPrefill({ type: adjType, percent, ltp, paidUp, autoRun: true });
    switchTab("adjustment");
    if (!(ltp > 0)) {
      document.querySelector('#form-adjustment [name="ltp"]')?.focus();
    }
  }

  function openSortFilterMenu(triggerBtn, kind) {
    const menu = ensureRowActionMenu();
    if (activeMenuTrigger === triggerBtn && !menu.hidden) {
      closeRowActionMenu();
      return;
    }

    closeRowActionMenu();
    activeMenuTrigger = triggerBtn;
    triggerBtn.setAttribute("aria-expanded", "true");
    triggerBtn.classList.add("open");

    const isBookClose = kind === "bookclose";
    const current = isBookClose ? state.dividends.bookCloseSort : state.dividends.announcedFilter;
    const headText = isBookClose ? "Book Close" : "Announced";
    const options = isBookClose
      ? [
          { value: "today", label: "Today" },
          { value: "lastday", label: "Last Day" },
          { value: "soon", label: "Soon" },
          { value: "open", label: "All Open" },
        ]
      : [
          { value: "today", label: "Today" },
          { value: "week", label: "This Week" },
        ];

    menu.innerHTML = `
      <div class="row-menu-head">${headText}</div>
      ${options
        .map((opt) => {
          const active = current === opt.value;
          return `<button type="button" class="row-menu-item${active ? " primary" : ""}" role="menuitemradio" aria-checked="${active}" data-filter-value="${opt.value}"><span>${opt.label}</span>${active ? '<span class="menu-pct">&#10003;</span>' : ""}</button>`;
        })
        .join("")}
    `;

    menu.querySelectorAll("[data-filter-value]").forEach((optBtn) => {
      optBtn.addEventListener("click", () => {
        const val = optBtn.getAttribute("data-filter-value");
        closeRowActionMenu();
        if (isBookClose) {
          state.dividends.bookCloseSort = current === val ? "none" : val;
        } else {
          state.dividends.announcedFilter = current === val ? "none" : val;
        }
        state.dividends.page = 1;
        renderDividendsList();
      });
    });

    menu.hidden = false;
    const rect = triggerBtn.getBoundingClientRect();
    const menuW = menu.offsetWidth || 180;
    const menuH = menu.offsetHeight || 110;
    const left = Math.max(12, Math.min(rect.right - menuW, window.innerWidth - menuW - 12));
    const fitsBelow = rect.bottom + 6 + menuH <= window.innerHeight - 12;
    const top = fitsBelow ? rect.bottom + 6 : Math.max(12, rect.top - menuH - 6);
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
  }

  function openRowActionMenu(triggerBtn, row, { isRightTab = false } = {}) {
    const menu = ensureRowActionMenu();
    if (activeMenuTrigger === triggerBtn && !menu.hidden) {
      closeRowActionMenu();
      return;
    }

    closeRowActionMenu();
    activeMenuTrigger = triggerBtn;
    triggerBtn.setAttribute("aria-expanded", "true");
    triggerBtn.classList.add("open");

    const bonus = Number(row.bonus_percent) || 0;
    const cash = Number(row.cash_percent) || 0;
    const right = Number(row.right_percent) || 0;
    const fyShort = formatFyShort(row.fiscal_year);
    const headText = fyShort ? `${row.symbol} - ${fyShort}` : String(row.symbol || "");

    const items = [];
    if (isRightTab) {
      if (right > 0) {
        items.push(`<button type="button" class="row-menu-item primary" role="menuitem" data-menu-action="adjust-right"><span>Adjust Right Price</span><span class="menu-pct">${right.toFixed(2)}%</span></button>`);
        items.push(`<button type="button" class="row-menu-item" role="menuitem" data-menu-action="right-shares"><span>Calculate Right Shares</span><span class="menu-pct">${right.toFixed(2)}%</span></button>`);
      } else if (bonus > 0 || cash > 0 || isDividendRow(row)) {
        items.push(`<button type="button" class="row-menu-item" role="menuitem" data-menu-action="dividend"><span>Calculate Dividend</span></button>`);
      }
    } else {
      if (bonus > 0 || cash > 0 || right <= 0) {
        items.push(`<button type="button" class="row-menu-item primary" role="menuitem" data-menu-action="dividend"><span>Calculate Dividend</span></button>`);
      }
      if (bonus > 0) {
        items.push(`<button type="button" class="row-menu-item" role="menuitem" data-menu-action="adjust-bonus"><span>Adjust Bonus Price</span><span class="menu-pct">${bonus.toFixed(2)}%</span></button>`);
      }
      if (right > 0) {
        items.push(`<button type="button" class="row-menu-item${bonus <= 0 && cash <= 0 ? " primary" : ""}" role="menuitem" data-menu-action="adjust-right"><span>Adjust Right Price</span><span class="menu-pct">${right.toFixed(2)}%</span></button>`);
      }
    }

    menu.innerHTML = `
      <div class="row-menu-head">${escapeHtml(headText)}</div>
      ${items.join("")}
    `;

    menu.querySelectorAll("[data-menu-action]").forEach((actionBtn) => {
      actionBtn.addEventListener("click", () => {
        const action = actionBtn.getAttribute("data-menu-action");
        closeRowActionMenu();
        if (action === "dividend") {
          openDividendCalculator(row, { mode: "dividend" });
        } else if (action === "right-shares") {
          openDividendCalculator(row, { mode: "right" });
        } else if (action === "adjust-bonus") {
          openAdjustmentCalculator(row, "bonus");
        } else if (action === "adjust-right") {
          openAdjustmentCalculator(row, "right");
        }
      });
    });

    menu.hidden = false;
    const rect = triggerBtn.getBoundingClientRect();
    const menuW = menu.offsetWidth || 210;
    const menuH = menu.offsetHeight || 140;
    const left = Math.max(12, Math.min(rect.right - menuW, window.innerWidth - menuW - 12));
    const fitsBelow = rect.bottom + 6 + menuH <= window.innerHeight - 12;
    const top = fitsBelow ? rect.bottom + 6 : Math.max(12, rect.top - menuH - 6);
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
  }

  function formatFyShort(fy) {
    if (!fy) return "";
    const cleaned = String(fy).trim().replace(/-/g, "/");
    const m = cleaned.match(/^(\d{4})\/(\d{4})$/);
    if (m) return `FY ${m[1]}/${m[2].slice(-2)}`;
    return `FY ${cleaned}`;
  }

  function buildDividendRowView(item, idx, { isRightTab = false } = {}) {
    const rightNum = Number(item.right_percent) || 0;
    const ldTxt = item.last_trading_day || "";
    const annDate = item.announcement_date || "-";
    const fyShort = formatFyShort(item.fiscal_year);
    const statusCls = statusTagClass(item.status);
    const headerBadges = [
      fyShort ? `<span class="fy-pill">${escapeHtml(fyShort)}</span>` : "",
      !isRightTab && rightNum > 0
        ? `<span class="status-tag agm">Right ${rightNum.toFixed(2)}%</span>`
        : "",
      `<span class="status-tag ${statusCls}">${escapeHtml(item.status_label || "Proposed")}</span>`,
      item.is_live ? '<span class="status-tag live">Live</span>' : "",
    ]
      .filter(Boolean)
      .join("");

    return {
      symbol: escapeHtml(item.symbol),
      companyName: escapeHtml(item.company_name || item.symbol),
      headerBadges,
      bonusTxt: escapeHtml(isRightOnlyRow(item) ? "-" : formatDividendPct(item.bonus_percent)),
      cashTxt: escapeHtml(formatCashDisplay(item)),
      totalTxt: escapeHtml(formatTotalDividend(item)),
      cashTableHtml: formatTableAmountHtml(item, "cash"),
      totalTableHtml: formatTableAmountHtml(item, "total"),
      rightTxt: escapeHtml(Number(item.right_percent) > 0 ? formatDividendPct(item.right_percent) : "-"),
      ltpTxt: escapeHtml(formatLtp(item.ltp)),
      bcTxt: escapeHtml(item.book_close_date || "-"),
      ldTxt: escapeHtml(ldTxt),
      ldBadge: formatLastDayBadge(ldTxt),
      annDateTxt: escapeHtml(annDate),
      annTimeTxt: escapeHtml(item.announcement_time || ""),
      annTxt: escapeHtml(item.announcement_time ? `${annDate} ${item.announcement_time}` : annDate),
      actionsHtml: buildRowActionsHtml(item, idx, { isRightTab }),
    };
  }

  function buildPaginationPages(totalPages, page) {
    if (totalPages <= 7) {
      return Array.from({ length: totalPages }, (_, idx) => idx + 1);
    }
    const pages = new Set([1, totalPages, page - 1, page, page + 1]);
    if (page <= 3) {
      pages.add(2);
      pages.add(3);
      pages.add(4);
    }
    if (page >= totalPages - 2) {
      pages.add(totalPages - 1);
      pages.add(totalPages - 2);
      pages.add(totalPages - 3);
    }
    const sorted = [...pages].filter((p) => p >= 1 && p <= totalPages).sort((a, b) => a - b);
    const items = [];
    for (let i = 0; i < sorted.length; i += 1) {
      if (i > 0 && sorted[i] - sorted[i - 1] > 1) {
        items.push("...");
      }
      items.push(sorted[i]);
    }
    return items;
  }

  function buildPaginationHtml(totalRows, totalPages, page, startIdx, endIdx) {
    const summary = `Showing ${startIdx + 1}-${endIdx} of ${totalRows}`;
    if (totalPages <= 1) {
      return `<div class="dividends-pagination"><span class="page-summary">${summary}</span></div>`;
    }

    const pageButtons = buildPaginationPages(totalPages, page).map((entry) => {
      if (entry === "...") {
        return `<span class="page-ellipsis" aria-hidden="true">…</span>`;
      }
      const activeCls = entry === page ? " active" : "";
      const currentAttr = entry === page ? ' aria-current="page"' : "";
      return `<button type="button" class="page-btn${activeCls}" data-div-page="${entry}"${currentAttr}>${entry}</button>`;
    });

    return `
      <div class="dividends-pagination">
        <span class="page-summary">${summary}</span>
        <div class="page-controls" role="navigation" aria-label="Dividend list pages">
          <button type="button" class="page-btn" data-div-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>Prev</button>
          ${pageButtons.join("")}
          <button type="button" class="page-btn" data-div-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}>Next</button>
        </div>
      </div>
    `;
  }

  function renderDividendsList() {
    closeRowActionMenu();
    const container = document.getElementById("dividends-list");
    if (!container) return;
    renderDividendsMeta();

    const sortUi = getBookCloseSortUi();
    const announcedUi = getAnnouncedFilterUi();
    const isRightTab = state.dividends.filterType === "right";
    const mobileSortBtn = document.querySelector(".mobile-sort-btn[data-sort-bookclose]");
    if (mobileSortBtn) {
      mobileSortBtn.innerHTML = sortUi.mobileLabel;
      mobileSortBtn.classList.toggle("active", sortUi.active);
      mobileSortBtn.title = sortUi.title;
      mobileSortBtn.hidden = false;
    }
    const mobileAnnouncedBtn = document.querySelector(".mobile-sort-btn[data-sort-announced]");
    if (mobileAnnouncedBtn) {
      mobileAnnouncedBtn.innerHTML = announcedUi.mobileLabel;
      mobileAnnouncedBtn.classList.toggle("active", announcedUi.active);
      mobileAnnouncedBtn.title = announcedUi.title;
      mobileAnnouncedBtn.hidden = false;
    }

    const rows = getFilteredDividends();
    const totalPages = Math.max(1, Math.ceil(rows.length / dividendsPageSize));
    if (state.dividends.page > totalPages) state.dividends.page = totalPages;
    if (state.dividends.page < 1) state.dividends.page = 1;

    const startIdx = (state.dividends.page - 1) * dividendsPageSize;
    const endIdx = Math.min(rows.length, startIdx + dividendsPageSize);
    const pageRows = rows.slice(startIdx, endIdx);
    const views = pageRows.map((item, idx) => buildDividendRowView(item, idx, { isRightTab }));

    const emptyMsg = state.dividends.loadError
      ? "Unable to load saved dividend announcements."
      : state.dividends.items.length === 0 &&
          !state.dividends.lastUpdated &&
          !state.dividends.search.trim()
        ? "No announcements synced yet. Click Check Updates to fetch recent NEPSE announcements."
        : `No matching ${isRightTab ? "right share" : "dividend"} announcements found.`;
    const colSpan = isRightTab ? 6 : 8;

    const tableRows =
      views.length > 0
        ? views
            .map(
              (v) => `
          <tr>
            <td>
              <div class="sym-cell">
                <div class="sym-top">
                  <a class="sym-ticker sym-ticker-link" href="/company/${v.symbol}" data-route="/company/${v.symbol}">${v.symbol}</a>
                  ${v.headerBadges}
                </div>
                <span class="sym-name" title="${v.companyName}">${v.companyName}</span>
              </div>
            </td>
            ${
              isRightTab
                ? `<td class="num pct-col total-col">${v.rightTxt}</td>`
                : `<td class="num pct-col">${v.bonusTxt}</td>
                   <td class="num pct-col cash-col">${v.cashTableHtml}</td>
                   <td class="num pct-col total-col">${v.totalTableHtml}</td>`
            }
            <td class="num">${v.ltpTxt}</td>
            <td class="num">
              <div class="date-stack">
                <span>${v.bcTxt}</span>
                ${v.ldTxt ? `<span class="date-sub">Last: ${v.ldTxt} ${v.ldBadge}</span>` : ""}
              </div>
            </td>
            <td class="num">
              <div class="date-stack">
                <span>${v.annDateTxt}</span>
                ${v.annTimeTxt ? `<span class="date-sub">${v.annTimeTxt}</span>` : ""}
              </div>
            </td>
            <td>
              <div class="row-actions">${v.actionsHtml}</div>
            </td>
          </tr>
        `
            )
            .join("")
        : `<tr><td colspan="${colSpan}" class="dividends-empty-cell">${escapeHtml(emptyMsg)}</td></tr>`;

    const cards =
      views.length > 0
        ? views
            .map(
              (v) => `
          <article class="div-card">
            <div class="div-card-head">
              <div class="sym-cell">
                <div class="sym-top">
                  <a class="sym-ticker sym-ticker-link" href="/company/${v.symbol}" data-route="/company/${v.symbol}">${v.symbol}</a>
                  ${v.headerBadges}
                </div>
                <span class="sym-name">${v.companyName}</span>
              </div>
              <div class="row-actions">${v.actionsHtml}</div>
            </div>
            ${
              isRightTab
                ? `<div class="div-card-stats cols-1">
                     <div>
                       <span class="div-stat-label">Right Share</span>
                       <span class="div-stat-val total-val">${v.rightTxt}</span>
                     </div>
                   </div>`
                : `<div class="div-card-stats">
                     <div>
                       <span class="div-stat-label">Bonus</span>
                       <span class="div-stat-val">${v.bonusTxt}</span>
                     </div>
                     <div>
                       <span class="div-stat-label">Cash</span>
                       <span class="div-stat-val">${v.cashTxt}</span>
                     </div>
                     <div>
                       <span class="div-stat-label">Total</span>
                       <span class="div-stat-val total-val">${v.totalTxt}</span>
                     </div>
                   </div>`
            }
            <div class="div-card-foot">
              <span>LTP: ${v.ltpTxt}</span>
              <span>Book Close: ${v.bcTxt}</span>
              <span>Last Day: ${v.ldTxt || "-"} ${v.ldBadge}</span>
              <span>Announced: ${v.annTxt}</span>
            </div>
          </article>
        `
            )
            .join("")
        : `<div class="dividends-empty">${escapeHtml(emptyMsg)}</div>`;

    container.innerHTML = `
      <div class="dividends-table-wrap">
        <table class="dividends-table">
          <thead>
            <tr>
              <th class="sym-col">Company</th>
              ${
                isRightTab
                  ? '<th class="num pct-col total-col">Right</th>'
                  : '<th class="num pct-col">Bonus</th><th class="num pct-col cash-col">Cash</th><th class="num pct-col total-col">Total</th>'
              }
              <th class="num ltp-col">LTP</th>
              <th class="num bc-col" aria-sort="${sortUi.ariaSort}">
                <button type="button" class="th-sort-btn${sortUi.active ? " active" : ""}" data-sort-bookclose title="${escapeHtml(sortUi.title)}">${sortUi.label}</button>
              </th>
              <th class="num ann-col">
                <button type="button" class="th-sort-btn${announcedUi.active ? " active" : ""}" data-sort-announced title="${escapeHtml(announcedUi.title)}">${announcedUi.label}</button>
              </th>
              <th class="act-col"></th>
            </tr>
          </thead>
          <tbody>${tableRows}</tbody>
        </table>
      </div>
      <div class="dividends-cards">${cards}</div>
      ${rows.length > 0 ? buildPaginationHtml(rows.length, totalPages, state.dividends.page, startIdx, endIdx) : ""}
    `;

    container.querySelectorAll("[data-sort-bookclose]").forEach((btn) => {
      btn.addEventListener("click", cycleBookCloseSort);
      btn.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        e.stopPropagation();
        openSortFilterMenu(btn, "bookclose");
      });
    });
    container.querySelectorAll("[data-sort-announced]").forEach((btn) => {
      btn.addEventListener("click", cycleAnnouncedFilter);
      btn.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        e.stopPropagation();
        openSortFilterMenu(btn, "announced");
      });
    });

    container.querySelectorAll("[data-div-page]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextPage = Number(btn.getAttribute("data-div-page"));
        if (!Number.isInteger(nextPage) || nextPage < 1 || nextPage > totalPages) return;
        state.dividends.page = nextPage;
        renderDividendsList();
        document.getElementById("page-announcements")?.scrollIntoView({
          behavior: "smooth",
          block: "start",
        });
      });
    });

    container.querySelectorAll("[data-row-menu]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const idx = Number(btn.getAttribute("data-row-menu"));
        const row = pageRows[idx];
        if (!row) return;
        openRowActionMenu(btn, row, { isRightTab });
      });
    });
  }

  async function loadSavedDividends() {
    const errBanner = document.getElementById("dividends-error");
    try {
      const res = await fetch("/api/dividends");
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        throw new Error("Announcements are temporarily unavailable. Please try again later.");
      }
      const serverItems = Array.isArray(data?.items) ? data.items : [];
      const serverLastUpdated = data?.last_updated || null;
      const cachedReload = readFreshReloadSnapshot();

      if (cachedReload && isIsoTimestampNewer(cachedReload.lastUpdated, serverLastUpdated)) {
        state.dividends.items = cachedReload.items;
        state.dividends.lastUpdated = cachedReload.lastUpdated;
        state.dividends.reloadedAt = cachedReload.reloadedAt || null;
      } else {
        if (cachedReload) clearReloadSnapshot();
        state.dividends.items = serverItems;
        state.dividends.lastUpdated = serverLastUpdated;
      }
      state.dividends.loadError = false;
      state.dividends.page = 1;
      if (errBanner) {
        errBanner.hidden = true;
        errBanner.textContent = "";
      }
      applyServerCooldown(data);
      if (
        cachedReload &&
        Number.isFinite(cachedReload.cooldownUntilMs) &&
        cachedReload.cooldownUntilMs > state.dividends.cooldownUntilMs
      ) {
        const rem = Math.ceil((cachedReload.cooldownUntilMs - Date.now()) / 1000);
        if (rem > 0) startCooldown(rem);
      }
      renderDividendsList();
    } catch {
      state.dividends.loadError = true;
      state.dividends.items = [];
      if (errBanner) {
        errBanner.textContent = "Announcements are temporarily unavailable. Please try again later.";
        errBanner.hidden = false;
      }
      renderDividendsList();
    }
  }

  async function reloadLiveDividends() {
    const noticeBanner = document.getElementById("dividends-notice");
    const errBanner = document.getElementById("dividends-error");
    const symInput = document.getElementById("div-reload-symbol");
    const symbol = (symInput?.value || "").trim().toUpperCase();

    noticeBanner.hidden = true;
    errBanner.hidden = true;
    state.dividends.loading = true;
    updateReloadButtonState();

    try {
      const res = await fetch("/api/dividends/reload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(symbol ? { symbol } : {}),
      });
      const data = await res.json().catch(() => null);

      if (res.status === 429) {
        const rem = Number(data?.cooldown_remaining_seconds || 0);
        if (rem > 0) startCooldown(rem);
        errBanner.textContent = `Please wait ${formatSeconds(rem)} before checking again.`;
        errBanner.hidden = false;
        return;
      }

      if (res.status === 404) {
        errBanner.textContent = "Enter a valid stock symbol using letters only (for example, NABIL).";
        errBanner.hidden = false;
        return;
      }

      if (!res.ok) {
        errBanner.textContent =
          "Could not refresh announcements right now. Your current list is unchanged.";
        errBanner.hidden = false;
        return;
      }

      state.dividends.items = Array.isArray(data.items) ? data.items : state.dividends.items;
      state.dividends.lastUpdated = data.last_updated || state.dividends.lastUpdated;
      state.dividends.reloadedAt = data.reloaded_at || new Date().toISOString();
      state.dividends.loadError = false;
      if (data.cooldown_remaining_seconds > 0) {
        startCooldown(data.cooldown_remaining_seconds);
      }
      saveReloadSnapshot();

      if (symbol) {
        state.dividends.search = symbol;
        const filterBox = document.getElementById("div-filter-search");
        if (filterBox) filterBox.value = symbol;
        const matched = state.dividends.items.filter(
          (it) => String(it.symbol || "").toUpperCase() === symbol
        );
        const hasDiv = matched.some((it) => isDividendRow(it));
        const hasRight = matched.some((it) => Number(it.right_percent) > 0);
        if (!hasDiv && hasRight) {
          setDividendsFilter("right");
        } else if (hasDiv) {
          setDividendsFilter("dividends");
        }
      }

      state.dividends.page = 1;
      renderDividendsList();
      noticeBanner.textContent = "Update check complete.";
      noticeBanner.hidden = false;
    } catch {
      errBanner.textContent = "Could not check for updates right now. Please try again.";
      errBanner.hidden = false;
    } finally {
      state.dividends.loading = false;
      updateReloadButtonState();
    }
  }

  // --- FEE SCHEDULE MODAL ---
  async function loadRates() {
    const body = document.getElementById("rates-body");
    try {
      const res = await fetch("/api/rates");
      if (!res.ok) throw new Error("Failed");
      const data = await res.json();

      const slabRows = data.commission_slabs
        .map(
          (s) => `
          <tr>
            <td>${escapeHtml(s.range)}</td>
            <td>${s.rate_pct.toFixed(2)}%</td>
          </tr>`
        )
        .join("");

      const notesList = data.notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("");

      body.innerHTML = `
        <table class="rates-table">
          <thead>
            <tr>
              <th>Trade Amount Slab</th>
              <th>Commission</th>
            </tr>
          </thead>
          <tbody>${slabRows}</tbody>
        </table>
        <dl class="ledger">
          <div class="ledger-row">
            <dt>Minimum Commission</dt>
            <dd>${formatRs(data.minimum_commission)}</dd>
          </div>
          <div class="ledger-row">
            <dt>SEBON Fee (Buy &amp; Sell)</dt>
            <dd>${data.sebon_fee_pct}%</dd>
          </div>
          <div class="ledger-row">
            <dt>DP Charge (Buy &amp; Sell)</dt>
            <dd>${formatRs(data.dp_charge_per_leg)}</dd>
          </div>
          <div class="ledger-row">
            <dt>Individual CGT (≤ ${data.capital_gains_tax.short_term_days_max}d / &gt; ${data.capital_gains_tax.short_term_days_max}d)</dt>
            <dd>${data.capital_gains_tax.short_term_rate_pct}% / ${data.capital_gains_tax.long_term_rate_pct}%</dd>
          </div>
          <div class="ledger-row">
            <dt>Institutional CGT</dt>
            <dd>${data.capital_gains_tax.institutional_rate_pct}%</dd>
          </div>
          <div class="ledger-row">
            <dt>Dividend Tax (Cash &amp; Bonus @ Rs 100)</dt>
            <dd>${data.dividend_tax_pct}%</dd>
          </div>
        </dl>
        <ul class="rates-notes">${notesList}</ul>
      `;
    } catch {
      body.textContent = "Unable to load fee schedule.";
    }
  }

  // --- EVENT WIRING ---
  document.addEventListener("click", (e) => {
    const link = e.target.closest?.("[data-route]");
    if (!link || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    navigateToRoute(link.getAttribute("href") || link.dataset.route || "/");
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  TAB_KEYS.forEach((key) => {
    document.getElementById(`tab-${key}`)?.addEventListener("click", () => switchTab(key));
  });

  // Modal dialog
  const ratesDialog = document.getElementById("rates-dialog");
  document.getElementById("open-rates-btn")?.addEventListener("click", () => {
    ratesDialog.showModal();
  });
  document.getElementById("home-open-rates-btn")?.addEventListener("click", () => {
    ratesDialog.showModal();
  });
  document.getElementById("close-rates-btn")?.addEventListener("click", () => {
    ratesDialog.close();
  });
  ratesDialog?.addEventListener("click", (e) => {
    if (e.target === ratesDialog) ratesDialog.close();
  });

  // Buy/Sell
  document.querySelectorAll("[data-buysell-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.buysell.mode = btn.dataset.buysellMode;
      syncBuySellUI();
      clearErrors(
        document.getElementById("form-buysell"),
        document.getElementById("error-banner-buysell")
      );
      runBuySell({ silentOnIncomplete: true });
    });
  });

  document.querySelectorAll("[data-qty-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const qtyInput = document.getElementById("bs-qty");
      qtyInput.value = btn.dataset.qtyPreset;
      qtyInput.classList.remove("input-error");
      const span = document.querySelector('#form-buysell [data-error-for="qty"]');
      if (span) span.textContent = "";
      runBuySell({ silentOnIncomplete: true });
    });
  });

  document.querySelectorAll("[data-cost-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.buysell.isWaccEntry = btn.dataset.costMode === "wacc";
      syncBuySellUI();
      runBuySell({ silentOnIncomplete: true });
    });
  });

  document.querySelectorAll("[data-tax-bracket]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.buysell.taxBracket = btn.dataset.taxBracket;
      syncBuySellUI();
      runBuySell({ silentOnIncomplete: true });
    });
  });

  const bsForm = document.getElementById("form-buysell");
  bsForm.addEventListener("submit", (e) => {
    e.preventDefault();
    runBuySell({ silentOnIncomplete: false });
  });
  bsForm.addEventListener("input", (e) => {
    if (e.target instanceof HTMLInputElement) {
      e.target.classList.remove("input-error");
      const span = bsForm.querySelector(`[data-error-for="${e.target.name}"]`);
      if (span) span.textContent = "";
      document.getElementById("error-banner-buysell").hidden = true;
      scheduleAutoCalc("buysell", () => runBuySell({ silentOnIncomplete: true }));
    }
  });

  // Adjustment
  document.querySelectorAll("[data-adj-type]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.adjustment.type = btn.dataset.adjType;
      syncAdjustmentUI();
      clearErrors(
        document.getElementById("form-adjustment"),
        document.getElementById("error-banner-adjustment")
      );
      runAdjustment({ silentOnIncomplete: true });
    });
  });

  const adjForm = document.getElementById("form-adjustment");
  adjForm.addEventListener("submit", (e) => {
    e.preventDefault();
    runAdjustment({ silentOnIncomplete: false });
  });
  adjForm.addEventListener("input", (e) => {
    if (e.target instanceof HTMLInputElement) {
      e.target.classList.remove("input-error");
      const span = adjForm.querySelector(`[data-error-for="${e.target.name}"]`);
      if (span) span.textContent = "";
      document.getElementById("error-banner-adjustment").hidden = true;
      scheduleAutoCalc("adjustment", () => runAdjustment({ silentOnIncomplete: true }));
    }
  });

  // Dividend & Right
  const divForm = document.getElementById("form-dividend");
  document.querySelectorAll("[data-div-calc-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.dividend.mode = btn.dataset.divCalcMode === "right" ? "right" : "dividend";
      syncDividendModeUI();
      clearErrors(divForm, document.getElementById("error-banner-dividend"));
      renderDividendStandby();
      runDividend({ silentOnIncomplete: true });
    });
  });
  divForm.addEventListener("submit", (e) => {
    e.preventDefault();
    runDividend({ silentOnIncomplete: false });
  });
  divForm.addEventListener("input", (e) => {
    if (e.target instanceof HTMLInputElement) {
      e.target.classList.remove("input-error");
      const span = divForm.querySelector(`[data-error-for="${e.target.name}"]`);
      if (span) span.textContent = "";
      document.getElementById("error-banner-dividend").hidden = true;
      scheduleAutoCalc("dividend", () => runDividend({ silentOnIncomplete: true }));
    }
  });

  // Averaging
  document.getElementById("btn-add-avg-row").addEventListener("click", () => {
    state.avgRows.push({ id: state.nextRowId++, qty: "", price: "", lot_type: "buy" });
    renderAvgRows();
  });

  const avgRowsEl = document.getElementById("avg-rows");
  avgRowsEl.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-remove-row]");
    if (!btn) return;
    const id = Number(btn.dataset.removeRow);
    if (state.avgRows.length > 1) {
      state.avgRows = state.avgRows.filter((r) => r.id !== id);
      renderAvgRows();
      runAveraging({ silentOnIncomplete: true });
    }
  });

  avgRowsEl.addEventListener("input", (e) => {
    const rowEl = e.target.closest("[data-row-id]");
    if (!rowEl) return;
    const id = Number(rowEl.dataset.rowId);
    const field = e.target.dataset.rowField;
    const targetRow = state.avgRows.find((r) => r.id === id);
    if (!targetRow || !field) return;
    targetRow[field] = e.target.value;
    scheduleAutoCalc("averaging", () => runAveraging({ silentOnIncomplete: true }));
  });

  avgRowsEl.addEventListener("change", (e) => {
    const rowEl = e.target.closest("[data-row-id]");
    if (!rowEl) return;
    const id = Number(rowEl.dataset.rowId);
    const field = e.target.dataset.rowField;
    const targetRow = state.avgRows.find((r) => r.id === id);
    if (!targetRow || field !== "lot_type") return;
    targetRow.lot_type = e.target.value;
    if (targetRow.lot_type === "par" && !String(targetRow.price).trim()) {
      targetRow.price = "100";
      renderAvgRows();
    }
    runAveraging({ silentOnIncomplete: true });
  });

  document.getElementById("form-averaging").addEventListener("submit", (e) => {
    e.preventDefault();
    runAveraging({ silentOnIncomplete: false });
  });

  // Reset buttons
  document.querySelector('[data-clear="buysell"]').addEventListener("click", () => {
    bsForm.querySelector('[name="qty"]').value = "";
    bsForm.querySelector('[name="price"]').value = "";
    bsForm.querySelector('[name="purchase_price"]').value = "";
    clearErrors(bsForm, document.getElementById("error-banner-buysell"));
    renderBuySellStandby();
  });

  document.querySelector('[data-clear="adjustment"]').addEventListener("click", () => {
    adjForm.querySelector('[name="ltp"]').value = "";
    adjForm.querySelector('[name="percent"]').value = "";
    adjForm.querySelector('[name="paid_up"]').value = "100";
    clearErrors(adjForm, document.getElementById("error-banner-adjustment"));
    renderAdjustmentStandby();
  });

  document.querySelector('[data-clear="dividend"]').addEventListener("click", () => {
    divForm.querySelector('[name="qty"]').value = "";
    divForm.querySelector('[name="bonus_percent"]').value = "0";
    divForm.querySelector('[name="cash_percent"]').value = "0";
    const rightVal = divForm.querySelector('[name="right_percent"]');
    if (rightVal) rightVal.value = "0";
    divForm.querySelector('[name="face_value"]').value = "100";
    clearErrors(divForm, document.getElementById("error-banner-dividend"));
    renderDividendStandby();
  });

  document.querySelector('[data-clear="averaging"]').addEventListener("click", () => {
    state.avgRows = [{ id: 1, qty: "", price: "", lot_type: "buy" }];
    state.nextRowId = 2;
    renderAvgRows();
    document.getElementById("error-banner-averaging").hidden = true;
    renderAveragingStandby();
  });

  // Latest Dividends bindings
  document.getElementById("form-dividends-reload")?.addEventListener("submit", (e) => {
    e.preventDefault();
    reloadLiveDividends();
  });

  document.getElementById("div-filter-search")?.addEventListener("input", (e) => {
    state.dividends.search = e.target.value;
    state.dividends.page = 1;
    renderDividendsList();
  });

  document.querySelectorAll("[data-div-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setDividendsFilter(btn.dataset.divFilter);
      renderDividendsList();
    });
  });

  document.querySelector(".mobile-sort-btn[data-sort-bookclose]")?.addEventListener("click", cycleBookCloseSort);
  document.querySelector(".mobile-sort-btn[data-sort-bookclose]")?.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    e.stopPropagation();
    openSortFilterMenu(e.currentTarget, "bookclose");
  });
  document.querySelector(".mobile-sort-btn[data-sort-announced]")?.addEventListener("click", cycleAnnouncedFilter);
  document.querySelector(".mobile-sort-btn[data-sort-announced]")?.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    e.stopPropagation();
    openSortFilterMenu(e.currentTarget, "announced");
  });

  document.addEventListener("click", (e) => {
    const menu = document.getElementById("row-action-menu");
    if (!menu || menu.hidden) return;
    if (menu.contains(e.target) || e.target.closest("[data-row-menu]")) return;
    closeRowActionMenu();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeRowActionMenu();
  });

  window.addEventListener("scroll", closeRowActionMenu, { passive: true, capture: true });
  window.addEventListener("resize", () => {
    closeRowActionMenu();
    const nextPageSize = getDividendsPageSize();
    if (nextPageSize === dividendsPageSize) return;

    const firstVisibleRow = (state.dividends.page - 1) * dividendsPageSize;
    dividendsPageSize = nextPageSize;
    state.dividends.page = Math.floor(firstVisibleRow / dividendsPageSize) + 1;
    renderDividendsList();
  }, { passive: true });

  // Init
  syncBuySellUI();
  syncAdjustmentUI();
  renderBuySellStandby();
  renderAdjustmentStandby();
  renderDividendStandby();
  renderAvgRows();
  renderAveragingStandby();
  loadRates();
  loadSavedDividends();

  return {
    resolveLocation: resolveRouteAndPrefill,
  };
}
