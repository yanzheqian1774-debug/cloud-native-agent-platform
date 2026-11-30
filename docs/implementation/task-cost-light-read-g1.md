# F3 task and cost bounded light reads — G1

Baseline a815e42b1262dfa036503891b034d65ef1158e97; isolated tree only.
Root authorized task-list/cost optimization on 2026-11-30. This is engineering review, not HUMAN_REVIEWED or actual acceptance.

## First increment
Keep current-work exact authorization, actor/tenant/revocation, cursor, question and UNKNOWN semantics. Add opt-in `projection=summary` to the existing read query; default remains existing full behavior and old cursor hashes remain unchanged. Summary suppresses per-row formal outcome/artifact evaluation, returning null businessResolution/outcomeVersion. It does not assert acceptance or solved. Tasks request this mode; detail retains the original owner read. History permission preparation must not block already authorized rows; completion may refresh the page, failure remains visibly partial. No new write owner, schema, persistent cache, grants or model call.

## Remaining bounded work
Outcomes currently exhaust all pages then fetch every selected work. Replace eager detail reads only after an authoritative lightweight accepted-delivery projection is defined; never filter accepted by SUCCEEDED. Costs currently scan 20 chats then 100 invocation receipts. A new lightweight aggregation must reuse exact RESOURCE_USE READ plus EVIDENCE READ_MEASUREMENT authority (or existing explicit ledger authority), not derive organization totals from chat visibility. No global ledger disclosure is approved by this implementation note. Inspect original budget read owners before choosing endpoint shape. Costs remain independent from task availability.

## Verification
Pure query/owner tests: summary skips outcome reader but preserves exact authorization/counts/cursors; legacy default still enriches. Controlled UI: blocked history preparation still shows authorized page; no eager prepared result reads; history failure does not erase page; selected detail and return preserve filter/page/focus. No PG/full/build/actual access while root's frozen check and live acceptance run.

## Evidence limits
Historical 2026-11-11 timing-r2 showed current-work 2.1–3.0s; not a815 performance evidence. Current a815 N+1 and history wait identified by source only. No installed improvement claimed.

## Cost route authorization decision
GET planning-v2/usage reuses the planning service factory and its exact current
DEVELOPMENT_ADMIN USE development-administrator:local check, before and after
reading. Scope and ledger come only from the server's configured budget owner;
principal tenant/domain must equal that scope. No requested ledger or broad
role string is accepted. Ordinary invocation-specific usage READ remains its
original endpoint; it does not grant aggregate access. The optional cost page
may be denied while tasks remain readable. One read-only repeatable-read
transaction reads totals and keyset page (25 default); no provider receipt
settlement/migration/reservation is invoked. Retained reservations include
unknown/unsettled remote outcomes; they are never classified as paid or free.
No new rights are minted. This is a restricted ledger view, not an assertion
that all organization accounts/providers are represented.

History recovery is no longer automatic on every list visit/refresh. Existing
exact READ rows render directly; “查找较早的历史任务” invokes the unchanged bounded
history owner for one batch, then its returned continuation is explicit. This
is browsing older history, not an approval step; errors never blank current
rows or manufacture total completeness.

## Accepted outcomes correctness tradeoff
The stage tab requests lightweight task summaries and never fetches all pages
or selected-work details. The accepted tab verifies only the current page via
original PreparedDeliveryAcceptance.read (same source/artifact/package/current
rights gates and savepoint); only the status is returned, never package/actor.
This bounds expensive formal validation to at most 25 visible candidates;
it intentionally does not claim to have eliminated that validation or computed
a complete accepted-outcome count. Empty/UNAVAILABLE page cannot mean no
acceptance globally. Current package equality cannot be replaced by a stale
heads row. Detail still fetches original authorized readable report/basis inline.
Cursor/search/selection are URL state; return focus/scroll are session-scoped
view state. No alternate artifact repository or result copies are created.

## Assembly and compatibility
- Existing current-work/usage exact endpoints and original authorization remain.
- Accepted-summary lookup respects the existing PREPARED_DELIVERY_ACCEPTANCE_ENABLED
  switch, passed explicitly by one bootstrap keyword; default false reads no
  acceptance table. No migration occurs on these reads.
- This bootstrap source byte changes and must be included in the next approved
  installed source/provenance manifest; historical source pins cannot be reused
  as if unchanged. No prompt/model profile/pricing/allowance is modified.
- Known ordinary invocation `/usage?invocation=...` still uses the original exact
  usage endpoint independently of ledger aggregate permission. The aggregate
  view no longer offers the former limited 20-chat text-search/sampling view;
  it is an explicitly authorized configured-ledger page with keyset details.
- Accepted filtering is deliberately bounded scanning of current readable task
  pages, not global accepted pagination/counts. This visible behavior needs
  product acceptance. Original complete package checks are not weakened.
- Existing directory projection still computes authorized run/question totals
  over its scoped candidate snapshot. This increment does not claim SQL work is
  independent of total row count, nor optimize that unmeasured remaining path.

## Actual validation still required (root only)
With a fresh ordinary authorized session: task page -> selected task -> inline
report/basis -> exact original-chat link -> browser Back -> same filter/page/
focus; verify no extra model/business POST, task creation or all-page reads.
Then stage outcomes and accepted scan including an empty/unavailable first page
with a later accepted page. Check original grants/revocation while reading.
With current authorized cost role: configured ledger summary/next page/exact
record; ordinary ledger denial must not hide tasks and known exact invocation
READ remains independent. UNKNOWN/unsettled amounts retain budget occupancy.
Use installed source/bundle and formal owner data, not these controlled fixtures,
for final ordinary-path and latency acceptance. No Main/DB/model actions were
performed by the author in this increment.
