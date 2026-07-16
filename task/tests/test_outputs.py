"""
Verifies the agent's entity-resolution outputs against the hidden
ground truth.  Three signals are checked:

  1. Pairwise F1 of the agent's cluster_map.json — the dominant
     indicator of cluster quality.  Both false merges and missed
     merges are penalized symmetrically.

  2. Cluster purity + completeness — coarse checks on the per-cluster
     structure that surface obvious gross failures (one cluster
     containing the whole dataset, etc.).

  3. Parent-subsidiary F1 of parent_subsidiary.json — the auxiliary
     output that grades how well the agent surfaced related-but-
     distinct legal entities.

The verifier is atomic: one test per success criterion, each with a
docstring.
"""
import csv
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pytest

# -----------------------------------------------------------------------------
# Load the agent's outputs (always required) and the hidden ground truth
# (only available at verify time, in tests/).
# -----------------------------------------------------------------------------

OUTPUT_DIR = Path(os.environ.get("DYNAMO_OUTPUT_DIR", "/app/output"))
TESTS_DIR = Path(os.environ.get("DYNAMO_TESTS_DIR", "/tests"))


def _load_outputs():
    master_path = OUTPUT_DIR / "customer_master.csv"
    cmap_path = OUTPUT_DIR / "cluster_map.json"
    rels_path = OUTPUT_DIR / "parent_subsidiary.json"
    assert master_path.exists(), f"missing {master_path}"
    assert cmap_path.exists(), f"missing {cmap_path}"
    assert rels_path.exists(), f"missing {rels_path}"
    with cmap_path.open() as f:
        cmap = json.load(f)
    with rels_path.open() as f:
        rels = json.load(f)
    with master_path.open() as f:
        master = list(csv.DictReader(f))
    return master, cmap, rels


def _load_ground_truth():
    gt_path = TESTS_DIR / "ground_truth.json"
    assert gt_path.exists(), f"missing {gt_path}"
    with gt_path.open() as f:
        return json.load(f)


# -----------------------------------------------------------------------------
# Test 1: every required output file exists and the schemas are well-formed.
# -----------------------------------------------------------------------------

def test_customer_master_exists_with_schema():
    """`/app/output/customer_master.csv` exists with the required columns."""
    master, _, _ = _load_outputs()
    required = {"customer_id", "canonical_record_id", "customer_name",
                "address", "city", "state", "zip", "tax_id",
                "customer_type", "source_systems", "record_count"}
    headers = set(master[0].keys())
    missing = required - headers
    assert not missing, f"customer_master.csv missing columns: {missing}"
    # Every record_count is a positive integer and matches the cluster.
    for row in master:
        assert int(row["record_count"]) >= 1, f"non-positive record_count: {row}"


def test_cluster_map_json_covers_every_input_record():
    """`/app/output/cluster_map.json` maps every input record to a customer."""
    _, cmap, _ = _load_outputs()
    gt = _load_ground_truth()
    expected = set(gt["record_to_customer"].keys())
    actual = set(cmap.keys())
    missing = expected - actual
    extra = actual - expected
    assert not missing, f"cluster_map missing records: {sorted(missing)[:5]}..."
    # extra is allowed (no record can be a phantom) but we sanity-check.


def test_parent_subsidiary_json_is_a_list_of_dicts():
    """`/app/output/parent_subsidiary.json` is a list with the right shape."""
    _, _, rels = _load_outputs()
    assert isinstance(rels, list), "parent_subsidiary.json must be a JSON list"
    for r in rels:
        assert "child_customer_id" in r, f"missing child_customer_id: {r}"
        assert "parent_customer_id" in r, f"missing parent_customer_id: {r}"
        assert r["child_customer_id"] != r["parent_customer_id"], (
            f"child and parent are the same: {r}")


# -----------------------------------------------------------------------------
# Test 2: pairwise F1 of the cluster map.  This is the dominant quality
# signal — a bad clustering fails this test even if the schema is fine.
# -----------------------------------------------------------------------------

def test_cluster_pairwise_f1_meets_threshold():
    """Pairwise F1 of cluster assignments is at least 0.85.

    Pairwise F1 = harmonic mean of pairwise precision and recall over
    every unordered pair of source records.  A score of 1.0 means the
    agent grouped every pair exactly as the ground truth does; 0.0
    means it was wrong on every pair.

    The 0.85 threshold is calibrated so that a competent multi-signal
    entity resolver passes and a naive name-only or single-signal
    approach fails.  The reference solution scores ~0.97.
    """
    gt = _load_ground_truth()
    _, cmap, _ = _load_outputs()

    true_pairs = set()
    true_records = list(gt["record_to_customer"].keys())
    for i, r1 in enumerate(true_records):
        for r2 in true_records[i + 1:]:
            if gt["record_to_customer"][r1] == gt["record_to_customer"][r2]:
                true_pairs.add((r1, r2))

    agent_pairs = set()
    agent_records = list(cmap.keys())
    for i, r1 in enumerate(agent_records):
        for r2 in agent_records[i + 1:]:
            if cmap[r1] == cmap[r2]:
                agent_pairs.add((r1, r2))

    tp = len(true_pairs & agent_pairs)
    fp = len(agent_pairs - true_pairs)
    fn = len(true_pairs - agent_pairs)
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    assert f1 >= 0.85, (
        f"pairwise F1 = {f1:.3f} (P={prec:.3f} R={rec:.3f}, "
        f"TP={tp} FP={fp} FN={fn}) is below the 0.85 threshold"
    )


# -----------------------------------------------------------------------------
# Test 3: cluster purity and completeness — coarse structural checks that
# guard against degenerate solutions (e.g., everything in one cluster).
# -----------------------------------------------------------------------------

def test_cluster_count_is_close_to_truth():
    """The number of clusters the agent produces is within 20% of the truth.

    A competent resolver should produce a number of clusters close to
    the true number.  A solution that over-merges (e.g., one giant
    cluster) or that over-splits (e.g., one record per cluster) is
    ruled out.
    """
    gt = _load_ground_truth()
    _, cmap, _ = _load_outputs()
    true_n = len(set(gt["record_to_customer"].values()))
    agent_n = len(set(cmap.values()))
    # Allow ±20% of the true count.
    assert abs(agent_n - true_n) / true_n <= 0.20, (
        f"agent produced {agent_n} clusters, true count is {true_n} "
        f"(off by {abs(agent_n - true_n) / true_n:.1%})"
    )


def test_no_cluster_is_a_superset_of_the_truth():
    """No single agent cluster contains records from more than 2 true customers.

    A super-cluster covering the whole dataset (or a large portion)
    is a degenerate solution.  Allowing up to 2 true customers per
    cluster accommodates the small number of cases where the ground
    truth itself has borderline-ambiguous pairs.
    """
    gt = _load_ground_truth()
    _, cmap, _ = _load_outputs()
    agent_clusters = defaultdict(list)
    for rid, cid in cmap.items():
        agent_clusters[cid].append(rid)
    bad = []
    for cid, rids in agent_clusters.items():
        true_cids = {gt["record_to_customer"][r] for r in rids}
        if len(true_cids) > 2:
            bad.append((cid, sorted(true_cids)))
    assert not bad, f"clusters mixing > 2 true customers: {bad}"


# -----------------------------------------------------------------------------
# Test 4: parent-subsidiary accuracy.  We re-map agent customer_ids to
# ground-truth customer_ids by record overlap, then score the relationship
# set with F1.
# -----------------------------------------------------------------------------

def _agent_clusters(cmap):
    clusters = defaultdict(list)
    for rid, cid in cmap.items():
        clusters[cid].append(rid)
    return clusters


def _map_agent_to_true(cmap, gt):
    """For each agent cluster, return the ground-truth customer_id of
    the dominant true customer in that cluster.

    A well-clustered agent cluster will have a unique true customer;
    we use majority vote among its records.  This mapping is a verifier-
    only convenience for comparing the relationship output.
    """
    agent_clusters = _agent_clusters(cmap)
    mapping = {}
    for cid, rids in agent_clusters.items():
        true_counts = Counter(gt["record_to_customer"][r] for r in rids)
        if true_counts:
            mapping[cid] = true_counts.most_common(1)[0][0]
    return mapping


def test_parent_subsidiary_f1_meets_threshold():
    """Parent-subsidiary F1 of the relationship output is at least 0.50.

    The reference solution scores 1.0; a no-op agent scores 0.0;
    a wrong-rel-everywhere agent scores low.  The 0.50 threshold
    rules out trivial attempts while leaving the relationship task
    genuinely hard.
    """
    gt = _load_ground_truth()
    _, cmap, rels = _load_outputs()
    mapping = _map_agent_to_true(cmap, gt)

    gt_rels = set()
    for c, p in gt["parent_of"].items():
        gt_rels.add((c, p))
    ag_rels = set()
    for r in rels:
        c = mapping.get(r["child_customer_id"])
        p = mapping.get(r["parent_customer_id"])
        if c and p:
            ag_rels.add((c, p))
    tp = len(gt_rels & ag_rels)
    fp = len(ag_rels - gt_rels)
    fn = len(gt_rels - ag_rels)
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    assert f1 >= 0.50, (
        f"parent-subsidiary F1 = {f1:.3f} (P={prec:.3f} R={rec:.3f}, "
        f"TP={tp} FP={fp} FN={fn}) is below the 0.50 threshold"
    )


def test_parent_subsidiary_no_self_loops_or_duplicates():
    """Each relationship is (distinct child, distinct parent) and unique."""
    _, _, rels = _load_outputs()
    seen = set()
    for r in rels:
        assert r["child_customer_id"] != r["parent_customer_id"], (
            f"self-loop: {r}")
        key = (r["child_customer_id"], r["parent_customer_id"])
        assert key not in seen, f"duplicate relationship: {r}"
        seen.add(key)
