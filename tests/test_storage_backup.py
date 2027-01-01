import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

SCRIPTS = Path(__file__).parents[1]/'operations/scripts'


def _disk_shim_env(tmp_path: Path, *, total_bytes: int = 100 * 1024**3, free_bytes: int = 50 * 1024**3,
                   bindir: Path | None = None, **extra: str) -> dict[str, str]:
    """Deterministic disk geometry for backup-stream.py, storage_guard.py and dump-backup.sh."""
    pyshim = tmp_path / 'pyshim'
    pyshim.mkdir(exist_ok=True)
    (pyshim / 'sitecustomize.py').write_text(
        'import os, shutil\n'
        'if "MRANKED_TEST_DISK_TOTAL" in os.environ and "MRANKED_TEST_DISK_FREE" in os.environ:\n'
        '    _t = int(os.environ["MRANKED_TEST_DISK_TOTAL"])\n'
        '    _f = int(os.environ["MRANKED_TEST_DISK_FREE"])\n'
        '    shutil.disk_usage = lambda _path: shutil._ntuple_diskusage(_t, max(0, _t - _f), _f)\n',
        encoding='utf-8',
    )
    existing_pythonpath = os.environ.get('PYTHONPATH', '')
    pythonpath = f'{pyshim}:{existing_pythonpath}' if existing_pythonpath else str(pyshim)
    env = dict(
        os.environ,
        PYTHONPATH=pythonpath,
        MRANKED_TEST_DISK_TOTAL=str(total_bytes),
        MRANKED_TEST_DISK_FREE=str(free_bytes),
    )
    if bindir is not None:
        # Provide portable GNU-compatible shims for df/stat/numfmt/flock so tests run without skipping on macOS or low-disk hosts.
        (bindir / 'df').write_text(
            '#!/usr/bin/env bash\n'
            'echo "1B-blocks"\n'
            'echo "${MRANKED_TEST_DISK_TOTAL}"\n',
            encoding='utf-8',
        )
        (bindir / 'df').chmod(0o755)
        (bindir / 'stat').write_text(
            f'#!{sys.executable}\n'
            'import os, sys\n'
            'if len(sys.argv) >= 4 and sys.argv[1] == "-c" and sys.argv[2] == "%s":\n'
            '    print(os.stat(sys.argv[3]).st_size)\n'
            'elif len(sys.argv) >= 4 and sys.argv[1] == "-c" and sys.argv[2] == "%Y":\n'
            '    print(int(os.stat(sys.argv[3]).st_mtime))\n'
            'else:\n'
            '    os.execvp("/usr/bin/stat", ["stat", *sys.argv[1:]])\n',
            encoding='utf-8',
        )
        (bindir / 'stat').chmod(0o755)
        (bindir / 'numfmt').write_text(
            '#!/usr/bin/env bash\n'
            'echo "${@: -1}"\n',
            encoding='utf-8',
        )
        (bindir / 'numfmt').chmod(0o755)
        (bindir / 'python3').write_text(
            f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n',
            encoding='utf-8',
        )
        (bindir / 'python3').chmod(0o755)
        env['PATH'] = f'{bindir}:{os.environ["PATH"]}'
    env.update(extra)
    return env


def test_stream_size_cap_never_overwrites_existing_file(tmp_path):
    target = tmp_path/'dump.partial'
    cmd=[sys.executable,str(SCRIPTS/'backup-stream.py'),str(target),'10','1']
    env = _disk_shim_env(tmp_path)
    assert subprocess.run(cmd,input=b'01234567890',capture_output=True,env=env).returncode != 0
    assert target.stat().st_size == 0
    target.write_bytes(b'protected')
    assert subprocess.run(cmd,input=b'new',capture_output=True,env=env).returncode != 0
    assert target.read_bytes() == b'protected'


def test_stream_honors_configured_reserve_below_twenty_percent(tmp_path):
    """backup-stream.py follows the configured reserve instead of imposing a hardcoded 20% floor (AUD-019)."""
    total = 100 * 1024**3
    reserve_15 = 15 * 1024**3
    # 17% free with 15% reserve must succeed.
    ok_target = tmp_path / 'ok.partial'
    ok_env = _disk_shim_env(tmp_path, total_bytes=total, free_bytes=17 * 1024**3)
    ok = subprocess.run(
        [sys.executable, str(SCRIPTS / 'backup-stream.py'), str(ok_target), str(10**8), str(reserve_15)],
        input=b'payload',
        capture_output=True,
        env=ok_env,
    )
    assert ok.returncode == 0, ok.stderr
    assert ok_target.read_bytes() == b'payload'

    # 14% free with 15% reserve must fail closed.
    low_target = tmp_path / 'low.partial'
    low_env = _disk_shim_env(tmp_path, total_bytes=total, free_bytes=14 * 1024**3)
    low = subprocess.run(
        [sys.executable, str(SCRIPTS / 'backup-stream.py'), str(low_target), str(10**8), str(reserve_15)],
        input=b'payload',
        capture_output=True,
        env=low_env,
    )
    assert low.returncode != 0
    assert b'reserved disk space' in low.stderr


def test_rotation_keeps_verified_and_newest_until_new_restore(tmp_path):
    old=tmp_path/'mranked-20260921T010000Z.dump'
    middle=tmp_path/'mranked-20260922T010000Z.dump'
    new=tmp_path/'mranked-20260923T010000Z.dump'
    for f in [old,middle,new]:f.write_bytes(f.name.encode())
    cmd=[sys.executable,str(SCRIPTS/'rotate-dumps.py'),str(tmp_path),'1']
    assert subprocess.run(cmd,capture_output=True).returncode == 75
    assert all(f.exists() for f in [old,middle,new])
    def receipt(f):
        f.with_suffix('.restore-verified.json').write_text(json.dumps(dict(dump=f.name,restore_exit_code=0,sha256=hashlib.sha256(f.read_bytes()).hexdigest())))
    receipt(old)
    assert subprocess.run(cmd,capture_output=True).returncode == 0
    assert old.exists() and new.exists() and not middle.exists()
    receipt(new)
    new.write_bytes(b'corrupted')
    assert subprocess.run(cmd,capture_output=True).returncode != 0
    assert old.exists()
    new.write_bytes(new.name.encode());receipt(new)
    assert subprocess.run(cmd,capture_output=True).returncode == 0
    assert new.exists() and not old.exists()

def test_stream_rate_cap_slows_the_reader(tmp_path):
    import time
    target = tmp_path/'dump.partial'
    payload = b'x' * (3 * 1024 * 1024)
    started = time.monotonic()
    cmd=[sys.executable,str(SCRIPTS/'backup-stream.py'),str(target),str(10**9),'1',str(2 * 1024 * 1024)]
    result = subprocess.run(cmd,input=payload,capture_output=True,env=_disk_shim_env(tmp_path))
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == payload
    # 3 MiB at 2 MiB/s: at least a second.
    assert time.monotonic() - started >= 1.0

def test_dump_runs_in_a_named_container_that_the_exit_trap_stops():
    script = (SCRIPTS/'dump-backup.sh').read_text()
    assert 'docker exec -i -e PGPASSWORD' not in script
    assert 'docker run --rm -i --log-driver=none --name "$dumper"' in script
    assert 'trap cleanup EXIT' in script and 'docker kill "$dumper"' in script
    assert "application_name = '$dumper'" in script
    assert '"$BACKUP_MAX_BYTES_PER_SECOND" &' in script and 'wait $!' in script

def _start_streaming_dump(tmp_path, on_kill=''):
    """Дамп с поддельным docker, чей поток длится ~10 с; возвращается, когда писатель открыл .partial.

    Ждать надо сам файл: строка run в журнале docker появляется раньше, чем
    писатель успевает создать файл, — сигнал тогда приходит не посреди потока.
    """
    import time
    bindir = tmp_path/'bin'; bindir.mkdir()
    # macOS lacks flock; the lock itself is not what this test checks.
    (bindir/'flock').write_text('#!/usr/bin/env bash\nexit 0\n'); (bindir/'flock').chmod(0o755)
    log = tmp_path/'docker.log'
    (bindir/'docker').write_text(f'''#!/usr/bin/env bash
echo "$*" >> {log}
case "$1" in
  inspect) echo sha256:image ;;
  run) for i in $(seq 1 200); do head -c 65536 /dev/zero; sleep 0.05; done ;;
  kill) {on_kill} ;;
esac
''')
    (bindir/'docker').chmod(0o755)
    backups = tmp_path/'backups'
    env = _disk_shim_env(
        tmp_path,
        bindir=bindir,
        BACKUP_DATABASE='db',
        BACKUP_DB_USER='u',
        BACKUP_DIR=str(backups),
        MRANKED_DB_CONTAINER='pg',
        BACKUP_MAX_DUMP_BYTES='1000000',
        BACKUP_RESERVE_BYTES='1',
        BACKUP_RESERVE_PERCENT='15',
    )
    process = subprocess.Popen(['bash', str(SCRIPTS/'dump-backup.sh')], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + 10
    while time.time() < deadline and not list(backups.glob('mranked-*.dump.partial')):
        if process.poll() is not None:
            break
        time.sleep(0.05)
    assert process.poll() is None, f'dump-backup exited prematurely: {process.stderr.read()!r}'
    assert list(backups.glob('mranked-*.dump.partial')), 'stream writer never opened its file'
    return process, log, backups

def test_stopping_the_backup_stops_the_dump_container(tmp_path):
    """SIGTERM посреди потока: контейнер дампа убит, сессия снята, ни готового, ни частичного файла."""
    import signal, time
    process, log, backups = _start_streaming_dump(tmp_path)
    stopped = time.monotonic()
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=15) != 0
    # Остановка не ждёт, пока дамп доработает сам (поддельный длится ~10 с).
    assert time.monotonic() - stopped < 4
    calls = log.read_text()
    assert 'kill mranked-backup-' in calls
    assert "application_name = 'mranked-backup-" in calls
    assert not list(backups.glob('mranked-*.dump'))
    # Недоснятый файл этого запуска тоже убран, а не ждёт суток на диске.
    assert not list(backups.glob('mranked-*.dump.partial'))

def test_a_second_stop_signal_does_not_cut_the_cleanup_short(tmp_path):
    """Сигнал, пришедший, пока ловушка убирает за собой, не обрывает уборку.

    16.10 в CI сигнал теста совпал с собственным выходом скрипта: 'exit 143'
    сработал посреди cleanup, и .partial остался на диске. Приди сигнал чуть
    раньше — осталась бы и сессия pg_dump в базе.
    """
    import signal
    # Повторная остановка (второй systemctl stop, второй Ctrl-C) — пока идёт docker kill.
    process, log, backups = _start_streaming_dump(tmp_path, on_kill='kill -TERM "$PPID"')
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=15) != 0
    assert "application_name = 'mranked-backup-" in log.read_text()
    assert not list(backups.glob('mranked-*.dump.partial'))

def test_refresh_keeps_only_the_restore_verified_copy_before_a_new_dump(tmp_path):
    verified=tmp_path/'mranked-20260927T010000Z.dump'
    newer=tmp_path/'mranked-20260928T010000Z.dump'
    for f in [verified,newer]:f.write_bytes(f.name.encode())
    verified.with_suffix('.restore-verified.json').write_text(json.dumps(dict(dump=verified.name,restore_exit_code=0,sha256=hashlib.sha256(verified.read_bytes()).hexdigest())))
    cmd=[sys.executable,str(SCRIPTS/'rotate-dumps.py'),str(tmp_path),'1','--refresh']
    assert subprocess.run(cmd,capture_output=True).returncode == 0
    # После нового снимка копий будет ровно две: проверенная и новая.
    assert verified.exists() and not newer.exists()

def test_verified_copy_held_on_another_server_is_not_kept_locally(tmp_path):
    # Сервер 2 держит одну самую новую копию; проверенную держит Сервер 1 (0064).
    verified=tmp_path/'mranked-20260921T010000Z.dump'
    new=tmp_path/'mranked-20260923T010000Z.dump'
    for f in [verified,new]:f.write_bytes(f.name.encode())
    verified.with_suffix('.restore-verified.json').write_text(json.dumps(dict(dump=verified.name,restore_exit_code=0,sha256=hashlib.sha256(verified.read_bytes()).hexdigest())))
    cmd=[sys.executable,str(SCRIPTS/'rotate-dumps.py'),str(tmp_path),'1']
    # Нет сверенной копии на другом сервере — проверенная остаётся.
    assert subprocess.run(cmd+['--offsite',''],capture_output=True).returncode == 0
    assert verified.exists() and new.exists()
    assert subprocess.run(cmd+['--offsite',verified.name],capture_output=True).returncode == 0
    assert new.exists() and not verified.exists()
    # Дальше локальной проверенной нет, но она есть на другом сервере: ротация идёт.
    newer=tmp_path/'mranked-20260924T010000Z.dump'; newer.write_bytes(newer.name.encode())
    assert subprocess.run(cmd+['--offsite',verified.name],capture_output=True).returncode == 0
    assert newer.exists() and not new.exists()
    assert subprocess.run(cmd,capture_output=True).returncode == 75


def _fake_docker(tmp_path, *, offsite_reply: str = '', offsite_fail: bool = False):
    import shlex
    bindir = tmp_path/'bin'; bindir.mkdir()
    (bindir/'flock').write_text('#!/usr/bin/env bash\nexit 0\n'); (bindir/'flock').chmod(0o755)
    log = tmp_path/'docker.log'
    stdin_log = tmp_path/'docker-stdin.log'
    exec_body = (
        'echo "db connection refused" >&2; exit 1'
        if offsite_fail
        else f'cat > {stdin_log}; printf "%s" {shlex.quote(offsite_reply)}'
    )
    (bindir/'docker').write_text(f'''#!/usr/bin/env bash
echo "$*" >> {log}
case "$1" in
  inspect) echo sha256:image ;;
  run) case "$*" in *pg_dump*) head -c 2000000 /dev/zero ;; esac ;;
  exec)
    if [[ "$2" == "-i" ]]; then
      {exec_body}
    fi
    ;;
esac
''')
    (bindir/'docker').chmod(0o755)
    return bindir, log, stdin_log

def _dump_env(tmp_path, bindir, **extra):
    return _disk_shim_env(
        tmp_path,
        bindir=bindir,
        BACKUP_DATABASE='db',
        BACKUP_DB_USER='u',
        BACKUP_DIR=str(tmp_path/'backups'),
        MRANKED_DB_CONTAINER='pg',
        BACKUP_MAX_DUMP_BYTES='100000000',
        BACKUP_RESERVE_BYTES='1',
        BACKUP_RESERVE_PERCENT='0',
        **extra,
    )

def _pg_dump_call(log):
    assert log.exists() and 'pg_dump' in log.read_text(), 'dump-backup never invoked pg_dump'
    return next(line for line in log.read_text().splitlines() if 'pg_dump' in line)

def test_dump_leaves_out_rebuildable_cache_rows_by_default(tmp_path):
    """Готовая выдача истории (0043) и транзитный outbox — в снимок идёт их структура, а не строки."""
    bindir, log, _ = _fake_docker(tmp_path)
    result = subprocess.run(['bash', str(SCRIPTS/'dump-backup.sh')], env=_dump_env(tmp_path, bindir), capture_output=True, text=True)
    # Without a prior restore-verified copy, rotate-dumps refuses deletion with exit 75 after pg_dump succeeds.
    assert result.returncode == 75, result.stderr + result.stdout
    call = _pg_dump_call(log)
    assert '--exclude-table-data=analytics.publication_history_page' in call
    assert '--exclude-table-data=ops_and_admin.outbox_event' in call

def test_dump_can_be_taken_whole(tmp_path):
    bindir, log, _ = _fake_docker(tmp_path)
    result = subprocess.run(['bash', str(SCRIPTS/'dump-backup.sh')], env=_dump_env(tmp_path, bindir, BACKUP_EXCLUDE_TABLE_DATA=''),
                            capture_output=True, text=True)
    assert result.returncode == 75, result.stderr + result.stdout
    assert '--exclude-table-data' not in _pg_dump_call(log)

def test_dump_rejects_odd_excluded_table_names(tmp_path):
    bindir, log, _ = _fake_docker(tmp_path)
    odd = subprocess.run(['bash', str(SCRIPTS/'dump-backup.sh')],
                         env=_dump_env(tmp_path, bindir, BACKUP_EXCLUDE_TABLE_DATA='analytics.x;drop'),
                         capture_output=True, text=True)
    assert odd.returncode == 64 and 'schema.table' in odd.stderr
    assert not log.exists() or 'pg_dump' not in log.read_text()


def test_dump_passes_stdin_flag_for_offsite_query_and_rotates_offsite_verified_copy(tmp_path):
    """Offsite verified-backup SQL must reach psql via docker exec -i (AUD-018)."""
    backups = tmp_path / 'backups'
    backups.mkdir()
    verified = backups / 'mranked-20260921T010000Z.dump'
    verified.write_bytes(b'old-verified-backup' * 100)
    verified.with_suffix('.restore-verified.json').write_text(json.dumps({
        'dump': verified.name,
        'restore_exit_code': 0,
        'sha256': hashlib.sha256(verified.read_bytes()).hexdigest(),
    }))
    bindir, log, stdin_log = _fake_docker(tmp_path, offsite_reply=f'{verified.name}\n')
    result = subprocess.run(
        ['bash', str(SCRIPTS / 'dump-backup.sh')],
        env=_dump_env(tmp_path, bindir),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert 'exec -i pg sh -c' in log.read_text()
    assert 'ops_and_admin.storage_object' in stdin_log.read_text()
    # Verified copy confirmed offsite is rotated out locally, leaving only the new dump.
    assert not verified.exists()
    assert len(list(backups.glob('mranked-*.dump'))) == 1


def test_dump_warns_and_keeps_local_verified_copy_when_offsite_query_fails(tmp_path):
    backups = tmp_path / 'backups'
    backups.mkdir()
    verified = backups / 'mranked-20260921T010000Z.dump'
    verified.write_bytes(b'old-verified-backup' * 100)
    verified.with_suffix('.restore-verified.json').write_text(json.dumps({
        'dump': verified.name,
        'restore_exit_code': 0,
        'sha256': hashlib.sha256(verified.read_bytes()).hexdigest(),
    }))
    bindir, _, _ = _fake_docker(tmp_path, offsite_fail=True)
    result = subprocess.run(
        ['bash', str(SCRIPTS / 'dump-backup.sh')],
        env=_dump_env(tmp_path, bindir),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert 'warning: offsite verified-backup query failed' in result.stderr
    assert 'db connection refused' in result.stderr
    # Fail closed: local verified backup stays on disk.
    assert verified.exists()


def test_dump_admission_uses_1_15x_peak_estimate(tmp_path):
    """With 1.15x peak sizing, free = reserve + 1.2 * newest passes admission (1.5x previously blocked)."""
    backups = tmp_path / 'backups'
    backups.mkdir()
    verified = backups / 'mranked-20260927T010000Z.dump'
    verified.write_bytes(b'old-verified-backup' * 100)
    verified.with_suffix('.restore-verified.json').write_text(json.dumps({
        'dump': verified.name,
        'restore_exit_code': 0,
        'sha256': hashlib.sha256(verified.read_bytes()).hexdigest(),
    }))
    newest = backups / 'mranked-20261222T234026Z.dump'
    # 1 GiB synthetic existing dump (sparse file for instant test setup).
    one_gib = 1024**3
    with newest.open('wb') as stream:
        stream.truncate(one_gib)
    os.utime(verified, (1_700_000_000, 1_700_000_000))
    os.utime(newest, (1_750_000_000, 1_750_000_000))
    bindir, log, _ = _fake_docker(tmp_path, offsite_reply=f'{verified.name}\n')
    total = 20 * one_gib
    reserve_15 = total * 15 // 100  # 3 GiB
    # 1.2 GiB above reserve passes 1.15x peak (1.15 GiB) whereas 1.5x (1.5 GiB) would reject.
    free = reserve_15 + int(1.2 * one_gib)
    env = _disk_shim_env(
        tmp_path,
        total_bytes=total,
        free_bytes=free,
        bindir=bindir,
        BACKUP_DATABASE='db',
        BACKUP_DB_USER='u',
        BACKUP_DIR=str(backups),
        MRANKED_DB_CONTAINER='pg',
        BACKUP_MAX_DUMP_BYTES=str(6 * one_gib),
        BACKUP_RESERVE_BYTES='0',
        BACKUP_RESERVE_PERCENT='15',
    )
    result = subprocess.run(['bash', str(SCRIPTS / 'dump-backup.sh')], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr + result.stdout
    assert 'pg_dump' in log.read_text()


def test_dump_prerotates_offsite_verified_copy_before_admission_check(tmp_path):
    """When >BACKUP_KEEP dumps sit on disk and a verified copy is already offsite, pre-rotation frees space before admission."""
    backups = tmp_path / 'backups'
    backups.mkdir()
    verified = backups / 'mranked-20260927T215949Z.dump'
    verified_size = 16 * 1024**2  # 16 MiB (fast SHA-256)
    verified.write_bytes(b'V' * verified_size)
    verified.with_suffix('.restore-verified.json').write_text(json.dumps({
        'dump': verified.name,
        'restore_exit_code': 0,
        'sha256': hashlib.sha256(verified.read_bytes()).hexdigest(),
    }))
    newest = backups / 'mranked-20261229T233530Z.dump'
    newest_size = 600 * 1024**2  # 600 MiB sparse -> 1.15x peak = 690 MiB (>512 MiB floor)
    with newest.open('wb') as stream:
        stream.truncate(newest_size)
    os.utime(verified, (1_700_000_000, 1_700_000_000))
    os.utime(newest, (1_750_000_000, 1_750_000_000))

    bindir, log, _ = _fake_docker(tmp_path, offsite_reply=f'{verified.name}\n')
    total = 4 * 1024**3  # 4 GiB -> 15% reserve = 614.4 MiB; peak + reserve = 1304.4 MiB
    base_free = 1314 * 1024**2  # Without verified (16 MiB): 1314 MiB >= 1304.4 MiB; with verified: 1298 MiB < 1304.4 MiB
    env = _disk_shim_env(
        tmp_path,
        total_bytes=total,
        free_bytes=base_free,
        bindir=bindir,
        BACKUP_DATABASE='db',
        BACKUP_DB_USER='u',
        BACKUP_DIR=str(backups),
        MRANKED_DB_CONTAINER='pg',
        BACKUP_MAX_DUMP_BYTES=str(2 * 1024**3),
        BACKUP_RESERVE_BYTES='0',
        BACKUP_RESERVE_PERCENT='15',
        MRANKED_TEST_VERIFIED_FILE=str(verified),
        MRANKED_TEST_VERIFIED_SIZE=str(verified_size),
    )
    # Dynamically subtract verified's size from free space while it still exists on disk.
    (tmp_path / 'pyshim' / 'sitecustomize.py').write_text(
        'import os, pathlib, shutil\n'
        'if "MRANKED_TEST_DISK_TOTAL" in os.environ and "MRANKED_TEST_DISK_FREE" in os.environ:\n'
        '    _t = int(os.environ["MRANKED_TEST_DISK_TOTAL"])\n'
        '    _base = int(os.environ["MRANKED_TEST_DISK_FREE"])\n'
        '    _vf = pathlib.Path(os.environ["MRANKED_TEST_VERIFIED_FILE"])\n'
        '    _vs = int(os.environ["MRANKED_TEST_VERIFIED_SIZE"])\n'
        '    def _usage(_path):\n'
        '        _f = _base - (_vs if _vf.exists() else 0)\n'
        '        return shutil._ntuple_diskusage(_t, max(0, _t - _f), _f)\n'
        '    shutil.disk_usage = _usage\n',
        encoding='utf-8',
    )
    result = subprocess.run(['bash', str(SCRIPTS / 'dump-backup.sh')], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr + result.stdout
    assert 'pg_dump' in log.read_text()
    assert not verified.exists()
    assert len(list(backups.glob('mranked-*.dump'))) == 1
