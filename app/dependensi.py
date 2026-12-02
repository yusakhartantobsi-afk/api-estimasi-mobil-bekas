"""Dependency FastAPI untuk mengambil layanan dari `app.state` (memudahkan penggantian saat tes)."""

from fastapi import Request

from app.layanan.estimasi import LayananEstimasi
from app.layanan.katalog import LayananKatalog


def ambil_katalog(request: Request) -> LayananKatalog:
    return request.app.state.layanan_katalog


def ambil_estimasi(request: Request) -> LayananEstimasi:
    return request.app.state.layanan_estimasi
