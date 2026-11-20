"""对象存储抽象与本地文件系统实现。"""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import BinaryIO


class StorageProvider(ABC):
    @abstractmethod
    def save_bytes(self, data: bytes, key: str) -> str: ...

    @abstractmethod
    def read(self, key: str) -> bytes: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def abs_path(self, key: str) -> str: ...

    def save_file(self, source: BinaryIO, key: str) -> str:
        """Persist a file-like object; providers may override to stream it."""
        return self.save_bytes(source.read(), key)


class LocalFSStorage(StorageProvider):
    def __init__(self, root: str) -> None:
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)

    def _os_path(self, key: str) -> str:
        """Join root+key tolerating surrogate/undecodable bytes from MSYS env vars.

        os.path.join(root, key) 以当前 locale 解码 str 时，若 key/root 混入
        不可解码字节会抛 UnicodeDecodeError（Windows GBK 本地开发环境实测）。
        统一走 os.fsencode/os.fsdecode 容错路径。
        """
        return os.fsdecode(os.fsencode(self.root) + os.sep.encode() + os.fsencode(key))

    def save_bytes(self, data: bytes, key: str) -> str:
        path = self._os_path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return key

    def save_file(self, source: BinaryIO, key: str) -> str:
        path = self._os_path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as target:
            while chunk := source.read(1024 * 1024):
                target.write(chunk)
        return key

    def read(self, key: str) -> bytes:
        with open(self._os_path(key), "rb") as f:
            return f.read()

    def exists(self, key: str) -> bool:
        return os.path.exists(self._os_path(key))

    def delete(self, key: str) -> None:
        path = self._os_path(key)
        if os.path.exists(path):
            os.remove(path)

    def abs_path(self, key: str) -> str:
        return self._os_path(key)


storage: StorageProvider | None = None


def get_storage() -> StorageProvider:
    global storage
    if storage is None:
        from app.config import settings
        storage = LocalFSStorage(settings.storage_path)
    return storage
