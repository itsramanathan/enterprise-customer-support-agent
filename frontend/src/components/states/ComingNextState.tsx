interface ComingNextStateProps {
  title: string;
  description: string;
  phase: string;
}

/**
 * Marks a real nav destination whose backend contract does not exist yet (see the phase
 * gap register in `.harness/product_build_memory.md` §4/§6). This is not an error and not
 * an empty state — the feature is honestly unbuilt, and we say so instead of faking data
 * or hiding the nav entry.
 */
export function ComingNextState({ title, description, phase }: ComingNextStateProps) {
  return (
    <div className="state-panel state-panel--coming-next">
      <span className="state-panel__badge">Coming in {phase}</span>
      <p className="state-panel__title">{title}</p>
      <p className="state-panel__description">{description}</p>
    </div>
  );
}
