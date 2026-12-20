"""Lowest-common-ancestor (LCA) lookup and deterministic three-way block merge engine."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
from typing import Literal

from app.models.editor import DocumentRevision
from app.schemas.branching import (
    ConcurrentInsertionItem,
    ConflictResolutionInput,
    MergeConflictItem,
    ReorderInfoItem,
)
from app.schemas.editor import DocumentBlockSchema, StructuredContentSchema


@dataclass(frozen=True)
class AncestorLookupResult:
    status: Literal["unique", "missing", "ambiguous"]
    ancestor_id: str | None = None
    candidates: list[str] = field(default_factory=list)


def _parents_map(revisions: list[DocumentRevision]) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for rev in revisions:
        parents: list[str] = []
        if rev.parent_revision_id:
            parents.append(rev.parent_revision_id)
        if rev.second_parent_revision_id and rev.second_parent_revision_id not in parents:
            parents.append(rev.second_parent_revision_id)
        mapping[rev.id] = parents
    return mapping


def _ancestors_of(start_id: str, parents_map: dict[str, list[str]]) -> set[str]:
    visited: set[str] = set()
    queue: deque[str] = deque([start_id])
    while queue:
        node = queue.popleft()
        if node in visited:
            continue
        visited.add(node)
        for parent in parents_map.get(node, ()):
            if parent not in visited:
                queue.append(parent)
    return visited


def find_lowest_common_ancestor(
    revisions: list[DocumentRevision],
    source_revision_id: str,
    target_revision_id: str,
) -> AncestorLookupResult:
    """Find the unique lowest common ancestor in the revision DAG.

    Returns `ambiguous` when multiple incomparable minimal common ancestors exist
    (criss-cross merge history), and `missing` when the histories are disjoint.
    """
    parents = _parents_map(revisions)
    if source_revision_id not in parents or target_revision_id not in parents:
        return AncestorLookupResult(status="missing")

    source_anc = _ancestors_of(source_revision_id, parents)
    target_anc = _ancestors_of(target_revision_id, parents)
    common = source_anc & target_anc
    if not common:
        return AncestorLookupResult(status="missing")

    # Compute proper ancestors of each common node (restricted to `common`).
    # A common node is a lowest/maximal common ancestor iff no *other* common node
    # descends from it.
    dominated: set[str] = set()
    for node in common:
        anc = _ancestors_of(node, parents)
        anc.discard(node)
        dominated |= anc & common

    minimal = sorted(common - dominated)
    if len(minimal) == 1:
        return AncestorLookupResult(status="unique", ancestor_id=minimal[0], candidates=minimal)
    if len(minimal) == 0:
        return AncestorLookupResult(status="missing")
    return AncestorLookupResult(status="ambiguous", candidates=minimal)


def _block_fingerprint(block: DocumentBlockSchema) -> str:
    payload = block.model_dump(exclude_none=True)
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _blocks_equal(a: DocumentBlockSchema | None, b: DocumentBlockSchema | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return _block_fingerprint(a) == _block_fingerprint(b)


def _relative_order(ids: list[str], subset: set[str]) -> list[str]:
    return [bid for bid in ids if bid in subset]


@dataclass
class ThreeWayMergeResult:
    status: Literal["clean", "conflicts"]
    merged_content: StructuredContentSchema | None
    conflicts: list[MergeConflictItem]
    concurrent_insertions: list[ConcurrentInsertionItem]
    reordered: list[ReorderInfoItem]
    auto_merged_block_ids: list[str]
    # Internal ordered block slots used when applying human conflict resolutions.
    # Each entry is ("block", block) or ("conflict", conflict_id).
    _slots: list[tuple[str, object]] = field(default_factory=list)
    # Anchor metadata so custom reorder resolutions keep inserted blocks attached
    # to their original anchor block (H5).
    _ordered_base_spine: list[str] = field(default_factory=list)
    _insertion_buckets_by_anchor: dict[str | None, list[tuple[str, object]]] = field(
        default_factory=dict
    )


def _insertion_buckets(
    side_blocks: list[DocumentBlockSchema],
    base_ids: set[str],
    surviving_common: set[str],
) -> tuple[dict[str | None, list[DocumentBlockSchema]], dict[str, DocumentBlockSchema]]:
    """Group new blocks inserted on `side` by their nearest preceding surviving anchor."""
    buckets: dict[str | None, list[DocumentBlockSchema]] = {}
    inserted_map: dict[str, DocumentBlockSchema] = {}
    anchor: str | None = None
    for blk in side_blocks:
        if blk.block_id in base_ids:
            if blk.block_id in surviving_common:
                anchor = blk.block_id
            continue
        buckets.setdefault(anchor, []).append(blk)
        inserted_map[blk.block_id] = blk
    return buckets, inserted_map


def three_way_merge(
    base_content: StructuredContentSchema,
    source_content: StructuredContentSchema,
    target_content: StructuredContentSchema,
) -> ThreeWayMergeResult:
    """Perform a deterministic three-way merge at block granularity.

    Detects:
    - Same-block edits on both branches (`same_block_edit`)
    - Delete-vs-edit conflicts on either branch (`delete_vs_edit`)
    - Divergent reordering of common surviving blocks (`reorder_conflict`)
    - Concurrent insertions at the same anchor (kept deterministically, never discarded)
    """
    base_map = {b.block_id: b for b in base_content.blocks}
    source_map = {b.block_id: b for b in source_content.blocks}
    target_map = {b.block_id: b for b in target_content.blocks}

    base_ids = set(base_map.keys())
    source_ids = set(source_map.keys())
    target_ids = set(target_map.keys())

    base_order = [b.block_id for b in base_content.blocks]
    source_order = [b.block_id for b in source_content.blocks]
    target_order = [b.block_id for b in target_content.blocks]

    conflicts: list[MergeConflictItem] = []
    auto_merged_ids: list[str] = []
    reordered: list[ReorderInfoItem] = []
    concurrent_insertions: list[ConcurrentInsertionItem] = []

    # Decide content outcome for every block originating in base.
    resolved_base_blocks: dict[str, DocumentBlockSchema | None] = {}
    conflict_for_block: dict[str, str] = {}

    for bid in base_order:
        b_blk = base_map[bid]
        s_blk = source_map.get(bid)
        t_blk = target_map.get(bid)

        if s_blk is None and t_blk is None:
            # Deleted on both sides.
            resolved_base_blocks[bid] = None
            continue

        if s_blk is None and t_blk is not None:
            if _blocks_equal(b_blk, t_blk):
                # Clean deletion by source.
                resolved_base_blocks[bid] = None
                auto_merged_ids.append(bid)
            else:
                cid = f"c_del_{bid}"
                conflict_for_block[bid] = cid
                conflicts.append(
                    MergeConflictItem(
                        conflict_id=cid,
                        kind="delete_vs_edit",
                        block_id=bid,
                        message=(
                            f"Block '{bid}' was deleted on the source branch and modified on the target branch."
                        ),
                        base_block=b_blk,
                        source_block=None,
                        target_block=t_blk,
                    )
                )
            continue

        if t_blk is None and s_blk is not None:
            if _blocks_equal(b_blk, s_blk):
                # Clean deletion by target.
                resolved_base_blocks[bid] = None
                auto_merged_ids.append(bid)
            else:
                cid = f"c_del_{bid}"
                conflict_for_block[bid] = cid
                conflicts.append(
                    MergeConflictItem(
                        conflict_id=cid,
                        kind="delete_vs_edit",
                        block_id=bid,
                        message=(
                            f"Block '{bid}' was modified on the source branch and deleted on the target branch."
                        ),
                        base_block=b_blk,
                        source_block=s_blk,
                        target_block=None,
                    )
                )
            continue

        # Present in all three.
        assert s_blk is not None and t_blk is not None
        s_changed = not _blocks_equal(b_blk, s_blk)
        t_changed = not _blocks_equal(b_blk, t_blk)

        if not s_changed and not t_changed:
            resolved_base_blocks[bid] = b_blk
        elif s_changed and not t_changed:
            resolved_base_blocks[bid] = s_blk
            auto_merged_ids.append(bid)
        elif t_changed and not s_changed:
            resolved_base_blocks[bid] = t_blk
            auto_merged_ids.append(bid)
        elif _blocks_equal(s_blk, t_blk):
            # Convergent identical edit on both sides.
            resolved_base_blocks[bid] = s_blk
            auto_merged_ids.append(bid)
        else:
            cid = f"c_edit_{bid}"
            conflict_for_block[bid] = cid
            conflicts.append(
                MergeConflictItem(
                    conflict_id=cid,
                    kind="same_block_edit",
                    block_id=bid,
                    message=(
                        f"Block '{bid}' was modified differently on both source and target branches."
                    ),
                    base_block=b_blk,
                    source_block=s_blk,
                    target_block=t_blk,
                )
            )

    # Determine surviving common base blocks (for ordering & insertion anchoring).
    surviving_base = {
        bid
        for bid in base_ids
        if bid in conflict_for_block or resolved_base_blocks.get(bid) is not None
    }
    common_for_order = surviving_base & source_ids & target_ids

    base_rel = _relative_order(base_order, common_for_order)
    source_rel = _relative_order(source_order, common_for_order)
    target_rel = _relative_order(target_order, common_for_order)

    source_reordered = source_rel != base_rel
    target_reordered = target_rel != base_rel

    if source_reordered:
        reordered.append(ReorderInfoItem(side="source", block_ids=source_rel))
    if target_reordered:
        reordered.append(ReorderInfoItem(side="target", block_ids=target_rel))

    chosen_rel_order = base_rel
    if source_reordered and not target_reordered:
        chosen_rel_order = source_rel
    elif target_reordered and not source_reordered:
        chosen_rel_order = target_rel
    elif source_reordered and target_reordered:
        if source_rel == target_rel:
            chosen_rel_order = source_rel
        else:
            chosen_rel_order = target_rel
            conflicts.append(
                MergeConflictItem(
                    conflict_id="c_reorder",
                    kind="reorder_conflict",
                    block_id=None,
                    message=(
                        "Both source and target branches reordered common blocks differently."
                    ),
                    base_order=base_rel,
                    source_order=source_rel,
                    target_order=target_rel,
                )
            )

    # Build the final ordered spine of base-derived block IDs.
    # Start with chosen_rel_order, then insert any base blocks involved in delete_vs_edit
    # conflicts at their approximate base position so they are never lost.
    ordered_base_spine: list[str] = list(chosen_rel_order)
    in_spine = set(ordered_base_spine)
    for idx, bid in enumerate(base_order):
        if bid in surviving_base and bid not in in_spine:
            # Place right after the nearest preceding base block already in spine.
            insert_at = 0
            for prev_bid in reversed(base_order[:idx]):
                if prev_bid in in_spine:
                    insert_at = ordered_base_spine.index(prev_bid) + 1
                    break
            ordered_base_spine.insert(insert_at, bid)
            in_spine.add(bid)

    # Gather insertions from source and target anchored to surviving common blocks.
    src_buckets, src_inserted = _insertion_buckets(source_content.blocks, base_ids, surviving_base)
    tgt_buckets, tgt_inserted = _insertion_buckets(target_content.blocks, base_ids, surviving_base)

    # Handle rare case where both branches inserted the exact same new block_id.
    duplicate_new_ids = sorted(set(src_inserted.keys()) & set(tgt_inserted.keys()))
    dup_conflict_ids: set[str] = set()
    dup_keep_once: dict[str, DocumentBlockSchema] = {}
    for bid in duplicate_new_ids:
        s_blk = src_inserted[bid]
        t_blk = tgt_inserted[bid]
        if _blocks_equal(s_blk, t_blk):
            dup_keep_once[bid] = s_blk
        else:
            dup_conflict_ids.add(bid)
            cid = f"c_edit_{bid}"
            conflict_for_block[bid] = cid
            conflicts.append(
                MergeConflictItem(
                    conflict_id=cid,
                    kind="same_block_edit",
                    block_id=bid,
                    message=(
                        f"Both branches concurrently inserted different content using block ID '{bid}'."
                    ),
                    base_block=None,
                    source_block=s_blk,
                    target_block=t_blk,
                )
            )

    def _emit_insertions(anchor_id: str | None, slots: list[tuple[str, object]]) -> None:
        tgt_list = [b for b in tgt_buckets.get(anchor_id, [])]
        src_list = [b for b in src_buckets.get(anchor_id, [])]
        if tgt_list and src_list:
            # Deterministic ordering: target insertions first (in target order),
            # then source insertions (in source order). Never discard either side.
            t_ids = [b.block_id for b in tgt_list]
            s_ids = [b.block_id for b in src_list]
            ordered_ids: list[str] = []
            seen_local: set[str] = set()
            for bid in t_ids + s_ids:
                if bid not in seen_local:
                    ordered_ids.append(bid)
                    seen_local.add(bid)
            concurrent_insertions.append(
                ConcurrentInsertionItem(
                    anchor_block_id=anchor_id,
                    target_block_ids=t_ids,
                    source_block_ids=s_ids,
                    ordered_block_ids=ordered_ids,
                )
            )

        emitted: set[str] = set()
        for b in tgt_list:
            if b.block_id in emitted:
                continue
            emitted.add(b.block_id)
            if b.block_id in dup_conflict_ids:
                slots.append(("conflict", conflict_for_block[b.block_id]))
            elif b.block_id in dup_keep_once:
                slots.append(("block", dup_keep_once[b.block_id]))
                auto_merged_ids.append(b.block_id)
            else:
                slots.append(("block", b))
                auto_merged_ids.append(b.block_id)

        for b in src_list:
            if b.block_id in emitted:
                continue
            emitted.add(b.block_id)
            if b.block_id in dup_conflict_ids:
                slots.append(("conflict", conflict_for_block[b.block_id]))
            elif b.block_id in dup_keep_once:
                slots.append(("block", dup_keep_once[b.block_id]))
                auto_merged_ids.append(b.block_id)
            else:
                slots.append(("block", b))
                auto_merged_ids.append(b.block_id)

    insertion_slots_by_anchor: dict[str | None, list[tuple[str, object]]] = {}
    slots: list[tuple[str, object]] = []
    start_ins: list[tuple[str, object]] = []
    _emit_insertions(None, start_ins)
    insertion_slots_by_anchor[None] = start_ins
    slots.extend(start_ins)
    for bid in ordered_base_spine:
        if bid in conflict_for_block:
            slots.append(("conflict", conflict_for_block[bid]))
        else:
            blk = resolved_base_blocks.get(bid)
            if blk is not None:
                slots.append(("block", blk))
        anchor_ins: list[tuple[str, object]] = []
        _emit_insertions(bid, anchor_ins)
        insertion_slots_by_anchor[bid] = anchor_ins
        slots.extend(anchor_ins)

    if conflicts:
        return ThreeWayMergeResult(
            status="conflicts",
            merged_content=None,
            conflicts=conflicts,
            concurrent_insertions=concurrent_insertions,
            reordered=reordered,
            auto_merged_block_ids=auto_merged_ids,
            _slots=slots,
            _ordered_base_spine=ordered_base_spine,
            _insertion_buckets_by_anchor=insertion_slots_by_anchor,
        )

    final_blocks = [item for kind, item in slots if kind == "block" and isinstance(item, DocumentBlockSchema)]
    if not final_blocks:
        # Preserve a valid non-empty document structure if all blocks were deleted cleanly.
        final_blocks = [
            DocumentBlockSchema(block_id="blk_empty_merged", kind="paragraph", text="")
        ]

    return ThreeWayMergeResult(
        status="clean",
        merged_content=StructuredContentSchema(blocks=final_blocks),
        conflicts=[],
        concurrent_insertions=concurrent_insertions,
        reordered=reordered,
        auto_merged_block_ids=auto_merged_ids,
        _slots=slots,
    )


def apply_conflict_resolutions(
    merge_result: ThreeWayMergeResult,
    resolutions: list[ConflictResolutionInput],
) -> tuple[StructuredContentSchema | None, list[str]]:
    """Apply explicit human conflict resolutions to produce the final merged content.

    Returns `(content, errors)`. If any conflict is unresolved or a resolution is
    invalid, returns `(None, error_messages)`.
    """
    conflict_map = {c.conflict_id: c for c in merge_result.conflicts}
    res_map: dict[str, ConflictResolutionInput] = {}
    errors: list[str] = []

    for res in resolutions:
        if res.conflict_id in res_map:
            errors.append(f"Duplicate resolution for conflict '{res.conflict_id}'.")
            continue
        if res.conflict_id not in conflict_map:
            errors.append(f"Unknown conflict_id '{res.conflict_id}'.")
            continue
        res_map[res.conflict_id] = res

    missing = [cid for cid in conflict_map if cid not in res_map]
    if missing:
        errors.append(f"Unresolved conflicts remain: {', '.join(missing)}.")
        return None, errors

    # Check reorder resolution first if present.
    custom_order: list[str] | None = None
    reorder_conflict = conflict_map.get("c_reorder")
    if reorder_conflict is not None:
        r_res = res_map["c_reorder"]
        if r_res.choice == "use_source":
            custom_order = reorder_conflict.source_order
        elif r_res.choice == "use_target":
            custom_order = reorder_conflict.target_order
        elif r_res.choice == "keep_base":
            custom_order = reorder_conflict.base_order
        elif r_res.choice == "custom":
            expected_set = set(reorder_conflict.base_order or [])
            if (
                not r_res.custom_order
                or len(r_res.custom_order) != len(expected_set)
                or len(set(r_res.custom_order)) != len(r_res.custom_order)
                or set(r_res.custom_order) != expected_set
            ):
                errors.append(
                    "Custom reorder resolution must contain each surviving common block ID exactly once."
                )
            else:
                custom_order = r_res.custom_order
        else:
            errors.append("Invalid resolution choice for reorder_conflict.")

    if errors:
        return None, errors

    def _resolve_slot(kind: str, item: object) -> DocumentBlockSchema | None:
        if kind == "block" and isinstance(item, DocumentBlockSchema):
            return item
        if kind == "conflict" and isinstance(item, str):
            conflict = conflict_map[item]
            res = res_map[item]
            if res.choice == "use_source":
                return conflict.source_block
            if res.choice == "use_target":
                return conflict.target_block
            if res.choice == "keep_base":
                return conflict.base_block
            if res.choice == "delete":
                return None
            if res.choice == "custom":
                if res.custom_block is None:
                    errors.append(
                        f"Resolution for '{item}' requires custom_block when choice is 'custom'."
                    )
                    return None
                # M5 fix: keep block_id stable so comments/references stay anchored.
                if conflict.block_id is not None and res.custom_block.block_id != conflict.block_id:
                    errors.append(
                        f"custom_block.block_id for '{item}' must match '{conflict.block_id}'."
                    )
                    return None
                return res.custom_block
        return None

    blocks: list[DocumentBlockSchema] = []
    if custom_order and merge_result._insertion_buckets_by_anchor:
        # H5 fix: rebuild spine in the resolved order, keeping every inserted block
        # immediately after its original anchor block (or at document start for None).
        order_set = set(custom_order)
        final_spine: list[str] = list(custom_order)
        in_final = set(final_spine)
        for idx, bid in enumerate(merge_result._ordered_base_spine):
            if bid not in in_final:
                insert_at = 0
                for prev_bid in reversed(merge_result._ordered_base_spine[:idx]):
                    if prev_bid in in_final:
                        insert_at = final_spine.index(prev_bid) + 1
                        break
                final_spine.insert(insert_at, bid)
                in_final.add(bid)

        # Map each spine block_id to its slot entry.
        spine_slot_map: dict[str, tuple[str, object]] = {}
        for kind, item in merge_result._slots:
            if kind == "block" and isinstance(item, DocumentBlockSchema) and item.block_id in in_final:
                spine_slot_map[item.block_id] = (kind, item)
            elif kind == "conflict" and isinstance(item, str):
                conflict = conflict_map.get(item)
                if conflict and conflict.block_id in in_final:
                    spine_slot_map[conflict.block_id] = (kind, item)

        for kind, item in merge_result._insertion_buckets_by_anchor.get(None, []):
            resolved = _resolve_slot(kind, item)
            if resolved is not None:
                blocks.append(resolved)

        for bid in final_spine:
            slot = spine_slot_map.get(bid)
            if slot is not None:
                resolved = _resolve_slot(slot[0], slot[1])
                if resolved is not None:
                    blocks.append(resolved)
            for kind, item in merge_result._insertion_buckets_by_anchor.get(bid, []):
                resolved = _resolve_slot(kind, item)
                if resolved is not None:
                    blocks.append(resolved)
    else:
        for kind, item in merge_result._slots:
            resolved = _resolve_slot(kind, item)
            if resolved is not None:
                blocks.append(resolved)

    if errors:
        return None, errors

    # Ensure unique block IDs in final output.
    seen_ids: set[str] = set()
    for b in blocks:
        if b.block_id in seen_ids:
            errors.append(f"Resolved content contains duplicate block_id '{b.block_id}'.")
            return None, errors
        seen_ids.add(b.block_id)

    if not blocks:
        blocks = [DocumentBlockSchema(block_id="blk_empty_merged", kind="paragraph", text="")]

    return StructuredContentSchema(blocks=blocks), []
