import os
import stat

import pytest

from recorder.apikeys import KeyStore, RateLimiter, key_from_headers, main


def test_create_stores_only_a_hash(tmp_path):
    store = KeyStore(tmp_path / "api_keys.json")
    key = store.create("app")
    assert key.startswith("tfr_") and key not in (tmp_path / "api_keys.json").read_text()
    assert store.verify(key) == "app" and store.verify(key + "x") is None
    assert stat.S_IMODE((tmp_path / "api_keys.json").stat().st_mode) == 0o600
    with pytest.raises(ValueError):
        store.create("app")
    with pytest.raises(ValueError):
        store.create("  ")


def test_revoke_by_another_process_takes_effect(tmp_path):
    server, cli = KeyStore(tmp_path / "k.json"), KeyStore(tmp_path / "k.json")
    key = cli.create("app")
    assert server.verify(key) == "app"
    assert cli.revoke("app") is True
    assert server.verify(key) is None
    assert cli.revoke("app") is False


def test_missing_or_corrupt_file_denies(tmp_path):
    assert KeyStore(tmp_path / "none.json").verify("tfr_x") is None
    (tmp_path / "bad.json").write_text("{nope")
    assert KeyStore(tmp_path / "bad.json").verify("tfr_x") is None
    with pytest.raises(ValueError):  # never overwrite a file that may hold keys
        KeyStore(tmp_path / "bad.json").create("app")
    assert (tmp_path / "bad.json").read_text() == "{nope"


def test_file_written_as_root_belongs_to_the_data_folder_owner(tmp_path, monkeypatch):
    """A root shell in the container must not leave a file the server cannot read."""
    owned = []
    monkeypatch.setattr("recorder.apikeys.os.geteuid", lambda: 0)
    monkeypatch.setattr("recorder.apikeys.os.chown", lambda path, uid, gid: owned.append((uid, gid)))
    KeyStore(tmp_path / "api_keys.json").create("app")
    assert owned == [(os.stat(tmp_path).st_uid, os.stat(tmp_path).st_gid)]


def test_rate_limit_per_key_and_minute():
    now = [0.0]
    limiter = RateLimiter(per_minute=2, clock=lambda: now[0])
    assert [limiter.hit("a"), limiter.hit("a")] == [None, None]
    assert 0 < limiter.hit("a") <= 60
    assert limiter.hit("b") is None
    now[0] = 60.0
    assert limiter.hit("a") is None


def test_key_from_headers():
    assert key_from_headers({"authorization": "Bearer tfr_1"}) == "tfr_1"
    assert key_from_headers({"x-api-key": "tfr_2"}) == "tfr_2"
    assert key_from_headers({"authorization": "Basic abc"}) is None


def test_cli_prints_the_new_key_once(tmp_path, capsys):
    assert main(["--data-dir", str(tmp_path), "create", "app"]) == 0
    key = capsys.readouterr().out.strip().split()[-1]
    assert KeyStore(tmp_path / "api_keys.json").verify(key) == "app"
    assert main(["--data-dir", str(tmp_path), "list"]) == 0
    listed = capsys.readouterr().out
    assert "app" in listed and key not in listed
    assert main(["--data-dir", str(tmp_path), "create", "app"]) == 1
    assert main(["--data-dir", str(tmp_path), "revoke", "app"]) == 0
    assert main(["--data-dir", str(tmp_path), "revoke", "app"]) == 1
