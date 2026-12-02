"""Layanan katalog: mengisi dropdown berjenjang dan memvalidasi konsistensi pilihan.

Hierarki: Merek -> Model -> (Tahun) -> Tipe -> Jenis Mesin / Transmisi.

Prinsip keamanan: LLM hanya pernah dipanggil dengan nilai KANONIK yang sudah ada
di level induk (mis. model hanya diminta untuk merek yang ada di daftar merek),
sehingga input bebas dari pengguna tidak pernah diteruskan ke prompt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.galat import KatalogTidakDitemukan
from app.layanan.llm import ItemModel, ItemTipe, LayananReferensiLLM
from app.skema import JenisMesin, KendaraanTervalidasi, PermintaanEstimasi, Pilihan, Transmisi, kunci_teks


@dataclass
class HasilDropdown:
    pilihan: list[Pilihan]
    sumber: str
    dari_cache: bool
    filter: dict[str, Any] = field(default_factory=dict)


def _tidak_ditemukan(kode: str, lokasi: str, pesan: str) -> KatalogTidakDitemukan:
    return KatalogTidakDitemukan(pesan, kode=kode, detail=[{"lokasi": lokasi, "pesan": pesan}])


def _rentang(mulai: int, akhir: int) -> str:
    return f"{mulai}–{akhir}" if mulai != akhir else str(mulai)


class LayananKatalog:
    def __init__(self, referensi: LayananReferensiLLM) -> None:
        self._ref = referensi

    # ---------------- resolusi nilai kanonik ----------------
    async def _merek(self, merek: str) -> tuple[str, bool]:
        hasil = await self._ref.daftar_merek()
        cocok = next((m for m in hasil.data if kunci_teks(m) == kunci_teks(merek)), None)
        if cocok is None:
            raise _tidak_ditemukan("MEREK_TIDAK_DIKENAL", "merek", f"Merek Mobil '{merek}' tidak dikenal.")
        return cocok, hasil.dari_cache

    async def _model(self, merek: str, model: str) -> tuple[str, ItemModel, bool]:
        merek_k, _ = await self._merek(merek)
        hasil = await self._ref.daftar_model(merek_k)
        cocok = next((m for m in hasil.data if kunci_teks(m.nama) == kunci_teks(model)), None)
        if cocok is None:
            raise _tidak_ditemukan(
                "MODEL_TIDAK_DIKENAL", "model", f"Model Mobil '{model}' tidak tersedia untuk merek {merek_k}."
            )
        return merek_k, cocok, hasil.dari_cache

    @staticmethod
    def _cek_tahun(model: ItemModel, tahun: int) -> None:
        if not model.tahun_mulai <= tahun <= model.tahun_akhir:
            raise _tidak_ditemukan(
                "TAHUN_DI_LUAR_PRODUKSI", "tahun",
                f"Tahun Mobil {tahun} di luar masa produksi {model.nama} "
                f"({_rentang(model.tahun_mulai, model.tahun_akhir)}).",
            )

    async def _semua_tipe(self, merek: str, model: str) -> tuple[str, ItemModel, list[ItemTipe], bool]:
        merek_k, model_k, _ = await self._model(merek, model)
        hasil = await self._ref.daftar_tipe(merek_k, model_k.nama)
        return merek_k, model_k, hasil.data, hasil.dari_cache

    async def _tipe(
        self, merek: str, model: str, tipe: str, tahun: int | None = None
    ) -> tuple[str, ItemModel, ItemTipe, bool]:
        merek_k, model_k, daftar, cache = await self._semua_tipe(merek, model)
        if tahun is not None:
            self._cek_tahun(model_k, tahun)
        cocok = next((t for t in daftar if kunci_teks(t.nama) == kunci_teks(tipe)), None)
        if cocok is None:
            raise _tidak_ditemukan(
                "TIPE_TIDAK_DIKENAL", "tipe", f"Tipe Mobil '{tipe}' tidak tersedia untuk {merek_k} {model_k.nama}."
            )
        if tahun is not None and not cocok.tahun_mulai <= tahun <= cocok.tahun_akhir:
            raise _tidak_ditemukan(
                "TIPE_TIDAK_TERSEDIA_PADA_TAHUN", "tipe",
                f"Tipe {cocok.nama} hanya tersedia pada tahun {_rentang(cocok.tahun_mulai, cocok.tahun_akhir)}.",
            )
        return merek_k, model_k, cocok, cache

    # ---------------- dropdown ----------------
    async def pilihan_merek(self) -> HasilDropdown:
        hasil = await self._ref.daftar_merek()
        return HasilDropdown([Pilihan(nilai=m, label=m) for m in hasil.data], hasil.penyedia, hasil.dari_cache)

    async def pilihan_model(self, merek: str) -> HasilDropdown:
        merek_k, _ = await self._merek(merek)
        hasil = await self._ref.daftar_model(merek_k)
        pilihan = [
            Pilihan(nilai=m.nama, label=m.nama, keterangan=f"Produksi {_rentang(m.tahun_mulai, m.tahun_akhir)}")
            for m in hasil.data
        ]
        return HasilDropdown(pilihan, hasil.penyedia, hasil.dari_cache, {"merek": merek_k})

    async def pilihan_tahun(self, merek: str, model: str) -> HasilDropdown:
        merek_k, model_k, cache = await self._model(merek, model)
        tahun = range(model_k.tahun_akhir, model_k.tahun_mulai - 1, -1)  # terbaru di atas
        pilihan = [Pilihan(nilai=str(t), label=str(t)) for t in tahun]
        return HasilDropdown(pilihan, self._ref.penyedia, cache, {"merek": merek_k, "model": model_k.nama})

    async def pilihan_tipe(self, merek: str, model: str, tahun: int | None = None) -> HasilDropdown:
        merek_k, model_k, daftar, cache = await self._semua_tipe(merek, model)
        if tahun is not None:
            self._cek_tahun(model_k, tahun)
            daftar = [t for t in daftar if t.tahun_mulai <= tahun <= t.tahun_akhir]
        pilihan = [
            Pilihan(
                nilai=t.nama, label=t.nama,
                keterangan=f"{', '.join(m.value for m in t.jenis_mesin)} · "
                           f"{', '.join(x.value for x in t.transmisi)} · {_rentang(t.tahun_mulai, t.tahun_akhir)}",
            )
            for t in daftar
        ]
        filt: dict[str, Any] = {"merek": merek_k, "model": model_k.nama}
        if tahun is not None:
            filt["tahun"] = tahun
        return HasilDropdown(pilihan, self._ref.penyedia, cache, filt)

    async def pilihan_jenis_mesin(self, merek: str, model: str, tipe: str, tahun: int | None = None) -> HasilDropdown:
        merek_k, model_k, tipe_k, cache = await self._tipe(merek, model, tipe, tahun)
        pilihan = [Pilihan(nilai=m.value, label=m.value) for m in tipe_k.jenis_mesin]
        return HasilDropdown(pilihan, self._ref.penyedia, cache,
                             {"merek": merek_k, "model": model_k.nama, "tipe": tipe_k.nama})

    async def pilihan_transmisi(
        self, merek: str, model: str, tipe: str, jenis_mesin: JenisMesin | None = None, tahun: int | None = None
    ) -> HasilDropdown:
        merek_k, model_k, tipe_k, cache = await self._tipe(merek, model, tipe, tahun)
        filt: dict[str, Any] = {"merek": merek_k, "model": model_k.nama, "tipe": tipe_k.nama}
        if jenis_mesin is not None:
            self._cek_jenis_mesin(tipe_k, jenis_mesin)
            filt["jenis_mesin"] = jenis_mesin.value
        pilihan = [Pilihan(nilai=t.value, label=t.value) for t in tipe_k.transmisi]
        return HasilDropdown(pilihan, self._ref.penyedia, cache, filt)

    # ---------------- validasi penuh untuk estimasi ----------------
    @staticmethod
    def _cek_jenis_mesin(tipe: ItemTipe, jenis_mesin: JenisMesin) -> None:
        if jenis_mesin not in tipe.jenis_mesin:
            tersedia = ", ".join(m.value for m in tipe.jenis_mesin)
            raise _tidak_ditemukan(
                "JENIS_MESIN_TIDAK_TERSEDIA", "jenis_mesin",
                f"Jenis Mesin {jenis_mesin.value} tidak tersedia untuk tipe {tipe.nama} (tersedia: {tersedia}).",
            )

    @staticmethod
    def _cek_transmisi(tipe: ItemTipe, transmisi: Transmisi) -> None:
        if transmisi not in tipe.transmisi:
            tersedia = ", ".join(t.value for t in tipe.transmisi)
            raise _tidak_ditemukan(
                "TRANSMISI_TIDAK_TERSEDIA", "transmisi",
                f"Transmisi {transmisi.value} tidak tersedia untuk tipe {tipe.nama} (tersedia: {tersedia}).",
            )

    async def validasi_kendaraan(self, p: PermintaanEstimasi) -> KendaraanTervalidasi:
        merek_k, model_k, tipe_k, _ = await self._tipe(p.merek, p.model, p.tipe, p.tahun)
        self._cek_jenis_mesin(tipe_k, p.jenis_mesin)
        self._cek_transmisi(tipe_k, p.transmisi)
        return KendaraanTervalidasi(
            merek=merek_k, model=model_k.nama, tahun=p.tahun, tipe=tipe_k.nama,
            jenis_mesin=p.jenis_mesin, transmisi=p.transmisi, segmen=model_k.segmen,
        )
