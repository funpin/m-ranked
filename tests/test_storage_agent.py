from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qs, urlsplit

from operations.storage import agent as agent_module, main_agent, store
from operations.storage.hub import _clean_report, membership

OBJECT = "11111111-2222-3333-4444-555555555555"


class FakeHub:
    def __init__(self, data: bytes, tasks: list[dict], fail_after: int | None = None):
        self.data, self.tasks, self.reports, self.uploaded = data, tasks, [], b""
        self.requests = 0
        self.fail_after = fail_after
        self.committed = False

    def json(self, method, path, document=None):
        if path == "/node/v1/report":
            self.reports.append(document)
            return 200, {"tasks": self.tasks, "runtime": {"version": "1:server-1:vk", "membership": "server-1:vk",
                                                           "collection": {"trackPostDays": 20}}}
        if path.endswith("/commit"):
            self.committed = hashlib.sha256(self.uploaded).hexdigest() == hashlib.sha256(self.data).hexdigest()
            return 200, {"state": "verified"}
        raise AssertionError(path)

    def request(self, method, path, body=None):
        self.requests += 1
        if self.fail_after is not None and self.requests > self.fail_after:
            return 503, b""
        query = parse_qs(urlsplit(path).query)
        offset = int(query["offset"][0])
        if method == "GET":
            length = int(query["length"][0])
            return 200, self.data[offset:offset + length]
        if offset != len(self.uploaded):
            return 409, json.dumps({"offset": len(self.uploaded)}).encode()
        self.uploaded += body
        return 200, json.dumps({"offset": len(self.uploaded)}).encode()


def task(kind: str, data: bytes, type_: str) -> dict:
    return {"type": type_, "objectId": OBJECT, "kind": kind, "name": "mranked-x.dump", "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def make(tmp_path, hub, monkeypatch, chunk=4):
    monkeypatch.setattr(store, "CHUNK_BYTES", chunk)
    monkeypatch.setattr(agent_module, "unit_states", lambda units: {})
    return agent_module.Agent(hub, tmp_path / "store", tmp_path / "state", [], budget=60)


def test_fetch_resumes_after_a_broken_connection_and_verifies(tmp_path, monkeypatch):
    data = b"0123456789abcdefghij"
    hub = FakeHub(data, [task("backup", data, "fetch")], fail_after=2)
    agent = make(tmp_path, hub, monkeypatch)
    agent.run_once()
    assert json.loads((tmp_path / "state/state.json").read_text())["results"][0]["state"] == "failed"
    assert store.incoming_path(tmp_path / "store", OBJECT).stat().st_size == 8
    hub.fail_after = None
    agent.run_once()
    final = tmp_path / "store/backups/mranked-x.dump"
    assert final.read_bytes() == data
    # Итог прошлого запуска ушёл с отчётом, новый ждёт следующего.
    assert hub.reports[-1]["results"][0]["state"] == "failed"
    saved = json.loads((tmp_path / "state/state.json").read_text())["results"]
    assert saved == [{"objectId": OBJECT, "state": "verified", "sha256": hashlib.sha256(data).hexdigest(),
                      "bytes": len(data)}]
    assert json.loads((tmp_path / "state/runtime.json").read_text())["membership"] == "server-1:vk"


def test_corrupted_download_is_discarded(tmp_path, monkeypatch):
    data = b"payload-bytes"
    bad = dict(task("archive_full", data, "fetch"), sha256="0" * 64)
    hub = FakeHub(data, [bad])
    agent = make(tmp_path, hub, monkeypatch)
    agent.run_once()
    assert not (tmp_path / "store/archive/mranked-x.dump").exists()
    assert not store.incoming_path(tmp_path / "store", OBJECT).exists()


def test_push_uploads_from_where_main_stopped(tmp_path, monkeypatch):
    data = b"backup-file-contents"
    hub = FakeHub(data, [task("backup", data, "push")])
    hub.uploaded = data[:8]
    agent = make(tmp_path, hub, monkeypatch)
    final = tmp_path / "store/backups/mranked-x.dump"
    final.parent.mkdir(parents=True)
    final.write_bytes(data)
    agent.run_once()
    assert hub.uploaded == data and hub.committed


def test_delete_task_removes_the_copy(tmp_path, monkeypatch):
    data = b"old"
    hub = FakeHub(data, [task("backup", data, "delete")])
    agent = make(tmp_path, hub, monkeypatch)
    final = tmp_path / "store/backups/mranked-x.dump"
    final.parent.mkdir(parents=True)
    final.write_bytes(data)
    agent.run_once()
    assert not final.exists()


def test_membership_lists_only_connected_collectors():
    nodes = [{"id": "server-2", "role": "main", "state": "active", "platforms": []},
             {"id": "server-1", "role": "collector", "state": "active", "platforms": ["vk", "telegram"]},
             {"id": "server-3", "role": "collector", "state": "pending", "platforms": ["max"]},
             {"id": "server-4", "role": "collector", "state": "draining", "platforms": ["max"]}]
    # Один подключённый сборщик собирает всё сам: состава нет.
    assert membership(nodes) is None
    nodes[2]["state"] = "active"
    assert membership(nodes) == "server-1:telegram|vk,server-3:max"
    assert membership(nodes[:1]) is None


def test_report_is_sanitised():
    cleaned = _clean_report({"metrics": {"diskFreeBytes": 5, "evil": "x", "load1": True},
                             "units": {"a" * 200: "active"}, "inventory": [{"name": "f", "size": "3"}, "junk"]})
    assert cleaned["metrics"] == {"diskFreeBytes": 5}
    assert list(cleaned["units"]) == ["a" * 80]
    assert cleaned["files"] == [{"name": "f", "size": 3}]


def test_report_transfers_field_is_sanitised_and_bounded():
    huge_transfers = {
        f"obj-{i}": {
            "state": "x" * 500,
            "bytes": i,
            "nested": {"deep": [1, 2, 3]},
            "nan": float("nan"),
        }
        for i in range(100)
    }
    cleaned = _clean_report({"transfers": huge_transfers})
    assert len(cleaned["transfers"]) == 64
    sample = cleaned["transfers"]["obj-0"]
    assert sample["state"] == "x" * 200
    assert sample["bytes"] == 0
    assert "nested" not in sample
    assert "nan" not in sample
    assert _clean_report({"transfers": ["not", "a", "dict"]})["transfers"] == {}


def test_mark_restore_verified_unretires_and_restages_local_backup(tmp_path):
    root = tmp_path / "store"
    dumps = tmp_path / "dumps"
    store.ensure_layout(root)
    dumps.mkdir()
    body = b"restore-verified-dump-payload" * 16
    dump = dumps / "mranked-20260927T215949Z.dump"
    dump.write_bytes(body)
    receipt = dump.with_suffix(".restore-verified.json")
    receipt.write_text(json.dumps({
        "dump": dump.name,
        "sha256": hashlib.sha256(body).hexdigest(),
        "restore_exit_code": 0,
    }), encoding="utf-8")

    class _Cursor:
        def __init__(self, row=None):
            self._row = row

        def fetchone(self):
            return self._row

    class _FakeConn:
        def __init__(self):
            self.calls: list[tuple[str, dict | None]] = []
            self.update_calls = 0

        def execute(self, sql, params=None):
            self.calls.append((sql, params))
            if "UPDATE ops_and_admin.storage_object" in sql:
                assert "retired_at = NULL" in sql
                assert "NOT EXISTS" in sql
                self.update_calls += 1
                if self.update_calls == 1:
                    return _Cursor({"id": OBJECT, "size_bytes": len(body)})
                return _Cursor(None)
            if "INSERT INTO ops_and_admin.storage_replica" in sql:
                return _Cursor(None)
            raise AssertionError(f"Unexpected SQL: {sql}")

    conn = _FakeConn()
    marked = main_agent.mark_restore_verified(conn, dumps, node="server-2", root=root, group=None)
    assert marked == 1
    staged = root / "backups" / dump.name
    assert staged.exists()
    assert staged.stat().st_ino == dump.stat().st_ino
    replica_calls = [(sql, params) for sql, params in conn.calls if "INSERT INTO ops_and_admin.storage_replica" in sql]
    assert len(replica_calls) == 1
    assert "'verified'" in replica_calls[0][0]
    assert replica_calls[0][1]["object"] == OBJECT
    assert replica_calls[0][1]["node"] == "server-2"
    assert replica_calls[0][1]["size"] == len(body)

    # Второй вызов (когда запись уже активна и подтверждена) идемпотентен и не пересоздаёт реплику.
    staged.unlink()
    assert main_agent.mark_restore_verified(conn, dumps, node="server-2", root=root, group=None) == 0
    assert not staged.exists()
    assert len([sql for sql, _ in conn.calls if "INSERT INTO ops_and_admin.storage_replica" in sql]) == 1
