"""Select an isolated database before any test module imports the app."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import uuid4

import pytest


TEST_TEMP_ROOT = Path(__file__).resolve().parents[1] / ".test-tmp"
# Windows 沙箱下 backend/ 子树可能整目录拒绝创建/写入（WSL/ACL 限制）。
# 优先用 backend/.test-tmp，失败则回退到仓库根的 .dsh-tmp（同为 gitignore 范围）。
try:
    TEST_TEMP_ROOT.mkdir(exist_ok=True)
    _probe = TEST_TEMP_ROOT / f".wprobe-{uuid4().hex}"
    _probe.write_text("ok")
    _probe.unlink()
except OSError:
    _fallback = Path(__file__).resolve().parents[2] / ".dsh-tmp" / "pytest"
    try:
        _fallback.mkdir(parents=True, exist_ok=True)
        TEST_TEMP_ROOT = _fallback
    except OSError:
        TEST_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
TEST_RUN_ID = uuid4().hex
TEST_DATABASE_PATH = TEST_TEMP_ROOT / f"comfyui-console-tests-{TEST_RUN_ID}.db"
TEST_STORAGE_PATH = TEST_TEMP_ROOT / f"resources-{TEST_RUN_ID}"
os.environ["COMFY_CONSOLE_DATABASE_URL"] = (
    f"sqlite:///{TEST_DATABASE_PATH.as_posix()}"
)
os.environ["COMFY_CONSOLE_STORAGE_PATH"] = str(TEST_STORAGE_PATH)
# 测试不读本地 .env：灰度开关必须显式管理（防止开发者 .env 的
# COMFY_CONSOLE_ASSISTANT_ENABLED=true / V5_CANVAS_ENABLED=true 泄入「默认关闭」断言）。
os.environ.setdefault("COMFY_CONSOLE_ASSISTANT_ENABLED", "false")
os.environ.setdefault("COMFY_CONSOLE_SHORT_DRAMA_ENABLED", "true")
os.environ.setdefault("COMFY_CONSOLE_V5_CANVAS_ENABLED", "false")


@pytest.fixture
def monkey_patch_enabled():  # -> Iterator[None]
    """A-04：临时开启助手总开关，用后还原。"""
    from app.api.v2 import assistant as assistant_module

    original = assistant_module.settings.assistant_enabled
    assistant_module.settings.assistant_enabled = True
    try:
        yield
    finally:
        assistant_module.settings.assistant_enabled = original


@pytest.fixture
def monkey_patch_canvas_enabled():  # -> Iterator[None]
    """V5 自由画布开关：临时开启，用后还原。"""
    from app.api.v2 import free_canvas as free_canvas_module

    original = free_canvas_module.settings.v5_canvas_enabled
    free_canvas_module.settings.v5_canvas_enabled = True
    try:
        yield
    finally:
        free_canvas_module.settings.v5_canvas_enabled = original


@pytest.fixture
def tmp_path():  # type: ignore[no-untyped-def]
    """Workspace-local replacement for pytest's sandbox-inaccessible temp path."""
    path = TEST_TEMP_ROOT / f"case-{uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def pytest_sessionstart(session) -> None:  # type: ignore[no-untyped-def]
    """Migrate a clean database, then seed baseline data without workers."""
    from app.config import settings
    from app.db import SessionLocal, init_db
    from app.services import auth_service, generation_type_service, prompt_service

    from alembic import command
    from alembic.config import Config

    backend_root = Path(__file__).resolve().parents[1]
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    command.upgrade(config, "head")
    init_db()
    with SessionLocal() as db:
        auth_service.ensure_admin_seed(db, settings.admin_username, settings.admin_password)
        generation_type_service.seed_builtin_types(db)
        generation_type_service.seed_select_options(db)
        prompt_service.seed_default_categories(db)


def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
    # Release pooled SQLite handles before cleanup on Windows. Cleanup failure
    # must not hide the actual test result.
    try:
        from app.db import engine

        engine.dispose()
    finally:
        try:
            TEST_DATABASE_PATH.unlink(missing_ok=True)
        except PermissionError:
            # WinError 32：文件仍被占用（Windows 句柄延迟释放）；忽略，下次运行用新库文件。
            pass
        shutil.rmtree(TEST_STORAGE_PATH, ignore_errors=True)
        try:
            TEST_TEMP_ROOT.rmdir()
        except OSError:
            pass
