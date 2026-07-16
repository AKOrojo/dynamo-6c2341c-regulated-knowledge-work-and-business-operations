# Multi-Source Customer Master Reconciliation (KYC)

A Dynamo task in the `regulated_knowledge_work_and_business_operations`
/ `business_operations` category.  A regional bank holds the same
customer in three legacy systems (deposits, loans, wealth
management) and needs a single deduplicated customer master plus a
list of parent / subsidiary relationships surfaced separately.

The agent works from three CSVs in `/app/data/` and produces three
output files in `/app/output/`:

| Output | What it is |
| :--- | :--- |
| `customer_master.csv` | One row per unique customer, with a chosen canonical record per cluster. |
| `cluster_map.json` | Maps every source `record_id` to its `customer_id`. |
| `parent_subsidiary.json` | Parent / subsidiary pairs flagged as a separate signal. |

The trap that makes the task genuinely hard: a naive name-only or
address-only fuzzy match over-merges genuinely different legal
entities (``Delta Tech Solutions Inc`` in Seattle vs ``Delta Tech
Solutions LLC`` in Tampa, ``Coastal Bank`` vs ``Coastal Bank &
Trust``, two unrelated ``John Smith``s in different states), while
a naive exact match under-merges the realistic name variation
(``ACME Corp`` vs ``ACME Corporation``).  A sound resolver has to
combine tax_id, address, name, city/state/zip, email, and phone
with different weights for individuals vs businesses, and undo the
transitive-closure chain that lets a tax-id-less record bridge two
different tax-id groups.

## Approach

The reference solution is a multi-signal entity resolver with three
stages: pairwise scoring (with a hard tax_id veto for full
disagreements and a weak positive for partial-last-4 matches),
blocking + connected-components clustering, and a post-processing
pass that prevents tax-id-less records from bridging two different
full-tax-id groups.  A canonical record is then chosen for each
cluster, and a separate pass detects parent / subsidiary
relationships (same city/state/zip, both businesses, different
tax_ids, suffix-stripped name roots with one cluster containing a
subsidiary hint like ``Pharmacy`` / ``Securities`` / ``Logistics``
/ ``Division``).

## Environment

The single image is a digest-pinned `python:3.13-slim-bookworm`
with `rapidfuzz`, `pytest`, and `pytest-json-ctrf` baked in.  The
verifier shares this image and overlays `tests/` at verify time;
nothing is installed at verify time.  The agent has open internet
access (the default).

## Verification

Eight atomic pytest checks (see `task/tests/test_outputs.py`):

* Output schema (master CSV columns, cluster_map keys, parent_sub
  list shape) — 3 tests.
* Pairwise cluster F1 ≥ 0.85 against the hidden ground truth, with
  cluster count within ±20% and no super-cluster of > 2 true
  customers — 3 tests.
* Parent / subsidiary F1 ≥ 0.50 after mapping agent customer_ids to
  ground-truth customer_ids via record-overlap majority vote — 2
  tests.

The reference solution scores ≈ 0.97 pairwise F1 and 1.00
parent/subsidiary F1; a naive name-only or single-signal baseline
scores ≈ 0.55 pairwise F1 and 0.0 parent/subsidiary F1, which
fails.
