import { Link, NavLink, Outlet } from "react-router-dom";
import { useConfig } from "@/hooks/queries";

const navItems = [
  { to: "/", label: "Overview" },
  { to: "/positions", label: "Positions" },
  { to: "/orders", label: "Orders" },
  { to: "/sleeves", label: "Sleeves" },
  { to: "/hypothesis", label: "Hypothesis" },
  { to: "/health", label: "Health" },
  { to: "/research", label: "Research" },
];

export function Layout() {
  const cfg = useConfig();
  return (
    <div className="min-h-screen flex flex-col">
      <header className="border-b border-line px-6 py-3 flex items-center gap-6 bg-panel">
        <Link to="/" className="text-accent font-semibold tracking-wider">
          OPTIONSR · COCKPIT
        </Link>
        <nav className="flex gap-1 text-sm">
          {navItems.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === "/"}
              className={({ isActive }) =>
                `px-3 py-1 rounded ${
                  isActive ? "bg-line text-accent" : "text-slate-400 hover:text-slate-200"
                }`
              }
            >
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="ml-auto flex items-center gap-3 text-xs text-slate-500">
          {cfg.data?.feature_flag_writes ? (
            <span className="text-warn">writes:on</span>
          ) : (
            <span>writes:off</span>
          )}
          <span>v{cfg.data?.version ?? "?"}</span>
        </div>
      </header>
      <main className="flex-1 p-6">
        <Outlet />
      </main>
    </div>
  );
}
