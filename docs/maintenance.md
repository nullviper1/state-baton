# Patches, upgrades and recovery

The Python service and lab image are separate. The service never installs Terraform. The lab uses the official pinned CLI image only to generate disposable fixtures. Review applicable Terraform licensing for your own use. The runtime package, container install version, Compose tag and workflow image must agree. CI refuses drift. Treat the packet, observation, signing prefix, protocol and SQLite revision as independently versioned contracts.

## Before a patch

- Keep every production runner on a reviewed immutable checkout or verified image. Record the original commit, signer pin, service generation, current image digest, database revision and last exported audit sequence. Retain the last known good artifacts and a tested cold copy of the backup separately.
- Dependabot proposes updates. Review the actual diff, origin and release notes, including transitive changes. For Python use an isolated environment and change the intended pin in `pyproject.toml`. The checked-in hash locks were produced with uv 0.13.15. Add `--upgrade-package NAME` for an explicit transitive refresh. Reconcile both locks. Do not enable unattended promotion.
- Update a container base by reviewed digest. Before changing the Terraform image check supported plan and state formats, version labels in `scripts/evaluate.py` and the compatibility fixtures. Repeat the complete benchmark twice and compare every non-timing result. For an intentional version change inspect and explain differences before updating the reference. Never silently update the old comparison to pass CI.

~~~sh
uv pip compile pyproject.toml --python-version 3.12 --generate-hashes --universal -o requirements.txt
uv pip compile pyproject.toml --extra dev --python-version 3.12 --generate-hashes --universal -o requirements-dev.txt
python -m pip install --require-hashes -r requirements-dev.txt
python -m pip install --no-deps --no-build-isolation .
python -m pip check
ruff check .
ruff format --check .
mypy --strict
bandit -q -r baton scripts lab
python -m pytest --cov=baton --cov-fail-under=80
python -m scripts.verify
python -m scripts.compare reports/repeat.json
~~~

Run the [native replay](benchmark.md) and the [disposable integration](operations.md#native-integration-trial). Review the signed event fields and compare an offline allow and block before deployment. There is a Starlette deprecation warning for the test client's current HTTP transport. Revalidate the adapter before changing HTTP libraries.

## Contract changes

Strict models reject unknown fields. Preserve old signed receipts byte for byte and keep their old verification keys. Introduce a new schema with a separate reader and fixture before switching producers. Use a patch version for compatible fixes, a minor release for new commands and forward migrations, and a major release for incompatible user contracts. Announce any emergency denial change. Check [packet schema](packet-v1.schema.json) against runtime behavior. Pydantic also enforces cross-field constraints beyond the JSON Schema.

Append one numbered migration to `UPGRADES` in [migrations.py](../baton/migrations.py). Leave existing revisions immutable. The upgrade requires an offline service, obtains a writer lock, validates integrity and the application ID, creates a new verified backup, advances through each revision transactionally and invalidates pending proofs. It refuses future versions. Re-running at the current revision does nothing and creates no file. Test a fresh install, old data, a forced fault, a repeated run and a future database. The 2→3 migration places open transfers on hold for manual reconciliation.

## Maintenance window

Drain the queue and externally freeze all Terraform writers. Finish or explicitly hold open transfers. Back up to a unique filename on the volume and copy to independent encrypted storage. Protect the service key separately. Do not use a partial SQLite file copied from a running instance. Keep the same Compose project name and volume. Stage and verify the candidate image before stopping the application.

~~~sh
docker compose exec -T api state-baton backup /state/app.db /state/prepatch.db
docker compose build --pull api
docker compose stop api
docker compose run --rm -T --no-deps api state-baton upgrade /state/app.db /state/premigration.db
docker compose up -d --no-build --wait
docker compose exec -T api state-baton info /state/app.db
docker compose exec -T api state-baton pin /state/app.db
~~~

Use a fresh name each time. A successful in-place upgrade preserves the pin and generation. Verify health, actor access, history, reservation counts, deadlines and an isolated trial. Release the freeze only after reviewing the results.

## Recover

For a bad binary with an unchanged schema, use the retained known-good checkout and matching image. If a migration failed, confirm that SQLite rolled back before restarting. Never open committed newer data with an older reader.

For an incompatible or damaged database, preserve the incident volume. In a separate Compose project mount the matching standalone backup read-only at `/backup/app.db` and use an empty state volume. Run `state-baton restore /state/app.db /backup/app.db` in the corresponding API image instead of init. The new instance rotates the generation and signing key, disables restored actors, clears pending proofs, cancels queued requests and holds active transfers with their existing reservations. The recovery test checks this with an open transfer.

Re-enroll with fresh keys and names. Reconcile every decision since backup from the independent event log and real states. Never reuse old plans. A restore can lose later reservations and serial watermarks. Keep external locks until those gaps are accounted for and all affected approvals are replaced. Restoring State Baton never rolls back a Terraform backend.
