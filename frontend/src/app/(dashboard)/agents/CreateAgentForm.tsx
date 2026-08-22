"use client";

import { useRef } from "react";
import { createAgentAction } from "./actions";

export function CreateAgentForm() {
  const formRef = useRef<HTMLFormElement>(null);

  return (
    <form
      className="create-agent-form"
      action={async (formData) => {
        await createAgentAction(formData);
        formRef.current?.reset();
      }}
      ref={formRef}
    >
      <input name="name" placeholder="New agent name" aria-label="New agent name" required />
      <button type="submit" className="button button--primary">
        Create agent
      </button>
    </form>
  );
}
