"""Definisi galat (error) API dan penanganannya dalam format seragam.

Semua galat dikembalikan dengan amplop:

    {"galat": {"kode": "KODE_GALAT", "pesan": "...", "detail": [...]}}
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


class GalatAPI(Exception):
    """Galat dasar yang dipetakan langsung ke respons HTTP."""

    status_code: int = 400
    kode: str = "GALAT_PERMINTAAN"

    def __init__(
        self,
        pesan: str,
        *,
        kode: str | None = None,
        status_code: int | None = None,
        detail: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(pesan)
        self.pesan = pesan
        if kode:
            self.kode = kode
        if status_code:
            self.status_code = status_code
        self.detail = detail or []


class KatalogTidakDitemukan(GalatAPI):
    """Nilai dropdown tidak dikenal (merek/model/tahun/tipe/jenis mesin/transmisi)."""

    status_code = 404
    kode = "DATA_KATALOG_TIDAK_DITEMUKAN"


class LayananLLMTidakTersedia(GalatAPI):
    """Penyedia LLM tidak dapat dihubungi (timeout, kuota, jaringan)."""

    status_code = 503
    kode = "LAYANAN_LLM_TIDAK_TERSEDIA"


class ResponLLMTidakValid(GalatAPI):
    """LLM menjawab, tetapi isinya tidak sesuai skema atau tidak masuk akal."""

    status_code = 502
    kode = "RESPON_LLM_TIDAK_VALID"


# Terjemahan pesan validasi Pydantic yang paling sering muncul.
_PESAN_VALIDASI: dict[str, str] = {
    "missing": "Field wajib diisi.",
    "string_too_short": "Teks terlalu pendek.",
    "string_too_long": "Teks terlalu panjang (maksimal {max_length} karakter).",
    "string_pattern_mismatch": "Mengandung karakter yang tidak diizinkan.",
    "string_type": "Harus berupa teks.",
    "int_type": "Harus berupa bilangan bulat.",
    "int_parsing": "Harus berupa bilangan bulat.",
    "int_from_float": "Harus berupa bilangan bulat tanpa desimal.",
    "greater_than_equal": "Nilai minimal {ge}.",
    "less_than_equal": "Nilai maksimal {le}.",
    "enum": "Pilihan tidak valid. Nilai yang diizinkan: {expected}.",
    "extra_forbidden": "Field tidak dikenal.",
    "json_invalid": "Body bukan JSON yang valid.",
    "model_attributes_type": "Body harus berupa objek JSON.",
    "dict_type": "Body harus berupa objek JSON.",
}


def _terjemahkan(err: dict[str, Any]) -> str:
    tipe = err.get("type", "")
    if tipe == "value_error":
        return str(err.get("msg", "")).removeprefix("Value error, ")
    templat = _PESAN_VALIDASI.get(tipe)
    if templat:
        try:
            return templat.format(**(err.get("ctx") or {}))
        except (KeyError, IndexError):
            return templat
    return str(err.get("msg", "Nilai tidak valid."))


def amplop_galat(kode: str, pesan: str, detail: list[dict[str, Any]] | None = None) -> dict:
    return {"galat": {"kode": kode, "pesan": pesan, "detail": detail or []}}


def pasang_penangan_galat(app: FastAPI) -> None:
    @app.exception_handler(GalatAPI)
    async def _galat_api(_: Request, exc: GalatAPI) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=amplop_galat(exc.kode, exc.pesan, exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _galat_validasi(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail = [
            {
                "lokasi": ".".join(str(b) for b in err.get("loc", ())),
                "pesan": _terjemahkan(err),
                "tipe": err.get("type"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=amplop_galat("VALIDASI_GAGAL", "Input tidak valid. Periksa field pada 'detail'.", detail),
        )

    @app.exception_handler(Exception)
    async def _galat_internal(_: Request, exc: Exception) -> JSONResponse:  # pragma: no cover - jaring pengaman
        logger.exception("Galat tak terduga: %s", exc)
        return JSONResponse(
            status_code=500,
            content=amplop_galat("GALAT_INTERNAL", "Terjadi kesalahan internal pada server."),
        )
