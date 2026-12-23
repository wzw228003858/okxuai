"""Cross-platform single-instance lock (pid + flock/msvcrt)."""
from __future__ import annotations

import atexit
import os
import re
import sys
from pathlib import Path
from typing import Optional

# Canonical board-live lock (GUI / multi / legacy single all share this)
BOARD_LIVE_LOCK_NAME = "live_board_multi.lock"
BOARD_LIVE_LEGACY_LOCK_NAME = "live_board_crush.lock"


def board_live_lock_paths(root: Path) -> tuple[Path, Path]:
    runs = Path(root) / "runs"
    return runs / BOARD_LIVE_LOCK_NAME, runs / BOARD_LIVE_LEGACY_LOCK_NAME


def acquire_board_live_lock(root: Path) -> "ProcessLock":
    """Acquire canonical live lock; also hold legacy lock so old binaries cannot dual-run."""
    multi, legacy = board_live_lock_paths(root)
    if ProcessLock.is_held(legacy):
        raise SystemExit(
            f"检测到旧版单账号实盘仍在跑（{legacy}）。请先停掉后再开，避免同一 API 双开。"
        )
    lock = ProcessLock(multi)
    lock.acquire()
    # Hold legacy path too: old runners only check/acquire crush.lock
    companion = ProcessLock(legacy)
    try:
        companion.acquire()
    except SystemExit:
        try:
            lock.release()
        except Exception:
            pass
        raise
    lock._companion = companion  # type: ignore[attr-defined]
    _orig_release = lock.release

    def _release_both() -> None:
        try:
            companion.release()
        except Exception:
            pass
        _orig_release()

    lock.release = _release_both  # type: ignore[method-assign]
    return lock


def _safe_book_id(book: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(book or "").strip())
    return s or "book"


def board_book_lock_path(root: Path, book: str) -> Path:
    return Path(root) / "runs" / f"live_board_{_safe_book_id(book)}.lock"


def acquire_board_book_lock(root: Path, book: str) -> "ProcessLock":
    """Per-book lock so A and C can run concurrently on distinct APIs.

    Does not take the global multi/legacy lock (those remain for flip05 multi).
    """
    path = board_book_lock_path(root, book)
    lock = ProcessLock(path)
    lock.acquire()
    return lock


class ProcessLock:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._fh: Optional[object] = None

    @staticmethod
    def is_held(path: Path) -> bool:
        """True if another process currently holds this lock file."""
        p = Path(path)
        if not p.exists():
            return False
        try:
            fh = open(p, "a+", encoding="utf-8")
        except OSError:
            return False
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    return False
                except OSError:
                    return True
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                return False
            except OSError:
                return True
        finally:
            try:
                fh.close()
            except OSError:
                pass

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as e:
                    fh.close()
                    raise SystemExit(
                        f"另一实例已在运行（锁文件 {self.path}）。{e}"
                    ) from e
            else:
                import fcntl

                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as e:
                    fh.close()
                    raise SystemExit(
                        f"另一实例已在运行（锁文件 {self.path}）。{e}"
                    ) from e
        except SystemExit:
            raise
        except Exception as e:
            fh.close()
            raise SystemExit(f"无法获取进程锁 {self.path}: {e}") from e

        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n{sys.executable}\n")
        fh.flush()
        self._fh = fh
        atexit.register(self.release)

    def release(self) -> None:
        fh = self._fh
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()
        finally:
            self._fh = None
            try:
                if self.path.exists():
                    self.path.unlink()
            except OSError:
                pass
