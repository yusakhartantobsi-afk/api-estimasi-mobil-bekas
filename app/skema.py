"""Skema data (Pydantic) untuk request, response, dan kosakata terkendali.

Nama field mengikuti label formulir pada `image.png`:
Merek Mobil, Model Mobil, Tahun Mobil, Tipe Mobil, Jenis Mesin, Transmisi.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

TAHUN_MINIMUM = 1980

# Hanya huruf, angka, spasi, dan tanda baca umum pada nama kendaraan.
# Pembatasan ini juga mencegah teks bebas (mis. instruksi prompt injection) ikut terkirim ke LLM.
POLA_TEKS_PILIHAN = r"^[0-9A-Za-z .\-/+()&']+$"

TeksPilihan = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=60, pattern=POLA_TEKS_PILIHAN),
]


def kunci_teks(nilai: str) -> str:
    """Kunci pembanding tidak peka huruf besar/kecil dan spasi ganda."""
    return re.sub(r"\s+", " ", nilai).strip().casefold()


# ---------------------------------------------------------------------------
# Kosakata terkendali
# ---------------------------------------------------------------------------
class JenisMesin(str, Enum):
    BENSIN = "Bensin"
    DIESEL = "Diesel"
    HYBRID = "Hybrid"
    PLUG_IN_HYBRID = "Plug-in Hybrid"
    LISTRIK = "Listrik"


class Transmisi(str, Enum):
    MANUAL = "Manual"
    OTOMATIS = "Otomatis"


class KondisiKendaraan(str, Enum):
    SANGAT_BAIK = "sangat_baik"
    BAIK = "baik"
    CUKUP = "cukup"
    PERLU_PERBAIKAN = "perlu_perbaikan"


_SINONIM_JENIS_MESIN: dict[str, JenisMesin] = {
    "bensin": JenisMesin.BENSIN, "gasoline": JenisMesin.BENSIN, "petrol": JenisMesin.BENSIN,
    "gas": JenisMesin.BENSIN, "turbo bensin": JenisMesin.BENSIN,
    "diesel": JenisMesin.DIESEL, "solar": JenisMesin.DIESEL, "turbo diesel": JenisMesin.DIESEL,
    "hybrid": JenisMesin.HYBRID, "hibrida": JenisMesin.HYBRID, "hev": JenisMesin.HYBRID,
    "mild hybrid": JenisMesin.HYBRID, "full hybrid": JenisMesin.HYBRID, "e:hev": JenisMesin.HYBRID,
    "plug-in hybrid": JenisMesin.PLUG_IN_HYBRID, "phev": JenisMesin.PLUG_IN_HYBRID,
    "plug in hybrid": JenisMesin.PLUG_IN_HYBRID,
    "listrik": JenisMesin.LISTRIK, "electric": JenisMesin.LISTRIK, "ev": JenisMesin.LISTRIK,
    "bev": JenisMesin.LISTRIK, "listrik (bev)": JenisMesin.LISTRIK,
}

_SINONIM_TRANSMISI: dict[str, Transmisi] = {
    "manual": Transmisi.MANUAL, "mt": Transmisi.MANUAL, "m/t": Transmisi.MANUAL,
    "otomatis": Transmisi.OTOMATIS, "automatic": Transmisi.OTOMATIS, "matic": Transmisi.OTOMATIS,
    "at": Transmisi.OTOMATIS, "a/t": Transmisi.OTOMATIS, "cvt": Transmisi.OTOMATIS,
    "dct": Transmisi.OTOMATIS, "amt": Transmisi.OTOMATIS, "ivt": Transmisi.OTOMATIS,
    "e-cvt": Transmisi.OTOMATIS, "single speed": Transmisi.OTOMATIS, "otomatis (cvt)": Transmisi.OTOMATIS,
}


def normalisasi_jenis_mesin(nilai: Any) -> JenisMesin | None:
    if isinstance(nilai, JenisMesin):
        return nilai
    if not isinstance(nilai, str):
        return None
    return _SINONIM_JENIS_MESIN.get(kunci_teks(nilai))


def normalisasi_transmisi(nilai: Any) -> Transmisi | None:
    if isinstance(nilai, Transmisi):
        return nilai
    if not isinstance(nilai, str):
        return None
    return _SINONIM_TRANSMISI.get(kunci_teks(nilai))


# ---------------------------------------------------------------------------
# Metadata formulir (sesuai tata letak dua kolom pada image.png)
# ---------------------------------------------------------------------------
class FieldFormulir(BaseModel):
    nama: str
    label: str
    placeholder: str
    baris: int
    kolom: int
    bergantung_pada: list[str]
    endpoint_pilihan: str


FIELD_FORMULIR: dict[str, FieldFormulir] = {
    f.nama: f
    for f in [
        FieldFormulir(nama="merek", label="Merek Mobil", placeholder="Pilih Merek Mobil", baris=1, kolom=1,
                      bergantung_pada=[], endpoint_pilihan="/api/v1/dropdown/merek"),
        FieldFormulir(nama="model", label="Model Mobil", placeholder="Pilih Model Mobil", baris=1, kolom=2,
                      bergantung_pada=["merek"], endpoint_pilihan="/api/v1/dropdown/model"),
        FieldFormulir(nama="tahun", label="Tahun Mobil", placeholder="Pilih Tahun Mobil", baris=2, kolom=1,
                      bergantung_pada=["merek", "model"], endpoint_pilihan="/api/v1/dropdown/tahun"),
        FieldFormulir(nama="tipe", label="Tipe Mobil", placeholder="Pilih Tipe Mobil", baris=2, kolom=2,
                      bergantung_pada=["merek", "model", "tahun"], endpoint_pilihan="/api/v1/dropdown/tipe"),
        FieldFormulir(nama="jenis_mesin", label="Jenis Mesin", placeholder="Pilih Jenis Mesin", baris=3,
                      kolom=1, bergantung_pada=["merek", "model", "tipe"],
                      endpoint_pilihan="/api/v1/dropdown/jenis-mesin"),
        FieldFormulir(nama="transmisi", label="Transmisi", placeholder="Pilih Transmisi", baris=3, kolom=2,
                      bergantung_pada=["merek", "model", "tipe", "jenis_mesin"],
                      endpoint_pilihan="/api/v1/dropdown/transmisi"),
    ]
}


class ResponsFormulir(BaseModel):
    judul: str = "Estimasi Harga Mobil Bekas"
    jumlah_kolom: int = 2
    field: list[FieldFormulir]
    field_opsional: list[dict[str, Any]]


# ---------------------------------------------------------------------------
# Dropdown
# ---------------------------------------------------------------------------
class Pilihan(BaseModel):
    nilai: str = Field(description="Nilai yang dikirim kembali ke API.")
    label: str = Field(description="Teks yang ditampilkan pada dropdown.")
    keterangan: str | None = Field(default=None, description="Info tambahan, mis. rentang tahun produksi.")


class ResponsDropdown(BaseModel):
    field: str
    label: str
    placeholder: str
    bergantung_pada: list[str]
    filter: dict[str, Any] = Field(default_factory=dict, description="Parameter induk yang dipakai.")
    pilihan: list[Pilihan]
    jumlah: int
    sumber: str = Field(description="Asal data, mis. 'openai:gpt-4o-mini' atau 'statis'.")
    dari_cache: bool


# ---------------------------------------------------------------------------
# Estimasi
# ---------------------------------------------------------------------------
CONTOH_PERMINTAAN = {
    "merek": "Mitsubishi",
    "model": "Xpander",
    "tahun": 2021,
    "tipe": "Ultimate",
    "jenis_mesin": "Bensin",
    "transmisi": "Otomatis",
    "kilometer": 55000,
    "kondisi": "baik",
}


class PermintaanEstimasi(BaseModel):
    """Input estimasi. Enam field pertama wajib dan sesuai formulir; dua terakhir opsional."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [CONTOH_PERMINTAAN]})

    merek: TeksPilihan = Field(title="Merek Mobil", description="Nilai dari GET /api/v1/dropdown/merek.")
    model: TeksPilihan = Field(title="Model Mobil", description="Nilai dari GET /api/v1/dropdown/model.")
    tahun: int = Field(title="Tahun Mobil", ge=TAHUN_MINIMUM, description="Tahun pembuatan/registrasi.")
    tipe: TeksPilihan = Field(title="Tipe Mobil", description="Varian/trim, dari GET /api/v1/dropdown/tipe.")
    jenis_mesin: JenisMesin = Field(title="Jenis Mesin")
    transmisi: Transmisi = Field(title="Transmisi")
    kilometer: int | None = Field(
        default=None, ge=0, le=1_000_000, title="Kilometer Tempuh",
        description="Opsional. Bila kosong diasumsikan 15.000 km/tahun.",
    )
    kondisi: KondisiKendaraan | None = Field(
        default=None, title="Kondisi Kendaraan",
        description="Opsional. Bila kosong diasumsikan 'baik'.",
    )

    @field_validator("jenis_mesin", mode="before")
    @classmethod
    def _normalisasi_mesin(cls, v: Any) -> Any:
        return normalisasi_jenis_mesin(v) or v

    @field_validator("transmisi", mode="before")
    @classmethod
    def _normalisasi_transmisi(cls, v: Any) -> Any:
        return normalisasi_transmisi(v) or v

    @field_validator("kondisi", mode="before")
    @classmethod
    def _normalisasi_kondisi(cls, v: Any) -> Any:
        return kunci_teks(v).replace(" ", "_") if isinstance(v, str) else v

    @field_validator("tahun")
    @classmethod
    def _tahun_tidak_di_masa_depan(cls, v: int) -> int:
        batas = datetime.now().year + 1
        if v > batas:
            raise ValueError(f"Tahun Mobil tidak boleh melebihi {batas}.")
        return v


class NilaiRupiah(BaseModel):
    nilai: int = Field(description="Nominal dalam Rupiah (IDR).")
    teks: str = Field(description="Format tampilan, mis. 'Rp 215.000.000'.")


class RentangHarga(BaseModel):
    minimum: NilaiRupiah
    nilai_tengah: NilaiRupiah
    maksimum: NilaiRupiah


class TingkatKeyakinan(BaseModel):
    skor: float = Field(ge=0, le=1)
    label: Literal["rendah", "sedang", "tinggi"]


class RincianPerhitungan(BaseModel):
    segmen: str
    usia_kendaraan_tahun: int
    harga_baru_referensi: int
    nilai_pasar_referensi_llm: int
    nilai_kurva_depresiasi: int
    bobot_referensi_llm: float
    nilai_dasar: int
    kilometer_dipakai: int
    kilometer_wajar: int
    faktor_kilometer: float
    kondisi_dipakai: KondisiKendaraan
    faktor_kondisi: float
    selisih_referensi_persen: float


class SumberData(BaseModel):
    penyedia: str
    dari_cache: bool
    versi_prompt: str
    status_data: Literal["INDIKATIF_LLM", "CONTOH_STATIS"]
    catatan_llm: str | None = None


class KendaraanTervalidasi(BaseModel):
    merek: str
    model: str
    tahun: int
    tipe: str
    jenis_mesin: JenisMesin
    transmisi: Transmisi
    segmen: str


class ResponsEstimasi(BaseModel):
    kendaraan: KendaraanTervalidasi
    mata_uang: Literal["IDR"] = "IDR"
    estimasi: RentangHarga
    keyakinan: TingkatKeyakinan
    asumsi: list[str]
    rincian: RincianPerhitungan
    sumber_data: SumberData
    disclaimer: str
    dihitung_pada: datetime


class DetailGalat(BaseModel):
    lokasi: str | None = None
    pesan: str
    tipe: str | None = None


class IsiGalat(BaseModel):
    kode: str
    pesan: str
    detail: list[dict[str, Any]] = Field(default_factory=list)


class ResponsGalat(BaseModel):
    galat: IsiGalat
