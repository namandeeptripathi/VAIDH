"""Phase 5B Pass B regression tests: D-01/D-02 branch comment & reference anchors."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import login_as


def _create_doc(client: TestClient, title: str = "Phase 5B Pass B Doc") -> dict:
    resp = client.post(
        "/api/v1/matters/A-ACQ-001/editable-documents",
        json={
            "title": title,
            "content": {
                "blocks": [
                    {
                        "block_id": "blk-shared",
                        "kind": "paragraph",
                        "text": "Shared base clause.",
                    },
                    {
                        "block_id": "blk-main-kept",
                        "kind": "paragraph",
                        "text": "Kept on main, deleted on branch.",
                    },
                ]
            },
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_branch(client: TestClient, doc_id: str, name: str, base_revision_id: str) -> dict:
    resp = client.post(
        f"/api/v1/editable-documents/{doc_id}/branches",
        json={"name": name, "base_revision_id": base_revision_id},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_d02_branch_only_block_anchor_remains_present_and_stores_branch_revision(
    client: TestClient,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "D-02 Branch Only Anchor")
    rev1_id = doc["current_revision_id"]

    feat = _create_branch(client, doc["id"], "feat-anchor", rev1_id)
    r2 = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": {
                "blocks": [
                    {"block_id": "blk-shared", "kind": "paragraph", "text": "Shared base clause."},
                    {"block_id": "blk-main-kept", "kind": "paragraph", "text": "Kept on main, deleted on branch."},
                    {"block_id": "blk-feat-only", "kind": "paragraph", "text": "Branch-only clause."},
                ]
            },
            "change_summary": "Add branch-only block",
        },
    )
    assert r2.status_code == 201, r2.text
    feat_rev2_id = r2.json()["revision"]["id"]

    # Create comment anchored to branch-only block using feat rev2.
    c_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/comments",
        json={
            "revision_id": feat_rev2_id,
            "block_id": "blk-feat-only",
            "body": "Review this new branch-only clause.",
        },
    )
    assert c_resp.status_code == 201, c_resp.text
    created = c_resp.json()
    assert created["revision_id"] == feat_rev2_id
    assert created["anchor_present_in_current"] is True

    # list_comments reports anchor_present_in_current=True against feat head.
    listed = client.get(f"/api/v1/editable-documents/{doc['id']}/comments")
    assert listed.status_code == 200, listed.text
    by_id = {c["id"]: c for c in listed.json()}
    assert by_id[created["id"]]["anchor_present_in_current"] is True

    # resolve / reopen keep anchor_present_in_current=True.
    resolved = client.patch(f"/api/v1/comments/{created['id']}/resolve")
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["anchor_present_in_current"] is True

    reopened = client.patch(f"/api/v1/comments/{created['id']}/reopen")
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["anchor_present_in_current"] is True


def test_d02_block_deleted_on_branch_is_absent_even_if_present_on_main(
    client: TestClient,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "D-02 Deleted On Branch")
    rev1_id = doc["current_revision_id"]

    feat = _create_branch(client, doc["id"], "feat-delete", rev1_id)
    r2 = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": {
                "blocks": [
                    {"block_id": "blk-shared", "kind": "paragraph", "text": "Shared base clause."},
                    {"block_id": "blk-main-kept", "kind": "paragraph", "text": "Present in feat rev2."},
                ]
            },
            "change_summary": "Keep block in rev2",
        },
    )
    assert r2.status_code == 201, r2.text
    feat_rev2_id = r2.json()["revision"]["id"]

    # Comment anchored to blk-main-kept on feat rev2 (historical revision after rev3 deletes it).
    c_feat = client.post(
        f"/api/v1/editable-documents/{doc['id']}/comments",
        json={
            "revision_id": feat_rev2_id,
            "block_id": "blk-main-kept",
            "body": "Comment on block later deleted on feat.",
        },
    )
    assert c_feat.status_code == 201, c_feat.text
    assert c_feat.json()["anchor_present_in_current"] is True

    # Comment anchored to blk-main-kept on main rev1 (block stays on main).
    c_main = client.post(
        f"/api/v1/editable-documents/{doc['id']}/comments",
        json={
            "revision_id": rev1_id,
            "block_id": "blk-main-kept",
            "body": "Comment on main where block remains.",
        },
    )
    assert c_main.status_code == 201, c_main.text
    assert c_main.json()["anchor_present_in_current"] is True

    # Delete blk-main-kept on feat rev3 (main still has it).
    r3 = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": feat_rev2_id,
            "content": {
                "blocks": [
                    {"block_id": "blk-shared", "kind": "paragraph", "text": "Shared base clause."},
                ]
            },
            "change_summary": "Delete blk-main-kept on feat",
        },
    )
    assert r3.status_code == 201, r3.text

    listed = client.get(f"/api/v1/editable-documents/{doc['id']}/comments")
    assert listed.status_code == 200, listed.text
    by_id = {c["id"]: c for c in listed.json()}

    # Historical feat comment now reports absent because feat head deleted the block.
    assert by_id[c_feat.json()["id"]]["anchor_present_in_current"] is False
    # Main comment remains present because main head still has the block.
    assert by_id[c_main.json()["id"]]["anchor_present_in_current"] is True


def test_d01_reference_stores_non_default_branch_revision_id(
    client: TestClient,
) -> None:
    login_as(client, "maya@mehtarao.example")
    doc = _create_doc(client, "D-01 Branch Reference")
    rev1_id = doc["current_revision_id"]

    ws_resp = client.get("/api/v1/matters/A-ACQ-001/workspace")
    assert ws_resp.status_code == 200, ws_resp.text
    docs_list = ws_resp.json()["documents"]
    if not docs_list:
        import io
        from pypdf import PdfWriter

        buf = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buf)
        up = client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": ("source.pdf", buf.getvalue(), "application/pdf")},
        )
        assert up.status_code == 201, up.text
        source_doc_id = up.json()["id"]
    else:
        source_doc_id = docs_list[0]["id"]

    feat = _create_branch(client, doc["id"], "feat-ref", rev1_id)
    r2 = client.post(
        f"/api/v1/editable-documents/{doc['id']}/branches/{feat['id']}/revisions",
        json={
            "base_revision_id": rev1_id,
            "content": {
                "blocks": [
                    {"block_id": "blk-shared", "kind": "paragraph", "text": "Updated clause."},
                ]
            },
            "change_summary": "Update on feat",
        },
    )
    assert r2.status_code == 201, r2.text
    feat_rev2_id = r2.json()["revision"]["id"]

    ref_resp = client.post(
        f"/api/v1/editable-documents/{doc['id']}/references",
        json={
            "revision_id": feat_rev2_id,
            "block_id": "blk-shared",
            "source_document_id": source_doc_id,
            "source_location": "Section 2.1",
            "note": "Branch-scoped citation",
        },
    )
    assert ref_resp.status_code == 201, ref_resp.text
    assert ref_resp.json()["revision_id"] == feat_rev2_id
