"""Media ingestion pipelines. Expensive processing (OCR / vision) is opt-in via ENABLE_OCR / ENABLE_VISION.
Audio/video content requires a supplied transcript; only technical metadata is extracted locally."""
import csv
import io
import wave

from ..config import get_settings

MAX_BYTES = 25 * 1024 * 1024


class UnsupportedMedia(Exception):
    pass


def detect_kind(filename: str, media_type: str) -> str:
    name = filename.lower()
    if name.endswith(".pdf") or media_type == "application/pdf":
        return "pdf"
    if name.endswith((".csv", ".tsv", ".xlsx", ".xlsm")):
        return "table"
    if media_type.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        return "image"
    if media_type.startswith("audio/") or name.endswith((".wav", ".mp3", ".m4a", ".flac")):
        return "audio"
    if media_type.startswith("video/") or name.endswith((".mp4", ".mov", ".mkv", ".webm")):
        return "video"
    if media_type.startswith("text/") or name.endswith((".txt", ".md", ".json", ".log", ".vtt", ".srt")):
        return "text"
    raise UnsupportedMedia(f"unsupported file type: {filename} ({media_type})")


def _png_jpeg_size(data: bytes) -> tuple[int, int] | None:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    return None


def process(filename: str, media_type: str, data: bytes, transcript: str | None = None) -> dict:
    """Returns {kind, text, meta}. `text` is what gets chunked/indexed with source citations."""
    if len(data) > MAX_BYTES:
        raise UnsupportedMedia("file exceeds the 25 MB limit")
    kind, meta, text = detect_kind(filename, media_type), {"filename": filename, "bytes": len(data)}, ""
    s = get_settings()
    if kind == "text":
        text = data.decode("utf-8", errors="replace")
    elif kind == "pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text() or "") for p in reader.pages]
        text, meta["pages"] = "\n\n".join(f"[page {i + 1}] {t}" for i, t in enumerate(pages) if t.strip()), len(pages)
        if not text.strip():
            meta["warning"] = "no extractable text (scanned PDF?); enable OCR" + ("" if s.enable_ocr else " (ENABLE_OCR is off)")
    elif kind == "table":
        if filename.lower().endswith((".xlsx", ".xlsm")):
            from openpyxl import load_workbook

            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            ws = wb.worksheets[0]
            out = io.StringIO()
            writer = csv.writer(out)
            for row in ws.iter_rows(values_only=True):
                writer.writerow(["" if v is None else v for v in row])
            text, meta["sheets"] = out.getvalue(), wb.sheetnames
        else:
            text = data.decode("utf-8", errors="replace")
        meta["rows"] = max(0, text.count("\n"))
    elif kind == "image":
        size = _png_jpeg_size(data)
        meta.update({"width": size[0], "height": size[1]} if size else {})
        text = transcript or ""
        if not text and s.enable_ocr:
            try:
                import pytesseract  # type: ignore
                from PIL import Image  # type: ignore

                text = pytesseract.image_to_string(Image.open(io.BytesIO(data)))
                meta["ocr"] = True
            except ImportError:
                meta["warning"] = "OCR requested but pytesseract/Pillow are not installed"
        elif not text:
            meta["warning"] = "image stored with metadata only; provide a caption/transcript or enable OCR/vision"
        meta["vision_enabled"] = s.enable_vision
    elif kind == "audio":
        if filename.lower().endswith(".wav"):
            try:
                with wave.open(io.BytesIO(data)) as w:
                    meta.update({"duration_s": round(w.getnframes() / w.getframerate(), 2), "channels": w.getnchannels(), "sample_rate": w.getframerate()})
            except wave.Error:
                meta["warning"] = "unreadable WAV header"
        text = transcript or ""
        if not text:
            meta["warning"] = "no transcript provided; speech-to-text is not run locally"
    elif kind == "video":
        text = transcript or ""
        meta["warning"] = "video content is not decoded locally" + ("" if text else "; no transcript provided")
    return {"kind": kind, "text": text, "meta": meta}
