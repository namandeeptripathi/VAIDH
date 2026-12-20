"""Authorization, tenant isolation, non-leakage, RBAC, and live revocation tests."""

from fastapi.testclient import TestClient

from tests.conftest import login_as


def test_seeded_matter_visibility(client: TestClient) -> None:
    expected = {
        "maya@mehtarao.example": {"A-ACQ-001", "A-RESTRICTED-002"},
        "arjun@mehtarao.example": {"A-ACQ-001", "A-RESTRICTED-002"},
        "nisha@mehtarao.example": {"A-ACQ-001"},
        "kabir@reviewer.example": {"A-ACQ-001"},
        "leena@iyermenon.example": {"B-MATTER-001"},
    }
    for email, expected_ids in expected.items():
        login_as(client, email)
        resp = client.get("/api/v1/matters")
        assert resp.status_code == 200
        actual_ids = {item["id"] for item in resp.json()}
        assert actual_ids == expected_ids, f"Mismatch for {email}: {actual_ids}"
        client.post("/api/v1/auth/logout")


def test_cross_firm_access_denied_without_leaking_existence(client: TestClient) -> None:
    login_as(client, "leena@iyermenon.example")
    for blocked_id in ("A-ACQ-001", "A-RESTRICTED-002"):
        resp = client.get(f"/api/v1/matters/{blocked_id}")
        assert resp.status_code == 404
        assert "Sahyadri" not in resp.text
        assert "Aravali" not in resp.text
        assert "Restricted" not in resp.text
    client.post("/api/v1/auth/logout")

    for firm_a_email in (
        "maya@mehtarao.example",
        "arjun@mehtarao.example",
        "nisha@mehtarao.example",
        "kabir@reviewer.example",
    ):
        login_as(client, firm_a_email)
        resp = client.get("/api/v1/matters/B-MATTER-001")
        assert resp.status_code == 404
        assert "Malabar" not in resp.text
        assert "supplier" not in resp.text.lower()
        client.post("/api/v1/auth/logout")


def test_same_firm_unassigned_matter_denied_without_leaking_existence(client: TestClient) -> None:
    for email in ("nisha@mehtarao.example", "kabir@reviewer.example"):
        login_as(client, email)
        resp = client.get("/api/v1/matters/A-RESTRICTED-002")
        assert resp.status_code == 404
        assert "Aravali" not in resp.text
        assert "Restricted" not in resp.text
        assert client.get("/api/v1/matters/A-RESTRICTED-002/members").status_code == 404
        client.post("/api/v1/auth/logout")


def test_allowed_matter_reads_for_restricted_and_cross_firm(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")
    assert client.get("/api/v1/matters/A-RESTRICTED-002").status_code == 200
    client.post("/api/v1/auth/logout")

    login_as(client, "leena@iyermenon.example")
    assert client.get("/api/v1/matters/B-MATTER-001").status_code == 200


def test_reviewer_edit_denied(client: TestClient) -> None:
    login_as(client, "kabir@reviewer.example")
    resp = client.post("/api/v1/matters/A-ACQ-001/documents/edit-check")
    assert resp.status_code == 403


def test_editor_approval_and_merge_denied(client: TestClient) -> None:
    login_as(client, "arjun@mehtarao.example")
    assert client.post("/api/v1/matters/A-ACQ-001/documents/edit-check").status_code == 501
    assert client.post("/api/v1/matters/A-ACQ-001/reviews/approve-check").status_code == 403
    assert client.post("/api/v1/matters/A-ACQ-001/branches/merge-check").status_code == 403


def test_unauthorized_merge_denied_for_reviewer_and_cross_firm(client: TestClient) -> None:
    login_as(client, "kabir@reviewer.example")
    assert client.post("/api/v1/matters/A-ACQ-001/branches/merge-check").status_code == 403
    client.post("/api/v1/auth/logout")

    login_as(client, "leena@iyermenon.example")
    assert client.post("/api/v1/matters/A-ACQ-001/branches/merge-check").status_code == 404
    client.post("/api/v1/auth/logout")

    login_as(client, "maya@mehtarao.example")
    assert client.post("/api/v1/matters/A-ACQ-001/branches/merge-check").status_code == 501


def test_removed_membership_immediately_revokes_access(client: TestClient) -> None:
    login_as(client, "maya@mehtarao.example")
    rm = client.delete("/api/v1/matters/A-ACQ-001/members/A-EDITOR-2")
    assert rm.status_code == 200
    client.post("/api/v1/auth/logout")

    login_as(client, "nisha@mehtarao.example")
    assert client.get("/api/v1/matters/A-ACQ-001").status_code == 404
    assert client.get("/api/v1/matters").json() == []
