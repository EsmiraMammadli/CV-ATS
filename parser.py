import io
import os

import pdfplumber
from docx import Document

ALLOWED_EXT = {".pdf", ".docx", ".png", ".jpg", ".jpeg", ".tiff", ".bmp"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tiff", ".bmp"}
MIN_TEXT_LEN = 100  # bütün sənəddə bundan azdırsa, skan olunmuş sayırıq və OCR-a keçirik


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


# Oxunan maksimum səhifə sayı (əvvəl 15 idi, qalanı səssizcə atılırdı). Aşılarsa "truncated" bayrağı qaldırılır.
MAX_PDF_PAGES = _env_int("PDF_MAX_PAGES", 40)
# Bir PDF-də OCR-a göndərilən maksimum səhifə sayı (Azure həm xərc, həm sürət üçün)
MAX_OCR_PAGES = _env_int("PDF_OCR_MAX_PAGES", 20)
PAGE_MIN_CHARS = 40       # səhifədə bundan az mətn varsa, səhifə skandır
PAGE_IMAGE_CHARS = 200    # az mətn + səhifənin çoxunu şəkil tutursa, yenə skan sayılır
_OCR_MAX_CONSECUTIVE_FAILS = 3

_SIGNATURES = {
    ".pdf": (b"%PDF",),
    ".docx": (b"PK\x03\x04",),
    ".png": (b"\x89PNG",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".tiff": (b"II*\x00", b"MM\x00*"),
    ".bmp": (b"BM",),
}


def signature_ok(ext: str, data: bytes) -> bool:
    """Faylın daxili başlığı uzantıya uyğundurmu (adı dəyişdirilmiş .exe və s. keçməsin)."""
    return any(data.startswith(sig) for sig in _SIGNATURES.get(ext, ()))


def _azure_ocr(data: bytes) -> str:
    from azure.ai.documentintelligence import DocumentIntelligenceClient
    from azure.core.credentials import AzureKeyCredential

    import staging_budget
    staging_budget.reserve("azure", "prebuilt-read")
    options = {"retry_total": 0} if staging_budget.active() else {}
    pages = {"pages": "1"} if staging_budget.active() else {}
    client = DocumentIntelligenceClient(
        **options,
        endpoint=os.environ["AZURE_DI_ENDPOINT"],
        credential=AzureKeyCredential(os.environ["AZURE_DI_KEY"]),
    )
    poller = client.begin_analyze_document(
        "prebuilt-read", body=data, content_type="application/octet-stream", **pages
    )
    result = poller.result()
    try:
        import ai_usage
        ai_usage.record_usage("azure", "prebuilt-read", "document_ocr", units=len(getattr(result, "pages", []) or []) or 1, unit_type="pages")
    except Exception:
        pass
    return result.content or ""


def _single_page_pdf(data: bytes, index: int) -> bytes:
    """PDF-in yalnız bir səhifəsini ayrıca PDF kimi qaytarır (Azure pulsuz səviyyəsi sənədin ilk 2 səhifəsini oxuyur,
    səhifə-səhifə göndərəndə hər səhifə oxunur)."""
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter()
    w.add_page(PdfReader(io.BytesIO(data)).pages[index])
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _page_is_scanned(page, text: str) -> bool:
    """Səhifənin mətn qatı yoxdur və ya çox zəifdir (skan, foto)."""
    n = len(text.strip())
    if n < PAGE_MIN_CHARS:
        return True
    if n < PAGE_IMAGE_CHARS:
        try:
            area = sum(
                max(0.0, (im["x1"] - im["x0"])) * max(0.0, (im["bottom"] - im["top"])) for im in (page.images or [])
            )
            return bool(page.width and page.height and area / (page.width * page.height) > 0.5)
        except Exception:  # noqa: BLE001
            return False
    return False


def _pdf_extract(data: bytes) -> tuple[str, dict]:
    """PDF-dən mətn. Mətn qatı olan səhifələr birbaşa oxunur, skan səhifələr (qarışıq PDF-lər də) tək-tək OCR olunur."""
    texts: list[str] = []
    scanned: list[int] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        total = len(pdf.pages)
        limit = min(total, MAX_PDF_PAGES)
        for i in range(limit):
            page = pdf.pages[i]
            t = page.extract_text() or ""
            texts.append(t)
            if _page_is_scanned(page, t):
                scanned.append(i)
            flush = getattr(page, "flush_cache", None)
            if flush:
                flush()
    info = {
        "pages": total, "read_pages": limit, "truncated": total > limit,
        "ocr_pages": [], "ocr_failed_pages": [], "ocr_skipped_pages": [],
    }
    if len("".join(texts).strip()) < MIN_TEXT_LEN:
        scanned = list(range(limit))  # bütün sənəd praktiki olaraq boşdur: hamısı OCR-a

    first_err, fails = None, 0
    for n, i in enumerate(scanned):
        if n >= MAX_OCR_PAGES:
            info["ocr_skipped_pages"] = [x + 1 for x in scanned[n:]]
            break
        if fails >= _OCR_MAX_CONSECUTIVE_FAILS:
            info["ocr_failed_pages"].extend(x + 1 for x in scanned[n:])
            break
        try:
            ocr = (_azure_ocr(_single_page_pdf(data, i)) or "").strip()
        except Exception as e:  # noqa: BLE001
            first_err = first_err or e
            fails += 1
            info["ocr_failed_pages"].append(i + 1)
            continue
        fails = 0
        if len(ocr) > len(texts[i].strip()):
            texts[i] = ocr
        info["ocr_pages"].append(i + 1)

    text = "\n".join(texts).strip()
    if first_err is not None and len(text) < MIN_TEXT_LEN:
        raise first_err  # OCR lazım idi və alınmadı (məs. Azure açarı yoxdur): səbəb xəta mesajında görünsün
    return text, info


DOCX_MAX_EXPANDED = _env_int("DOCX_MAX_EXPANDED_MB", 60) * 1024 * 1024   # açılmış DOCX daxili faylların cəmi
DOCX_MAX_RATIO = _env_int("DOCX_MAX_RATIO", 200)                          # sıxılma əmsalı (zip bomb əlaməti)


def _docx_guard(data: bytes) -> None:
    """DOCX əslində ZIP-dir: açılanda yüzlərlə MB olan ("zip bomb") faylı oxumadan rədd edir.
    zipfile hər üzvü başlıqda yazılan ölçü qədər oxuyur, ona görə ölçülərin cəmi etibarlı yuxarı həddir."""
    import zipfile
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except zipfile.BadZipFile as exc:
        raise ValueError("DOCX faylı zədəlidir") from exc
    if len(infos) > 2000:
        raise ValueError("DOCX faylında həddindən çox daxili fayl var")
    total = sum(i.file_size for i in infos)
    packed = max(1, sum(i.compress_size for i in infos))
    if total > DOCX_MAX_EXPANDED or (total > 10 * 1024 * 1024 and total / packed > DOCX_MAX_RATIO):
        raise ValueError("DOCX faylı açılanda həddindən böyükdür (təhlükəli fayl ola bilər)")


def _docx_text(data: bytes) -> str:
    _docx_guard(data)
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    # başlıq/altlıqda (header/footer) tez-tez əlaqə məlumatı olur
    for section in doc.sections:
        for p in section.header.paragraphs:
            parts.append(p.text)
    return "\n".join(parts)


def extract_text_ex(filename: str, data: bytes) -> tuple[str, dict]:
    """(mətn, məlumat). Məlumatda: səhifə sayı, oxunan səhifələr, OCR olunan/olunmayan səhifələr, kəsilib-kəsilmədiyi."""
    ext = os.path.splitext(filename)[1].lower()
    if ext in IMAGE_EXT:
        return _azure_ocr(data).strip(), {"pages": 1, "ocr_pages": [1]}
    if ext == ".pdf":
        return _pdf_extract(data)
    if ext == ".docx":
        return _docx_text(data).strip(), {}
    raise ValueError(f"Dəstəklənməyən format: {ext}")


def extract_text_local(filename: str, data: bytes) -> str:
    """Yalnız lokal mətn çıxarışı: xarici OCR çağırılmır (razılıq olmadan da təhlükəsizdir).
    DOCX və mətn qatı olan PDF oxunur; şəkil və skan səhifələr boş qalır."""
    ext = os.path.splitext(filename)[1].lower()
    try:
        if ext == ".docx":
            return _docx_text(data).strip()
        if ext == ".pdf":
            out = []
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                for page in pdf.pages[:MAX_PDF_PAGES]:
                    out.append(page.extract_text() or "")
            return "\n".join(out).strip()
    except Exception:  # noqa: BLE001  (zədəli fayl: əlaqə məlumatı sadəcə boş qalır)
        return ""
    return ""


def extract_text(filename: str, data: bytes) -> str:
    return extract_text_ex(filename, data)[0]
