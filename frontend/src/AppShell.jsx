import { createElement, useMemo } from "react";
import sourceHtml from "./app-shell.html?raw";

const VOID_ELEMENTS = new Set([
  "area",
  "base",
  "br",
  "col",
  "embed",
  "hr",
  "img",
  "input",
  "link",
  "meta",
  "param",
  "source",
  "track",
  "wbr",
]);

const ATTRIBUTE_NAMES = {
  class: "className",
  for: "htmlFor",
  tabindex: "tabIndex",
  autocomplete: "autoComplete",
  autofocus: "autoFocus",
  inputmode: "inputMode",
  novalidate: "noValidate",
  readonly: "readOnly",
  colspan: "colSpan",
  rowspan: "rowSpan",
  crossorigin: "crossOrigin",
  viewbox: "viewBox",
  fillrule: "fillRule",
  strokewidth: "strokeWidth",
  strokelinecap: "strokeLinecap",
  strokelinejoin: "strokeLinejoin",
};

const BOOLEAN_ATTRIBUTES = new Set([
  "disabled",
  "hidden",
  "multiple",
  "open",
  "required",
  "novalidate",
  "readonly",
  "autofocus",
]);

function styleStringToObject(value) {
  return value.split(";").reduce((styles, declaration) => {
    const separator = declaration.indexOf(":");
    if (separator < 0) return styles;

    const rawName = declaration.slice(0, separator).trim();
    const rawValue = declaration.slice(separator + 1).trim();
    if (!rawName || !rawValue) return styles;

    const name = rawName.startsWith("--")
      ? rawName
      : rawName.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
    styles[name] = rawValue;
    return styles;
  }, {});
}

function attributeToProp(element, name, value) {
  const lowerName = name.toLowerCase();
  if (lowerName === "style") return ["style", styleStringToObject(value)];
  if (lowerName === "value" && ["input", "textarea"].includes(element.tagName.toLowerCase())) {
    return ["defaultValue", value];
  }
  if (lowerName === "checked") return ["defaultChecked", true];
  if (BOOLEAN_ATTRIBUTES.has(lowerName)) {
    return [ATTRIBUTE_NAMES[lowerName] || lowerName, true];
  }

  const propName = ATTRIBUTE_NAMES[lowerName] || name;
  return [propName, value];
}

function toReactNode(node, key, route) {
  if (node.nodeType === Node.TEXT_NODE) return node.nodeValue;
  if (node.nodeType !== Node.ELEMENT_NODE) return null;

  const tagName = node.tagName.toLowerCase();
  if (tagName === "script") return null;

  const props = { key };
  for (const attribute of node.attributes) {
    const [propName, value] = attributeToProp(node, attribute.name, attribute.value);
    props[propName] = value;
  }

  const id = node.getAttribute("id");
  if (id?.startsWith("page-")) {
    props.hidden = id !== `page-${route.page}`;
  }
  if (id === "nav-announcements" || id === "nav-calculator") {
    const active = id === `nav-${route.page}`;
    props.className = `site-nav-btn${active ? " active" : ""}`;
    props["aria-current"] = active ? "page" : "false";
  }
  if (id === "nav-companies") {
    const active = route.page === "companies" || route.page === "company";
    props.className = `site-nav-btn${active ? " active" : ""}`;
    props["aria-current"] = active ? "page" : "false";
  }
  if (id?.startsWith("tab-")) {
    props["aria-selected"] = String(id === `tab-${route.tab}`);
  }
  if (id?.startsWith("panel-")) {
    props.hidden = id !== `panel-${route.tab}`;
  }

  const children = Array.from(node.childNodes)
    .map((child, index) => toReactNode(child, `${key}.${index}`, route))
    .filter((child) => child !== null);

  if (VOID_ELEMENTS.has(tagName)) return createElement(tagName, props);
  return createElement(tagName, props, ...children);
}

function parsePageMarkup() {
  const body = sourceHtml.match(/<body[^>]*>([\s\S]*?)<\/body>/i)?.[1] || "";
  const parsed = new DOMParser().parseFromString(body, "text/html");
  const pageWrap = parsed.querySelector(".page-wrap");

  return {
    header: pageWrap.querySelector(".topbar"),
    home: pageWrap.querySelector("#page-home"),
    calculator: pageWrap.querySelector("#page-calculator"),
    announcements: pageWrap.querySelector("#page-announcements"),
    footer: pageWrap.querySelector(".site-footer"),
    feeSchedule: parsed.querySelector("#rates-dialog"),
  };
}

function SiteHeader({ node, route }) {
  return toReactNode(node, "site-header", route);
}

function HomePage({ node, route }) {
  return toReactNode(node, "home-page", route);
}

function CalculatorPage({ node, route }) {
  return toReactNode(node, "calculator-page", route);
}

function AnnouncementsPage({ node, route }) {
  return toReactNode(node, "announcements-page", route);
}

function SiteFooter({ node, route }) {
  return toReactNode(node, "site-footer", route);
}

function FeeScheduleDialog({ node, route }) {
  return toReactNode(node, "fee-schedule", route);
}

function AppShell({ source, route, children }) {
  return (
    <>
      <div className="page-wrap">
        <SiteHeader node={source.header} route={route} />
        <main>
          <HomePage node={source.home} route={route} />
          <CalculatorPage node={source.calculator} route={route} />
          <AnnouncementsPage node={source.announcements} route={route} />
          {children}
        </main>
        <SiteFooter node={source.footer} route={route} />
      </div>
      <FeeScheduleDialog node={source.feeSchedule} route={route} />
    </>
  );
}

export default function AppShellView({ page, tab, children }) {
  const source = useMemo(parsePageMarkup, []);
  return (
    <AppShell source={source} route={{ page, tab }}>
      {children}
    </AppShell>
  );
}
