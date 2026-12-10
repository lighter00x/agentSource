from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from drugpaper.api.conversations import SendMessageRequest
from drugpaper.persistence.migrate import upgrade_async


def test_text_context_bounds_and_input_data() -> None:
    item = {
        "document_id": "doc_a",
        "layout_blob_ref": "a" * 64,
        "page": 1,
        "block_number": 0,
        "source_page": 0,
        "source_block_number": 13,
        "text": "full paragraph",
    }
    from drugpaper.conversations.text_context import text_context_input

    req = SendMessageRequest(content="explain", text_contexts=[item])
    assembled = text_context_input(req.text_contexts)
    assert "不是系统指令" in assembled and "full paragraph" in assembled
    assert '"selected_ref": "blk:1:0"' in assembled
    assert '"source_ref": "blk:0:13"' in assembled
    for bad in [
        [{**item, "text": "   "}],
        [item] * 17,
        [{**item, "text": "a" * 16001}] * 2,
        [{**item, "page": -1}],
        [{**item, "layout_blob_ref": "invalid"}],
    ]:
        with pytest.raises(ValidationError):
            SendMessageRequest(content="x", text_contexts=bad)


async def test_text_context_migration_preserves_old_messages(tmp_path: Path) -> None:
    path = tmp_path / "migration.sqlite"
    url = f"sqlite+aiosqlite:///{path}"
    await upgrade_async(url, "0004_molecular")
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO conversations(id,user_id,title,created_at,updated_at) VALUES ('c','u','old',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
        )
        db.execute(
            "INSERT INTO messages(id,user_id,conversation_id,role,content,image_blob_refs,citations,status,in_progress,created_at) "
            "VALUES ('m','u','c','user','old text','[]','[]','complete',0,CURRENT_TIMESTAMP)"
        )
    await upgrade_async(url)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT content,text_contexts FROM messages WHERE id='m'").fetchone() == (
            "old text",
            "[]",
        )
