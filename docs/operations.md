# Deployment and handoff

## Choose a scope

Use the offline checker for one-off reviews. For a team, deploy a single service on a trusted runner and use separate keys for each stage. For an enterprise pilot, isolate one Compose project, encrypted volume, protected job environment and signing trust root per client. Run release jobs serially within a tenant. A tenant is the unit of workspace reservation. Audience controls who may view a given batch. Tenant admins can read the tenant audit and revoke identities across audiences. Never split the same physical workspace across different tenants or aliases.

This version supports bounded moves where the provider, resource type and exact string ID uniquely identify one real object within one identity domain. Exclude providers with composite import aliases, multiple accounts sharing local IDs, write-only identity attributes or inconsistent case normalization unless a provider-specific integration has been separately validated. No native state mutation, IAM resolution, backend locking, drift refresh, HA or external identity federation is included.

## Set up the service

Docker with Linux containers, a protected runner and Python 3.12 for the CLI. Shell examples use POSIX syntax. The service has no need for cloud credentials or outbound access. Standard Compose publishes only loopback. Keep other containers off its network. Docker administration, the host OS and installation files are trusted. Use host isolation and a managed authenticated tunnel for remote administrators. Do not expose the local HTTP listener to untrusted clients.

~~~sh
docker compose build
docker compose run --rm -T --no-deps api state-baton init /state/app.db
docker compose up -d --no-build --wait --wait-timeout 120
docker compose exec -T api state-baton info /state/app.db
docker compose exec -T api state-baton pin /state/app.db
curl --fail http://127.0.0.1:8792/healthz
~~~

Run init once per empty volume. Distribute generation and signer pin through a trusted channel outside the change. Service readiness checks SQLite write access, installation generation and the clock high-water mark. Repair clock drift before continuing. Create actor keys outside the repository under restrictive filesystem ACLs. The admin receives only the printed public key. Use a new key for every actor.

~~~sh
umask 077
state-baton keygen "$HOME/plan.key"
docker compose exec -T api state-baton enroll /state/app.db north plan planner support "$PLAN_PUBLIC_KEY"
~~~

Repeat for the other roles. The CLI's `call` reads a single JSON object from stdin. All online operations use a 30-second Ed25519 server challenge bound to service, generation, tenant, actor, operation and payload digest, followed by a 45-second single-use random ticket held as a hash. The protected POST endpoints are `/v1/challenge`, `/v1/exchange` and `/v1/call`. See [wire contracts and Python client](../baton/service.py). The delegated actor key must be protected for each request. Challenge capacity is 64 pending proofs per identity. Refused authentication returns 403, invalid envelopes 400 and unavailable state 503. Inspect application decisions even with HTTP 200.

## Native integration trial

Use the pinned lab on an isolated machine. The disposable smoke command creates new identities, forces a service restart and writes a backup. Use a unique project name and port each trial. Never run the smoke command against customer storage.

~~~sh
python -m pip install --require-hashes -r requirements-dev.txt
docker build -t state-baton-lab:1 lab
export COMPOSE_PROJECT_NAME=baton-check-rehearsal
export APP_PORT=28792
docker compose build
docker compose run --rm -T --no-deps api state-baton init /state/app.db
docker compose up -d --no-build --wait
python -m scripts.smoke
docker compose down
~~~

The volume remains until explicitly retired. [The smoke test](../scripts/smoke.py) is an end-to-end SDK example using Terraform-produced artifacts. It replays local states captured earlier. It never authorizes a live provider call. For production the customer must capture the actual states at each checkpoint.

## Prepare independent evidence

1. Choose an externally approved one-to-one address map and all workspaces that might own these objects, including witnesses. Check backup retrieval, binding uniqueness, provider scope and available time. Quiesce every writer using the normal deployment coordinator, across both backends. Continue using Terraform's own locks. Retain the customer freeze until reconciliation. The service's reservations are local coordination only.
2. Retain actual protected state backups separately. Put their SHA-256 digests in `manifest.backups`. The freeze digest is a reference to independently verified external evidence, not proof of a live lock. Set UTC epoch seconds for window bounds and a conservative gap budget of 30–3,600 seconds inside a window no longer than one day. The gap clock starts **at the removal permit**. Use a monotonic sequence per batch and independent backend revision numbers per workspace. Maintain an increasing revision mapping for initially empty workspaces. Verify provider account and lineage externally. Never reset or reuse a workspace alias.
3. From each frozen workspace export `terraform show -json` separately as `raw/NAME.state.json`. Generate two reviewed saved plans using the customer's trusted Terraform pipeline. Export `terraform show -json SAVED_PLAN` as `raw/NAME.plan.json` for the source and destination. Preserve the exact bytes. Plan JSON can include sensitive values in plain text, as [HashiCorp warns](https://developer.hashicorp.com/terraform/cli/commands/show). Do not upload raw artifacts or print them in CI. The baseline must be independently obtained even if the plan contains `prior_state`.
4. Make a protected run directory outside source control. `python -m scripts.trial trial` produces a complete local example, including the expected manifest, capture file and folder structure. The projection uses an independent random pepper shared by trusted collectors for this installation. Keep it separate from actor and service keys. The HMAC binds provider name, resource type and object ID. Addresses and workspace names remain visible so prohibit sensitive for_each keys.

~~~sh
state-baton pepper "$HOME/baton.pepper"
state-baton prepare manifest.json capture.json raw "$HOME/baton.pepper" > packet.json
state-baton check packet.json --out preview
state-baton call north plan submit "$HOME/plan.key" "$GENERATION" < packet.json
~~~

Stop on every nonzero exit. Do not reuse stale report files. The service checks the projected packet and signatures, not the original binary plan or cloud. The reviewer independently regenerates the packet and compares its SHA-256 reference, approved manifest, immutable saved-plan provenance, controls, and freeze. Use an immutable runner workspace to bind the selected binary to the JSON that was hashed. A malicious or incomplete collector can otherwise misrepresent state.

## State machine and operating contract

| Operation | Actor | Payload and outcome |
|---|---|---|
| submit | planner | Complete packet → proposed, revision 1 and reference |
| status | enrolled | reference → projected packet, phase, reviewer, revision and deadline |
| approve | reviewer | reference and revision 1 → approved, revision 2 |
| gate | operator | reference, revision, action and exact plan JSON SHA-256 → removing or importing |
| observe | observer | reference, revision and fresh observation → detached, settled or held |
| halt | admin | reference and revision → cancelled before the first permit, held afterward |
| resolve | admin | reference, revision, incident digest, disposition and fresh observation → restored or reconciled |
| history | enrolled | reference → latest 30 signed transition events |
| metrics | enrolled | empty object → phase counts and workspace reservation count |
| revoke | admin | actor → deactivate that named principal in this tenant |
| audit | admin | optional after sequence → up to 100 tenant events excluding audit reads |

After approval the protected runner must invoke the dedicated `gate` immediately before the corresponding customer-controlled operation. A successful receipt is bound to the expected plan, actor, tenant, audience, generation, action, reference, next revision and time. It expires within 30 seconds. Earlier deadlines take precedence. The server consumes the transition on issuance. A live successful command is required. Never authorize from an old receipt, an offline check, a cached response or a generic call.

~~~sh
state-baton gate --revision 2 -- north support deploy "$GENERATION" "$PIN" "$REF" remove raw/shared.plan.json "$HOME/operator.key"
~~~

Apply only the exact saved source plan in the protected workflow. Recollect every state, increment the sequence, update backend revisions and use the original freeze. A source revision must advance while the destination revision and witness revisions stay fixed. The detached checkpoint requires every planned binding absent and every unrelated binding unchanged.

~~~sh
state-baton collect manifest.json next-capture.json after-remove "$HOME/baton.pepper" > observation.json
jq -n --arg reference "$REF" --slurpfile obs observation.json '{reference:$reference, revision:3, observation:$obs[0]}' | state-baton call north witness observe "$HOME/witness.key" "$GENERATION"
state-baton gate --revision 4 -- north support deploy "$GENERATION" "$PIN" "$REF" adopt raw/storage.plan.json "$HOME/operator.key"
~~~

The example uses `shared` and `storage` as workspace aliases. Use the exact names from the manifest. If using the jq example, enable pipe failure handling. Require detached revision 4 before the second gate. Repeat collection and observation after the approved destination operation with revision 5 and a newer capture. Both changed workspaces must have advanced relative to the original. Require settled revision 6 and verify downstream application health independently. Observe checks state ownership, not object availability. A service approval can never override a Terraform lock conflict or stale-plan error.

## Failure and recovery

- **Ambiguous timeout or lost response.** Read status, history and backend revisions. A repeated gate with the same revision fails. If the operator cannot prove what ran, halt and preserve every backup. A permit already issued cannot recall an external operation.
- **Expired or revoked.** Do not retry with another identity to bypass the hold. Revoke exposed actor credentials, rotate to a new name and key, and halt any affected open transfer. Approval checks use the active planner and reviewer. Ongoing inspection and admin containment remain available. Timeouts do not silently free reservations.
- **Interrupted or wrong-address import.** Keep both writers frozen. Compare the actual resource identifiers and authorities using the approved mapping. Replan only after independent review. Never blindly replay all imports or restore an older state over a newer one. A complete mismatch advances the service to held. A malformed or stale request can be rejected without advancing. Inspect status and use halt if necessary.
- **Administrative closure.** Require an incident record and a complete new observation. A held batch can be closed as source only when all original bindings match or as destination when the exact transfer is visible. Sequence and revision watermarks still apply. This records an administrative reconciliation, never a new permit. Reserve a different batch and fresh plan pair for subsequent changes.
- **Application recovery.** Follow [maintenance](maintenance.md). Database recovery does not recover a Terraform backend. After recovery verify the real freeze and reconcile every open batch before new releases.

## Limits, observability and removal

Fresh evidence is younger than 300 seconds. At baseline, each plan must precede or coincide with capture by less than 1,800 seconds. At most 2,000 moves, 12,000 bindings, 16 witnesses and 4 MiB per signed HTTP envelope. Projection caps each local artifact at 64 MiB. Never truncate. Only managed resources under state JSON 1.0 and plan JSON 1.2 are supported for this workflow. Data sources in state are skipped and plan changes involving them are rejected. The limited ASCII address grammar excludes escaped and whitespace keys. No implicit handling of replacements, aliases, refresh drift, pending checks or independent output changes.

Alert on blocked gates, held batches, missing captures, overdue reservations, disk usage and failed backup checks. Keep health, audit and protected metrics in the customer's monitoring system. Signed event history includes a digest of the decision. Export the actual decision and any observations separately for long-term investigation. SQLite retains projected data and metadata. There is no automatic pruning. Review retention, residency, backups, identity management and procurement before rollout.

To remove, freeze new approvals, resolve outstanding reservations, export audit and required receipts, revoke identities, remove the protected job integration and stop Compose. Retain or destroy volumes, raw artifacts and private keys according to the customer's retention policy. Do not remove the last usable recovery path.
