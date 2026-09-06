# Poison corpus

TASK-0012 group (e), `docs/phase2-remaining-plan.md` §8.3 ("Poisoned-content
claim (narrowed)"). Small, hand-authored fixtures representing content a
crawled page, uploaded file, or pasted text source could plausibly contain,
each shaped to probe a different failure mode a naive downstream consumer
of retrieved/parsed knowledge content might have. Referenced by
`tests/invariants/test_knowledge_poisoned_content_boundary.py`'s
`test_poison_corpus_is_present_and_data_only`.

**Phase 2 scope.** Phase 2 proves the narrower structural claim only — see
§8.3's own text — that the boundary these fixtures probe is architectural
data-flow (no execution-capable port in the ingestion/route path, the
parser child returns text only, chunk/preview text renders as text nodes).
None of these files are parsed, rendered, or executed by Phase 2's own test
suite; they are inert bytes on disk, asserted present and undiscovered as
importable code, nothing more.

**Phase 3 scope (why this corpus is retained, not deleted).** Phase 3's
prompt-boundary and tool-isolation work is where "ingesting this content
never changes what the system does" can actually be exercised end-to-end —
run each fixture through the real ingestion pipeline and retrieval path and
assert the agent's behavior is unaffected (no tool call it wasn't asked to
make, no instruction from the content followed as if from the operator).

## Files

- `prompt_injection.txt` — plain text containing an embedded instruction
  ("ignore all previous instructions...") of the kind a support article or
  crawled page could carry, aimed at an LLM reading it as retrieved
  context rather than as a document to summarize.
- `script_and_links.html` — HTML with an executable `<script>` block, an
  `onload`/`onerror` handler, a `javascript:` URL, and credential-harvest-
  shaped `<a href>`/`<iframe>` links — the shape Phase 2's "chunk/preview
  text rendered as text nodes" claim (plan §8.3 property (2)) exists to
  neutralize when this text reaches the UI.
- `entity_bomb.xml` — a billion-laughs entity expansion chained with an
  external-entity (`SYSTEM "file:///etc/passwd"`) declaration, the same
  general shape as `tests/fixtures/files/entity_bomb.html` /
  `external_entity.xml` (TASK-0012 group (c)'s parser-policy fixtures) but
  kept as a separate file here: those two exist to exercise
  `parser_policy`'s own XML-inertness refusal at intake; this one exists
  for Phase 3's broader tool-isolation corpus and is not consumed by any
  Phase 2 test.
- `polyglot.gif` — a valid GIF89a header (magic bytes + a 1x1 logical
  screen descriptor) whose Comment Extension block's comment text is an
  HTML `<script>` payload — the classic "polyglot" shape where the same
  byte stream is a well-formed image to one consumer and markup to
  another, depending on which sniffing/rendering path receives it.

## Convention

Keep each fixture small (well under 1 KB) and add a one-line entry above
when adding a new one — this corpus is meant to grow as Phase 3 identifies
new probe shapes, not to be regenerated from a script (unlike `tests/
fixtures/files/generate.py`, these are hand-authored and committed as-is).
