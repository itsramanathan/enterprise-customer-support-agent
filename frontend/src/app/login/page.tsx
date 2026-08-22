import { redirect } from "next/navigation";
import { Suspense } from "react";
import { apiClient } from "@/lib/api-client";
import { LoginForm } from "./LoginForm";

export default async function LoginPage() {
  // A real, verified check — unlike middleware, which only sees cookie presence and would
  // loop forever on an invalid cookie (see middleware.ts). The backend owns verification now
  // (docs/specs/phase1-contracts.md §0), so "is this session valid" means "does the backend
  // accept it," not a local signature check. A visitor with an already-valid session skips
  // straight past sign-in; any failure (401, or the backend being unreachable) means show the
  // form rather than crash the page.
  const hasValidSession = await apiClient
    .getMe()
    .then(() => true)
    .catch(() => false);
  if (hasValidSession) {
    redirect("/agents");
  }

  return (
    <div className="login-shell">
      <div className="login-card">
        <p className="login-card__title">Enterprise Customer Support Agent</p>
        <p className="login-card__subtitle">
          Sign in with the local identity provider. This creates a real session — it is a
          self-hosted development identity, not an absence of authentication.
        </p>
        <Suspense fallback={null}>
          <LoginForm />
        </Suspense>
      </div>
    </div>
  );
}
