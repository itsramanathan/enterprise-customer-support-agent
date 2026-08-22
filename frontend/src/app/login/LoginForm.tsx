"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { FormEvent, useState } from "react";
import { resolveSafeRedirect } from "@/lib/auth/safe-redirect";

export function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [workspaceName, setWorkspaceName] = useState("");
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setIsSubmitting(true);

    const response = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workspaceName, email }),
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
        <label htmlFor="workspaceName">Workspace name</label>
        <input
          id="workspaceName"
          value={workspaceName}
          onChange={(event) => setWorkspaceName(event.target.value)}
          placeholder="Acme Support"
          required
        />
      </div>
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
      <button type="submit" className="button button--primary login-card__submit" disabled={isSubmitting}>
        {isSubmitting ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
