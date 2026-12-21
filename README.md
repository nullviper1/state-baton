# State Baton

[![CI](https://github.com/nullviper1/state-baton/actions/workflows/ci.yml/badge.svg)](https://github.com/nullviper1/state-baton/actions/workflows/ci.yml)

**Which objects still need an owner after a Terraform state split?**

A platform team is moving two buckets from a shared workspace to a storage workspace. The source has forgotten both. The destination imported one before the job stopped. Before anyone retries the migration, the on-call engineer needs the missing address, the observed owners and the exact plans that were approved.

State Baton checks both plans against a transfer manifest, reserves the affected workspaces inside the service, and compares independent state snapshots before, during and after the handoff. It runs on a private runner. The service has no cloud credentials and never applies Terraform.

[Native trial](#run-the-native-trial) · [Sample report](reports/example.json) · [Benchmark](docs/benchmark.md) · [Operations](docs/operations.md) · [Upgrades and recovery](docs/maintenance.md)

![State Baton blocking a retry because one bucket has no owner](docs/demo.png)

*Drawn from the real output of `state-baton demo`.*

## Try the interrupted handoff

From a clean checkout, activate a Python 3.12 virtual environment.

~~~sh
python -m pip install --require-hashes -r requirements.txt
python -m pip install --no-deps .
state-baton demo
~~~

Measured output from the built-in example.

~~~json
{
  "attention": [
    "aws_s3_bucket.audit"
  ],
  "decision": "block",
  "rules": [
    "R3"
  ],
  "totals": {
    "destination": 1,
    "gap": 1
  }
}
~~~

Replay the protected baseline and interrupted state. The first command succeeds. The second exits 1 and writes a review showing the unresolved object. Open `out/interrupted/review.html` or inspect `check.json` and `check.sarif`.

~~~sh
state-baton check fixtures/packet.json --at 1800000000 --out out/before
state-baton check fixtures/packet.json --observation fixtures/partial.json --phase destination --started 1800000000 --at 1800000030 --out out/interrupted
~~~

The fixture is synthetic. `--at` enables historical review only. Preview exit codes are 0 for allow, 1 for a policy block and 2 for input or runtime failure. Live jobs require a successful online `gate` and independent backend locks. Stop on every nonzero code.

## Run the native trial

Install Docker with Linux containers. These commands run the official Terraform 1.14.7 binary with built-in `terraform_data` resources. The disposable lab has a read-only root, a temporary filesystem, no host mounts and no network.

~~~sh
python -m pip install --require-hashes -r requirements-dev.txt
docker build -t state-baton-lab:1 lab
python -m scripts.trial trial
~~~

Open `trial/interrupted/review.html` and `trial/committed/review.html`. Compare the same transfer after two of four imports and after all four. Keep the trial folder private. Use a new directory for a fresh run. To exercise the signed service and database recovery, run the [Compose rehearsal](docs/operations.md#native-integration-trial).

## Why two checkpoints?

[HashiCorp's refactoring procedure](https://developer.hashicorp.com/terraform/language/state/refactor) separates source removal from destination import. [Its import guidance](https://developer.hashicorp.com/terraform/cli/commands/import) also warns against binding an object at multiple addresses. [Data Minded's migration account](https://medium.com/datamindedbe/slaying-the-terraform-monostate-beast-52299c34e83e) describes the operating burden of a large shared state.

Terraform can run the individual operations. [tfmigrate](https://github.com/minamijoyo/tfmigrate) can simulate migrations and check the resulting plan. Keep those capabilities. State Baton answers a separate question during the maintenance window. Did each object actually arrive at its approved address, and did any other observed workspace retain a binding?

An import plan's embedded `prior_state` can already contain the planned import. Our local trial reproduced this. The checker therefore requires a separate `terraform show -json` export for each observed state. The protected runner converts provider name, type and literal ID into a keyed handle and sends only the projection to the service. Workspace and resource addresses remain visible.

~~~mermaid
flowchart LR
  A[Approved address map] --> C[Local projection]
  B[Two plans and separate states] --> C
  C --> D[Binding index and decision]
  D --> E[JSON, SARIF and HTML]
  D --> F[FastAPI approval service]
  F <--> G[(SQLite receipts and reservations)]
  F --> H[One-use transition]
  H --> I[Protected customer runner]
  I --> J[Independent observation]
  J --> D
~~~

~~~mermaid
stateDiagram-v2
  [*] --> Proposed
  Proposed --> Approved: independent review
  Approved --> Removing: consume source permit
  Removing --> Detached: all planned bindings absent
  Detached --> Importing: consume destination permit
  Importing --> Settled: exact ownership verified
  Removing --> Held: mismatch or halt
  Detached --> Held: halt
  Importing --> Held: mismatch or halt
  Held --> Restored: source evidence and incident
  Held --> Reconciled: destination evidence and incident
  Approved --> Cancelled: admin halt
~~~

Held batches keep their reservations. Administrative resolution records reconciled evidence. It does not grant another permit. The service uses separate planner, reviewer, operator and observer identities. Each transition is serialized in SQLite with Ed25519 authentication, expiring server nonces, single-use tickets and an audit event.

## Decisions

Every triggered rule blocks. Distinct rule weights add up to a maximum of 100. The score prioritizes review and carries no probability interpretation.

| Rule | Weight | Example |
|---|---:|---|
| R1 | 65 | Source and import identifiers disagree |
| R2 | 75 | Another workspace still owns the object |
| R3 | 55 | Import missing or at the wrong address |
| R4 | 60 | The maintenance or gap deadline has passed |
| R5 | 85 | Evidence is incomplete, stale or inconsistent |

## What was measured

Twelve pinned public Terraform repositories supplied 1,362 distinct declaration labels. The lab created disposable local objects, generated actual Terraform plans and compared the checker with a separate raw state observer. Six controlled scenarios produced 8,172 correlated binding observations.

| Check | Unsafe bindings missed | Safe bindings flagged |
|---|---:|---:|
| Mark all bindings if counts differ | 680 | 682 |
| Check target ownership by ID | 680 | 0 |
| Check object and approved address | 0 | 0 |

Exact checks identified all 5,446 unsafe observations and cleared 2,726 safe ones in this experiment. Across two runs with fresh IDs, batch p95 measured 14.726 ms and 20.517 ms for in-memory checks. These numbers exclude Terraform, disk and HTTP. [Full methods and results](docs/benchmark.md) · [Primary run](reports/benchmark.json) · [Independent rerun](reports/repeat.json).

## Threat model

| Risk | Control | Responsibility outside the service |
|---|---|---|
| Count-preserving address swap | Compare each binding with the approved manifest | Independent mapping review |
| Overlap or interrupted import | Witness snapshots, holds and explicit recovery | Complete list of workspaces |
| Different plan or repeated job | Digest-bound, short-lived permits and spent-plan tracking | Immutable binary plan and runner integrity |
| Concurrent migration | Serialized tenant-wide workspace reservations | Native locks and external writer freeze |
| Exposed Terraform values | Runner-side projection and keyed identifiers | Protect raw artifacts, address labels and pepper |
| Database rollback | Revoke restored access, preserve active reservations, re-enroll | Reconcile events after backup |

The supported pilot is one trusted host with literal-ID resource types in one identity domain. The checker rejects destructive plans, unsupported changes and incomplete evidence. No automatic rollback, enterprise identity federation or high availability. Public metadata and controlled local faults do not establish production incident rates.

[Packet schema](docs/packet-v1.schema.json) · [Security](SECURITY.md) · [Changes](CHANGELOG.md) · [MIT](LICENSE)
