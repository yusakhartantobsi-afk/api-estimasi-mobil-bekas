"""Logika perhitungan estimasi harga mobil bekas.

Metode (hibrida, deterministik setelah referensi diperoleh):

1. Referensi pasar dari LLM   : rentang harga bekas "kondisi baik, km wajar" -> nilai tengah.
2. Kurva depresiasi per segmen : harga baru OTR (dari LLM) x retensi nilai menurut usia.
3. Nilai dasar                 : 60% referensi LLM + 40% kurva depresiasi.
   Kurva berfungsi sebagai jangkar/sanity-check terhadap halusinasi angka LLM.
4. Penyesuaian                 : x faktor kilometer x faktor kondisi.
5. Rentang                     : nilai tengah ± lebar yang bergantung pada skor keyakinan.

Semua konstanta di bawah bertanda TODO[DATA-PASAR-NYATA] adalah asumsi awal yang
HARUS dikalibrasi ulang dengan data transaksi nyata (mis. data trade-in dealer,
lelang, atau marketplace) sebelum dipakai untuk keputusan harga.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from app.galat import GalatAPI, KatalogTidakDitemukan
from app.layanan.katalog import LayananKatalog
from app.layanan.llm import VERSI_PROMPT, LayananReferensiLLM, ReferensiHarga
from app.skema import (
    KendaraanTervalidasi,
    KondisiKendaraan,
    NilaiRupiah,
    PermintaanEstimasi,
    RentangHarga,
    ResponsEstimasi,
    RincianPerhitungan,
    SumberData,
    TingkatKeyakinan,
)

# TODO[DATA-PASAR-NYATA]: rata-rata jarak tempuh tahunan mobil penumpang di Indonesia.
KM_WAJAR_PER_TAHUN = 15_000
# TODO[DATA-PASAR-NYATA]: elastisitas harga terhadap kilometer (per 10.000 km di atas/bawah wajar).
PENALTI_PER_10RB_KM = 0.015
BATAS_FAKTOR_KM = (0.85, 1.05)

# TODO[DATA-PASAR-NYATA]: pengali kondisi; kalibrasi dengan hasil inspeksi vs harga transaksi.
FAKTOR_KONDISI: dict[KondisiKendaraan, float] = {
    KondisiKendaraan.SANGAT_BAIK: 1.04,
    KondisiKendaraan.BAIK: 1.00,
    KondisiKendaraan.CUKUP: 0.92,
    KondisiKendaraan.PERLU_PERBAIKAN: 0.80,
}

# TODO[DATA-PASAR-NYATA]: (depresiasi tahun pertama, depresiasi tahunan berikutnya) per segmen.
KURVA_DEPRESIASI: dict[str, tuple[float, float]] = {
    "lcgc": (0.14, 0.070),
    "hatchback": (0.15, 0.075),
    "sedan": (0.18, 0.090),
    "mpv": (0.12, 0.065),
    "suv": (0.13, 0.070),
    "pickup": (0.10, 0.060),
    "premium": (0.20, 0.100),
    "listrik": (0.22, 0.110),
    "lainnya": (0.15, 0.080),
}

BOBOT_REFERENSI_LLM = 0.6
BATAS_SELISIH_REFERENSI = 0.30
KELIPATAN_PEMBULATAN = 100_000

DISCLAIMER = (
    "Estimasi bersifat indikatif, dihitung dari nilai referensi LLM dan kurva depresiasi, "
    "bukan penawaran harga. Harga akhir ditentukan inspeksi fisik, kelengkapan dokumen, "
    "dan kondisi pasar saat transaksi."
)


# ---------------------------------------------------------------------------
# Fungsi murni (mudah diuji)
# ---------------------------------------------------------------------------
def bulatkan(nilai: float, kelipatan: int = KELIPATAN_PEMBULATAN) -> int:
    return int(round(nilai / kelipatan) * kelipatan)


def format_rupiah(nilai: int) -> str:
    return "Rp " + f"{nilai:,}".replace(",", ".")


def rupiah(nilai: int) -> NilaiRupiah:
    return NilaiRupiah(nilai=nilai, teks=format_rupiah(nilai))


def nilai_kurva_depresiasi(harga_baru: int, segmen: str, usia: int) -> float:
    d1, d = KURVA_DEPRESIASI.get(segmen, KURVA_DEPRESIASI["lainnya"])
    if usia <= 0:
        return harga_baru * (1 - d1 * 0.6)  # mobil tahun berjalan: sudah turun karena status "bekas"
    return harga_baru * (1 - d1) * (1 - d) ** (usia - 1)


def faktor_kilometer(kilometer: int, usia: int) -> tuple[float, int]:
    km_wajar = max(usia, 1) * KM_WAJAR_PER_TAHUN
    selisih_10rb = (kilometer - km_wajar) / 10_000
    faktor = 1 - PENALTI_PER_10RB_KM * selisih_10rb
    return round(min(max(faktor, BATAS_FAKTOR_KM[0]), BATAS_FAKTOR_KM[1]), 4), km_wajar


def label_keyakinan(skor: float) -> str:
    if skor >= 0.75:
        return "tinggi"
    if skor >= 0.5:
        return "sedang"
    return "rendah"


@dataclass(frozen=True)
class HasilPerhitungan:
    minimum: int
    tengah: int
    maksimum: int
    skor_keyakinan: float
    asumsi: list[str]
    rincian: RincianPerhitungan
    peringatan: list[str] = field(default_factory=list)


def hitung_estimasi(
    referensi: ReferensiHarga,
    *,
    segmen: str,
    tahun: int,
    tahun_sekarang: int,
    kilometer: int | None = None,
    kondisi: KondisiKendaraan | None = None,
) -> HasilPerhitungan:
    asumsi: list[str] = []
    skor = 0.25 + 0.6 * referensi.keyakinan
    usia = max(tahun_sekarang - tahun, 0)
    segmen = segmen if segmen != "lainnya" else referensi.segmen

    # 1-3. Nilai dasar
    nilai_llm = (referensi.harga_bekas_min + referensi.harga_bekas_maks) / 2
    nilai_kurva = nilai_kurva_depresiasi(referensi.harga_baru_otr, segmen, usia)
    nilai_dasar = BOBOT_REFERENSI_LLM * nilai_llm + (1 - BOBOT_REFERENSI_LLM) * nilai_kurva
    selisih = abs(nilai_llm - nilai_kurva) / nilai_llm
    if selisih > BATAS_SELISIH_REFERENSI:
        skor -= 0.15
        asumsi.append(
            f"Referensi pasar LLM dan kurva depresiasi berselisih {selisih:.0%}; "
            "rentang diperlebar dan keyakinan diturunkan."
        )
    if referensi.harga_bekas_maks > referensi.harga_baru_otr * 1.1:
        skor -= 0.10
        asumsi.append("Referensi harga bekas dari LLM melebihi harga baru; angka perlu diverifikasi manual.")

    # 4. Kilometer
    km_wajar_hitung = max(usia, 1) * KM_WAJAR_PER_TAHUN
    if kilometer is None:
        km_dipakai = km_wajar_hitung
        skor -= 0.05
        asumsi.append(
            f"Kilometer tidak diisi; diasumsikan wajar {km_dipakai:,} km "
            f"({max(usia, 1)} tahun × {KM_WAJAR_PER_TAHUN:,} km).".replace(",", ".")
        )
    else:
        km_dipakai = kilometer
    f_km, km_wajar = faktor_kilometer(km_dipakai, usia)
    if f_km in BATAS_FAKTOR_KM:
        skor -= 0.05
        asumsi.append("Kilometer jauh dari rata-rata; pengaruhnya dibatasi sehingga ketidakpastian meningkat.")

    # 4. Kondisi
    if kondisi is None:
        kondisi_dipakai = KondisiKendaraan.BAIK
        skor -= 0.05
        asumsi.append("Kondisi tidak diisi; diasumsikan 'baik' (tanpa perbaikan besar).")
    else:
        kondisi_dipakai = kondisi
    f_kondisi = FAKTOR_KONDISI[kondisi_dipakai]

    if usia > 12:
        skor -= 0.05
        asumsi.append("Usia kendaraan di atas 12 tahun; variasi harga antar-unit biasanya lebih besar.")

    asumsi.extend([
        "Pajak kendaraan hidup, BPKB/STNK lengkap, bukan bekas banjir atau tabrakan berat.",
        "Acuan wilayah Jabodetabek; harga di daerah lain dapat berbeda sekitar 5–10%.",
    ])

    # 5. Rentang
    skor = round(min(max(skor, 0.05), 0.9), 2)
    lebar = 0.05 + (1 - skor) * 0.15
    tengah_mentah = nilai_dasar * f_km * f_kondisi
    tengah = bulatkan(tengah_mentah)
    minimum = bulatkan(tengah_mentah * (1 - lebar))
    maksimum = bulatkan(tengah_mentah * (1 + lebar))

    rincian = RincianPerhitungan(
        segmen=segmen,
        usia_kendaraan_tahun=usia,
        harga_baru_referensi=referensi.harga_baru_otr,
        nilai_pasar_referensi_llm=int(nilai_llm),
        nilai_kurva_depresiasi=int(nilai_kurva),
        bobot_referensi_llm=BOBOT_REFERENSI_LLM,
        nilai_dasar=int(nilai_dasar),
        kilometer_dipakai=km_dipakai,
        kilometer_wajar=km_wajar,
        faktor_kilometer=f_km,
        kondisi_dipakai=kondisi_dipakai,
        faktor_kondisi=f_kondisi,
        selisih_referensi_persen=round(selisih * 100, 1),
    )
    return HasilPerhitungan(minimum, tengah, maksimum, skor, asumsi, rincian)


# ---------------------------------------------------------------------------
# Layanan
# ---------------------------------------------------------------------------
class LayananEstimasi:
    def __init__(
        self, katalog: LayananKatalog, referensi: LayananReferensiLLM, jam: Callable[[], datetime]
    ) -> None:
        self._katalog = katalog
        self._ref = referensi
        self._jam = jam

    async def estimasi(self, p: PermintaanEstimasi) -> ResponsEstimasi:
        try:
            kendaraan: KendaraanTervalidasi = await self._katalog.validasi_kendaraan(p)
        except KatalogTidakDitemukan as exc:
            # Pada body POST, nilai yang tidak cocok dengan katalog = input tidak dapat diproses (422).
            raise GalatAPI(exc.pesan, kode=exc.kode, status_code=422, detail=exc.detail) from exc

        hasil_ref = await self._ref.referensi_harga({
            "merek": kendaraan.merek, "model": kendaraan.model, "tahun": kendaraan.tahun,
            "tipe": kendaraan.tipe, "jenis_mesin": kendaraan.jenis_mesin.value,
            "transmisi": kendaraan.transmisi.value,
        })
        sekarang = self._jam()
        hasil = hitung_estimasi(
            hasil_ref.data, segmen=kendaraan.segmen, tahun=kendaraan.tahun,
            tahun_sekarang=sekarang.year, kilometer=p.kilometer, kondisi=p.kondisi,
        )
        statis = hasil_ref.penyedia == "statis"
        asumsi = [
            "Nilai referensi berasal dari katalog contoh statis (ilustratif)." if statis
            else f"Nilai referensi berasal dari LLM ({hasil_ref.penyedia}), bukan data transaksi pasar.",
            *hasil.asumsi,
        ]
        return ResponsEstimasi(
            kendaraan=kendaraan.model_copy(update={"segmen": hasil.rincian.segmen}),
            estimasi=RentangHarga(
                minimum=rupiah(hasil.minimum), nilai_tengah=rupiah(hasil.tengah), maksimum=rupiah(hasil.maksimum)
            ),
            keyakinan=TingkatKeyakinan(skor=hasil.skor_keyakinan, label=label_keyakinan(hasil.skor_keyakinan)),
            asumsi=asumsi,
            rincian=hasil.rincian,
            sumber_data=SumberData(
                penyedia=hasil_ref.penyedia,
                dari_cache=hasil_ref.dari_cache,
                versi_prompt=VERSI_PROMPT,
                status_data="CONTOH_STATIS" if statis else "INDIKATIF_LLM",
                catatan_llm=hasil_ref.data.catatan or None,
            ),
            disclaimer=DISCLAIMER,
            dihitung_pada=sekarang,
        )
