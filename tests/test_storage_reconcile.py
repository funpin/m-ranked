from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from operations.storage.reconcile import Node, StoredObject, plan, validate_storage_policy

NOW = datetime(2026, 10, 3, tzinfo=timezone.utc)
GB = 1024 ** 3
MAIN = Node("server-2", "main", "active", True, 13 * GB, 3 * GB)
S1 = Node("server-1", "collector", "active", True, 19 * GB, 3 * GB)
S3 = Node("server-3", "storage", "active", True, 50 * GB, 3 * GB)
POLICY = {"backupCopies": 1, "backupNodes": ["server-2", "server-1"], "archiveNodes": ["server-2", "server-1"]}


def backup(name: str, age_days: int, size: int = 3 * GB) -> StoredObject:
    return StoredObject(name, "backup", size, NOW - timedelta(days=age_days))


def test_new_backup_is_copied_to_every_policy_server():
    result = plan([MAIN, S1], [backup("b1", 0)], {("b1", "server-2"): "verified"}, POLICY)
    assert result.want == [("b1", "server-1")] and not result.delete


def test_older_backup_retires_only_after_the_newest_is_verified_somewhere():
    objects = [backup("new", 0), backup("old", 1)]
    pending = plan([MAIN, S1], objects, {("old", "server-2"): "verified", ("old", "server-1"): "verified",
                                         ("new", "server-2"): "transferring"}, POLICY)
    assert pending.retire == [] and not pending.delete
    ready = plan([MAIN, S1], objects, {("old", "server-2"): "verified", ("old", "server-1"): "verified",
                                       ("new", "server-2"): "verified"}, POLICY)
    assert ready.retire == ["old"]
    assert sorted(ready.delete) == [("old", "server-1"), ("old", "server-2")]


def test_moving_archives_off_main_keeps_the_copy_until_targets_are_verified():
    policy = {**POLICY, "archiveNodes": ["server-1", "server-3"]}
    archive = StoredObject("a", "archive_full", 2 * GB, NOW)
    first = plan([MAIN, S1, S3], [archive], {("a", "server-2"): "verified"}, policy)
    assert sorted(first.want) == [("a", "server-1"), ("a", "server-3")] and not first.delete
    middle = plan([MAIN, S1, S3], [archive], {("a", "server-2"): "verified", ("a", "server-1"): "verified",
                                              ("a", "server-3"): "transferring"}, policy)
    assert not middle.delete
    done = plan([MAIN, S1, S3], [archive], {("a", "server-2"): "verified", ("a", "server-1"): "verified",
                                            ("a", "server-3"): "verified"}, policy)
    assert done.delete == [("a", "server-2")]


def test_browse_file_always_stays_on_main():
    policy = {**POLICY, "archiveNodes": ["server-1", "server-3"]}
    browse = StoredObject("v", "archive_browse", GB, NOW)
    result = plan([MAIN, S1, S3], [browse], {("v", "server-2"): "verified", ("v", "server-1"): "verified",
                                             ("v", "server-3"): "verified"}, policy)
    assert result.delete == [] and result.want == []


def test_copy_between_remote_servers_is_relayed_through_main():
    policy = {**POLICY, "backupNodes": ["server-3"]}
    result = plan([MAIN, S1, S3], [backup("b", 0)], {("b", "server-1"): "verified"}, policy)
    assert sorted(result.want) == [("b", "server-2"), ("b", "server-3")]


def test_server_without_room_waits_and_is_reported():
    tight = Node("server-1", "collector", "active", True, 4 * GB, 3 * GB)
    result = plan([MAIN, tight], [backup("b", 0)], {("b", "server-2"): "verified"}, POLICY)
    assert result.want == [] and result.blocked == [("b", "server-1", "no_space")]


def test_disabled_or_draining_servers_receive_nothing_and_unreachable_copies_are_kept():
    disabled = Node("server-1", "collector", "disabled", True, 19 * GB, 3 * GB)
    result = plan([MAIN, disabled], [backup("b", 0)], {("b", "server-2"): "verified",
                                                      ("b", "server-1"): "verified"}, POLICY)
    assert result.want == [] and result.delete == []


def test_policy_validation():
    good = validate_storage_policy({"coldAfterDays": 30, "backupCopies": 2, "backupNodes": ["server-2"],
                                    "archiveNodes": ["server-2", "server-1"]}, ["server-1", "server-2"])
    assert good["archiveNodes"] == ["server-2", "server-1"]
    for bad in ({"coldAfterDays": 10}, {"archiveNodes": ["server-2"]}, {"backupNodes": ["server-9"]}):
        with pytest.raises(ValueError):
            validate_storage_policy({"coldAfterDays": 30, "backupCopies": 1, "backupNodes": ["server-2"],
                                     "archiveNodes": ["server-2", "server-1"], **bad}, ["server-1", "server-2"])


def test_restore_verified_backup_stays_on_its_own_servers_while_others_retire():
    # Сервер 2 держит только самую новую копию, Сервер 1 — ещё и последнюю
    # проверенную восстановлением: только она доказанно восстанавливается.
    policy = {**POLICY, "verifiedBackupNodes": ["server-1"]}
    verified = StoredObject("verified", "backup", 3 * GB, NOW - timedelta(days=8), restore_verified=True)
    objects = [backup("new", 0), backup("middle", 4), verified]
    replicas = {("new", "server-2"): "verified", ("new", "server-1"): "verified",
                ("middle", "server-2"): "verified", ("middle", "server-1"): "verified",
                ("verified", "server-2"): "verified", ("verified", "server-1"): "verified"}
    result = plan([MAIN, S1], objects, replicas, policy)
    assert result.retire == ["middle"]
    assert ("verified", "server-2") in result.delete and ("verified", "server-1") not in result.delete
    assert ("new", "server-2") not in result.delete and ("new", "server-1") not in result.delete


def test_restore_verified_copy_reaches_server_1_before_main_lets_it_go():
    policy = {**POLICY, "verifiedBackupNodes": ["server-1"]}
    verified = StoredObject("verified", "backup", 3 * GB, NOW - timedelta(days=8), restore_verified=True)
    result = plan([MAIN, S1], [backup("new", 0), verified],
                  {("new", "server-2"): "verified", ("verified", "server-2"): "verified"}, policy)
    assert ("verified", "server-1") in result.want
    assert ("verified", "server-2") not in result.delete


def test_newest_backup_that_is_verified_needs_no_extra_copy():
    policy = {**POLICY, "verifiedBackupNodes": ["server-1"]}
    newest = StoredObject("new", "backup", 3 * GB, NOW, restore_verified=True)
    result = plan([MAIN, S1], [newest, backup("old", 3)],
                  {("new", "server-2"): "verified", ("new", "server-1"): "verified",
                   ("old", "server-1"): "verified"}, policy)
    assert result.retire == ["old"]


def test_policy_accepts_verified_backup_servers():
    value = validate_storage_policy({**POLICY, "coldAfterDays": 30, "verifiedBackupNodes": ["server-1"]},
                                    ["server-1", "server-2"])
    assert value["verifiedBackupNodes"] == ["server-1"]
    with pytest.raises(ValueError):
        validate_storage_policy({**POLICY, "coldAfterDays": 30, "verifiedBackupNodes": ["server-9"]},
                                ["server-1", "server-2"])


def test_disabled_node_verification_does_not_retire_active_backups():
    """A backup verified only on a disabled node must not retire older active backups (AUD-052)."""
    disabled = Node("server-1", "collector", "disabled", True, 19 * GB, 3 * GB)
    objects = [backup("new", 0), backup("old", 1)]
    replicas = {("new", "server-1"): "verified", ("old", "server-2"): "verified"}
    result = plan([MAIN, disabled], objects, replicas, POLICY)
    assert result.retire == []
    assert result.delete == []


def test_transit_replica_on_main_respects_disk_reserve_and_commits_space():
    """Relaying between remote servers through main must enforce main's reserve_bytes and committed bytes (AUD-052)."""
    policy = {**POLICY, "backupNodes": ["server-3"]}
    # Tight main has 5 GB free and 3 GB reserve -> room for at most 2 GB.
    tight_main = Node("server-2", "main", "active", True, 5 * GB, 3 * GB)
    b1 = backup("b1", 0, size=2 * GB)
    b2 = backup("b2", 1, size=2 * GB)
    # b1 fits in main's 2 GB headroom; b2 exceeds it once b1 is committed.
    result = plan(
        [tight_main, S1, S3],
        [b1, b2],
        {("b1", "server-1"): "verified", ("b2", "server-1"): "verified"},
        {**policy, "backupCopies": 2},
    )
    assert ("b1", "server-2") in result.want
    assert ("b2", "server-2") not in result.want
    assert ("b2", "server-2", "no_space") in result.blocked
