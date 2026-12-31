import { createElement, useEffect, useMemo, useState } from "react";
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
  if (
    id === "nav-announcements" ||
    id === "nav-calculator" ||
    id === "nav-calendar" ||
    id === "nav-sebon"
  ) {
    const active = id === `nav-${route.page}`;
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

const NAV_ITEMS = [
  { id: "nav-announcements", page: "announcements", href: "/announcements", label: "Announcements" },
  { id: "nav-public-issues", page: "public-issues", href: "/public-issues", label: "Public Issue" },
  { id: "nav-sebon", page: "sebon", href: "/sebon/ipo/pipeline", label: "SEBON Pipeline" },
  { id: "nav-calculator", page: "calculator", href: "/calculator", label: "Calculator" },
  { id: "nav-calendar", page: "calendar", href: "/calendar", label: "Calendar" },
];

function SiteHeader({ route }) {
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    setMenuOpen(false);
  }, [route.page, route.tab]);

  useEffect(() => {
    if (!menuOpen) return undefined;
    const onKeyDown = (event) => {
      if (event.key === "Escape") setMenuOpen(false);
    };
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  const handleOpenRates = () => {
    setMenuOpen(false);
    document.getElementById("rates-dialog")?.showModal?.();
  };

  return (
    <header className="topbar">
      <a href="/" className="brand brand-link" id="nav-home" data-route="/" aria-label="NEPSE Toolkit Home">
        <div className="brand-mark" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
            <path
              d="M4 16.5L9.5 11L13.5 14.5L20 7.5"
              stroke="#22c55e"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path
              d="M15.5 7.5H20V12"
              stroke="#22c55e"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </div>
        <div className="brand-text">
          <h1 className="brand-title">NEPSE Toolkit</h1>
          <p className="brand-sub">Trade settlement, book-closure adjustment, dividend &amp; WACC</p>
        </div>
      </a>

      <nav className="site-nav" aria-label="Primary sections">
        {NAV_ITEMS.map((item) => {
          const active =
            route.page === item.page ||
            (item.page === "public-issues" && route.page === "sebon-approved-detail") ||
            (item.page === "sebon" && route.page === "sebon-pipeline-detail");
          return (
            <a
              key={item.id}
              href={item.href}
              className={`site-nav-btn${active ? " active" : ""}`}
              id={item.id}
              data-route={item.href}
              data-page={item.page}
              aria-current={active ? "page" : "false"}
            >
              {item.label}
            </a>
          );
        })}
      </nav>

      <div className="topbar-actions">
        <button type="button" className="rates-trigger" id="open-rates-btn">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M12 16V12M12 8H12.01M21 12C21 16.9706 16.9706 21 12 21C7.02944 21 3 16.9706 3 12C3 7.02944 7.02944 3 12 3C16.9706 3 21 7.02944 21 12Z"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
            />
          </svg>
          Fee Schedule
        </button>

        <button
          type="button"
          className={`mobile-menu-toggle${menuOpen ? " open" : ""}`}
          aria-label={menuOpen ? "Close navigation menu" : "Open navigation menu"}
          aria-expanded={menuOpen}
          aria-controls="mobile-nav-drawer"
          onClick={() => setMenuOpen((prev) => !prev)}
        >
          <span className="menu-bar" aria-hidden="true" />
          <span className="menu-bar" aria-hidden="true" />
          <span className="menu-bar" aria-hidden="true" />
        </button>
      </div>

      <div
        className={`mobile-nav-backdrop${menuOpen ? " open" : ""}`}
        aria-hidden="true"
        onClick={() => setMenuOpen(false)}
      />
      <aside
        id="mobile-nav-drawer"
        className={`mobile-nav-drawer${menuOpen ? " open" : ""}`}
        aria-label="Mobile navigation"
        aria-hidden={!menuOpen}
      >
        <div className="mobile-nav-head">
          <span className="mobile-nav-title">Menu</span>
          <button
            type="button"
            className="mobile-nav-close"
            aria-label="Close menu"
            onClick={() => setMenuOpen(false)}
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path
                d="M18 6L6 18M6 6L18 18"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
              />
            </svg>
          </button>
        </div>

        <nav className="mobile-nav-list">
          {NAV_ITEMS.map((item) => {
            const active = route.page === item.page;
            return (
              <a
                key={`${item.id}-mobile`}
                href={item.href}
                className={`mobile-nav-link${active ? " active" : ""}`}
                data-route={item.href}
                data-page={item.page}
                aria-current={active ? "page" : "false"}
                tabIndex={menuOpen ? 0 : -1}
                onClick={() => setMenuOpen(false)}
              >
                <span>{item.label}</span>
                {active && <span className="mobile-nav-dot" aria-hidden="true" />}
              </a>
            );
          })}
          <div className="mobile-nav-divider" aria-hidden="true" />
          <button
            type="button"
            className="mobile-nav-link mobile-nav-rates"
            tabIndex={menuOpen ? 0 : -1}
            onClick={handleOpenRates}
          >
            <span>Fee Schedule</span>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden="true">
              <path
                d="M12 16V12M12 8H12.01M21 12C21 16.9706 16.9706 21 12 21C7.02944 21 3 16.9706 3 12C3 7.02944 7.02944 3 12 3C16.9706 3 21 7.02944 21 12Z"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
              />
            </svg>
          </button>
        </nav>
      </aside>
    </header>
  );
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
        <SiteHeader route={route} />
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
