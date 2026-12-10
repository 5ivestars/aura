"""Test del file del refresh token: salvataggio, cancellazione e file non leggibili."""

import json
import stat

from aura.token_store import TokenStore


def test_save_and_load(tmp_path):
    store = TokenStore(tmp_path / "stato" / "token.json")
    assert store.load() == ""
    store.save("refresh-1")
    assert store.load() == "refresh-1"
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert set(json.loads(store.path.read_text())) == {"refresh_token", "saved_at"}
    assert not (tmp_path / "stato" / "token.json.tmp").exists()
    store.save("refresh-2")
    assert store.load() == "refresh-2"


def test_clear(tmp_path):
    store = TokenStore(tmp_path / "token.json")
    store.clear()
    store.save("refresh-1")
    store.clear()
    assert store.load() == ""


def test_unreadable_or_invalid_files_count_as_empty(tmp_path, caplog):
    path = tmp_path / "token.json"
    store = TokenStore(path)
    for content in ("non json", "[1, 2]", '{"refresh_token": 5}'):
        path.write_text(content)
        assert store.load() == ""
    assert "non leggibile (JSONDecodeError)" in caplog.text
    assert "non json" not in caplog.text
