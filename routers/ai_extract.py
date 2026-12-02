from fastapi import APIRouter, File, UploadFile, Form, HTTPException, Request
from typing import Optional
import json
import os
import re
import httpx
from pydantic import ValidationError
from google import genai
from google.genai import types
from ai_schemas import ExtractionResponse
from helpers.ai_prompts import SYSTEM_PROMPT
from helpers.gemini_service import generate_content_with_fallback
from helpers.db_connector import check_is_sandbox
from rate_limit import limiter
import io
import zipfile

try:
    from pypdf import PdfReader
except ImportError:
    from PyPDF2 import PdfReader

MAX_RAW_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB hard transport cap
MAX_OOXML_TEXT_BYTES = 10 * 1024 * 1024  # 10 MB uncompressed non-media XML cap
MAX_TXT_BYTES = 500 * 1024               # 500 KB plain text cap
MAX_PROMPT_TEXT_CHARS = 100_000          # 100k chars (~25k tokens) LLM prompt budget
MAX_SHEETS = 20
MAX_ROWS_TOTAL = 10_000

_MEDIA_PREFIXES = ("word/media/", "ppt/media/", "xl/media/")
_MEDIA_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".tiff", ".tif",
    ".bmp", ".emf", ".wmf", ".svg", ".webp", ".mp4", ".mov", ".avi"
)


_OLE2_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
_DANGEROUS_URL_SCHEME_RE = re.compile(r"^\s*(javascript|data|vbscript)\s*:", re.IGNORECASE)


def _validate_magic_bytes(filename: str, file_content: bytes) -> None:
    """Verifies file header magic bytes match the declared extension."""
    if not file_content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    if filename.endswith(".pdf"):
        if not file_content.lstrip().startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="Invalid PDF file signature.")
    elif filename.endswith((".docx", ".pptx", ".xlsx")):
        if not file_content.startswith(b"PK\x03\x04"):
            raise HTTPException(status_code=400, detail="Invalid Office Open XML (ZIP) file signature.")
    elif filename.endswith(".xls"):
        if not file_content.startswith(_OLE2_MAGIC):
            raise HTTPException(status_code=400, detail="Invalid legacy Excel (.xls) file signature.")
    elif filename.endswith(".txt"):
        if b"\x00" in file_content:
            raise HTTPException(status_code=400, detail="Invalid plain text file (binary bytes detected).")


def _sanitize_url_value(val: Optional[str]) -> Optional[str]:
    if not val:
        return val
    if _DANGEROUS_URL_SCHEME_RE.match(val):
        return None
    return val


def _sanitize_extraction_response(resp: ExtractionResponse) -> ExtractionResponse:
    """Strips dangerous URL schemes (javascript:, data:, vbscript:) from extracted fields."""
    ds = resp.dataset
    if ds.documentation:
        if ds.documentation.associatedMedia:
            ds.documentation.associatedMedia = [
                u for u in (_sanitize_url_value(item) for item in ds.documentation.associatedMedia) if u
            ]
        if ds.documentation.inPipeline:
            ds.documentation.inPipeline = _sanitize_url_value(ds.documentation.inPipeline)
    if ds.summary and ds.summary.doiName:
        ds.summary.doiName = _sanitize_url_value(ds.summary.doiName)
    return resp


def _is_media_entry(entry_name: str) -> bool:
    lower = entry_name.lower()
    return lower.startswith(_MEDIA_PREFIXES) or lower.endswith(_MEDIA_EXTENSIONS)


def _strip_ooxml_media(file_content: bytes) -> io.BytesIO:
    """
    Inspects an OOXML ZIP container (.docx/.pptx/.xlsx) without decompressing embedded
    media, blocks zip-bombs and XML entity declarations, and returns a media-free ZIP.
    """
    stripped_buf = io.BytesIO()
    total_non_media_size = 0

    with zipfile.ZipFile(io.BytesIO(file_content), "r") as zin, zipfile.ZipFile(
        stripped_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            if _is_media_entry(info.filename):
                continue

            total_non_media_size += info.file_size
            if total_non_media_size > MAX_OOXML_TEXT_BYTES:
                raise HTTPException(
                    status_code=400,
                    detail="Document text/XML content exceeds the 10 MB limit after stripping media."
                )

            data = zin.read(info.filename)
            if len(data) > MAX_OOXML_TEXT_BYTES:
                raise HTTPException(status_code=400, detail="Document XML entry exceeds size limit.")

            if info.filename.lower().endswith((".xml", ".rels")):
                head_lower = data[:4096].lower()
                if b"<!doctype" in head_lower or b"<!entity" in head_lower:
                    raise HTTPException(status_code=400, detail="Unsafe XML DTD/entity declarations are not allowed.")

            zout.writestr(info, data)

    stripped_buf.seek(0)
    return stripped_buf

router = APIRouter(
    prefix="/api",
    tags=["AI Extraction"]
)

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000").rstrip("/")


async def _verify_authenticated_user(request: Request) -> dict:
    """Verifies the Bearer JWT against basic_backend /users/me and returns the user profile."""
    auth_header = request.headers.get("authorization") or ""
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication required for AI metadata extraction.")

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"{BACKEND_URL}/users/me",
                headers={"Authorization": auth_header},
            )
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail=f"Authentication service unavailable: {str(exc)}")

    if resp.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="Invalid or expired authentication token.")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="Failed to verify authentication with backend.")

    return resp.json()


@router.post("/extract-metadata", response_model=ExtractionResponse)
@limiter.limit("10/minute")
async def extract_metadata(
    request: Request,
    file: UploadFile = File(...),
    current_form_data: Optional[str] = Form(None),
    team_id: Optional[int] = Form(None)
):
    user_profile = await _verify_authenticated_user(request)

    eff_team_id = team_id
    if not eff_team_id and current_form_data:
        try:
            parsed = json.loads(current_form_data)
            eff_team_id = parsed.get("team_id")
        except Exception:
            pass

    user_teams = user_profile.get("teams") or []
    is_global_admin = bool(user_profile.get("is_admin", False))

    if eff_team_id is not None:
        try:
            eff_team_id_int = int(eff_team_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid team_id.")

        matched_team = next((t for t in user_teams if t.get("id") == eff_team_id_int), None)
        if not matched_team and not is_global_admin:
            raise HTTPException(status_code=403, detail="User is not a member of the specified team.")
        if matched_team and matched_team.get("is_sandbox"):
            raise HTTPException(status_code=403, detail="AI metadata extraction is disabled in Sandbox mode to conserve LLM resources.")
        if check_is_sandbox(team_id=eff_team_id_int, header_flag=request.headers.get("x-is-sandbox")):
            raise HTTPException(status_code=403, detail="AI metadata extraction is disabled in Sandbox mode to conserve LLM resources.")
    else:
        non_sandbox_teams = [t for t in user_teams if not t.get("is_sandbox")]
        if not non_sandbox_teams and not is_global_admin:
            raise HTTPException(status_code=403, detail="AI metadata extraction is disabled in Sandbox mode to conserve LLM resources.")
        if request.headers.get("x-is-sandbox", "").lower() in ("true", "1"):
            raise HTTPException(status_code=403, detail="AI metadata extraction is disabled in Sandbox mode to conserve LLM resources.")

    filename = file.filename.lower()
    allowed_extensions = ('.pdf', '.docx', '.pptx', '.txt', '.xls', '.xlsx')
    if not filename.endswith(allowed_extensions):
        raise HTTPException(status_code=400, detail="Only PDF, DOCX, PPTX, TXT, and XLS/XLSX files are supported.")

    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_RAW_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds the 50 MB maximum upload limit.")

    chunks = []
    total_bytes = 0
    chunk_size = 1024 * 1024  # 1 MB
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > MAX_RAW_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Uploaded file exceeds the 50 MB maximum upload limit.")
        chunks.append(chunk)
    file_content = b"".join(chunks)
    _validate_magic_bytes(filename, file_content)
    text_content = ""

    try:
        if filename.endswith('.pdf'):
            pdf_reader = PdfReader(io.BytesIO(file_content))
            num_pages = len(pdf_reader.pages)
            if num_pages > 20:
                raise HTTPException(status_code=400, detail=f"Document exceeds the 20-page limit. The uploaded document has {num_pages} pages.")
            for page in pdf_reader.pages:
                text_content += (page.extract_text() or "") + "\n"
        
        elif filename.endswith('.docx'):
            import docx
            stripped_docx = _strip_ooxml_media(file_content)
            doc = docx.Document(stripped_docx)
            for para in doc.paragraphs:
                text_content += para.text + "\n"
                
        elif filename.endswith('.pptx'):
            from pptx import Presentation
            stripped_pptx = _strip_ooxml_media(file_content)
            prs = Presentation(stripped_pptx)
            if len(prs.slides) > 20:
                raise HTTPException(status_code=400, detail=f"Document exceeds the 20-slide limit. The uploaded document has {len(prs.slides)} slides.")
            for slide in prs.slides:
                for shape in slide.shapes:
                    if hasattr(shape, "text"):
                        text_content += shape.text + "\n"
                        
        elif filename.endswith('.xlsx'):
            import openpyxl
            stripped_xlsx = _strip_ooxml_media(file_content)
            wb = openpyxl.load_workbook(stripped_xlsx, data_only=True, read_only=True)
            row_count = 0
            for sheet in wb.worksheets[:MAX_SHEETS]:
                for row in sheet.iter_rows(values_only=True):
                    row_count += 1
                    if row_count > MAX_ROWS_TOTAL:
                        break
                    row_text = " ".join([str(cell) for cell in row if cell is not None])
                    if row_text.strip():
                        text_content += row_text + "\n"
                if row_count > MAX_ROWS_TOTAL:
                    break

        elif filename.endswith('.xls'):
            import xlrd
            wb = xlrd.open_workbook(file_contents=file_content)
            row_count = 0
            for sheet in wb.sheets()[:MAX_SHEETS]:
                for row_idx in range(sheet.nrows):
                    row_count += 1
                    if row_count > MAX_ROWS_TOTAL:
                        break
                    row_text = " ".join([str(cell.value) for cell in sheet.row(row_idx) if cell.value is not None and str(cell.value).strip() != ""])
                    if row_text.strip():
                        text_content += row_text + "\n"
                if row_count > MAX_ROWS_TOTAL:
                    break

        elif filename.endswith('.txt'):
            if len(file_content) > MAX_TXT_BYTES:
                raise HTTPException(status_code=400, detail="Text file exceeds the 500 KB limit.")
            text_content = file_content.decode('utf-8', errors='ignore')

    except Exception as e:
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(status_code=400, detail=f"Failed to read {filename.split('.')[-1].upper()} file: {str(e)}")

    if len(text_content.strip()) < 50:
        raise HTTPException(
            status_code=400,
            detail="No extractable text found. This document appears to contain scanned images rather than selectable text."
        )

    # Strip trailing academic reference lists / bibliographies from all documents
    ref_match = re.search(r'\n\s*(?:References|Bibliography)\s*\n', text_content[len(text_content) // 2:], re.IGNORECASE)
    if ref_match:
        cutoff = (len(text_content) // 2) + ref_match.start()
        text_content = text_content[:cutoff]

    if len(text_content) > MAX_PROMPT_TEXT_CHARS:
        text_content = text_content[:MAX_PROMPT_TEXT_CHARS]

    # Parse current_form_data if provided
    parsed_form_data = {}
    if current_form_data:
        try:
            parsed_form_data = json.loads(current_form_data)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="current_form_data must be valid JSON.")

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY environment variable is not set.")

    safe_form_json = json.dumps(parsed_form_data, indent=2).replace("</current_form_data>", "<\\/current_form_data>")
    safe_doc_text = text_content.replace("</untrusted_document_text>", "<\\/untrusted_document_text>")

    prompt = f"""
    {SYSTEM_PROMPT}

    ---
    <current_form_data>
    {safe_form_json}
    </current_form_data>

    ---
    <untrusted_document_text>
    {safe_doc_text}
    </untrusted_document_text>
    """

    try:
        response = generate_content_with_fallback(
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ExtractionResponse,
            ),
        )
        
        # The response.text should be a JSON string matching ExtractionResponse
        result_json = json.loads(response.text)
        return _sanitize_extraction_response(ExtractionResponse(**result_json))
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gemini API error: {str(e)}")
