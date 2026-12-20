"""Folder management, upload validation, and collision-handling tests."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from tests.conftest import login_as

SAMPLE_PDF = Path(__file__).resolve().parents[2] / "sample_data" / "sources" / "02_commercial_terms.pdf"
SAMPLE_DOCX = Path(__file__).resolve().parents[2] / "sample_data" / "sources" / "03_bilingual_client_note.docx"


def test_valid_pdf_and_docx_upload_and_collision_handling(client: TestClient) -> None:
    login_as(client, "arjun@mehtarao.example")

    pdf_bytes = SAMPLE_PDF.read_bytes()
    r1 = client.post(
        "/api/v1/matters/A-ACQ-001/documents",
        files={"file": ("terms.pdf", pdf_bytes, "application/pdf")},
    )
    assert r1.status_code == 201
    assert r1.json()["display_name"] == "terms.pdf"
    assert r1.json()["encryption_algorithm"] == "AES-256-GCM"

    # Duplicate filename must NOT silently overwrite.
    r2 = client.post(
        "/api/v1/matters/A-ACQ-001/documents",
        files={"file": ("terms.pdf", pdf_bytes, "application/pdf")},
    )
    assert r2.status_code == 201
    assert r2.json()["id"] != r1.json()["id"]
    assert r2.json()["display_name"] == "terms (2).pdf"

    # Valid DOCX upload.
    r3 = client.post(
        "/api/v1/matters/A-ACQ-001/documents",
        files={
            "file": (
                "bilingual.docx",
                SAMPLE_DOCX.read_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert r3.status_code == 201
    assert r3.json()["detected_file_type"] == "docx"


def test_invalid_empty_corrupt_and_oversized_uploads_rejected(client: TestClient) -> None:
    login_as(client, "arjun@mehtarao.example")

    # Unsupported extension.
    assert (
        client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": ("script.exe", b"MZ...", "application/octet-stream")},
        ).status_code
        == 400
    )

    # Empty file.
    assert (
        client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": ("empty.pdf", b"", "application/pdf")},
        ).status_code
        == 400
    )

    # Spoofed extension / corrupt PDF.
    assert (
        client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": ("fake.pdf", b"not a real pdf", "application/pdf")},
        ).status_code
        == 400
    )

    # Corrupt DOCX.
    assert (
        client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": ("fake.docx", b"PK\x03\x04corrupt", "application/octet-stream")},
        ).status_code
        == 400
    )

    # Oversized upload.
    oversized = b"%PDF-1.4\n" + (b"0" * (get_settings().max_upload_bytes + 10))
    assert (
        client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": ("big.pdf", oversized, "application/pdf")},
        ).status_code
        == 400
    )


def test_nested_folders_rename_move_cycle_and_cross_matter_denial(client: TestClient) -> None:
    login_as(client, "arjun@mehtarao.example")

    f_parent = client.post("/api/v1/matters/A-ACQ-001/folders", json={"name": "Contracts"}).json()
    f_child = client.post(
        "/api/v1/matters/A-ACQ-001/folders",
        json={"name": "Drafts", "parent_id": f_parent["id"]},
    ).json()
    f_other_matter = client.post(
        "/api/v1/matters/A-RESTRICTED-002/folders",
        json={"name": "Private"},
    ).json()

    # Rename.
    renamed = client.patch(f"/api/v1/folders/{f_child['id']}/rename", json={"name": "Final Drafts"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Final Drafts"

    # Cannot delete non-empty parent folder.
    assert client.delete(f"/api/v1/folders/{f_parent['id']}").status_code == 409

    # Circular move (parent into its own descendant) rejected.
    cycle = client.patch(
        f"/api/v1/folders/{f_parent['id']}/move",
        json={"target_parent_id": f_child["id"]},
    )
    assert cycle.status_code == 400

    # Cross-matter move rejected with non-leaking 404.
    cross = client.patch(
        f"/api/v1/folders/{f_child['id']}/move",
        json={"target_parent_id": f_other_matter["id"]},
    )
    assert cross.status_code == 404

    # Move child to root, then delete empty folders.
    assert (
        client.patch(f"/api/v1/folders/{f_child['id']}/move", json={"target_parent_id": None}).status_code
        == 200
    )
    assert client.delete(f"/api/v1/folders/{f_child['id']}").status_code == 200
    assert client.delete(f"/api/v1/folders/{f_parent['id']}").status_code == 200


def test_search_sets_truncated_flag_when_caps_exceeded(client: TestClient) -> None:
    from unittest.mock import patch

    login_as(client, "maya@mehtarao.example")
    pdf_bytes = SAMPLE_PDF.read_bytes()
    for i in range(2):
        up = client.post(
            "/api/v1/matters/A-ACQ-001/documents",
            files={"file": (f"cap_test_{i}.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 201, up.text

    # Uncapped search reports truncated=False and returns both matches.
    normal = client.get("/api/v1/matters/A-ACQ-001/search?q=cap_test")
    assert normal.status_code == 200
    body = normal.json()
    assert body["truncated"] is False
    assert len(body["results"]) == 2

    # Result cap triggers truncated=True explicitly.
    with patch("app.api.documents.MAX_SEARCH_RESULTS", 1):
        capped_results = client.get("/api/v1/matters/A-ACQ-001/search?q=cap_test").json()
    assert capped_results["truncated"] is True
    assert len(capped_results["results"]) == 1

    # Scan cap triggers truncated=True explicitly.
    with patch("app.api.documents.MAX_SEARCH_DOCUMENTS_SCANNED", 1):
        capped_scan = client.get("/api/v1/matters/A-ACQ-001/search?q=cap_test").json()
    assert capped_scan["truncated"] is True
    assert len(capped_scan["results"]) == 1
