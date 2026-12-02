"""Titik masuk aplikasi FastAPI.

Jalankan: `uvicorn app.main:app --reload`
Dokumentasi OpenAPI: /docs (Swagger UI) dan /redoc.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.config import Pengaturan
from app.galat import pasang_penangan_galat
from app.layanan.cache import Cache, CacheMemori
from app.layanan.estimasi import LayananEstimasi
from app.layanan.katalog import LayananKatalog
from app.layanan.llm import KlienLLM, KlienOpenAI, KlienStatis, LayananReferensiLLM
from app.rute import estimasi as rute_estimasi
from app.rute import katalog as rute_katalog

logger = logging.getLogger(__name__)
ZONA_WAKTU = ZoneInfo("Asia/Jakarta")

DESKRIPSI = """
REST API estimasi harga **mobil bekas** untuk pasar Indonesia.

**Alur pemakaian (mengikuti formulir dua kolom):**
1. `GET /api/v1/dropdown/merek` → **Merek Mobil**
2. `GET /api/v1/dropdown/model?merek=` → **Model Mobil**
3. `GET /api/v1/dropdown/tahun?merek=&model=` → **Tahun Mobil**
4. `GET /api/v1/dropdown/tipe?merek=&model=&tahun=` → **Tipe Mobil**
5. `GET /api/v1/dropdown/jenis-mesin?...&tipe=` → **Jenis Mesin**
6. `GET /api/v1/dropdown/transmisi?...&tipe=&jenis_mesin=` → **Transmisi**
7. `POST /api/v1/estimasi` → rentang harga (Rupiah), nilai tengah, keyakinan, asumsi.

⚠️ Data katalog dan nilai referensi harga dihasilkan oleh LLM; hasil bersifat **indikatif**
dan belum dikalibrasi dengan data transaksi pasar nyata.
"""


def buat_klien_llm(p: Pengaturan) -> KlienLLM:
    kunci = p.kunci_openai()
    if p.penyedia_llm == "statis" or (p.penyedia_llm == "otomatis" and not kunci):
        if p.penyedia_llm == "otomatis":
            logger.warning("OPENAI_API_KEY kosong: memakai katalog contoh statis (bukan data LLM).")
        return KlienStatis()
    if not kunci:
        raise RuntimeError("PENYEDIA_LLM=openai tetapi OPENAI_API_KEY belum diisi.")
    return KlienOpenAI(
        api_key=kunci, model=p.openai_model, base_url=p.openai_base_url or None,
        timeout_detik=p.llm_timeout_detik, maks_percobaan_ulang=p.llm_maks_percobaan_ulang,
    )


def buat_aplikasi(
    pengaturan: Pengaturan | None = None,
    *,
    klien_llm: KlienLLM | None = None,
    cache: Cache | None = None,
    jam: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Factory aplikasi. Semua dependensi eksternal dapat disuntikkan (dipakai pada tes)."""
    p = pengaturan or Pengaturan()
    jam = jam or (lambda: datetime.now(ZONA_WAKTU))
    klien = klien_llm or buat_klien_llm(p)
    cache = cache or CacheMemori(maks_entri=p.cache_maks_entri)

    referensi = LayananReferensiLLM(
        klien, cache,
        ttl_katalog_detik=p.cache_ttl_katalog_detik,
        ttl_harga_detik=p.cache_ttl_harga_detik,
        tahun_sekarang=lambda: jam().year,
    )
    katalog = LayananKatalog(referensi)

    app = FastAPI(
        title=p.nama_aplikasi,
        version=p.versi_api,
        description=DESKRIPSI,
        openapi_tags=[
            {"name": "Formulir", "description": "Metadata label & tata letak formulir."},
            {"name": "Dropdown Berjenjang", "description": "Pilihan dropdown yang saling bergantung."},
            {"name": "Estimasi Harga", "description": "Perhitungan estimasi harga mobil bekas."},
            {"name": "Sistem", "description": "Pemeriksaan kesehatan layanan."},
        ],
    )
    app.state.pengaturan = p
    app.state.layanan_referensi = referensi
    app.state.layanan_katalog = katalog
    app.state.layanan_estimasi = LayananEstimasi(katalog, referensi, jam)

    pasang_penangan_galat(app)
    app.include_router(rute_katalog.router)
    app.include_router(rute_estimasi.router)

    @app.get("/", include_in_schema=False)
    async def beranda() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    @app.get("/kesehatan", tags=["Sistem"], summary="Status layanan")
    async def kesehatan() -> dict:
        return {"status": "sehat", "versi": p.versi_api, "penyedia_llm": referensi.penyedia}

    return app


app = buat_aplikasi()
