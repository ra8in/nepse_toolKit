export const TAB_PATHS = {
  buysell: "/calculator",
  adjustment: "/calculator/adjustment",
  dividend: "/calculator/dividend",
  averaging: "/calculator/averaging",
};

export function getRouteView(rawPath) {
  const cleaned = String(rawPath || "")
    .replace(/^\/+|\/+$/g, "")
    .toLowerCase();

  if (!cleaned || cleaned === "home" || cleaned === "index.html") {
    return { page: "home", tab: "buysell" };
  }
  if (["announcements", "latest-dividends", "dividends"].includes(cleaned)) {
    return { page: "announcements", tab: "buysell" };
  }
  if (cleaned === "companies") {
    return { page: "companies", tab: "buysell" };
  }
  const companyMatch = cleaned.match(/^company\/([a-z0-9-]+)$/);
  if (companyMatch) {
    return { page: "company", tab: "buysell", symbol: companyMatch[1].toUpperCase() };
  }
  if (["calculator", "calculator/buy-sell", "calculator/buysell", "buysell"].includes(cleaned)) {
    return { page: "calculator", tab: "buysell" };
  }
  if (["calculator/adjustment", "adjustment"].includes(cleaned)) {
    return { page: "calculator", tab: "adjustment" };
  }
  if (["calculator/dividend", "dividend"].includes(cleaned)) {
    return { page: "calculator", tab: "dividend" };
  }
  if (["calculator/averaging", "averaging"].includes(cleaned)) {
    return { page: "calculator", tab: "averaging" };
  }
  return { page: "home", tab: "buysell" };
}
