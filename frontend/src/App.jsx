import { useLayoutEffect, useRef } from "react";
import { Route, Routes, useLocation, useNavigate } from "react-router";
import AppShell from "./AppShell.jsx";
import { CalendarPage } from "./pages/CalendarPage.jsx";
import { CompanyPage } from "./pages/CompanyPage.jsx";
import { PublicIssuesPage } from "./pages/PublicIssuesPage.jsx";
import { SebonApprovedDetailPage } from "./pages/SebonApprovedDetailPage.jsx";
import { SebonPage } from "./pages/SebonPage.jsx";
import { SebonPipelineDetailPage } from "./pages/SebonPipelineDetailPage.jsx";
import { createToolkitController } from "./controller.js";
import { getRouteView } from "./routes.js";
import "./styles.css";

function FrontendApp() {
  const controller = useRef(null);
  const location = useLocation();
  const navigate = useNavigate();
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  const route = getRouteView(location.pathname);

  useLayoutEffect(() => {
    controller.current = createToolkitController({
      navigate: (...args) => navigateRef.current(...args),
    });
  }, []);

  useLayoutEffect(() => {
    controller.current?.resolveLocation(
      location.pathname,
      location.search,
      location.hash
    );
  }, [location.pathname, location.search, location.hash]);

  let dynamicPage = null;
  if (route.page === "company") dynamicPage = <CompanyPage symbol={route.symbol} />;
  if (route.page === "calendar") dynamicPage = <CalendarPage />;
  if (route.page === "public-issues") dynamicPage = <PublicIssuesPage />;
  if (route.page === "sebon") {
    dynamicPage = (
      <SebonPage
        category={route.sebonCategory || "ipo"}
        feed={route.sebonFeed || "pipeline"}
      />
    );
  }
  if (route.page === "sebon-approved-detail") {
    dynamicPage = (
      <SebonApprovedDetailPage
        category={route.sebonCategory || "ipo"}
        symbol={route.symbol}
      />
    );
  }
  if (route.page === "sebon-pipeline-detail") {
    dynamicPage = (
      <SebonPipelineDetailPage
        category={route.sebonCategory || "ipo"}
        symbol={route.symbol}
      />
    );
  }

  return (
    <AppShell page={route.page} tab={route.tab}>
      {dynamicPage}
    </AppShell>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="*" element={<FrontendApp />} />
    </Routes>
  );
}
