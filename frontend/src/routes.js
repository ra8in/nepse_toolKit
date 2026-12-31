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
  if (cleaned === "calendar") {
    return { page: "calendar", tab: "buysell" };
  }
  if (cleaned === "public-issues" || cleaned === "public-issue") {
    return { page: "public-issues", tab: "buysell" };
  }
  const publicIssueTypedMatch = cleaned.match(/^public-issues?\/(ipo|fpo|right)\/([a-z0-9-]+)$/);
  if (publicIssueTypedMatch) {
    return {
      page: "sebon-approved-detail",
      tab: "buysell",
      sebonCategory: publicIssueTypedMatch[1],
      symbol: publicIssueTypedMatch[2].toUpperCase(),
    };
  }
  const publicIssueDetailMatch = cleaned.match(/^public-issues?\/([a-z0-9-]+)$/);
  if (publicIssueDetailMatch) {
    return {
      page: "sebon-approved-detail",
      tab: "buysell",
      sebonCategory: "ipo",
      symbol: publicIssueDetailMatch[1].toUpperCase(),
    };
  }
  const shortApprovedMatch = cleaned.match(/^approved\/([a-z0-9-]+)$/);
  if (shortApprovedMatch) {
    return {
      page: "sebon-approved-detail",
      tab: "buysell",
      sebonCategory: "ipo",
      symbol: shortApprovedMatch[1].toUpperCase(),
    };
  }
  const sebonPipelineMatch = cleaned.match(/^sebon\/([a-z0-9-]+)\/pipeline\/([a-z0-9-]+)$/);
  if (sebonPipelineMatch) {
    return {
      page: "sebon-pipeline-detail",
      tab: "buysell",
      sebonCategory: sebonPipelineMatch[1],
      symbol: sebonPipelineMatch[2].toUpperCase(),
    };
  }
  const sebonApprovedMatch = cleaned.match(/^sebon\/([a-z0-9-]+)\/approved\/([a-z0-9-]+)$/);
  if (sebonApprovedMatch) {
    return {
      page: "sebon-approved-detail",
      tab: "buysell",
      sebonCategory: sebonApprovedMatch[1],
      symbol: sebonApprovedMatch[2].toUpperCase(),
    };
  }
  const sebonMatch = cleaned.match(/^sebon(?:\/([a-z0-9-]+)(?:\/([a-z0-9-]+))?)?$/);
  if (sebonMatch) {
    const category = sebonMatch[1] || "ipo";
    const feed = sebonMatch[2] === "approved" ? "approved" : "pipeline";
    return { page: "sebon", tab: "buysell", sebonCategory: category, sebonFeed: feed };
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
