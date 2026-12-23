import { AuthProvider } from "../context/AuthContext";
import { useAuth } from "../hooks/useAuth";
import { Button } from "../components/ui";
import { useHashRoute } from "../lib/useHashRoute";
import AccountPage from "../pages/AccountPage";
import LeaderboardPage from "../pages/LeaderboardPage";
import PlayPage from "../pages/PlayPage";
import { ProtectedRoute } from "../components/ProtectedRoute";

const NAV = [
  { route: "play", label: "Play" },
  { route: "leaderboard", label: "Leaderboard" },
  { route: "account", label: "Account" },
];

export default function App() {
  const [route, navigate] = useHashRoute("play");
  const { user, logout, isAuthenticated } = useAuth();

  const handleLoggedIn = (username: string) => {
    navigate("play");
  };

  return (
    <AuthProvider>
      <>
        <header className="topbar">
          <div className="container topbar-inner">
            <strong className="brand">Mini Arcade</strong>
            <nav aria-label="Main">
              {NAV.map((n) => (
                <a key={n.route} href={`#/${n.route}`} aria-current={route === n.route ? "page" : undefined}
                  className={route === n.route ? "nav-link active" : "nav-link"}>{n.label}</a>
              ))}
            </nav>
            <div className="spacer" />
            {user ? <Button variant="ghost" onClick={logout}>Log out</Button> : null}
          </div>
        </header>
        <main className="container">
          {route === "leaderboard" && <LeaderboardPage />}
          {route === "account" && <AccountPage onLoggedIn={handleLoggedIn} />}
          {route !== "leaderboard" && route !== "account" && (
            <ProtectedRoute>
              <PlayPage loggedIn={isAuthenticated} onNeedLogin={() => navigate("account")} />
            </ProtectedRoute>
          )}
        </main>
      </>
    </AuthProvider>
  );
}
