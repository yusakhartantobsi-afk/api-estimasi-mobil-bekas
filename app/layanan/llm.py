"""Modul layanan LLM — SATU-SATUNYA titik pemanggilan LLM di aplikasi.

Lapisan:
1. `KlienLLM` (protokol)  : kontrak minimal "kirim permintaan, terima objek JSON".
   - `KlienOpenAI`        : implementasi produksi via OpenAI Chat Completions (JSON mode).
   - `KlienStatis`        : implementasi offline dari katalog contoh lokal (dev/demo).
   - Tes memakai stub sendiri yang memenuhi protokol yang sama (tanpa jaringan).
2. `LayananReferensiLLM` : membangun prompt, memanggil klien, MEMVALIDASI & MEMBERSIHKAN
   keluaran LLM, lalu menyimpannya di cache.

Untuk mengganti penyedia (Azure OpenAI, Claude, model internal, atau sumber data pasar
nyata), cukup buat kelas baru yang memenuhi `KlienLLM` lalu suntikkan ke `buat_aplikasi()`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from app.galat import LayananLLMTidakTersedia, ResponLLMTidakValid
from app.layanan.cache import Cache, buat_kunci_cache
from app.skema import (
    POLA_TEKS_PILIHAN,
    TAHUN_MINIMUM,
    JenisMesin,
    Transmisi,
    kunci_teks,
    normalisasi_jenis_mesin,
    normalisasi_transmisi,
)

logger = logging.getLogger(__name__)

# Naikkan versi ini setiap kali prompt diubah agar cache lama otomatis tidak terpakai.
VERSI_PROMPT = "2026-12-v1"

SEGMEN_VALID = ("lcgc", "hatchback", "sedan", "mpv", "suv", "pickup", "premium", "listrik", "lainnya")

HARGA_MINIMUM_WAJAR = 15_000_000
HARGA_MAKSIMUM_WAJAR = 30_000_000_000

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Kontrak klien
# ---------------------------------------------------------------------------
class TugasLLM(str, Enum):
    DAFTAR_MEREK = "daftar_merek"
    DAFTAR_MODEL = "daftar_model"
    DAFTAR_TIPE = "daftar_tipe"
    REFERENSI_HARGA = "referensi_harga"


@dataclass(frozen=True)
class PermintaanLLM:
    tugas: TugasLLM
    parameter: dict[str, Any]
    prompt_sistem: str
    prompt_pengguna: str


class KlienLLM(Protocol):
    nama: str

    async def minta_json(self, permintaan: PermintaanLLM) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------
PROMPT_SISTEM = (
    "Anda adalah analis data otomotif untuk pasar mobil Indonesia. "
    "Jawab HANYA dengan satu objek JSON valid sesuai skema yang diminta, tanpa teks lain. "
    "Gunakan penamaan resmi yang dipakai agen pemegang merek (APM) di Indonesia. "
    "Jangan mengarang merek, model, atau tipe yang tidak pernah dijual resmi di Indonesia; "
    "bila tidak yakin, lebih baik dihilangkan daripada menebak. "
    "Semua nilai uang dalam Rupiah sebagai bilangan bulat tanpa pemisah ribuan."
)

_DAFTAR_SEGMEN = " | ".join(SEGMEN_VALID)


def _prompt_merek(tahun: int) -> str:
    return (
        "Berikan daftar merek mobil penumpang dan niaga ringan yang dijual resmi di Indonesia dan umum "
        f"diperdagangkan di pasar mobil bekas per tahun {tahun}. Maksimal 40 merek.\n"
        'Skema: {"merek": ["Toyota", "Daihatsu", "..."]}'
    )


def _prompt_model(merek: str, tahun: int) -> str:
    return (
        f'Untuk merek "{merek}", berikan daftar model yang pernah dijual resmi di Indonesia sejak '
        f"{TAHUN_MINIMUM}. Isi tahun_akhir = {tahun} bila model masih dijual. Maksimal 40 model.\n"
        'Skema: {"model": [{"nama": "string", "tahun_mulai": 2015, "tahun_akhir": 2024, '
        f'"segmen": "{_DAFTAR_SEGMEN}"}}]}}'
    )


def _prompt_tipe(merek: str, model: str) -> str:
    return (
        f'Untuk mobil "{merek} {model}" di Indonesia, berikan daftar tipe/varian (trim) beserta tahun '
        "ketersediaan, jenis mesin, dan transmisi yang tersedia. Gunakan nama tipe singkat seperti di "
        'brosur Indonesia (contoh: "1.5 G", "Ultimate", "Dakar 4x2"). Maksimal 25 tipe.\n'
        'Skema: {"tipe": [{"nama": "string", "tahun_mulai": 2018, "tahun_akhir": 2024, '
        '"jenis_mesin": ["Bensin | Diesel | Hybrid | Plug-in Hybrid | Listrik"], '
        '"transmisi": ["Manual | Otomatis"]}]}'
    )


def _prompt_harga(k: dict[str, Any], tahun_acuan: int) -> str:
    return (
        "Berikan nilai referensi harga untuk mobil bekas berikut di pasar Indonesia (wilayah Jabodetabek) "
        f"per tahun {tahun_acuan}, dengan asumsi kondisi baik dan kilometer wajar (±15.000 km/tahun):\n"
        f"- Merek: {k['merek']}\n- Model: {k['model']}\n- Tipe: {k['tipe']}\n- Tahun: {k['tahun']}\n"
        f"- Jenis mesin: {k['jenis_mesin']}\n- Transmisi: {k['transmisi']}\n"
        "Skema: {"
        f'"harga_baru_otr": <harga baru OTR Jakarta tipe ini saat tahun {k["tahun"]}>, '
        '"harga_bekas_min": <batas bawah harga transaksi bekas saat ini>, '
        '"harga_bekas_maks": <batas atas harga transaksi bekas saat ini>, '
        f'"segmen": "{_DAFTAR_SEGMEN}", '
        '"keyakinan": <0.0 sampai 1.0, seberapa yakin Anda atas angka ini>, '
        '"catatan": "<maks 200 karakter, bahasa Indonesia>"}'
    )


# ---------------------------------------------------------------------------
# Implementasi klien: OpenAI
# ---------------------------------------------------------------------------
class KlienOpenAI:
    """Klien OpenAI Chat Completions dengan JSON mode.

    `klien_sdk` dapat disuntikkan (mis. `AsyncAzureOpenAI` atau objek palsu pada tes).
    """

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str = "gpt-4o-mini",
        base_url: str | None = None,
        timeout_detik: float = 30.0,
        maks_percobaan_ulang: int = 2,
        klien_sdk: Any | None = None,
    ) -> None:
        self.model = model
        self.nama = f"openai:{model}"
        if klien_sdk is None:
            from openai import AsyncOpenAI  # impor malas: modul tetap bisa dimuat tanpa SDK

            klien_sdk = AsyncOpenAI(
                api_key=api_key, base_url=base_url, timeout=timeout_detik, max_retries=maks_percobaan_ulang
            )
        self._sdk = klien_sdk

    async def minta_json(self, permintaan: PermintaanLLM) -> dict[str, Any]:
        import openai

        try:
            respons = await self._sdk.chat.completions.create(
                model=self.model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": permintaan.prompt_sistem},
                    {"role": "user", "content": permintaan.prompt_pengguna},
                ],
            )
        except openai.APIError as exc:
            logger.warning("Panggilan OpenAI gagal (%s): %s", permintaan.tugas.value, exc)
            raise LayananLLMTidakTersedia(
                "Layanan referensi data (LLM) sedang tidak tersedia. Coba lagi beberapa saat."
            ) from exc
        except asyncio.TimeoutError as exc:
            raise LayananLLMTidakTersedia("Layanan referensi data (LLM) melewati batas waktu.") from exc

        pilihan = getattr(respons, "choices", None) or []
        konten = pilihan[0].message.content if pilihan else None
        if not konten:
            raise ResponLLMTidakValid("LLM tidak mengembalikan konten.")
        try:
            data = json.loads(konten)
        except json.JSONDecodeError as exc:
            raise ResponLLMTidakValid("Respons LLM bukan JSON yang valid.") from exc
        if not isinstance(data, dict):
            raise ResponLLMTidakValid("Respons LLM harus berupa objek JSON.")
        return data


# ---------------------------------------------------------------------------
# Implementasi klien: statis (offline)
# ---------------------------------------------------------------------------
LOKASI_KATALOG_CONTOH = Path(__file__).resolve().parent.parent / "data" / "katalog_contoh.json"


def _cari_kunci(kamus: dict[str, Any], nama: str) -> str | None:
    target = kunci_teks(nama)
    return next((k for k in kamus if kunci_teks(k) == target), None)


class KlienStatis:
    """Menjawab tugas LLM dari `data/katalog_contoh.json`.

    # TODO[DATA-PASAR-NYATA]: angka di katalog contoh bersifat ILUSTRATIF untuk demo dan
    # pengembangan, bukan data transaksi. Jangan dipakai untuk keputusan bisnis.
    """

    nama = "statis"

    def __init__(self, lokasi: Path = LOKASI_KATALOG_CONTOH) -> None:
        self._katalog: dict[str, Any] = json.loads(lokasi.read_text(encoding="utf-8"))["merek"]

    async def minta_json(self, permintaan: PermintaanLLM) -> dict[str, Any]:
        p = permintaan.parameter
        if permintaan.tugas is TugasLLM.DAFTAR_MEREK:
            return {"merek": list(self._katalog)}

        kunci_merek = _cari_kunci(self._katalog, p.get("merek", ""))
        daftar_model = self._katalog[kunci_merek]["model"] if kunci_merek else {}

        if permintaan.tugas is TugasLLM.DAFTAR_MODEL:
            return {
                "model": [
                    {"nama": n, "tahun_mulai": m["tahun_mulai"], "tahun_akhir": m["tahun_akhir"],
                     "segmen": m["segmen"]}
                    for n, m in daftar_model.items()
                ]
            }

        kunci_model = _cari_kunci(daftar_model, p.get("model", ""))
        data_model = daftar_model.get(kunci_model, {}) if kunci_model else {}
        daftar_tipe = data_model.get("tipe", {})

        if permintaan.tugas is TugasLLM.DAFTAR_TIPE:
            return {"tipe": [{"nama": n, **{k: v for k, v in t.items() if k != "harga_baru_otr"}}
                             for n, t in daftar_tipe.items()]}

        # REFERENSI_HARGA — heuristik sederhana dari harga baru (ILUSTRATIF).
        kunci_tipe = _cari_kunci(daftar_tipe, p.get("tipe", ""))
        if not kunci_tipe:
            return {}
        harga_baru = daftar_tipe[kunci_tipe]["harga_baru_otr"]
        usia = max(int(p["tahun_acuan"]) - int(p["tahun"]), 0)
        bekas = harga_baru * 0.88 if usia == 0 else harga_baru * 0.82 * (0.915 ** (usia - 1))
        return {
            "harga_baru_otr": harga_baru,
            "harga_bekas_min": int(bekas * 0.93),
            "harga_bekas_maks": int(bekas * 1.07),
            "segmen": data_model.get("segmen", "lainnya"),
            "keyakinan": 0.35,
            "catatan": "Angka ilustratif dari katalog contoh lokal, bukan data pasar.",
        }


# ---------------------------------------------------------------------------
# Model hasil yang sudah dibersihkan
# ---------------------------------------------------------------------------
class ItemModel(BaseModel):
    nama: str
    tahun_mulai: int
    tahun_akhir: int
    segmen: str = "lainnya"


class ItemTipe(BaseModel):
    nama: str
    tahun_mulai: int
    tahun_akhir: int
    jenis_mesin: list[JenisMesin]
    transmisi: list[Transmisi]


class ReferensiHarga(BaseModel):
    harga_baru_otr: int
    harga_bekas_min: int
    harga_bekas_maks: int
    segmen: str
    keyakinan: float
    catatan: str = ""


@dataclass
class HasilLLM(Generic[T]):
    data: T
    dari_cache: bool
    penyedia: str


# ---------------------------------------------------------------------------
# Pembersih keluaran LLM (pertahanan terhadap halusinasi/format salah)
# ---------------------------------------------------------------------------
def _nama_valid(nilai: Any) -> str | None:
    if not isinstance(nilai, str):
        return None
    nilai = re.sub(r"\s+", " ", nilai).strip()
    if not nilai or len(nilai) > 60 or not re.match(POLA_TEKS_PILIHAN, nilai):
        return None
    return nilai


def _normalisasi_segmen(nilai: Any) -> str:
    teks = kunci_teks(nilai) if isinstance(nilai, str) else ""
    return teks if teks in SEGMEN_VALID else "lainnya"


def _rentang_tahun(item: dict[str, Any], tahun_sekarang: int) -> tuple[int, int] | None:
    try:
        mulai = max(int(item["tahun_mulai"]), TAHUN_MINIMUM)
        akhir = min(int(item.get("tahun_akhir") or tahun_sekarang), tahun_sekarang)
    except (KeyError, TypeError, ValueError):
        return None
    return (mulai, akhir) if mulai <= akhir else None


def bersihkan_merek(mentah: dict[str, Any]) -> list[str]:
    hasil: dict[str, str] = {}
    for item in mentah.get("merek") or []:
        nama = _nama_valid(item)
        if nama:
            hasil.setdefault(kunci_teks(nama), nama)
    if not hasil:
        raise ResponLLMTidakValid("LLM tidak mengembalikan daftar merek yang valid.")
    return sorted(hasil.values(), key=str.casefold)


def bersihkan_model(mentah: dict[str, Any], tahun_sekarang: int) -> list[dict[str, Any]]:
    hasil: dict[str, dict[str, Any]] = {}
    for item in mentah.get("model") or []:
        if not isinstance(item, dict) or not (nama := _nama_valid(item.get("nama"))):
            continue
        if not (rentang := _rentang_tahun(item, tahun_sekarang)):
            continue
        hasil.setdefault(kunci_teks(nama), {
            "nama": nama, "tahun_mulai": rentang[0], "tahun_akhir": rentang[1],
            "segmen": _normalisasi_segmen(item.get("segmen")),
        })
    return sorted(hasil.values(), key=lambda m: m["nama"].casefold())


def bersihkan_tipe(mentah: dict[str, Any], tahun_sekarang: int) -> list[dict[str, Any]]:
    hasil: dict[str, dict[str, Any]] = {}
    for item in mentah.get("tipe") or []:
        if not isinstance(item, dict) or not (nama := _nama_valid(item.get("nama"))):
            continue
        if not (rentang := _rentang_tahun(item, tahun_sekarang)):
            continue
        mesin = list(dict.fromkeys(m for m in map(normalisasi_jenis_mesin, item.get("jenis_mesin") or []) if m))
        trans = list(dict.fromkeys(t for t in map(normalisasi_transmisi, item.get("transmisi") or []) if t))
        if not mesin or not trans:
            continue
        hasil.setdefault(kunci_teks(nama), {
            "nama": nama, "tahun_mulai": rentang[0], "tahun_akhir": rentang[1],
            "jenis_mesin": [m.value for m in mesin], "transmisi": [t.value for t in trans],
        })
    return sorted(hasil.values(), key=lambda t: t["nama"].casefold())


def bersihkan_harga(mentah: dict[str, Any]) -> dict[str, Any]:
    try:
        baru = int(mentah["harga_baru_otr"])
        bawah = int(mentah["harga_bekas_min"])
        atas = int(mentah["harga_bekas_maks"])
        keyakinan = float(mentah.get("keyakinan", 0.5))
    except (KeyError, TypeError, ValueError) as exc:
        raise ResponLLMTidakValid("Referensi harga dari LLM tidak lengkap atau bukan angka.") from exc
    if bawah > atas:
        bawah, atas = atas, bawah
    for nilai in (baru, bawah, atas):
        if not HARGA_MINIMUM_WAJAR <= nilai <= HARGA_MAKSIMUM_WAJAR:
            raise ResponLLMTidakValid("Referensi harga dari LLM di luar rentang wajar.")
    catatan = mentah.get("catatan")
    return {
        "harga_baru_otr": baru,
        "harga_bekas_min": bawah,
        "harga_bekas_maks": atas,
        "segmen": _normalisasi_segmen(mentah.get("segmen")),
        "keyakinan": min(max(keyakinan, 0.0), 1.0),
        "catatan": catatan[:200] if isinstance(catatan, str) else "",
    }


# ---------------------------------------------------------------------------
# Layanan referensi (prompt + validasi + cache)
# ---------------------------------------------------------------------------
class LayananReferensiLLM:
    def __init__(
        self,
        klien: KlienLLM,
        cache: Cache,
        *,
        ttl_katalog_detik: int,
        ttl_harga_detik: int,
        tahun_sekarang: Callable[[], int],
    ) -> None:
        self._klien = klien
        self._cache = cache
        self._ttl_katalog = ttl_katalog_detik
        self._ttl_harga = ttl_harga_detik
        self._tahun_sekarang = tahun_sekarang
        self._kunci_proses: dict[str, asyncio.Lock] = {}

    @property
    def penyedia(self) -> str:
        return self._klien.nama

    async def daftar_merek(self) -> HasilLLM[list[str]]:
        tahun = self._tahun_sekarang()
        data, cache = await self._minta(
            TugasLLM.DAFTAR_MEREK, {"tahun_acuan": tahun}, _prompt_merek(tahun),
            self._ttl_katalog, bersihkan_merek,
        )
        return HasilLLM(list(data), cache, self.penyedia)

    async def daftar_model(self, merek: str) -> HasilLLM[list[ItemModel]]:
        tahun = self._tahun_sekarang()
        data, cache = await self._minta(
            TugasLLM.DAFTAR_MODEL, {"merek": merek, "tahun_acuan": tahun}, _prompt_model(merek, tahun),
            self._ttl_katalog, lambda m: bersihkan_model(m, tahun),
        )
        return HasilLLM([ItemModel(**d) for d in data], cache, self.penyedia)

    async def daftar_tipe(self, merek: str, model: str) -> HasilLLM[list[ItemTipe]]:
        tahun = self._tahun_sekarang()
        data, cache = await self._minta(
            TugasLLM.DAFTAR_TIPE, {"merek": merek, "model": model, "tahun_acuan": tahun},
            _prompt_tipe(merek, model), self._ttl_katalog, lambda m: bersihkan_tipe(m, tahun),
        )
        return HasilLLM([ItemTipe(**d) for d in data], cache, self.penyedia)

    async def referensi_harga(self, kendaraan: dict[str, Any]) -> HasilLLM[ReferensiHarga]:
        """`kendaraan` WAJIB berisi nilai kanonik yang sudah divalidasi terhadap katalog."""
        tahun = self._tahun_sekarang()
        parameter = {**kendaraan, "tahun_acuan": tahun}
        data, cache = await self._minta(
            TugasLLM.REFERENSI_HARGA, parameter, _prompt_harga(kendaraan, tahun),
            self._ttl_harga, bersihkan_harga,
        )
        try:
            return HasilLLM(ReferensiHarga(**data), cache, self.penyedia)
        except ValidationError as exc:  # pragma: no cover - sudah dijaga bersihkan_harga
            raise ResponLLMTidakValid("Referensi harga dari LLM tidak sesuai skema.") from exc

    async def _minta(
        self,
        tugas: TugasLLM,
        parameter: dict[str, Any],
        prompt_pengguna: str,
        ttl: int,
        pembersih: Callable[[dict[str, Any]], Any],
    ) -> tuple[Any, bool]:
        kunci = buat_kunci_cache(VERSI_PROMPT, self._klien.nama, tugas.value,
                                 {k: kunci_teks(str(v)) for k, v in parameter.items()})
        tersimpan = await self._cache.ambil(kunci)
        if tersimpan is not None:
            return tersimpan, True

        # Single-flight: permintaan identik yang bersamaan hanya memicu satu panggilan LLM.
        kunci_lock = self._kunci_proses.setdefault(kunci, asyncio.Lock())
        async with kunci_lock:
            tersimpan = await self._cache.ambil(kunci)
            if tersimpan is not None:
                return tersimpan, True
            mentah = await self._klien.minta_json(
                PermintaanLLM(tugas=tugas, parameter=parameter, prompt_sistem=PROMPT_SISTEM,
                              prompt_pengguna=prompt_pengguna)
            )
            bersih = pembersih(mentah if isinstance(mentah, dict) else {})
            # Hasil kosong tidak di-cache agar kegagalan sesaat tidak "membeku" selama TTL.
            if bersih:
                await self._cache.simpan(kunci, bersih, ttl)
        self._kunci_proses.pop(kunci, None)
        return bersih, False
