"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { FormEvent, useState } from "react";
import { resolveSafeRedirect } from "@/lib/auth/safe-redirect";

export function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [email, setEmail] = useState("");
  const [secret, setSecret] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setIsSubmitting(true);

    // Proxied by /api/session to POST /api/v1/auth/login — the backend authenticates and
    // issues the session cookie itself (docs/specs/phase1-contracts.md §0/§1); this form no
    // longer mints a session locally.
    const response = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(secret ? { email, secret } : { email }),
    });

    if (!response.ok) {
      const body = await response.json().catch(() => null);
      setError(body?.message ?? "Sign-in failed. Please try again.");
      setIsSubmitting(false);
      return;
    }

    const destination = resolveSafeRedirect(searchParams.get("from"));
    router.push(destination);
    router.refresh();
  }

  return (
    <form onSubmit={handleSubmit}>
      {error ? <p className="login-card__error">{error}</p> : null}
      <div className="login-field">
        <label htmlFor="email">Email</label>
        <input
          id="email"
          type="email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          placeholder="you@acme.com"
          required
        />
      </div>
      <div className="login-field">
        <label htmlFor="secret">Secret (dev identity provider, optional)</label>
        <input
          id="secret"
          type="password"
          value={secret}
          onChange={(event) => setSecret(event.target.value)}
          placeholder="Leave blank if your seeded user has none"
        />
      </div>
      <button type="submit" className="button button--primary login-card__submit" disabled={isSubmitting}>
        {isSubmitting ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
