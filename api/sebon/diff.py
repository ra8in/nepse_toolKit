"""Pure change detection helpers for SEBON pipeline and approved snapshots."""

from __future__ import annotations

from typing import Any

from api.sebon.common import base_norm

_PIPELINE_DIFF_FIELDS = (
    "price",
    "share_quantity",
    "issue_amount",
    "issue_manager",
    "issue_type",
    "sector",
    "remarks",
    "comment_date",
    "reply_date",
    "net_worth_per_share",
)

_APPROVED_DIFF_FIELDS = (
    "rate",
    "public_issue_size",
    "public_issue_amount",
    "issue_manager",
    "approval_date",
    "sector",
)


def _index_items(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    idx: dict[str, dict[str, Any]] = {}
    for item in items:
        nk = item.get("company_key") or base_norm(item.get("company_name", ""))
        sk = str(item.get("symbol") or "").strip().upper()
        if nk:
            idx[nk] = item
        if sk:
            idx[sk] = item
    return idx


def diff_pipeline_items(
    old_items: list[dict[str, Any]],
    new_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return structured change records between old and new pipeline items."""
    if not old_items:
        return []

    old_idx = _index_items(old_items)
    new_idx = _index_items(new_items)
    changes: list[dict[str, Any]] = []
    seen_new: set[str] = set()

    for c in new_items:
        nk = c.get("company_key") or base_norm(c.get("company_name", ""))
        sk = str(c.get("symbol") or "").strip().upper()
        uid = nk or sk
        if not uid or uid in seen_new:
            continue
        seen_new.add(uid)

        old_c = old_idx.get(nk) or (old_idx.get(sk) if sk else None)
        if not old_c:
            changes.append(
                {
                    "change_type": "added",
                    "company_key": nk,
                    "symbol": sk,
                    "company_name": c.get("company_name", ""),
                    "old_stage_number": None,
                    "new_stage_number": c.get("stage_number"),
                    "old_stage_name": "",
                    "new_stage_name": c.get("stage_name", ""),
                    "diff": {},
                }
            )
            continue

        old_stage = old_c.get("stage_number")
        new_stage = c.get("stage_number")
        if old_stage is not None and new_stage is not None and int(old_stage) != int(new_stage):
            changes.append(
                {
                    "change_type": "stage_moved",
                    "company_key": nk,
                    "symbol": sk,
                    "company_name": c.get("company_name", ""),
                    "old_stage_number": int(old_stage),
                    "new_stage_number": int(new_stage),
                    "old_stage_name": old_c.get("stage_name", ""),
                    "new_stage_name": c.get("stage_name", ""),
                    "diff": {},
                }
            )

        diffs: dict[str, dict[str, str]] = {}
        for field in _PIPELINE_DIFF_FIELDS:
            ov = str(old_c.get(field) if old_c.get(field) is not None else "").strip()
            nv = str(c.get(field) if c.get(field) is not None else "").strip()
            if ov and nv and ov != nv:
                diffs[field] = {"old": ov, "new": nv}
        if diffs:
            changes.append(
                {
                    "change_type": "updated",
                    "company_key": nk,
                    "symbol": sk,
                    "company_name": c.get("company_name", ""),
                    "old_stage_number": old_stage,
                    "new_stage_number": new_stage,
                    "old_stage_name": old_c.get("stage_name", ""),
                    "new_stage_name": c.get("stage_name", ""),
                    "diff": diffs,
                }
            )

    seen_old: set[str] = set()
    for c in old_items:
        nk = c.get("company_key") or base_norm(c.get("company_name", ""))
        sk = str(c.get("symbol") or "").strip().upper()
        uid = nk or sk
        if not uid or uid in seen_old:
            continue
        seen_old.add(uid)
        if not (new_idx.get(nk) or (new_idx.get(sk) if sk else None)):
            changes.append(
                {
                    "change_type": "removed",
                    "company_key": nk,
                    "symbol": sk,
                    "company_name": c.get("company_name", ""),
                    "old_stage_number": c.get("stage_number"),
                    "new_stage_number": None,
                    "old_stage_name": c.get("stage_name", ""),
                    "new_stage_name": "",
                    "diff": {},
                }
            )

    return changes


def diff_approved_items(
    old_items: list[dict[str, Any]],
    new_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return structured change records between old and new approved items."""
    if not old_items:
        return []

    old_idx = _index_items(old_items)
    new_idx = _index_items(new_items)
    changes: list[dict[str, Any]] = []
    seen_new: set[str] = set()

    for c in new_items:
        nk = c.get("company_key") or base_norm(c.get("company_name", ""))
        sk = str(c.get("symbol") or "").strip().upper()
        uid = nk or sk
        if not uid or uid in seen_new:
            continue
        seen_new.add(uid)

        old_c = old_idx.get(nk) or (old_idx.get(sk) if sk else None)
        if not old_c:
            changes.append(
                {
                    "change_type": "added",
                    "company_key": nk,
                    "symbol": sk,
                    "company_name": c.get("company_name", ""),
                    "old_stage_number": None,
                    "new_stage_number": None,
                    "old_stage_name": "",
                    "new_stage_name": "",
                    "diff": {},
                }
            )
            continue

        diffs: dict[str, dict[str, str]] = {}
        for field in _APPROVED_DIFF_FIELDS:
            ov = str(old_c.get(field) if old_c.get(field) is not None else "").strip()
            nv = str(c.get(field) if c.get(field) is not None else "").strip()
            if ov and nv and ov != nv:
                diffs[field] = {"old": ov, "new": nv}
        if diffs:
            changes.append(
                {
                    "change_type": "updated",
                    "company_key": nk,
                    "symbol": sk,
                    "company_name": c.get("company_name", ""),
                    "old_stage_number": None,
                    "new_stage_number": None,
                    "old_stage_name": "",
                    "new_stage_name": "",
                    "diff": diffs,
                }
            )

    seen_old: set[str] = set()
    for c in old_items:
        nk = c.get("company_key") or base_norm(c.get("company_name", ""))
        sk = str(c.get("symbol") or "").strip().upper()
        uid = nk or sk
        if not uid or uid in seen_old:
            continue
        seen_old.add(uid)
        if not (new_idx.get(nk) or (new_idx.get(sk) if sk else None)):
            changes.append(
                {
                    "change_type": "removed",
                    "company_key": nk,
                    "symbol": sk,
                    "company_name": c.get("company_name", ""),
                    "old_stage_number": None,
                    "new_stage_number": None,
                    "old_stage_name": "",
                    "new_stage_name": "",
                    "diff": {},
                }
            )

    return changes
