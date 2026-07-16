#!/usr/bin/env python3
"""
Reference (Oracle) solution for the multi-source customer entity resolution task.

Reads the three system CSVs from /app/data/, performs fuzzy entity resolution
on a multi-signal scoring basis, and writes:
  * /app/output/customer_master.csv
  * /app/output/cluster_map.json
  * /app/output/parent_subsidiary.json

The algorithm is intentionally transparent and human-readable so reviewers
can follow it line by line; it is not a one-line library call.
"""
import csv
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

from rapidfuzz import fuzz

DATA_DIR = Path(os.environ.get("DYNAMO_DATA_DIR", "/app/data"))
OUT_DIR = Path(os.environ.get("DYNAMO_OUT_DIR", "/app/output"))

# -----------------------------------------------------------------------------
# Normalization helpers
# -----------------------------------------------------------------------------

LEGAL_SUFFIX_RE = re.compile(
    r"\b(incorporated|corporation|company|limited|llc|llc\.|l\.l\.c\.|"
    r"inc|inc\.|corp|corp\.|co|co\.|ltd|ltd\.|lp|l\.p\.|pllc)\b\.?",
    re.IGNORECASE,
)
SUBSIDIARY_HINT_RE = re.compile(
    r"\b(division|pharmacy|securities|logistics)\b",
    re.IGNORECASE,
)
PUNCT_RE = re.compile(r"[.,]")
MULTI_WS_RE = re.compile(r"\s+")
SSN_RE = re.compile(r"(\d{3})-?(\d{2})-?(\d{4})")
EIN_RE = re.compile(r"(\d{2})-?(\d{7})")
PARTIAL_SSN_RE = re.compile(r"xxx-xx-(\d{4})")
PHONE_RE = re.compile(r"\D")


def _strip_legal_suffix(name):
    s = LEGAL_SUFFIX_RE.sub(" ", name)
    s = PUNCT_RE.sub(" ", s)
    s = MULTI_WS_RE.sub(" ", s).strip().lower()
    return s


def _normalize_address(addr):
    if not addr:
        return ""
    s = addr.lower()
    s = s.replace(".", " ")
    s = re.sub(r"\b(street|avenue|boulevard|parkway|drive|road|lane|court|"
               r"way|place|square|terrace|highway|plaza|center|edge)\b",
               lambda m: m.group(0)[:3], s)
    s = s.replace("suite", "ste")
    s = PUNCT_RE.sub(" ", s)
    s = MULTI_WS_RE.sub(" ", s).strip()
    return s


def _normalize_tax_id(tax_id):
    """Return canonical digits-only form, or '' if empty / not parseable."""
    if not tax_id:
        return ""
    t = tax_id.strip()
    if SSN_RE.fullmatch(t):
        return re.sub(r"\D", "", t)
    if EIN_RE.fullmatch(t):
        return re.sub(r"\D", "", t)
    m = PARTIAL_SSN_RE.fullmatch(t)
    if m:
        return m.group(1)
    d = re.sub(r"\D", "", t)
    return d if d else ""


def _normalize_phone(phone):
    if not phone:
        return ""
    return PHONE_RE.sub("", phone)


def _is_subsidiary_hint(name):
    return bool(SUBSIDIARY_HINT_RE.search(name))


# -----------------------------------------------------------------------------
# Load the three system files
# -----------------------------------------------------------------------------

def load_records():
    records = []
    for fname in ("deposits_customers.csv", "loans_customers.csv", "wealth_customers.csv"):
        with (DATA_DIR / fname).open() as f:
            rdr = csv.DictReader(f)
            for row in rdr:
                records.append({
                    "record_id": row["record_id"].strip(),
                    "system": row["system"].strip(),
                    "customer_name": (row.get("customer_name") or "").strip(),
                    "address": (row.get("address") or "").strip(),
                    "city": (row.get("city") or "").strip(),
                    "state": (row.get("state") or "").strip(),
                    "zip": (row.get("zip") or "").strip(),
                    "tax_id": (row.get("tax_id") or "").strip(),
                    "email": (row.get("email") or "").strip().lower(),
                    "phone": _normalize_phone(row.get("phone") or ""),
                    "customer_type": (row.get("customer_type") or "").strip(),
                })
    return records


# -----------------------------------------------------------------------------
# Pairwise scoring.
#
# We deliberately separate "full tax id" (a complete 7- or 9-digit number)
# from "partial" (the 4-digit tail) and "empty".  A *full* tax id mismatch
# is a hard veto — two different legal-entity tax ids means two different
# entities, even if the names and addresses are identical.  A *partial*
# tax id match is a weak positive, never enough on its own.
# -----------------------------------------------------------------------------

def score_pair(a, b):
    a_tid = _normalize_tax_id(a["tax_id"])
    b_tid = _normalize_tax_id(b["tax_id"])
    a_full = len(a_tid) >= 7
    b_full = len(b_tid) >= 7
    a_partial = (len(a_tid) == 4)
    b_partial = (len(b_tid) == 4)

    # Hard rules on full tax ids.
    if a_full and b_full:
        if a_tid == b_tid:
            return 1.0, "tax_id_full"
        return -1.0, "tax_id_full_mismatch"

    # Email
    a_email = a["email"]
    b_email = b["email"]
    email_match = bool(a_email and b_email and a_email == b_email)

    # Phone
    a_phone = a["phone"]
    b_phone = b["phone"]
    phone_match = bool(a_phone and b_phone and a_phone == b_phone)

    # Address
    a_addr = _normalize_address(a["address"])
    b_addr = _normalize_address(b["address"])
    if a_addr and b_addr and len(a_addr) >= 6 and len(b_addr) >= 6:
        # Use character-level ratio.  WRatio and partial_ratio are too
        # aggressive: "77 state st" and "412 maple street" share the
        # "st" token and would score > 0.5 under WRatio/partial, which
        # is the kind of false positive that merges two completely
        # different addresses.  We also require both addresses to be
        # at least 6 characters long, so a single shared token like
        # "st" alone doesn't dominate a short comparison.
        addr_score = fuzz.ratio(a_addr, b_addr) / 100.0
    else:
        addr_score = 0.0

    # City / state / zip
    if (a["city"].lower() == b["city"].lower()
            and a["state"].lower() == b["state"].lower()
            and a["zip"] == b["zip"]):
        city_match = 1.0
    else:
        city_match = 0.0

    # Name similarity
    a_name = _strip_legal_suffix(a["customer_name"])
    b_name = _strip_legal_suffix(b["customer_name"])
    if a_name and b_name:
        if a["customer_type"] == "business":
            name_score = fuzz.token_set_ratio(a_name, b_name) / 100.0
        else:
            # For individuals, the median of the four rapidfuzz ratios is
            # the most defensible aggregate: it resists the
            # token-set-ratio trap ("John Smith" vs "John R Smith" both
            # share "john" and "smith" → set 1.0) and the partial-ratio
            # trap ("Patricia A Wilson" vs "Patricia A Wilson Jr" →
            # partial 1.0 but the names *are* the same), and tracks the
            # actual character overlap most of the time.
            r = fuzz.ratio(a_name, b_name) / 100.0
            s = fuzz.token_sort_ratio(a_name, b_name) / 100.0
            t = fuzz.token_set_ratio(a_name, b_name) / 100.0
            p = fuzz.partial_ratio(a_name, b_name) / 100.0
            sorted_ = sorted([r, s, t, p])
            name_score = (sorted_[1] + sorted_[2]) / 2.0
    else:
        name_score = 0.0

    # Partial-tax-id bonus
    partial_tid_bonus = 0.0
    if a_full and b_partial:
        partial_tid_bonus = 0.15 if a_tid.endswith(b_tid) else -0.10
    elif a_partial and b_full:
        partial_tid_bonus = 0.15 if b_tid.endswith(a_tid) else -0.10
    elif a_partial and b_partial:
        partial_tid_bonus = 0.05 if a_tid == b_tid else -0.05

    # Combine.  The basic identity signals are name, address, and
    # city/state/zip.  Email match is a near-perfect positive; phone
    # match is a strong positive but not perfect (couples share a
    # phone, employees share a work line).
    score = (
        0.50 * name_score
        + 0.40 * addr_score
        + 0.30 * city_match
        + 0.50 * (1.0 if email_match else 0.0)
        + 0.30 * (1.0 if phone_match else 0.0)
        + partial_tid_bonus
    )
    if score > 1.0:
        score = 1.0
    if score < -1.0:
        score = -1.0
    return score, "composite"


# -----------------------------------------------------------------------------
# Blocking.  Compare only records that share at least one cheap signal so the
# pairwise work stays tractable.
# -----------------------------------------------------------------------------

def build_blocks(records):
    blocks = defaultdict(list)
    for r in records:
        geo_key = (r["city"].lower(), r["state"].lower(), r["zip"])
        blocks[("geo", geo_key)].append(r)
        tid = _normalize_tax_id(r["tax_id"])
        if tid and len(tid) >= 4:
            blocks[("tax", tid)].append(r)
        if r["email"]:
            blocks[("email", r["email"])].append(r)
        if r["phone"]:
            blocks[("phone", r["phone"])].append(r)
        name_key = _strip_legal_suffix(r["customer_name"])[:5]
        if name_key:
            blocks[("name", name_key)].append(r)
    return blocks


def cluster(records):
    parent = {r["record_id"]: r["record_id"] for r in records}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    blocks = build_blocks(records)
    for key, group in blocks.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a = group[i]
                b = group[j]
                if find(a["record_id"]) == find(b["record_id"]):
                    continue
                s, _ = score_pair(a, b)
                if s >= 0.60:
                    union(a["record_id"], b["record_id"])
    raw_map = {rid: find(rid) for rid in parent}

    # Post-processing: a single cluster must not contain two records with
    # conflicting *full* tax ids.  Such a cluster arises from
    # *transitive* merges through a record that lacks a tax id
    # (e.g. "Vermont Maple Company" with EIN 03-0224415 and "Vermont
    # Maple Co" with EIN 03-0224408 can both be chained to a record
    # that has no tax id but matches both on the suffix-stripped name
    # "vermont maple").  We de-chain by ensuring each tax-less record
    # joins at most one tax-full group.
    by_cluster = defaultdict(list)
    for r in records:
        by_cluster[raw_map[r["record_id"]]].append(r)
    new_map = {}
    for cluster_id, recs in by_cluster.items():
        local_parent = {r["record_id"]: r["record_id"] for r in recs}

        def find_local(x):
            while local_parent[x] != x:
                local_parent[x] = local_parent[local_parent[x]]
                x = local_parent[x]
            return x

        def union_local(a, b):
            ra, rb = find_local(a), find_local(b)
            if ra != rb:
                local_parent[rb] = ra

        # Step 1: lock each full-tax-id group.
        full_tid_of = {}
        for r in recs:
            tid = _normalize_tax_id(r["tax_id"])
            if len(tid) >= 7:
                full_tid_of[r["record_id"]] = tid
        by_full_tid = defaultdict(list)
        for r in recs:
            if r["record_id"] in full_tid_of:
                by_full_tid[full_tid_of[r["record_id"]]].append(r)
        for grp in by_full_tid.values():
            for r in grp[1:]:
                union_local(grp[0]["record_id"], r["record_id"])

        # Step 2: among the tax-less records, re-merge with each
        # other using the same blocking + score_pair logic as the
        # main pass.  This is what allows "John Smith" and
        # "John A Smith Jr" to merge even though neither has a full
        # tax id.
        taxless = [r for r in recs if r["record_id"] not in full_tid_of]
        taxless_blocks = defaultdict(list)
        for r in taxless:
            geo_key = (r["city"].lower(), r["state"].lower(), r["zip"])
            taxless_blocks[("geo", geo_key)].append(r)
            if r["email"]:
                taxless_blocks[("email", r["email"])].append(r)
            if r["phone"]:
                taxless_blocks[("phone", r["phone"])].append(r)
            name_key = _strip_legal_suffix(r["customer_name"])[:5]
            if name_key:
                taxless_blocks[("name", name_key)].append(r)
        for key, group in taxless_blocks.items():
            if len(group) < 2:
                continue
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    a = group[i]
                    b = group[j]
                    if find_local(a["record_id"]) == find_local(b["record_id"]):
                        continue
                    s, _ = score_pair(a, b)
                    if s >= 0.60:
                        union_local(a["record_id"], b["record_id"])

        # Step 3: for each tax-less record, find the SINGLE tax-full
        # group it best matches (if any) and union it with that
        # group.  This prevents a tax-less record from bridging two
        # different tax-full groups.  We also refuse to merge a
        # tax-less record into a tax-full group when the name
        # contains a subsidiary hint (Pharmacy, Securities, etc.)
        # and the tax-full group's name does not, because that
        # pattern is a parent-subsidiary relationship, not a
        # same-entity match.
        tax_groups = list(by_full_tid.values())
        for r in taxless:
            hint = _is_subsidiary_hint(r["customer_name"])
            best_target = None
            best_score = -1.0
            for grp in tax_groups:
                # Don't merge a hinted (child) record into a
                # non-hinted (parent) group — that would destroy a
                # parent-subsidiary pair we want to surface
                # separately.  A non-hinted (parent) record into a
                # hinted (child) group is also wrong.
                grp_hint = any(_is_subsidiary_hint(g["customer_name"])
                               for g in grp)
                if hint != grp_hint:
                    continue
                s, _ = score_pair(r, grp[0])
                if s > best_score:
                    best_score = s
                    best_target = grp
            if best_target is not None and best_score >= 0.60:
                union_local(r["record_id"], best_target[0]["record_id"])

        for r in recs:
            new_map[r["record_id"]] = f"{cluster_id}-{find_local(r['record_id'])}"
    return new_map


# -----------------------------------------------------------------------------
# Canonical-record selection.
# -----------------------------------------------------------------------------

def select_canonical(cluster_records):
    def score(rec):
        return (
            sum(len(str(rec.get(k) or "")) for k in
                ("customer_name", "address", "city", "state", "zip",
                 "tax_id", "email", "phone"))
        )
    return max(cluster_records, key=score)


# -----------------------------------------------------------------------------
# Parent / subsidiary detection.
# -----------------------------------------------------------------------------

def detect_relationships(records, cluster_map):
    by_cluster = defaultdict(list)
    for r in records:
        by_cluster[cluster_map[r["record_id"]]].append(r)
    rels = []
    seen = set()
    customers = list(by_cluster.keys())
    for i, ca in enumerate(customers):
        recs_a = by_cluster[ca]
        for cb in customers[i + 1:]:
            recs_b = by_cluster[cb]
            geos_a = {(r["city"].lower(), r["state"].lower(), r["zip"]) for r in recs_a}
            geos_b = {(r["city"].lower(), r["state"].lower(), r["zip"]) for r in recs_b}
            if not (geos_a & geos_b):
                continue
            types_a = {r["customer_type"] for r in recs_a}
            types_b = {r["customer_type"] for r in recs_b}
            if types_a != {"business"} or types_b != {"business"}:
                continue
            tids_a = {_normalize_tax_id(r["tax_id"]) for r in recs_a if r["tax_id"]}
            tids_b = {_normalize_tax_id(r["tax_id"]) for r in recs_b if r["tax_id"]}
            # Require that the two clusters do not share a tax id
            # (which would make them the same legal entity, not a
            # parent-child pair).  If at least one side lacks a
            # tax id entirely we proceed on name+address only.
            if tids_a and tids_b and (tids_a & tids_b):
                continue
            # Use the canonical-record name for each cluster, not the
            # concatenation of all member names (which is noisy).
            name_a = select_canonical(recs_a)["customer_name"]
            name_b = select_canonical(recs_b)["customer_name"]
            hint_a = _is_subsidiary_hint(name_a)
            hint_b = _is_subsidiary_hint(name_b)
            if hint_a == hint_b:
                continue
            base_a = _strip_legal_suffix(name_a)
            base_b = _strip_legal_suffix(name_b)
            common = fuzz.token_set_ratio(base_a, base_b) / 100.0
            if common < 0.5:
                continue
            if hint_a:
                child, parent = ca, cb
            else:
                child, parent = cb, ca
            pair = (child, parent)
            if pair in seen:
                continue
            seen.add(pair)
            rels.append({"child_customer_id": child,
                         "parent_customer_id": parent})
    return rels


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------

def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    records = load_records()
    cluster_map = cluster(records)
    by_cluster = defaultdict(list)
    for r in records:
        by_cluster[cluster_map[r["record_id"]]].append(r)

    # Re-label clusters to a clean sequential C-#### scheme, in the
    # order they first appear in the records list.  This keeps the
    # output deterministic and the IDs human-readable.
    new_to_seq = {}
    seq = 0
    for r in records:
        old_cid = cluster_map[r["record_id"]]
        if old_cid not in new_to_seq:
            seq += 1
            new_to_seq[old_cid] = f"C-{seq:04d}"
    seq_cluster_map = {rid: new_to_seq[cluster_map[rid]] for rid in cluster_map}
    seq_by_cluster = defaultdict(list)
    for r in records:
        seq_by_cluster[seq_cluster_map[r["record_id"]]].append(r)

    master_path = OUT_DIR / "customer_master.csv"
    with master_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["customer_id", "canonical_record_id", "customer_name",
                    "address", "city", "state", "zip", "tax_id",
                    "customer_type", "source_systems", "record_count"])
        for cid in sorted(seq_by_cluster.keys()):
            recs = seq_by_cluster[cid]
            canon = select_canonical(recs)
            w.writerow([
                cid,
                canon["record_id"],
                canon["customer_name"],
                canon["address"],
                canon["city"],
                canon["state"],
                canon["zip"],
                canon["tax_id"],
                canon["customer_type"],
                "|".join(sorted({r["system"] for r in recs})),
                len(recs),
            ])

    cmap_path = OUT_DIR / "cluster_map.json"
    cmap_path.write_text(json.dumps(seq_cluster_map, indent=2, sort_keys=True))

    rels = detect_relationships(records, seq_cluster_map)
    # Re-label parent/child IDs to the sequential scheme.
    for r in rels:
        r["child_customer_id"] = new_to_seq.get(
            r["child_customer_id"], r["child_customer_id"])
        r["parent_customer_id"] = new_to_seq.get(
            r["parent_customer_id"], r["parent_customer_id"])
    rels_path = OUT_DIR / "parent_subsidiary.json"
    rels_path.write_text(json.dumps(rels, indent=2, sort_keys=True))

    print(f"clusters: {len(seq_by_cluster)}  records: {len(records)}  "
          f"parent_child_pairs: {len(rels)}")
    print(f"wrote {master_path}")
    print(f"wrote {cmap_path}")
    print(f"wrote {rels_path}")


if __name__ == "__main__":
    main()
