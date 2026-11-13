"""
Diagnostic v2: for every market group tree scan, this now:
  1. Confirms whether each currently-configured ALLOWED_CATEGORIES name
     exists ANYWHERE in the full ~2100-group tree (not just top-level --
     v1's check was too narrow and flagged Minerals/Materials/Components/
     Commodities as "not matching" just because they aren't top-level
     groups themselves, which doesn't mean they're missing).
  2. Reports how many type_ids build_allowed_type_ids()'s own recursive
     walk actually resolves for EACH configured category individually,
     so we can see which categories are pulling real weight and which
     are silently contributing zero.
  3. Reports the same recursive type-id count for every TOP-LEVEL
     category that ISN'T currently configured, so we can see what's
     being left out entirely (this is where "Ship and Module
     Modifications" -- likely rigs -- would show up if it's missing).
  4. Specifically breaks down "Ship Equipment" and "Ship and Module
     Modifications" child-by-child so we know exactly what item types
     live under each.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import market_universe as mu

print("Fetching market group tree from ESI (this walks a few hundred small "
      "endpoints, takes maybe 10-20s)...")

group_ids = mu.fetch_market_group_tree()
groups = {}
with ThreadPoolExecutor(max_workers=20) as pool:
    futures = {pool.submit(mu.fetch_market_group, gid): gid for gid in group_ids}
    for future in as_completed(futures):
        group = future.result()
        groups[group["market_group_id"]] = group

children_of = {}
for gid, group in groups.items():
    children_of.setdefault(group.get("parent_group_id"), []).append(gid)

top_level = [g for g in groups.values() if g.get("parent_group_id") is None]
top_level.sort(key=lambda g: g["name"])


def recursive_type_ids(root_id):
    seen = set()

    def walk(gid):
        seen.update(groups[gid].get("types", []))
        for child in children_of.get(gid, []):
            walk(child)

    walk(root_id)
    return seen


print(f"\n{len(groups)} total market groups, {len(top_level)} top-level categories:\n")
for g in top_level:
    child_count = len(children_of.get(g["market_group_id"], []))
    type_count = len(recursive_type_ids(g["market_group_id"]))
    configured = " <-- CURRENTLY CONFIGURED" if g["name"] in mu.ALLOWED_CATEGORIES else ""
    print(f"  {g['name']!r:40} (id={g['market_group_id']}, {child_count} direct subgroups, "
          f"{type_count} total item types recursively){configured}")

print("\n--- Checking every configured ALLOWED_CATEGORIES entry against the FULL tree (any level) ---")
by_name = {}
for g in groups.values():
    by_name.setdefault(g["name"], []).append(g)

for name in sorted(mu.ALLOWED_CATEGORIES):
    matches = by_name.get(name, [])
    if not matches:
        print(f"  {name!r:40} *** NOT FOUND ANYWHERE in the tree -- this is a real typo/mismatch, contributes 0 items ***")
        continue
    for m in matches:
        parent = groups.get(m.get("parent_group_id"))
        parent_name = parent["name"] if parent else "(top-level)"
        type_count = len(recursive_type_ids(m["market_group_id"]))
        print(f"  {name!r:40} found under parent {parent_name!r} (id={m['market_group_id']}) "
              f"-> {type_count} item types recursively")

print("\n--- Ship Equipment: direct children ---")
se = next((g for g in top_level if g["name"] == "Ship Equipment"), None)
if se:
    for child_id in children_of.get(se["market_group_id"], []):
        child = groups[child_id]
        print(f"  {child['name']!r:40} -> {len(recursive_type_ids(child_id))} item types recursively")
else:
    print("  (top-level group 'Ship Equipment' not found)")

print("\n--- Ship and Module Modifications: direct children ---")
smm = next((g for g in top_level if g["name"] == "Ship and Module Modifications"), None)
if smm:
    for child_id in children_of.get(smm["market_group_id"], []):
        child = groups[child_id]
        print(f"  {child['name']!r:40} -> {len(recursive_type_ids(child_id))} item types recursively")
else:
    print("  (top-level group 'Ship and Module Modifications' not found)")

print("\nDone.")
