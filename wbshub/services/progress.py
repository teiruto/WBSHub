from collections import defaultdict


def rollup(items: list[dict]) -> dict[int, int]:
    children: dict[int | None, list[dict]] = defaultdict(list)
    by_id = {item["id"]: item for item in items}
    for item in items:
        children[item.get("parent_id")].append(item)
    memo: dict[int, int] = {}
    visiting: set[int] = set()

    def calc(item: dict) -> int:
        item_id = item["id"]
        if item_id in memo:
            return memo[item_id]
        if item_id in visiting:
            return int(item.get("progress_pct") or 0)
        visiting.add(item_id)
        kids = [child for child in children.get(item_id, []) if child["id"] in by_id]
        if kids:
            value = round(sum(calc(child) for child in kids) / len(kids))
        else:
            value = int(item.get("progress_pct") or 0)
        visiting.discard(item_id)
        memo[item_id] = max(0, min(100, value))
        return memo[item_id]

    for item in items:
        calc(item)
    return memo


def overall_progress(items: list[dict]) -> int:
    if not items:
        return 0
    rollup_values = rollup(items)
    ids_with_parent = {item.get("parent_id") for item in items if item.get("parent_id")}
    roots = [item for item in items if item["id"] not in ids_with_parent]
    if not roots:
        roots = items
    return round(sum(rollup_values[item["id"]] for item in roots) / len(roots))
