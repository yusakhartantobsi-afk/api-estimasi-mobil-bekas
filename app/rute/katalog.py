"""Endpoint GET untuk metadata formulir dan dropdown berjenjang."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.dependensi import ambil_katalog
from app.galat import GalatAPI
from app.layanan.katalog import HasilDropdown, LayananKatalog
from app.skema import (
    FIELD_FORMULIR,
    POLA_TEKS_PILIHAN,
    TAHUN_MINIMUM,
    JenisMesin,
    ResponsDropdown,
    ResponsFormulir,
    ResponsGalat,
    normalisasi_jenis_mesin,
)

router = APIRouter(prefix="/api/v1")

_teks = dict(min_length=1, max_length=60, pattern=POLA_TEKS_PILIHAN)
QMerek = Annotated[str, Query(description="Merek Mobil (nilai dari /dropdown/merek).", examples=["Mitsubishi"], **_teks)]
QModel = Annotated[str, Query(description="Model Mobil (nilai dari /dropdown/model).", examples=["Xpander"], **_teks)]
QTipe = Annotated[str, Query(description="Tipe Mobil (nilai dari /dropdown/tipe).", examples=["Ultimate"], **_teks)]
QTahunOpsional = Annotated[
    int | None, Query(ge=TAHUN_MINIMUM, le=2100, description="Opsional. Saring berdasarkan Tahun Mobil.")
]

RESPONS_GALAT = {
    404: {"model": ResponsGalat, "description": "Nilai induk tidak ditemukan di katalog (mis. MEREK_TIDAK_DIKENAL)."},
    422: {"model": ResponsGalat, "description": "Parameter query tidak valid (VALIDASI_GAGAL)."},
    502: {"model": ResponsGalat, "description": "Respons LLM tidak valid (RESPON_LLM_TIDAK_VALID)."},
    503: {"model": ResponsGalat, "description": "Layanan LLM tidak tersedia (LAYANAN_LLM_TIDAK_TERSEDIA)."},
}

Katalog = Annotated[LayananKatalog, Depends(ambil_katalog)]


def _respons(nama_field: str, hasil: HasilDropdown) -> ResponsDropdown:
    f = FIELD_FORMULIR[nama_field]
    return ResponsDropdown(
        field=f.nama, label=f.label, placeholder=f.placeholder, bergantung_pada=f.bergantung_pada,
        filter=hasil.filter, pilihan=hasil.pilihan, jumlah=len(hasil.pilihan),
        sumber=hasil.sumber, dari_cache=hasil.dari_cache,
    )


@router.get("/formulir", response_model=ResponsFormulir, tags=["Formulir"],
            summary="Metadata formulir (label, placeholder, tata letak dua kolom, dependensi)")
async def metadata_formulir() -> ResponsFormulir:
    return ResponsFormulir(
        field=list(FIELD_FORMULIR.values()),
        field_opsional=[
            {"nama": "kilometer", "label": "Kilometer Tempuh", "placeholder": "Contoh: 55000", "tipe_input": "angka"},
            {"nama": "kondisi", "label": "Kondisi Kendaraan", "placeholder": "Pilih Kondisi Kendaraan",
             "pilihan": [{"nilai": "sangat_baik", "label": "Sangat Baik"}, {"nilai": "baik", "label": "Baik"},
                         {"nilai": "cukup", "label": "Cukup"},
                         {"nilai": "perlu_perbaikan", "label": "Perlu Perbaikan"}]},
        ],
    )


@router.get("/dropdown/merek", response_model=ResponsDropdown, responses=RESPONS_GALAT,
            tags=["Dropdown Berjenjang"], summary="Pilihan Merek Mobil")
async def dropdown_merek(katalog: Katalog) -> ResponsDropdown:
    return _respons("merek", await katalog.pilihan_merek())


@router.get("/dropdown/model", response_model=ResponsDropdown, responses=RESPONS_GALAT,
            tags=["Dropdown Berjenjang"], summary="Pilihan Model Mobil (bergantung pada Merek)")
async def dropdown_model(katalog: Katalog, merek: QMerek) -> ResponsDropdown:
    return _respons("model", await katalog.pilihan_model(merek))


@router.get("/dropdown/tahun", response_model=ResponsDropdown, responses=RESPONS_GALAT,
            tags=["Dropdown Berjenjang"], summary="Pilihan Tahun Mobil (bergantung pada Merek & Model)")
async def dropdown_tahun(katalog: Katalog, merek: QMerek, model: QModel) -> ResponsDropdown:
    return _respons("tahun", await katalog.pilihan_tahun(merek, model))


@router.get("/dropdown/tipe", response_model=ResponsDropdown, responses=RESPONS_GALAT,
            tags=["Dropdown Berjenjang"], summary="Pilihan Tipe Mobil (bergantung pada Model, opsional Tahun)")
async def dropdown_tipe(katalog: Katalog, merek: QMerek, model: QModel,
                        tahun: QTahunOpsional = None) -> ResponsDropdown:
    return _respons("tipe", await katalog.pilihan_tipe(merek, model, tahun))


@router.get("/dropdown/jenis-mesin", response_model=ResponsDropdown, responses=RESPONS_GALAT,
            tags=["Dropdown Berjenjang"], summary="Pilihan Jenis Mesin (bergantung pada Tipe)")
async def dropdown_jenis_mesin(katalog: Katalog, merek: QMerek, model: QModel, tipe: QTipe,
                               tahun: QTahunOpsional = None) -> ResponsDropdown:
    return _respons("jenis_mesin", await katalog.pilihan_jenis_mesin(merek, model, tipe, tahun))


@router.get("/dropdown/transmisi", response_model=ResponsDropdown, responses=RESPONS_GALAT,
            tags=["Dropdown Berjenjang"], summary="Pilihan Transmisi (bergantung pada Tipe, opsional Jenis Mesin)")
async def dropdown_transmisi(
    katalog: Katalog, merek: QMerek, model: QModel, tipe: QTipe,
    jenis_mesin: Annotated[str | None, Query(max_length=30, description="Opsional. Jenis Mesin terpilih.",
                                             examples=["Bensin"])] = None,
    tahun: QTahunOpsional = None,
) -> ResponsDropdown:
    mesin: JenisMesin | None = None
    if jenis_mesin is not None:
        mesin = normalisasi_jenis_mesin(jenis_mesin)
        if mesin is None:
            pilihan = ", ".join(m.value for m in JenisMesin)
            raise GalatAPI(
                "Input tidak valid. Periksa field pada 'detail'.", kode="VALIDASI_GAGAL", status_code=422,
                detail=[{"lokasi": "query.jenis_mesin", "pesan": f"Pilihan tidak valid. Nilai yang diizinkan: {pilihan}.",
                         "tipe": "enum"}],
            )
    return _respons("transmisi", await katalog.pilihan_transmisi(merek, model, tipe, mesin, tahun))
