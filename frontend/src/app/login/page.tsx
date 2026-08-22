import { Suspense } from "react";
import { LoginForm } from "./LoginForm";

export default function LoginPage() {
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
