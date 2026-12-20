"""Milestone 2 security audit: securely migrate plaintext extracted_text to AES-256-GCM.

Upgrade behaviour on an existing revision-0002 database:
1. Reads any non-empty plaintext `extracted_text` rows into memory.
2. Fails closed if plaintext rows exist and no storage encryption key is configured
   (never silently discards searchable content).
3. Encrypts each row's extracted text in memory with AES-256-GCM, a fresh 96-bit nonce,
   and purpose-bound AAD (`extracted_text:{document_id}:{matter_id}:{firm_id}`).
4. Uses `batch_alter_table` to drop `extracted_text` and add encrypted columns.
5. Writes encrypted payloads back to the migrated rows and clears plaintext references.
6. `alembic/env.py` runs `PRAGMA secure_delete = ON`, `VACUUM`, and
   `PRAGMA wal_checkpoint(TRUNCATE)` outside the transaction to remove freed plaintext
   pages and truncate WAL files.

Revision ID: 0003_encrypt_extracted_text
Revises: 0002_documents_and_folders
Create Date: 2026-12-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.config import get_settings
from app.services.storage import ALGORITHM, EncryptedFileStorage, load_encryption_key

revision: str = "0003_encrypt_extracted_text"
down_revision: Union[str, None] = "0002_documents_and_folders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    if is_sqlite:
        bind.exec_driver_sql("PRAGMA secure_delete = ON;")

    rows = bind.execute(
        sa.text("SELECT id, firm_id, matter_id, extracted_text FROM documents")
    ).fetchall()

    encrypted_updates: list[dict[str, str]] = []
    plaintext_rows = [r for r in rows if r.extracted_text]
    if plaintext_rows:
        # Fail closed if no encryption key is available.
        settings = get_settings()
        key = load_encryption_key()
        helper = EncryptedFileStorage(key=key, key_id=settings.storage_key_id)
        for row in plaintext_rows:
            payload = helper.encrypt_text(
                row.extracted_text,
                document_id=row.id,
                matter_id=row.matter_id,
                firm_id=row.firm_id,
            )
            encrypted_updates.append(
                {
                    "id": row.id,
                    "ciphertext": payload.ciphertext_b64,
                    "nonce": payload.nonce_b64,
                    "key_id": payload.key_id,
                }
            )
        del plaintext_rows
        del helper
    del rows

    with op.batch_alter_table("documents") as batch_op:
        batch_op.drop_column("extracted_text")
        batch_op.add_column(sa.Column("extracted_text_ciphertext_b64", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("extracted_text_nonce_b64", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("extracted_text_key_id", sa.String(length=64), nullable=True))

    if encrypted_updates:
        update_stmt = sa.text(
            "UPDATE documents "
            "SET extracted_text_ciphertext_b64 = :ciphertext, "
            "    extracted_text_nonce_b64 = :nonce, "
            "    extracted_text_key_id = :key_id "
            "WHERE id = :id"
        )
        for upd in encrypted_updates:
            bind.execute(update_stmt, upd)
        encrypted_updates.clear()


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        batch_op.drop_column("extracted_text_key_id")
        batch_op.drop_column("extracted_text_nonce_b64")
        batch_op.drop_column("extracted_text_ciphertext_b64")
        batch_op.add_column(
            sa.Column("extracted_text", sa.Text(), nullable=False, server_default="")
        )
