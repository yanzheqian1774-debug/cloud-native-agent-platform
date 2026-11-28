# Standing model publication v2

`model-standing-publication.v1` remains the original 100-call/$10 policy, with identical fields and historical serialization. `ModelPublicationPolicy.load` and historical decision reading dispatch explicitly by schema version. Existing HUMAN_REVIEWED history and the distinct POLICY_APPROVED owner action are unchanged.

V2 inherits the same exact model/configuration/provider/endpoint/predecessor/source/evidence/publisher requirements. Its fixed publication ceiling is 200 calls / 20,000,000 microUSD, on the same original ledger and immutable 100-call/$10 allowance digest. It adds `budgetExtension` with inline `selection`, a pinned `selector` file, pinned original `authorizationEvidence`, and exact `activationCommandId`. Selector bytes must equal the inline selection. The authorization file must hash to the selected extension authorization digest. This is a binding to existing authorization, not a new approval or a claim of individual human review.

Within the existing owner publication transaction, the root policy is locked FOR SHARE, the original allowance is validated, and original `provider_budget_extension.require(lock=True)` verifies the extension parent, selected record, activation, active window and absence of deactivation. The extension must retain the original allowance cutoff (which is at most the original Dec12 deadline). Operator activation/deactivation needs FOR UPDATE on that same root, so cannot race this decision. Conservative totals still include every reservation on the same ledger and use actual settlement cost or held worst-case cost, including unresolved reservations. Publication does not reserve or reset a budget.

The existing decision stores extension/activation digests. History verifies these against immutable extension and activation records, the exact original allowance digest and the publication-time window; it does not require current activation or reread private evidence files. Later expiry or deactivation does not invalidate historical publication. Current READ and new PUBLISH authority remain independently enforced by existing owners. No DDL, migration, provider invocation, registration or actual publication occurs through parsing.

## Remaining activation boundary

Publication is not context call admission. A v5 context still needs an independently valid exact subject / authorizationDigest / configurationDigest basis in `context_limits` and normal source/runtime/permission/budget gates. This candidate does not change contextBases, configuration ceilings, provider credentials, active extension, allowance, ledger, prices, authorization evidence or the original deadline. Do not treat publication success as proof that v5 can call a model.

Validation is targeted only. Actual isolated PostgreSQL transaction cases are defined but are pending until the main release check ends and root permits the separate test container. No production/Native acceptance is claimed.
