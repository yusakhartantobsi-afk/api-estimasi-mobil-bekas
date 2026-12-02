"""Abstraksi cache untuk hasil LLM.

`CacheMemori` cukup untuk satu instance/pengembangan. Untuk produksi multi-pod
(AKS), ganti dengan implementasi Redis yang memenuhi protokol `Cache` yang sama
agar hasil LLM konsisten antar-instance dan tidak dipanggil berulang.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Protocol


class Cache(Protocol):
    async def ambil(self, kunci: str) -> Any | None: ...

    async def simpan(self, kunci: str, nilai: Any, ttl_detik: int) -> None: ...

    async def hapus_semua(self) -> None: ...


class CacheMemori:
    """Cache TTL + LRU dalam memori proses."""

    def __init__(self, maks_entri: int = 5000, jam: Callable[[], float] = time.monotonic) -> None:
        self._data: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._maks = maks_entri
        self._jam = jam
        self._lock = asyncio.Lock()

    async def ambil(self, kunci: str) -> Any | None:
        async with self._lock:
            entri = self._data.get(kunci)
            if entri is None:
                return None
            kedaluwarsa, nilai = entri
            if kedaluwarsa < self._jam():
                del self._data[kunci]
                return None
            self._data.move_to_end(kunci)
            return nilai

    async def simpan(self, kunci: str, nilai: Any, ttl_detik: int) -> None:
        async with self._lock:
            self._data[kunci] = (self._jam() + ttl_detik, nilai)
            self._data.move_to_end(kunci)
            while len(self._data) > self._maks:
                self._data.popitem(last=False)

    async def hapus_semua(self) -> None:
        async with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        return len(self._data)


def buat_kunci_cache(*bagian: Any) -> str:
    mentah = json.dumps(bagian, sort_keys=True, ensure_ascii=False, default=str)
    return "estimator:" + hashlib.sha256(mentah.encode("utf-8")).hexdigest()
