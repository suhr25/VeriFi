import { StrictMode, useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { LoginPage } from "./auth/LoginPage";
import { BrandMark } from "./components/Brand";
import { authApi, UNAUTHORIZED_EVENT, type SessionUser } from "./services/api";
import "./theme.css";
import "./styles.css";
import "./ux-polish.css";

import Home from "./home/Home";
import "./workspace.css";

function Root() {
  const [hash, setHash] = useState(location.hash);
  const [user, setUser] = useState<SessionUser | null | undefined>();
  const [loginMode, setLoginMode] = useState<"signin" | "signup">("signin");
  const authError = new URLSearchParams(location.search).has("auth_error");
  const home = (!hash || hash === "#home") && !authError;
  const signin = hash === "#signin" || authError;
  useEffect(() => {
    const change = () => { setHash(location.hash); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  useEffect(() => { authApi.me().then(setUser).catch(() => setUser(null)); }, []);
  useEffect(() => {
    const expired = () => setUser(null);
    window.addEventListener(UNAUTHORIZED_EVENT, expired);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, expired);
  }, []);
  const signOut = useCallback(async (next: "signin" | "signup" = "signin") => {
    await authApi.logout();
    setLoginMode(next);
    setUser(null);
    location.hash = "signin";
  }, []);
  const authenticated = (session: SessionUser) => {
    setUser(session);
    if (signin || home) {
      history.replaceState(null, "", location.pathname + "#companies");
      setHash("#companies");
    }
  };
  const entering = useRef(false);
  const enterWorkspace = async (destination: string) => {
    if (entering.current) return;
    entering.current = true;
    try {
      const session = user || await authApi.me().catch(() => null) || await authApi.demo();
      setUser(session);
    } catch {
      setUser(null);
    }
    entering.current = false;
    if (!location.hash || location.hash === "#home") location.hash = destination;
  };
  if (home) return <Home signedIn={!!user} enterWorkspace={enterWorkspace} />;
  if (user === undefined) return <div className="boot" aria-busy="true" aria-label="Loading VeriFi"><BrandMark size={44} /></div>;
  if (!user || signin) return <LoginPage key={loginMode} initialMode={loginMode} onAuthenticated={authenticated} />;
  return <App user={user} onSignOut={signOut} route={hash.slice(1)} />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
