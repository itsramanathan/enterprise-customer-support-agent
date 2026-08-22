import { redirect } from "next/navigation";
import { Suspense } from "react";
import { readSession } from "@/lib/auth/session";
import { LoginForm } from "./LoginForm";

export default async function LoginPage() {
  // A verified check (Node.js runtime, real signature verification) — unlike middleware,
  // which only sees cookie presence and would loop forever on an invalid cookie (see
  // middleware.ts). A visitor with an already-valid session skips straight past sign-in.
  const session = await readSession();
  if (session) {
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
