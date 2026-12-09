import { useLayoutEffect, useRef } from "react";
import { Route, Routes, useLocation, useNavigate } from "react-router";
import AppShell from "./AppShell.jsx";
import { CompaniesPage, CompanyPage } from "./pages/CompanyPages.jsx";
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

  let companyPage = null;
  if (route.page === "companies") companyPage = <CompaniesPage />;
  if (route.page === "company") companyPage = <CompanyPage symbol={route.symbol} />;

  return (
    <AppShell page={route.page} tab={route.tab}>
      {companyPage}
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
