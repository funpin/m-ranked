"""Проверка здоровья в operations/deploy/deploy-release.sh."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "operations" / "deploy" / "deploy-release.sh"


def _wait_healthy(page: str, commit: str = "abc123", tail: int = 5_000_000) -> int:
    """wait_healthy из скрипта под его же set -Eeuo pipefail; curl и sleep — заглушки."""
    function = re.search(r"^wait_healthy\(\) \{.*?^\}", SCRIPT.read_text(encoding="utf-8"), re.S | re.M)
    assert function, "в deploy-release.sh нет wait_healthy"
    program = f"""
set -Eeuo pipefail
MRANKED_API_URL=http://api MRANKED_WEB_URL=http://web
sleep() {{ :; }}
# GNU grep -q (как на сервере) выходит на первом совпадении и закрывает канал;
# grep из macOS дочитывает ввод, и без заглушки тест там бы не краснел.
grep() {{ command head -c 64 >/dev/null; return 0; }}
seq() {{ printf '1\\n2\\n'; }}
curl() {{
  case "${{@: -1}}" in
    # Как настоящий curl: пишет и после того, как читатель ушёл.
    http://web/) printf '%s' "$PAGE"; head -c "$TAIL" /dev/zero | tr '\\0' x ;;
    *) printf '{{"status":"UP"}}' ;;
  esac
}}
{function.group(0)}
wait_healthy {commit}
"""
    return subprocess.run(["bash", "-c", program], env={"PAGE": page, "TAIL": str(tail), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True, timeout=30).returncode


def test_large_page_with_the_release_commit_is_healthy() -> None:
    # Метка в начале большой страницы: «curl | grep -q» под pipefail падал здесь
    # с кодом 23, хотя совпадение было (01.11.2026, ~370 КБ HTML).
    assert _wait_healthy("<html data-dpl-id=abc123 dpl=abc123>") == 0


def test_page_of_another_build_is_not_healthy() -> None:
    assert _wait_healthy("<html dpl=mranked-main-7e71cff>", tail=1000) == 1


def _build_release_tarball(
    tmp_path: Path,
    version: str,
    commit: str,
    *,
    config_change: bool = False,
    migrations: dict[str, str] | None = None,
) -> tuple[Path, str]:
    import hashlib
    import json
    import tarfile

    stage = tmp_path / f"stage-{version}"
    (stage / "frontend" / ".next" / "static").mkdir(parents=True)
    (stage / "frontend" / "server.js").write_text("console.log('ok');\n", encoding="utf-8")
    (stage / "frontend" / ".next" / "BUILD_ID").write_text("build42", encoding="utf-8")
    (stage / "requirements").mkdir(parents=True)
    for name in ("tooling", "api", "collector", "anomaly"):
        (stage / "requirements" / f"{name}.lock").write_text(f"{name}==1.0\n", encoding="utf-8")
    (stage / "operations" / "systemd").mkdir(parents=True)
    (stage / "operations" / "systemd" / "unit.service").write_text(
        "[Unit]\nDescription=changed\n" if config_change else "[Unit]\nDescription=base\n",
        encoding="utf-8",
    )
    (stage / "db" / "migrations").mkdir(parents=True)
    for mig_name, sql in (migrations or {}).items():
        (stage / "db" / "migrations" / mig_name).write_text(sql, encoding="utf-8")
    (stage / "release.json").write_text(
        json.dumps({"version": version, "commit": commit}),
        encoding="utf-8",
    )
    archive = tmp_path / f"m-ranked-{version}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for item in sorted(stage.rglob("*")):
            tar.add(item, arcname=item.relative_to(stage))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    return archive, digest


def _run_deploy_harness(
    tmp_path: Path,
    archive: Path,
    digest: str,
    *,
    version: str = "v2026.12.1",
    commit: str = "deadbeef1234",
    migrations_flag: str = "no",
    config_flag: str = "no",
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    import os
    import sys

    root = tmp_path / "opt"
    releases = root / "releases"
    prev = releases / "mranked-v2026.12.0-s2"
    (prev / "requirements").mkdir(parents=True)
    for name in ("tooling", "api", "collector", "anomaly"):
        (prev / "requirements" / f"{name}.lock").write_text(f"{name}==1.0\n", encoding="utf-8")
    (prev / "operations" / "systemd").mkdir(parents=True)
    (prev / "operations" / "systemd" / "unit.service").write_text("[Unit]\nDescription=base\n", encoding="utf-8")
    (prev / ".venv" / "bin").mkdir(parents=True)
    py_log = tmp_path / "python.log"
    (prev / ".venv" / "bin" / "python").write_text(
        f'#!/usr/bin/env bash\necho "python:$*" >> "{py_log}"\nexit 0\n',
        encoding="utf-8",
    )
    (prev / ".venv" / "bin" / "python").chmod(0o755)
    (root / "current").symlink_to(prev)

    state = tmp_path / "state"
    state.mkdir()
    (state / "applied-migrations").write_text("0001_init.sql\n", encoding="utf-8")
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "mranked-fresh.dump").write_bytes(b"dump")
    build_conf = tmp_path / "build.conf"
    build_conf.write_text('map $host $m_ranked_build { default "old"; }\n', encoding="utf-8")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls_log = tmp_path / "calls.log"
    (bindir / "flock").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (bindir / "chown").write_text(f'#!/usr/bin/env bash\necho "chown:$*" >> "{calls_log}"\n', encoding="utf-8")
    (bindir / "chgrp").write_text(f'#!/usr/bin/env bash\necho "chgrp:$*" >> "{calls_log}"\n', encoding="utf-8")
    (bindir / "nginx").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (bindir / "systemctl").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (bindir / "docker").write_text(f'#!/usr/bin/env bash\necho "docker:$*" >> "{calls_log}"\ncat >/dev/null || true\n', encoding="utf-8")
    (bindir / "runuser").write_text(
        f'#!/usr/bin/env bash\necho "runuser:$*" >> "{calls_log}"\n'
        'while [[ $# -gt 0 && "$1" != "--" ]]; do shift; done\n'
        'shift\n'
        'if [[ "$1" == "env" && "$2" == "-C" ]]; then cd "$3"; shift 3; fi\n'
        'exec "$@"\n',
        encoding="utf-8",
    )
    (bindir / "curl").write_text(
        f'#!/usr/bin/env bash\n'
        'out=""\n'
        'for ((i=1; i<=$#; i++)); do\n'
        '  if [[ "${!i}" == "-o" ]]; then j=$((i+1)); out="${!j}"; fi\n'
        'done\n'
        f'if [[ -n "$out" ]]; then cp "{archive}" "$out"; exit 0; fi\n'
        f'printf "<html dpl={commit}>"\n',
        encoding="utf-8",
    )
    (bindir / "sha256sum").write_text(
        f'#!{sys.executable}\n'
        'import hashlib, sys\n'
        'args = sys.argv[1:]\n'
        'if "--check" in args:\n'
        '    for line in sys.stdin:\n'
        '        digest, path = line.strip().split(None, 1)\n'
        '        actual = hashlib.sha256(open(path, "rb").read()).hexdigest()\n'
        '        if actual != digest:\n'
        '            sys.exit(1)\n'
        '    sys.exit(0)\n'
        'for path in args:\n'
        '    print(f"{hashlib.sha256(open(path, \'rb\').read()).hexdigest()}  {path}")\n',
        encoding="utf-8",
    )
    (bindir / "mv").write_text(
        f'#!{sys.executable}\n'
        'import os, shutil, sys\n'
        'args = [a for a in sys.argv[1:] if a not in ("-T", "-f")]\n'
        'src, dst = args[0], args[1]\n'
        'if os.path.islink(dst) or os.path.isfile(dst): os.unlink(dst)\n'
        'shutil.move(src, dst)\n',
        encoding="utf-8",
    )
    (bindir / "stat").write_text(
        f'#!{sys.executable}\n'
        'import os, sys\n'
        'if len(sys.argv) >= 4 and sys.argv[1] == "-c" and sys.argv[2] == "%Y":\n'
        '    print(int(os.stat(sys.argv[3]).st_mtime))\n'
        'else:\n'
        '    os.execvp("/usr/bin/stat", ["stat", *sys.argv[1:]])\n',
        encoding="utf-8",
    )
    (bindir / "jq").write_text(
        f'#!{sys.executable}\n'
        'import json, sys\n'
        'args = sys.argv[1:]\n'
        'if args[0] == "-r":\n'
        '    key = args[1].lstrip(".")\n'
        '    print(json.load(open(args[2]))[key])\n'
        'else:\n'
        '    print("{}")\n',
        encoding="utf-8",
    )
    (bindir / "date").write_text(
        f'#!{sys.executable}\n'
        'import datetime, sys, time\n'
        'arg = sys.argv[1] if len(sys.argv) > 1 else ""\n'
        'if arg == "+%s": print(int(time.time()))\n'
        'elif arg == "-Is": print(datetime.datetime.now(datetime.timezone.utc).isoformat())\n'
        'else: print("00:00:00Z")\n',
        encoding="utf-8",
    )
    for tool in bindir.iterdir():
        tool.chmod(0o755)

    # Also redirect LOCK inside tmp_path via a patched copy of deploy-release.sh (only LOCK line).
    script_copy = tmp_path / "deploy-release.sh"
    script_copy.write_text(
        SCRIPT.read_text(encoding="utf-8").replace(
            "LOCK=/run/lock/m-ranked-release.lock",
            f"LOCK={tmp_path}/deploy.lock",
        ),
        encoding="utf-8",
    )
    env = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        MRANKED_ROOT=str(root),
        MRANKED_STATE_DIR=str(state),
        MRANKED_BACKUP_DIR=str(backups),
        MRANKED_BUILD_CONF=str(build_conf),
        MRANKED_SMOKE_USER="m-ranked-api",
        MRANKED_RELEASE_GROUP="m-ranked-release-readers",
    )
    result = subprocess.run(
        ["bash", str(script_copy), "deploy", version, digest, f"migrations={migrations_flag}", f"config={config_flag}"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, calls_log, py_log


def test_deploy_blocks_config_delta_before_executing_release_code(tmp_path: Path) -> None:
    """config_delta must abort before prepare_venv and Python smoke import (AUD-020)."""
    archive, digest = _build_release_tarball(tmp_path, "v2026.12.1", "deadbeef1234", config_change=True)
    result, calls_log, py_log = _run_deploy_harness(tmp_path, archive, digest, config_flag="no")
    assert result.returncode != 0
    assert "config_reviewed" in result.stderr
    assert not py_log.exists(), "release Python code ran despite unreviewed config delta"
    assert not calls_log.exists() or "runuser:" not in calls_log.read_text()
    assert not (tmp_path / "opt" / "releases" / "mranked-v2026.12.1-s2").exists()


def test_deploy_blocks_manual_migration_before_executing_release_code(tmp_path: Path) -> None:
    """-- deploy: manual migration must abort before prepare_venv and smoke import (AUD-020)."""
    archive, digest = _build_release_tarball(
        tmp_path,
        "v2026.12.2",
        "cafebabe1234",
        migrations={"0098_manual.sql": "-- deploy: manual\nSELECT 1;\n"},
    )
    result, calls_log, py_log = _run_deploy_harness(
        tmp_path,
        archive,
        digest,
        version="v2026.12.2",
        commit="cafebabe1234",
        migrations_flag="yes",
    )
    assert result.returncode != 0
    assert "-- deploy: manual" in result.stderr
    assert not py_log.exists(), "release Python code ran despite manual migration gate"
    assert not calls_log.exists() or "runuser:" not in calls_log.read_text()
    assert not (tmp_path / "opt" / "releases" / "mranked-v2026.12.2-s2").exists()


def test_deploy_runs_smoke_import_as_unprivileged_user(tmp_path: Path) -> None:
    """Smoke import runs via runuser as MRANKED_SMOKE_USER, never directly as root (AUD-020)."""
    archive, digest = _build_release_tarball(tmp_path, "v2026.12.3", "abcdef012345")
    result, calls_log, py_log = _run_deploy_harness(tmp_path, archive, digest, version="v2026.12.3", commit="abcdef012345")
    assert result.returncode == 0, result.stderr + result.stdout
    calls = calls_log.read_text(encoding="utf-8")
    assert "runuser:-u m-ranked-api -- env -C " in calls
    assert "import api.app, anomaly_analysis.v2.worker, transfer_ingest" in py_log.read_text(encoding="utf-8")
