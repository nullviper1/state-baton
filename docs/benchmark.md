# Terraform handoff replay

## Question

When the operator says the transfer is complete, which individual objects still need intervention? A positive means an object is missing, multiply bound or at an address other than its approved destination. Whole-batch approval is a separate decision. The ID-only baseline can establish target membership but cannot distinguish a permutation.

## Evidence and construction

The [source manifest](../fixtures/sources.json) pins 12 public archives by commit and SHA-256. Seven terraform-aws-modules repositories and three terraform-google-modules repositories use Apache-2.0. Two Azure repositories use MIT. The collection excludes an unavailable Azure/terraform-azurerm-caf candidate. The repository distributes no upstream modules, customer states or raw plans.

1. Read plain `.tf` archive members in memory. Count lines resembling literal resource declarations, including examples, tests and nested modules. The extractor is a regex, so a commented snippet may qualify. This is a source of noisy names, not a count of deployed resources. Derive a unique key from type, name and a 12-hex path and position suffix. AWS, Google and Azure groups produced 489, 692 and 181 keys respectively.
2. Pass only a validated JSON list of names into an isolated, non-root Terraform 1.14.7 container. It has no credentials, host mounts or network. The driver writes its own configurations using only the built-in `terraform_data` resource. It never executes upstream HCL. Create the original objects locally, plan a `removed` block with destruction disabled and prepare pure imports in an independent directory.
3. Save both plan JSON documents and separately collect `terraform show -json` from the local states. In this Terraform version, the plan's embedded prior state for an import can include that import. It is unsuitable as the independent baseline. Compare the real removal and correct import plan against the manifest and require a second, permuted import plan to be rejected.
4. Run a complete transfer and two alternative destination configurations. Sample every other ID to model an interrupted import. Swap the first two IDs in each complete or partial group of four where both exist to model an address error. An overlap joins the pre-removal source with the post-import destination. These are controlled branches, not a measured distribution of operator mistakes or a real crash.
5. Independently read raw `terraform state pull` output, using this lab's known root module and keys. Use the original raw ID, approved key and all observed workspace/address locations to label each check. The production reader uses projected `show` JSON and keyed handles. Require exact owner lists to match, even for negative decisions. Compare with the same manifest and identical input groups. A shared mistake in the experimental mapping or in Terraform itself can escape detection.

## Results

| Final-state scenario | Bindings evaluated | Requiring intervention | Batch outcome |
|---|---:|---:|---|
| Complete transfer | 1,362 | 0 | Allow |
| Source still owns everything | 1,362 | 1,362 | Block |
| All detached | 1,362 | 1,362 | Block |
| Source and destination both own objects | 1,362 | 1,362 | Block |
| Alternate subset imported | 1,362 | 680 | Block |
| Some import addresses exchanged | 1,362 | 680 | Block |

| Individual binding decision | TP | FP | TN | FN | Precision | Recall | F1 | FPR |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Flag every binding if counts disagree | 4,766 | 682 | 2,044 | 680 | .874816 | .875138 | .874977 | .250183 |
| Require exactly one owner in target | 4,766 | 0 | 2,726 | 680 | 1 | .875138 | .933412 | 0 |
| Require the approved target address | 5,446 | 0 | 2,726 | 0 | 1 | 1 | 1 | 0 |

The count method blocks the entire incomplete batch, which is correct at batch level. Its 682 false positives reflect the cost of treating every item in that batch as individually unresolved. The ID-only baseline makes the same decisions as the exact comparison in five scenarios. For teams that do not care about destination addresses it may be sufficient. A custom script joining IDs to approved address pairs could tie the exact method. The workflow's additional value is keeping the comparison consistent across approval, interruption and recovery.

Windows, CPython 3.12.16. The timed section calls `inspect` on already projected batches, including report construction and packet digest. Twenty repetitions per scenario and family produced 360 samples. The median was 5.845 ms and nearest-rank p95 was 14.726 ms. The 692-object group measured 18.838 ms p95. Excludes artifact parsing, Terraform, Docker, network, signatures and SQLite. CPU contention and machine configuration affect timings. Full local lab times and per-family results are in [benchmark.json](../reports/benchmark.json).

## Reproduce

We rebuilt the lab and generated a fresh set of object IDs for a [second run](../reports/repeat.json). All non-timing results matched. Its median was 5.584 ms and p95 was 20.517 ms. These are two local runs, not a service-level objective.

Use a Python 3.12 environment and Docker with Linux containers. The first pass requires internet for public archives and images. The Terraform process itself runs without internet.

~~~sh
python -m pip install --require-hashes -r requirements-dev.txt
docker build -t state-baton-lab:1 lab
python scripts/evaluate.py ../baton-data --fetch --out ../measured.json
python -m scripts.compare ../measured.json
~~~

With the archives cached omit `--fetch` to create fresh states. Adding `--reuse` also skips Terraform and only retimes saved local outputs. Keep the output directory private. An archive mismatch stops the run. Check the upstream commit and compression change before accepting a different digest. CI runs a small native lab on every push. Run the full replay before upgrades.

This experiment uses realistic names and native Terraform outputs with generated identities. It does not test production account configurations, actual cloud imports, drift detectors, S3 state locks, confidential Terraform state or managed remote backends. The 8,172 observations reuse 1,362 identities. They are correlated. The separate [20 control cases](../fixtures/benchmark_data.json) are regressions and do not contribute to these metrics.
