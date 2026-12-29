import { Outlet } from "react-router-dom";
import { Rail, BottomNav } from "./Rail";

/** App frame: fixed 64px icon rail + routed content column. */
export function Shell() {
  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <Rail />
      <main id="main" className="shell__main" tabIndex={-1}>
        <Outlet />
      </main>
      <BottomNav />
    </div>
  );
}
