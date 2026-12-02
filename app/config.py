"""Konfigurasi aplikasi yang dibaca dari variabel lingkungan atau file `.env`."""

from __future__ import annotations

from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Pengaturan(BaseSettings):
    """Seluruh konfigurasi runtime. Nama variabel lingkungan = nama field (tidak peka huruf besar)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    nama_aplikasi: str = "API Estimasi Harga Mobil Bekas Indonesia"
    versi_api: str = "1.0.0"

    # --- Penyedia LLM -------------------------------------------------------
    # otomatis : pakai OpenAI bila OPENAI_API_KEY terisi, selain itu pakai data statis.
    # openai   : wajib OpenAI (aplikasi gagal start bila kunci kosong).
    # statis   : selalu pakai katalog contoh lokal (pengembangan/offline).
    penyedia_llm: Literal["otomatis", "openai", "statis"] = "otomatis"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str | None = None  # isi untuk gateway/proxy yang kompatibel OpenAI
    llm_timeout_detik: float = 30.0
    llm_maks_percobaan_ulang: int = 2

    # --- Cache --------------------------------------------------------------
    cache_ttl_katalog_detik: int = 7 * 24 * 3600  # data dropdown relatif stabil
    cache_ttl_harga_detik: int = 24 * 3600  # referensi harga diperbarui harian
    cache_maks_entri: int = 5000

    def kunci_openai(self) -> str | None:
        if self.openai_api_key is None:
            return None
        nilai = self.openai_api_key.get_secret_value().strip()
        return nilai or None
