export function formatNepaliNumber(value, decimals = 2) {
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

export function isRightOnlyRow(item) {
  return (
    Number(item?.right_percent) > 0 &&
    !(Number(item?.bonus_percent) > 0) &&
    !(Number(item?.cash_percent) > 0)
  );
}

export function isDividendRow(item) {
  return !isRightOnlyRow(item);
}

export function formatDividendPct(value) {
  if (value === null || value === undefined || value === "") return "-";
  const num = Number(value);
  if (!Number.isFinite(num) || num < 0) return "-";
  return `${num.toFixed(2)}%`;
}

export function formatCashDisplay(item) {
  if (isRightOnlyRow(item)) return "-";
  if (item?.cash_percent === null || item?.cash_percent === undefined || item?.cash_percent === "") {
    return "-";
  }
  const num = Number(item.cash_percent);
  if (!Number.isFinite(num) || num < 0) return "-";
  if (item.cash_is_per_share && num > 0) {
    return `Rs ${formatNepaliNumber(num, 2)}/sh`;
  }
  return `${num.toFixed(2)}%`;
}

export function formatTotalDividend(item) {
  if (isRightOnlyRow(item)) return "-";
  const bonus = Number(item?.bonus_percent);
  const cash = Number(item?.cash_percent);
  const safeBonus = Number.isFinite(bonus) && bonus > 0 ? bonus : 0;
  const safeCash = Number.isFinite(cash) && cash > 0 ? cash : 0;
  if (item?.cash_is_per_share && safeCash > 0) {
    if (safeBonus > 0) {
      return `${safeBonus.toFixed(2)}% + Rs ${formatNepaliNumber(safeCash, 2)}/sh`;
    }
    return `Rs ${formatNepaliNumber(safeCash, 2)}/sh`;
  }
  const total = safeBonus + safeCash;
  if (!Number.isFinite(total) || total < 0) return "-";
  return `${total.toFixed(2)}%`;
}
