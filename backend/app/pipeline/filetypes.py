"""File-type detection by magic bytes (never trust the extension or client MIME type alone)."""

import zipfile
from dataclasses import dataclass
from pathlib import Path

from app.models import FileType

ALLOWED_EXTENSIONS = {
    ".pdf": FileType.pdf,
    ".png": FileType.image,
    ".jpg": FileType.image,
    ".jpeg": FileType.image,
    ".tif": FileType.image,
    ".tiff": FileType.image,
    ".xlsx": FileType.xlsx,
    ".xls": FileType.xls,
    ".csv": FileType.csv,
}

MIME_BY_KIND = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "tiff": "image/tiff",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "csv": "text/csv",
}


class UnsupportedFileError(ValueError):
    pass


@dataclass(frozen=True)
class DetectedType:
    file_type: FileType
    kind: str  # pdf | png | jpeg | tiff | xlsx | xls | csv
    mime_type: str


def _sniff(head: bytes, path: Path | None) -> str | None:
    if head.startswith(b"%PDF-") or b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "xls"  # OLE2 compound file (legacy Excel)
    if head.startswith(b"PK\x03\x04") and path is not None:
        try:
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
            if any(n.startswith("xl/") for n in names):
                return "xlsx"
        except zipfile.BadZipFile:
            return None
        return None
    if head and b"\x00" not in head[:4096]:
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                head[:4096].decode(enc)
                return "csv"
            except UnicodeDecodeError:
                continue
    return None


def detect_file_type(path: Path, filename: str) -> DetectedType:
    """Detect and cross-check a file's type. Raises UnsupportedFileError on mismatch/unknown."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise UnsupportedFileError(
            f"Unsupported file extension '{ext or '(none)'}'. Allowed: "
            + ", ".join(sorted(ALLOWED_EXTENSIONS))
        )
    with open(path, "rb") as fh:
        head = fh.read(8192)
    if not head:
        raise UnsupportedFileError("File is empty")

    kind = _sniff(head, path)
    expected = ALLOWED_EXTENSIONS[ext]
    if kind is None:
        # A truncated/corrupted PDF or image whose signature is gone: accept by extension only if
        # it is a binary format we'd otherwise fail on later — reject early with a clear message.
        raise UnsupportedFileError(f"File content does not match a supported {expected.value} format")

    kind_type = {
        "pdf": FileType.pdf, "png": FileType.image, "jpeg": FileType.image, "tiff": FileType.image,
        "xlsx": FileType.xlsx, "xls": FileType.xls, "csv": FileType.csv,
    }[kind]
    if kind_type != expected:
        raise UnsupportedFileError(
            f"File content looks like {kind.upper()} but the extension is '{ext}'"
        )
    return DetectedType(file_type=kind_type, kind=kind, mime_type=MIME_BY_KIND[kind])
