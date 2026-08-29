# ADR 0040: Outbound Fetch & URL Security Posture

- **Status**: Accepted
- **Date**: 2026-08-29
- **Deciders**: Phase 2 remaining-work planning (TASK-0014)
- **Component**: Knowledge Module (URL sources), Platform Runtime (egress)
- **Relates To**: [ADR 0003](0003-document-ingestion-sync-strategy.md), [ADR 0038](0038-durable-job-execution-and-worker-posture.md), [ADR 0039](0039-blob-ledger-and-file-storage-posture.md), [ADR 0041](0041-isolated-parser-and-file-processing-posture.md), `docs/specs/phase2-contracts.md` §14, `docs/phase2-remaining-plan.md` §6, §8.1

*Numbering note: `docs/phase2-remaining-plan.md` §6 (line 273) calls this
"ADR 0039 (outbound fetch posture)". That label is stale — 0039 is
TASK-0011's blob-ledger decision and has been Accepted since 2026-08-28.
This decision takes **0040**, the number ADR 0041's own preamble and
`TASK-0012.analysis.yaml` both reserved for it. The plan's companion labels
are stale in the same way: the contract amendment is **§14**, not "§11", and
this task carries **no migration** (`0011_knowledge_pages` belongs to
TASK-0015). Those mappings are recorded in `docs/specs/phase2-contracts.md`
§14's preamble; the plan is not edited to match — the plan is the input.*

## 1. Context & Problem Statement

TASK-0015 will let a tenant name a URL and have the service fetch it. That
single sentence adds a capability the system has never had: an authenticated
tenant, or anyone who can reach the API as an editor, decides which host the
server opens a socket to. Every previous knowledge source was inbound — text
pasted, Q&A typed, a file uploaded (ADR 0039) whose bytes are inert until a
sacrificial child parses them (ADR 0041). A URL source is the first *outbound*
one, and the server's network position is the asset: it sits inside a compose
network beside Postgres, and in any real deployment beside a cloud metadata
endpoint at `169.254.169.254` that hands out credentials to whoever asks from
the right network.

Server-Side Request Forgery is not one bug to avoid; it is a class with a
long history of defeating each obvious defence in turn:

- A **blocklist of hostnames** is defeated by naming an IP literal.
- A **check on the IP literal** is defeated by naming a host that *resolves*
  to a forbidden address.
- A **resolve-then-check-then-connect** sequence is defeated by DNS
  rebinding: the check and the connect are two separate lookups, and an
  attacker who controls the authoritative server answers the first with a
  public address and the second with `127.0.0.1`. This is the defect that
  makes "validate the URL" a fundamentally different problem from "connect
  safely", and it is why a pure predicate is the wrong shape.
- A **check on the first URL** is defeated by a redirect: the origin the
  policy approved answers `302 Location: http://169.254.169.254/latest/…`.
- A **correct policy** is defeated by an ambient `HTTP_PROXY` in the
  environment, which routes the approved address through an unapproved hop.
- A **range check** is defeated by spelling: `2130706433`, `0177.0.0.1`,
  `127.1`, `[::ffff:127.0.0.1]`, `fe80::1%eth0` are all loopback or
  link-local in some parser's reading and public in another's.

The plan's revision 1 additionally proposed two escape hatches — an env
allowlist to bypass the policy in development, and a per-source
`respect_robots: false` override. The external review found the second to
contradict the same document's robots section outright. Both are decided
against here, for the same reason: a bypass makes the production path the
untested path.

The problem to decide, therefore, is not "how do we validate a URL" but
"what component owns egress, and what does it guarantee".

## 2. Decision

1. **One trusted boundary owns resolve *and* connect.** `SafeHttpFetcher` is
   the only outbound-egress component. It resolves through an injected
   `Resolver`, classifies every candidate address, and opens the socket
   through an injected `Connector` **to the address it approved**. There is
   deliberately **no** public "is this URL safe?" predicate a caller could
   call and then connect on its own — that shape *is* the rebinding defect,
   and a contract that permits it cannot be made safe by care at the call
   sites. The approved address is handed to the connector as the same value
   the policy classified, so no second lookup exists to be poisoned.

2. **Any forbidden candidate rejects the whole set.** A host resolving to
   both a public and a loopback address is refused. Selecting the allowed
   answer would hand an attacker who controls the DNS response a per-
   connection choice of which answer the socket reaches.

3. **The forbidden ranges and their reasons are a closed vocabulary.**
   loopback, link-local, metadata (`169.254.169.254`), RFC1918 private,
   IPv6 ULA, multicast, reserved, unspecified, broadcast, `::ffff:`-mapped
   forms of any of these, ambiguous numeric literals (decimal/octal/hex/
   short IPv4), IPv6 zone ids, and any non-global address. Closed, because
   a free-text reason cannot be asserted against, and an unasserted refusal
   reason is how a range quietly stops being checked.

4. **Connection pinning does not weaken TLS.** The socket goes to the
   approved IP; `Host`, SNI and certificate verification all use the
   original hostname. Verifying the certificate against the pinned IP would
   break every legitimate HTTPS host and invite a later "disable
   verification" fix — the pinning must be invisible to TLS.

5. **Ambient network configuration is disabled.** `trust_env=False`: no
   `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`NO_PROXY`/`.netrc` may influence
   a fetch. A proxy the policy did not approve is a second egress path, and
   decision 1 is that there is exactly one.

6. **Every redirect hop is a new fetch.** At most 5 hops; the sixth is
   refused. Each hop's `Location:` is resolved and canonicalised, then
   re-runs admission, resolution, classification and pinning **in full**,
   and must land inside `allowed_domains`. A hop is requested by a remote
   server, so it carries none of the first hop's trust.

7. **URL admission is restrictive and refuses rather than repairs.**
   `http`/`https` only; userinfo refused outright (not stripped — a URL
   whose authority reads as one host and connects to another is not
   repairable); ports limited to `crawl_config.allowed_ports` plus the
   scheme defaults; IDNA normalisation; trailing dot stripped.

8. **Canonicalisation is a separate, pure module with a closed deny list.**
   Eight ordered rules (§14.6) and an enumerated tracking-parameter deny
   list — enumerated rather than a `utm_*` pattern, because a pattern
   cannot be asserted as complete and would silently swallow a future
   meaningful parameter. Dedupe is by canonical form. Keeping it pure and
   separate is what lets the ≥ 40-case adversarial table and the canonical
   table run as fast offline unit tests rather than through a socket.

9. **No runtime bypass; the success path is proven by injection.**
   Revision 1's env allowlist is withdrawn. The success path is proven by
   injecting a resolver returning a public address and a connector reaching
   a local test server: the policy code path is byte-for-byte production's,
   and only the two injected dependencies differ. A real-resolver test
   against a host that resolves to loopback proves the refusal path with no
   injection at all. Nothing in this task reaches the public internet in a
   test.

10. **`respect_robots` is always true.** Revision 1's override is withdrawn
    as a self-contradiction the review found. robots.txt is fetched
    *through the same fetcher* (a shortcut would be a second egress path),
    with a fixed, contactable User-Agent
    (`EnterpriseSupportAgent-Crawler/1.0 (+<KNOWLEDGE_CRAWL_CONTACT>)`),
    cached once per host for the duration of one sync.

11. **Sitemaps reuse TASK-0012's decompression cap.** Index recursion ≤ 2;
    gzip bounded by `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES` — deliberately
    the same knob, not a new one, because a gzip bomb in a sitemap and one
    in an uploaded archive are the same defect with the same bound, and two
    independently-tunable caps for one class is how one of them ends up
    unset. Cross-domain `<loc>` entries are dropped.

12. **Every limit is env-backed and fail-closed.**
    `KNOWLEDGE_CRAWL_USER_AGENT`, `KNOWLEDGE_CRAWL_CONTACT` (required, no
    default), `KNOWLEDGE_CRAWL_MAX_REDIRECTS` (1..5),
    `KNOWLEDGE_CRAWL_MAX_BODY_BYTES`, `KNOWLEDGE_CRAWL_CONNECT_TIMEOUT_S`,
    `KNOWLEDGE_CRAWL_READ_TIMEOUT_S`, `KNOWLEDGE_CRAWL_SITEMAP_MAX_DEPTH`
    (1..2). Refused outside range, never clamped: a clamped
    `MAX_REDIRECTS=50` would run a 5-hop policy while its operator believed
    otherwise.

13. **The single-egress claim is proven structurally, not by review.** A
    static invariant asserts that no module under `src/` opens an outbound
    socket outside the connector adapter. The guarantee in decision 1 is
    only worth what mechanically enforces it.

## 3. Consequences & Trade-offs

- **Positive**: the rebinding window is closed by construction rather than
  by discipline — there is no API shape in which a caller can check one
  address and connect to another, so no future call site can reintroduce
  the defect.
- **Positive**: the two injected seams (`Resolver`, `Connector`) make the
  entire policy testable offline, at unit speed, against the production
  code path. The usual trade-off — "either your SSRF tests hit the network
  or they test a mock of your policy" — is avoided; only the transport is
  substituted.
- **Positive**: refusing to expose a bypass means the development, test and
  production paths are one path. A defect found in any of them is a defect
  in all of them.
- **Positive**: the closed reason and canonicalisation-kind vocabularies
  make refusals assertable, so a range that stops being checked fails a
  test rather than passing silently.
- **Negative**: pinning the connection means the HTTP client cannot be used
  at its default level of abstraction — redirects, connection pooling and
  proxy handling must be driven by this code rather than by the library.
  That is more code to own, and it is the cost of decisions 1, 5 and 6.
- **Negative**: a legitimate host behind an operator's proxy cannot be
  crawled, because `trust_env=False` ignores it. Approved egress through a
  proxy would have to be an explicit, policy-aware setting; it is not one
  today, and adding it as an env var read by the client would reintroduce
  decision 5's defect.
- **Negative**: `allowed_domains` restricting every redirect hop will refuse
  some real sites that redirect across their own CDN or country domains.
  The refusal is visible and the operator can widen `allowed_domains`; the
  alternative — following any hop the origin names — is the open-proxy
  defect.
- **Negative**: the closed tracking-param deny list will go stale as new
  parameters appear. That is accepted deliberately: a stale enumerated list
  under-dedupes (a visible, harmless miss), whereas a pattern over-strips
  (a silent, harmful one).
- **Deferred**: `crawl_config` persistence, its route validation and the
  corpus-management UI are TASK-0016 (plan §8.1); the crawl loop, page
  storage and migration `0011_knowledge_pages` are TASK-0015. TASK-0014
  ships no route and no rendered surface, so the adversarial trio's
  role-variant journey and keyboard-path proofs are recorded `deferred` to
  TASK-0016 rather than invented here.
- **Deferred**: a warm connection pool and per-host rate limiting. The
  fetcher is the seam both would live behind; correctness first.
