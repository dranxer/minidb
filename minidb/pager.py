"""
Paged file storage.

The database file is a flat array of fixed-size pages. Everything above this layer
(the B+tree, the catalog) thinks in page numbers, never in byte offsets. Page 0 is
reserved for the header, which records the page count and the root page of the catalog.
"""
from __future__ import annotations

import os
import struct

PAGE_SIZE = 4096
MAGIC = b"MINIDB01"
HEADER_FMT = "<8sII"  # magic, num_pages, catalog_root
HEADER_SIZE = struct.calcsize(HEADER_FMT)


class Pager:
    def __init__(self, path: str):
        self.path = path
        new = not os.path.exists(path) or os.path.getsize(path) == 0
        # r+b keeps us in binary random-access mode; create the file first if needed.
        if new:
            open(path, "wb").close()
        self.f = open(path, "r+b")
        if new:
            self.num_pages = 1          # page 0 = header
            self.catalog_root = 0       # 0 == "no catalog yet"
            self._write_header()
        else:
            self._read_header()

    # ---------------- header ----------------
    def _read_header(self):
        self.f.seek(0)
        raw = self.f.read(HEADER_SIZE)
        magic, num_pages, catalog_root = struct.unpack(HEADER_FMT, raw)
        if magic != MAGIC:
            raise ValueError(f"{self.path} is not a minidb file")
        self.num_pages = num_pages
        self.catalog_root = catalog_root

    def _write_header(self):
        page = bytearray(PAGE_SIZE)
        page[:HEADER_SIZE] = struct.pack(
            HEADER_FMT, MAGIC, self.num_pages, self.catalog_root
        )
        self.f.seek(0)
        self.f.write(page)

    def set_catalog_root(self, pno: int):
        self.catalog_root = pno
        self._write_header()

    # ---------------- pages ----------------
    def read_page(self, pno: int) -> bytearray:
        if pno >= self.num_pages:
            raise IndexError(f"page {pno} out of range ({self.num_pages} pages)")
        self.f.seek(pno * PAGE_SIZE)
        data = self.f.read(PAGE_SIZE)
        if len(data) < PAGE_SIZE:  # file was truncated (e.g. crash) -> zero-fill
            data = data + b"\x00" * (PAGE_SIZE - len(data))
        return bytearray(data)

    def write_page(self, pno: int, data: bytes):
        if len(data) != PAGE_SIZE:
            raise ValueError("page writes must be exactly PAGE_SIZE")
        self.f.seek(pno * PAGE_SIZE)
        self.f.write(data)

    def allocate_page(self) -> int:
        pno = self.num_pages
        self.num_pages += 1
        self.write_page(pno, bytes(PAGE_SIZE))
        self._write_header()
        return pno

    def flush(self):
        self.f.flush()
        os.fsync(self.f.fileno())

    def close(self):
        try:
            self.flush()
        finally:
            self.f.close()
