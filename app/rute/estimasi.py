"""Endpoint POST estimasi harga mobil bekas."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends

from app.dependensi import ambil_estimasi
from app.layanan.estimasi import LayananEstimasi
from app.skema import CONTOH_PERMINTAAN, PermintaanEstimasi, ResponsEstimasi, ResponsGalat

router = APIRouter(prefix="/api/v1", tags=["Estimasi Harga"])

CONTOH_BODY = {
    "lengkap": {
        "summary": "Enam field formulir + kilometer & kondisi",
        "value": CONTOH_PERMINTAAN,
    },
    "minimal": {
        "summary": "Hanya enam field formulir (kilometer & kondisi diasumsikan)",
        "value": {k: v for k, v in CONTOH_PERMINTAAN.items() if k not in ("kilometer", "kondisi")},
    },
}

CONTOH_GALAT_422 = {
    "validasi": {
        "summary": "Field wajib kosong / format salah",
        "value": {"galat": {"kode": "VALIDASI_GAGAL", "pesan": "Input tidak valid. Periksa field pada 'detail'.",
                            "detail": [{"lokasi": "body.tipe", "pesan": "Field wajib diisi.", "tipe": "missing"}]}},
    },
    "katalog": {
        "summary": "Kombinasi tidak sesuai katalog",
        "value": {"galat": {"kode": "TRANSMISI_TIDAK_TERSEDIA",
                            "pesan": "Transmisi Manual tidak tersedia untuk tipe Ultimate (tersedia: Otomatis).",
                            "detail": [{"lokasi": "transmisi",
                                        "pesan": "Transmisi Manual tidak tersedia untuk tipe Ultimate "
                                                 "(tersedia: Otomatis)."}]}},
    },
}


@router.post(
    "/estimasi",
    response_model=ResponsEstimasi,
    summary="Hitung estimasi harga mobil bekas (Rupiah)",
    description=(
        "Menerima enam field formulir (Merek, Model, Tahun, Tipe, Jenis Mesin, Transmisi) serta "
        "`kilometer` dan `kondisi` opsional. Mengembalikan rentang harga minimum–maksimum, nilai tengah, "
        "tingkat keyakinan, daftar asumsi, dan rincian perhitungan."
    ),
    responses={
        422: {"model": ResponsGalat, "description": "Validasi gagal atau kombinasi tidak sesuai katalog.",
              "content": {"application/json": {"examples": CONTOH_GALAT_422}}},
        502: {"model": ResponsGalat, "description": "Respons LLM tidak valid (RESPON_LLM_TIDAK_VALID)."},
        503: {"model": ResponsGalat, "description": "Layanan LLM tidak tersedia (LAYANAN_LLM_TIDAK_TERSEDIA)."},
    },
)
async def hitung_estimasi_harga(
    permintaan: Annotated[PermintaanEstimasi, Body(openapi_examples=CONTOH_BODY)],
    layanan: Annotated[LayananEstimasi, Depends(ambil_estimasi)],
) -> ResponsEstimasi:
    return await layanan.estimasi(permintaan)
