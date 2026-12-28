"""Недостижимость CVE-2026-137940 в Pillow 13.0.0 (docs/architecture/security/vex.json).

Уязвимость затрагивает деление/остаток INT32_MIN на -1 в PIL.ImageMath над
32-битными знаковыми растрами (режим I). Исключение для requirements/api.lock
держится на трёх проверяемых здесь условиях:
1. PIL.ImageMath нигде в репозитории не импортируется и не упоминается.
2. В коде приложения Pillow используется только в telegram_bot/ (и локальном
   скрипте замера шрифтов operations/scripts/measure-bot-cover.py).
3. Все вызовы Image.open() в коде приложения читают только встроенные статические
   файлы из каталога ASSETS (telegram_bot/assets), а не внешние или пользовательские
   потоки байтов.
"""
from __future__ import annotations

import ast
import datetime
import importlib.util
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
RUNTIME_DIRS = (
    "api",
    "anomaly_analysis",
    "collector_runtime",
    "collector_target",
    "operations",
    "telegram_bot",
    "transfer_ingest",
)
ALLOWED_PIL_FILES = {
    "telegram_bot/cover.py",
    "telegram_bot/views_chart.py",
    "operations/scripts/measure-bot-cover.py",
}


def _tracked_python_files() -> list[pathlib.Path]:
    output = subprocess.check_output(["git", "ls-files", "*.py"], cwd=ROOT, text=True)
    return [ROOT / rel for rel in output.splitlines() if rel and (ROOT / rel).is_file()]


def _root_name(node: ast.AST) -> str | None:
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        node = node.left
    return node.id if isinstance(node, ast.Name) else None


def test_imagemath_is_never_imported_or_referenced() -> None:
    self_path = pathlib.Path(__file__).resolve()
    offenders: list[str] = []
    for path in _tracked_python_files():
        if path.resolve() == self_path:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "ImageMath" in alias.name:
                        offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if "ImageMath" in module or any(alias.name == "ImageMath" for alias in node.names):
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
            elif isinstance(node, ast.Attribute) and node.attr == "ImageMath":
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
            elif isinstance(node, ast.Name) and node.id == "ImageMath":
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == [], f"использование PIL.ImageMath делает CVE-2026-137940 достижимой: {offenders}"


def test_pillow_runtime_usage_is_confined_to_bundled_assets() -> None:
    pil_files: set[str] = set()
    open_calls: list[tuple[str, ast.Call]] = []
    for directory in RUNTIME_DIRS:
        base = ROOT / directory
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = str(path.relative_to(ROOT))
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            uses_pil = False
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    if any(alias.name == "PIL" or alias.name.startswith("PIL.") for alias in node.names):
                        uses_pil = True
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "PIL" or node.module.startswith("PIL."):
                        uses_pil = True
                elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "open" and isinstance(node.func.value, ast.Name)
                      and node.func.value.id == "Image"):
                    open_calls.append((f"{rel}:{node.lineno}", node))
            if uses_pil:
                pil_files.add(rel)

    assert pil_files <= ALLOWED_PIL_FILES, f"неожиданный импорт PIL в runtime: {sorted(pil_files - ALLOWED_PIL_FILES)}"
    assert open_calls, "Image.open больше не используется — проверьте актуальность исключения VEX"
    for where, call in open_calls:
        assert call.args, f"{where}: Image.open без позиционного пути"
        assert _root_name(call.args[0]) == "ASSETS", (
            f"{where}: Image.open должен открывать только статические файлы из ASSETS"
        )


def test_pillow_vex_entry_is_active_and_scoped_to_api_lock() -> None:
    spec = importlib.util.spec_from_file_location("vex_ignores", ROOT / "operations/scripts/vex_ignores.py")
    assert spec and spec.loader
    vex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vex)
    today = datetime.date.today()
    assert "CVE-2026-137940" in vex.ignores("requirements/api.lock", today)
    assert "CVE-2026-137940" not in vex.ignores("requirements/collector.lock", today)
    assert "CVE-2026-137940" not in vex.ignores("requirements/anomaly.lock", today)
