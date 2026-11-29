import concurrent.futures
import io
import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
import anthropic
from anthropic import RateLimitError as AnthropicRateLimitError
import openai
from openai import RateLimitError as OpenAIRateLimitError

from app.services.llm_prompts import (
    ANTHROPIC_MODEL,
    OPENAI_MODEL,
    excel_catalogue_enrichment_prompt,
    excel_category_metadata_prompt,
    excel_table_structure_prompt,
)

_log = logging.getLogger(__name__)

# Working response_format level cache (schema → json_object → none), TTL'd so a
# cached "none" does not disable schema until process restart.
_FORMAT_CACHE_LOCK = threading.Lock()
_FORMAT_CACHE: Dict[Tuple[str, str], Tuple[str, float]] = {}
_FORMAT_CACHE_TTL_SEC = 20 * 60
_MIN_CALL_BUDGET_SEC = 8.0
_MAX_HTTP_TIMEOUT_SEC = 180.0
_FORMAT_LEVELS = ("json_schema", "json_object", "none")


def _format_cache_key(base_url: Optional[str], model: str) -> Tuple[str, str]:
    return ((base_url or "").rstrip("/"), (model or "").strip())


def get_cached_format_level(base_url: Optional[str], model: str) -> Optional[str]:
    key = _format_cache_key(base_url, model)
    now = time.monotonic()
    with _FORMAT_CACHE_LOCK:
        entry = _FORMAT_CACHE.get(key)
        if not entry:
            return None
        level, expires = entry
        if expires <= now:
            _FORMAT_CACHE.pop(key, None)
            return None
        return level


def set_cached_format_level(base_url: Optional[str], model: str, level: str) -> None:
    if level not in _FORMAT_LEVELS:
        return
    key = _format_cache_key(base_url, model)
    with _FORMAT_CACHE_LOCK:
        _FORMAT_CACHE[key] = (level, time.monotonic() + _FORMAT_CACHE_TTL_SEC)


def clear_format_level_cache() -> None:
    """Test helper — wipe the module-level format cache."""
    with _FORMAT_CACHE_LOCK:
        _FORMAT_CACHE.clear()


def ollama_keep_alive() -> Optional[str]:
    """DHARA_OLLAMA_KEEP_ALIVE — e.g. ``30m``. Empty/unset → no extra_body (current behavior)."""
    raw = (os.environ.get("DHARA_OLLAMA_KEEP_ALIVE") or "").strip()
    return raw or None


class LlmDeadlineExceeded(RuntimeError):
    """Raised when a per-group autofill deadline has too little time left."""


class LlmContextLengthExceeded(RuntimeError):
    """Raised when the server reports context/prompt too long."""

DDI_PREFIX = "DDI_DEL_DES_VS"
DDI_YEAR   = "2024"
DDI_VER    = "V1"


def _row_text(row) -> str:
    """Join non-empty cells of a raw header row into a single string."""
    if isinstance(row, (list, tuple)):
        return " ".join(str(c).strip() for c in row if c is not None and str(c).strip())
    return str(row).strip()


def _build_ddi_id(tbl: dict) -> str:
    """
    Build a DDI-format table ID.

    _strip_title_desc puts the raw title rows into tbl["table_id"] / tbl["title"];
    raw_header_rows holds the COLUMN header rows (not the table label rows).

    Mapping:
      tbl["table_id"]      e.g. "Table : D-3"                                  → code "D3"
      tbl["title"]         e.g. "Live Birth by Age … (Rural)"                  → top  "RURAL"
      raw_header_rows[0]   e.g. ["Religion-All", None, …]  (optional sub-row)  → nxt  "ALL"

    Result: DDI_DEL_DES_VS_B14_RURAL_ALL_2024_V1
    """
    table_id = tbl.get("table_id", "")
    title    = tbl.get("title", "")
    raw_headers = tbl.get("raw_header_rows", [])

    # 1. Table code from table_id row: "Table : D-3" → "D3", "Table : B-14" → "B14"
    code = ""
    m = re.search(r"\b([A-Za-z]-\d+(?:\.\d+)?)\b", table_id)
    if m:
        code = re.sub(r"[^A-Z0-9]", "", m.group(1).upper())

    # 2. Top-level from the LAST parenthetical in title: "(Urban)" → "URBAN"
    #    The geographic/scope qualifier is always the last parenthetical.
    #    Fall back to table_id if title has none.
    top = ""
    for src in [title, table_id]:
        matches = re.findall(r"\(([^)]+)\)", src)
        if matches:
            candidate = re.sub(r"[^A-Z0-9]", "", matches[-1].strip().upper())
            if candidate and not candidate.isdigit():
                top = candidate
                break

    # 3. Next-level from first raw_header_rows entry: "Religion-All" → "ALL"
    #    Looks for "Word-Value" pattern at end of the row text.
    nxt = ""
    for row in raw_headers:
        text = _row_text(row)
        m = re.search(r"[A-Za-z][A-Za-z\s]*-\s*([A-Za-z][A-Za-z\s]*)$", text.strip())
        if m:
            candidate = re.sub(r"[^A-Z0-9]", "", m.group(1).strip().upper())
            if candidate:
                nxt = candidate
                break

    parts = [DDI_PREFIX]
    if code:
        parts.append(code)
    if top:
        parts.append(top)
    if nxt:
        parts.append(nxt)
    parts.append(DDI_YEAR)
    parts.append(DDI_VER)

    return "_".join(parts)


def _detect_provider(api_key: Optional[str]) -> str:
    """Guess the LLM provider from an API key's prefix. Anthropic-style keys
    are \"sk-ant-...\"; anything else is treated as an OpenAI-compatible
    MEITY-empanelled endpoint."""
    if api_key and api_key.startswith("sk-ant-"):
        return "anthropic"
    return "openai"


def _parse_retry_delay(error: Exception) -> Optional[float]:
    """
    Extract the server-suggested retry delay from a 429 error body.
    Gemini embeds a retryDelay field (e.g. "24s") in the error details.
    Returns seconds as a float, or None if not found.
    """
    try:
        body = getattr(error, "body", None) or {}
        for detail in body.get("error", {}).get("details", []):
            raw = detail.get("retryDelay", "")
            if raw:
                m = re.match(r"([\d.]+)", str(raw))
                if m:
                    return float(m.group(1)) + 3  # add 3 s buffer
    except Exception:
        pass
    return None


def _is_daily_quota_error(error: Exception) -> bool:
    """
    Return True when the quota that's exhausted resets daily (not per-minute).
    Retrying in the same session won't help — fail fast so the caller falls
    back to heuristic immediately instead of burning 60+ seconds waiting.
    """
    try:
        body = getattr(error, "body", None) or {}
        for detail in body.get("error", {}).get("details", []):
            for v in detail.get("violations", []):
                if "PerDay" in v.get("quotaId", ""):
                    return True
        # Also check the plain message string as a fallback
        msg = body.get("error", {}).get("message", "")
        if "PerDay" in msg or "per_day" in msg.lower():
            return True
    except Exception:
        pass
    return False


def _call_with_retry(call, max_retries: int = 3):
    """
    Call `call()` (a zero-arg thunk wrapping a provider-specific create call)
    with smart backoff on RateLimitError.
    - Checks Retry-After header for the suggested wait time.
    - Falls back to 30 s / 60 s exponential backoff when no header is present.
    """
    for attempt in range(max_retries):
        try:
            return call()
        except (AnthropicRateLimitError, OpenAIRateLimitError) as e:
            if attempt == max_retries - 1:
                raise
            wait = _parse_retry_delay(e) or (30 * (2 ** attempt))
            print(f"Rate limit — waiting {wait:.0f}s before retry {attempt + 2}/{max_retries} …")
            time.sleep(wait)


def _extract_json_with_key(text: str, required_key: str) -> Optional[Dict]:
    """Find the first valid JSON object in `text` that contains `required_key`."""
    # Strip markdown fences first
    text = re.sub(r"```[a-z]*\n?", "", text).strip().rstrip("`")
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(text):
        # Find the next opening brace
        start = text.find("{", idx)
        if start == -1:
            break
        try:
            obj, end_pos = decoder.raw_decode(text, start)
            if isinstance(obj, dict) and required_key in obj:
                return obj
            idx = start + 1
        except json.JSONDecodeError:
            idx = start + 1
    return None


# ═══════════════════════════════════════════════════════════════════════════════
# TableExtractor
# ═══════════════════════════════════════════════════════════════════════════════

class TableExtractor:
    def __init__(
        self,
        api_key: Optional[str] = None,
        skip_llm: bool = False,
        provider: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
    ):
        self.skip_llm = skip_llm
        self.base_url = (base_url or "").strip() or None
        self.model_override = (model or "").strip() or None
        self._api_key = (api_key or "").strip() or None
        self._raw_provider = (provider or "").strip() or None
        raw_provider = provider or _detect_provider(api_key)
        # self-hosted → OpenAI-compatible SDK with optional base_url (Ollama).
        if raw_provider == "self-hosted" or self.base_url:
            self.provider = "openai"
            self._self_hosted = True
        else:
            self.provider = raw_provider
            self._self_hosted = False
        # Don't touch the SDK at all in skip_llm mode -- constructing it raises
        # if no API key is configured anywhere, which would otherwise make
        # SKIP_LLM=1 unusable without also having a (unused) key set.
        if skip_llm:
            self.client = None
        elif self.provider == "openai":
            from app.services.llm_client import make_openai_client

            self.client = make_openai_client(api_key, base_url=self.base_url)
        else:
            self.client = anthropic.Anthropic(api_key=api_key)
        # Last OpenAI-compatible completion telemetry (Stage 4 timing logs).
        self._last_complete_stats: Dict[str, Any] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    def extract_from_file(self, file_content: bytes, filename: str) -> List[Dict]:
        try:
            wb = openpyxl.load_workbook(io.BytesIO(file_content), data_only=True)
        except Exception as e:
            raise ValueError(f"Cannot open Excel file: {e}")

        # Process sheets concurrently -- each sheet is 1+ independent LLM calls,
        # and a large workbook (e.g. 36 sheets) run sequentially is the main
        # source of slowness. Capped at 5 workers to stay well under Anthropic
        # rate limits; _call_with_retry still backs off if we hit them anyway.
        sheets = [(name, wb[name]) for name in wb.sheetnames]
        results_by_sheet: List[List[Dict]] = [[] for _ in sheets]
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            future_to_idx = {
                pool.submit(self._process_sheet, ws, name, filename): i
                for i, (name, ws) in enumerate(sheets)
            }
            for future in concurrent.futures.as_completed(future_to_idx):
                results_by_sheet[future_to_idx[future]] = future.result()

        all_tables: List[Dict] = []
        for tables in results_by_sheet:
            all_tables.extend(tables)

        # Generate DDI-format table ID from raw header rows.
        # Format: DDI_DEL_DES_VS_{TABLECODE}_{TOPLEVEL}[_{NEXTLEVEL}]_2024_V1
        for tbl in all_tables:
            tbl["id"] = _build_ddi_id(tbl)

        # Deduplicate IDs within this batch (append _2, _3 for collisions)
        seen_ids: Dict[str, int] = {}
        for tbl in all_tables:
            base = tbl["id"]
            if base in seen_ids:
                seen_ids[base] += 1
                tbl["id"] = f"{base}_{seen_ids[base]}"
            else:
                seen_ids[base] = 1

        # Within each sheet, if multiple tables share the same table_id (ignoring
        # whitespace differences like "TABLE: D-3" vs "TABLE : D-3"), keep the
        # first one's table_id unchanged and suffix later ones with (2), (3)…
        seen: Dict[Tuple[str, str], int] = {}  # (sheet, normalised_table_id) -> count seen so far
        for tbl in all_tables:
            norm_key = (tbl["sheet"], re.sub(r'\s+', '', tbl.get("table_id", "")).lower())
            count = seen.get(norm_key, 0) + 1
            seen[norm_key] = count
            if count > 1:
                tbl["table_id"] = f"{tbl['table_id']} ({count})"

        return all_tables

    # ── Sheet processing ──────────────────────────────────────────────────────

    def _process_sheet(self, ws, sheet_name: str, filename: str) -> List[Dict]:
        grid = self._filled_grid(ws)
        if not grid:
            return []

        blocks = self._find_blocks(grid)
        print(f"[DEBUG] sheet={sheet_name!r}  grid_rows={len(grid)}  blocks={blocks}")

        results = []
        for idx, (start, end) in enumerate(blocks):
            try:
                tbl = self._extract_table(grid, start, end, sheet_name, filename, idx)
                if tbl and tbl["row_count"] > 0:
                    results.append(tbl)
            except Exception as e:
                print(f"[{sheet_name}] block {start}-{end} error: {e}")
            # This pause only exists to stay under Anthropic rate limits between
            # per-block LLM calls -- skip it entirely when there are none.
            if not self.skip_llm and idx < len(blocks) - 1:
                time.sleep(3)
        return results

    # ── Grid builder ──────────────────────────────────────────────────────────

    def _filled_grid(self, ws) -> List[List[Any]]:
        merge_lookup: Dict[Tuple[int, int], Any] = {}
        for mrng in ws.merged_cells.ranges:
            master = ws.cell(mrng.min_row, mrng.min_col).value
            for r in range(mrng.min_row, mrng.max_row + 1):
                for c in range(mrng.min_col, mrng.max_col + 1):
                    if r != mrng.min_row or c != mrng.min_col:
                        merge_lookup[(r, c)] = master

        max_row = max_col = 0
        for row in ws.iter_rows():
            for cell in row:
                v = merge_lookup.get((cell.row, cell.column), cell.value)
                if v is not None and str(v).strip():
                    max_row = max(max_row, cell.row)
                    max_col = max(max_col, cell.column)

        if not max_row:
            return []
        return [
            [merge_lookup.get((r, c), ws.cell(r, c).value) for c in range(1, max_col + 1)]
            for r in range(1, max_row + 1)
        ]

    # ── Block detection ───────────────────────────────────────────────────────

    # Short CRS / vital-stats table codes used as full-width banners (D-14, B-6).
    _SHORT_TABLE_CODE_RE = re.compile(
        r"^(?:TABLE\s*[:.\-–—]?\s*)?"
        r"(?P<code>[A-Z]{1,3})\s*[-–—]?\s*(?P<num>\d+(?:\.\d+)?)\s*$",
        re.IGNORECASE,
    )

    @staticmethod
    def _blank(row: List[Any]) -> bool:
        return all(v is None or str(v).strip() == "" for v in row)

    @staticmethod
    def _row_unique_label(row: List[Any]) -> Optional[str]:
        """Single repeated/non-empty label for a full-width banner row, else None."""
        non_empty = [str(v).strip() for v in row if v is not None and str(v).strip()]
        if not non_empty:
            return None
        unique = {s.upper() for s in non_empty}
        if len(unique) != 1:
            return None
        return non_empty[0]

    @classmethod
    def _has_table_marker(cls, row: List[Any]) -> bool:
        """True for a row that *starts* a new table block.

        Matches short id banners (``TABLE: D-12``, ``D-14``, ``TABLE B-6``).
        Rejects column headers like ``Table Name`` and long footnotes that
        merely mention a table code.
        """
        label = cls._row_unique_label(row)
        if label is not None:
            if len(label) <= 40 and cls._SHORT_TABLE_CODE_RE.match(label):
                return True
            if len(label) <= 48 and re.match(
                r"^TABLE\s*[:.\-–—]\s*[A-Z0-9]", label, re.IGNORECASE
            ):
                return True
            return False

        # Single primary cell (rest empty) — still allow short TABLE ids.
        non_empty = [str(v).strip() for v in row if v is not None and str(v).strip()]
        if len(non_empty) != 1:
            return False
        label = non_empty[0]
        if len(label) > 40:
            return False  # footnotes / prose
        if cls._SHORT_TABLE_CODE_RE.match(label):
            return True
        if re.match(r"^TABLE\s*[:.\-–—]\s*[A-Z0-9]", label, re.IGNORECASE):
            return True
        return False

    @staticmethod
    def _is_columnar_header_row(row: List[Any]) -> bool:
        """True when a row looks like a real multi-column header, not a title banner."""
        non_empty = [v for v in row if v is not None and str(v).strip()]
        if len(non_empty) < 3:
            return False
        unique = {str(v).strip().upper() for v in non_empty}
        if len(unique) < 3:
            return False
        # Banners are usually one long label; header labels stay relatively short.
        longish = sum(1 for v in non_empty if len(str(v).strip()) > 48)
        return longish <= max(1, len(non_empty) // 3)

    def _blocks_from_markers(
        self, grid: List[List[Any]], markers: List[int]
    ) -> List[Tuple[int, int]]:
        blocks = []
        for j, start in enumerate(markers):
            limit = markers[j + 1] if j + 1 < len(markers) else len(grid)
            end = limit - 1
            while end > start and self._blank(grid[end]):
                end -= 1
            # Drop trailing footnote prose (long single-cell notes).
            while end > start:
                row = grid[end]
                if self._blank(row):
                    end -= 1
                    continue
                cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
                text = " ".join(cells)
                if (
                    len(cells) <= 2
                    and len(text) > 48
                    and not self._is_columnar_header_row(row)
                    and not self._has_table_marker(row)
                ):
                    end -= 1
                    continue
                break
            if end > start:
                blocks.append((start, end))
        return blocks

    def _blocks_from_blank_gaps(self, grid: List[List[Any]]) -> List[Tuple[int, int]]:
        """Split on 2+ consecutive blank rows (multi-table sheets with gaps)."""
        blocks, current, blanks = [], None, 0
        for i, row in enumerate(grid):
            if self._blank(row):
                blanks += 1
                if blanks >= 2 and current is not None:
                    end = i - blanks
                    if end > current:
                        blocks.append((current, end))
                    current, blanks = None, 0
            else:
                blanks = 0
                if current is None:
                    current = i
        if current is not None:
            end = len(grid) - 1
            while end > current and self._blank(grid[end]):
                end -= 1
            if end > current:
                blocks.append((current, end))
        return blocks

    def _find_blocks(self, grid: List[List[Any]]) -> List[Tuple[int, int]]:
        # 1) Short table-id banners (TABLE: D-12 / D-14) — strongest signal.
        markers = [i for i, r in enumerate(grid) if self._has_table_marker(r)]
        if markers:
            blocks = self._blocks_from_markers(grid, markers)
            if blocks:
                return blocks

        # 2) Blank-gap split when chunks look like separate titled tables
        #    (id/title banner + columnar header). Skip for single inventory
        #    sheets that only have decorative mid-grid blanks.
        gap_blocks = self._blocks_from_blank_gaps(grid)
        if len(gap_blocks) > 1:
            strong = 0
            for start, end in gap_blocks:
                chunk = [r for r in grid[start : end + 1] if not self._blank(r)]
                if len(chunk) < 3:
                    continue
                top = chunk[0]
                titled = bool(self._has_table_marker(top) or self._row_unique_label(top))
                if titled and any(self._is_columnar_header_row(r) for r in chunk[1:6]):
                    strong += 1
            if strong >= 2:
                return gap_blocks

        # 3) Whole sheet as one table (catalogue inventories, single grids).
        non_blank = [i for i, r in enumerate(grid) if not self._blank(r)]
        if not non_blank:
            return []
        start, end = non_blank[0], non_blank[-1]
        return [(start, end)] if end >= start else []

    # ── Table extraction ──────────────────────────────────────────────────────

    def _extract_table(
        self, grid, start: int, end: int, sheet_name: str, filename: str, idx: int
    ) -> Optional[Dict]:
        block = grid[start : end + 1]
        table_id, title, body_start = self._strip_title_desc(block)
        body = block[body_start:]
        if not body:
            return None

        n_cols = max(len(r) for r in body)

        if self.skip_llm:
            structure = self._heuristic_structure(body, n_cols)
        else:
            try:
                structure = self._direct_llm_structure(body, table_id, title, n_cols)
            except Exception as e:
                print(f"Structure analysis failed ({e}), using heuristic")
                structure = self._heuristic_structure(body, n_cols)

        header_rows: int = structure.get("header_rows", 1)
        skip_set: set = set(structure.get("skip_rows", []))
        columns: List[str] = list(structure.get("columns", []))

        # Clamp runaway multi-row headers when a *claimed* header row is
        # clearly data (LLM/heuristic swallowed early records). Do not use
        # later body rows — genuine group+leaf headers are followed by data.
        try:
            from app.services.metadata.excel_facts import looks_like_data_row
            if header_rows > 1 and body:
                claimed = body[1:header_rows]
                if any(
                    (not self._blank(r)) and looks_like_data_row(r)
                    for r in claimed
                ):
                    header_rows = 1
                    skip_set = {i for i in skip_set if i < 1}
                    columns = [
                        str(v).strip() if v is not None else f"Col_{i+1}"
                        for i, v in enumerate(body[0][:n_cols])
                    ]
        except Exception:
            pass

        while len(columns) < n_cols:
            columns.append(f"Col_{len(columns)+1}")
        columns = columns[:n_cols]

        # Deduplicate column names
        seen: Dict[str, int] = {}
        deduped = []
        for col in columns:
            if col in seen:
                seen[col] += 1
                deduped.append(f"{col}_{seen[col]}")
            else:
                seen[col] = 0
                deduped.append(col)
        columns = deduped

        # Keep titles short and free of column-list suffixes before row build.
        from app.services.metadata.validation import normalize_table_title
        title = normalize_table_title(title, columns) or title
        if not (title or "").strip():
            title = sheet_name or f"Table {idx + 1}"
        if not (table_id or "").strip() or table_id == title:
            # Prefer a stable id when strip left the columnar header as "title".
            if self._is_columnar_header_row(body[0] if body else []):
                table_id = f"Table {idx + 1}"
            elif not (table_id or "").strip():
                table_id = f"Table {idx + 1}"

        rows = []
        for i, row in enumerate(body[header_rows:], start=header_rows):
            if i in skip_set or self._blank(row):
                continue
            padded = list(row) + [None] * (n_cols - len(row))
            row_dict = {}
            for j, col in enumerate(columns):
                v = padded[j]
                if hasattr(v, "item"):
                    v = v.item()
                row_dict[col] = v
            rows.append(row_dict)

        def _ser(row):
            out = []
            for v in row:
                if v is None:
                    out.append(None)
                elif hasattr(v, "item"):
                    out.append(v.item())
                else:
                    out.append(str(v).strip())
            return out

        # Raw header rows before AI flattening (multi-level structure)
        raw_header_rows = [_ser(row) for row in body[:header_rows]]

        # Column-index rows like (1)(2)(3) that were skipped
        raw_col_num_rows = [_ser(body[i]) for i in sorted(skip_set) if i < len(body)]

        # Footer notes: text-heavy rows at the end of the body after data
        raw_notes: List[str] = []
        for row in reversed(body[header_rows:]):
            non_none = [v for v in row if v is not None and str(v).strip()]
            if not non_none:
                continue
            nums = sum(1 for v in non_none if isinstance(v, (int, float)))
            if nums > len(non_none) * 0.3:
                break  # hit a data row — stop scanning
            text = " ".join(str(v).strip() for v in non_none)
            if len(text) > 8:
                raw_notes.insert(0, text)
            if len(raw_notes) >= 10:
                break

        # Leading sheet rows for title repair if validation later disagrees.
        title_context_rows: List[str] = []
        for row in block[:8]:
            if self._blank(row):
                continue
            seen_vals, parts = set(), []
            for v in row:
                if v is None:
                    continue
                sv = str(v).strip()
                if sv and sv not in seen_vals:
                    seen_vals.add(sv)
                    parts.append(sv)
            if parts:
                title_context_rows.append(" ".join(parts))
            if len(title_context_rows) >= 6:
                break

        return {
            "id": f"{filename}__{sheet_name}__{idx}",
            "table_id": table_id or f"Table {idx+1}",
            "title": title,
            "sheet": sheet_name,
            "filename": filename,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "raw_header_rows": raw_header_rows,
            "raw_col_num_rows": raw_col_num_rows,
            "raw_notes": raw_notes,
            "title_context_rows": title_context_rows,
        }

    # ── Title / description extraction ────────────────────────────────────────

    def _strip_title_desc(self, block: List[List[Any]]) -> Tuple[str, str, int]:
        """
        Pull Source Table ID + descriptive title from leading full-width banners.

        Same pattern as PDF in-grid captions: ``TABLE: B-12`` then the long
        title row, then optional subtitle banners (joined into the title).
        Falls back to the legacy first/second-row heuristic when no banner
        pattern is detected.
        """
        from app.services.extraction.pdf.utils.header_utils import extract_in_grid_caption

        def row_text(row):
            seen_vals, parts = set(), []
            for v in row:
                if v is None:
                    continue
                sv = str(v).strip()
                if sv and sv not in seen_vals:
                    seen_vals.add(sv)
                    parts.append(sv)
            return " ".join(parts)

        caption = extract_in_grid_caption(block)
        table_id = (caption.get("table_id_label") or "").strip()
        title = (caption.get("title") or "").strip()
        body_start = int(caption.get("rows_consumed") or 0)

        if table_id or title:
            while body_start < len(block) and self._blank(block[body_start]):
                body_start += 1
            # If we only got an id, try the next non-blank row as title (legacy).
            if table_id and not title:
                for j in range(body_start, len(block)):
                    if self._blank(block[j]):
                        continue
                    text = row_text(block[j])
                    non_none = [v for v in block[j] if v is not None and str(v).strip()]
                    n_nums = sum(1 for v in non_none if isinstance(v, (int, float)))
                    if text and len(text) > 10 and n_nums < max(1, len(non_none) / 2):
                        # Prefer a single-label banner-like row over a real header.
                        unique = {str(v).strip().upper() for v in non_none}
                        if len(unique) == 1 or len(non_none) <= 2:
                            title = text
                            body_start = j + 1
                    break
            while body_start < len(block) and self._blank(block[body_start]):
                body_start += 1
            return table_id, title, body_start

        # Rectangular sheets (catalogue inventories, SQL dumps): keep the first
        # multi-column header row inside the body so structure detection can use
        # it. Peeling it as "title" + the next row as "description" drops early
        # data rows and feeds data into the header flattener.
        non_blank = [(i, r) for i, r in enumerate(block) if not self._blank(r)]
        if not non_blank:
            return "", "", 0

        i0, r0 = non_blank[0]
        if self._is_columnar_header_row(r0):
            return "", "", i0

        first = row_text(r0)
        body_start = i0 + 1
        second = ""

        if len(non_blank) > 1:
            i1, r1 = non_blank[1]
            # Never swallow a dense data/header-looking row as a "description".
            if not self._is_columnar_header_row(r1):
                text1 = row_text(r1)
                non_none = [v for v in r1 if v is not None and str(v).strip()]
                unique = {str(v).strip().upper() for v in non_none}
                n_nums = sum(1 for v in non_none if isinstance(v, (int, float)))
                banner_like = len(unique) == 1 or len(non_none) <= 2
                if (
                    banner_like
                    and text1
                    and len(text1) > 10
                    and n_nums < len(non_none) / 2
                ):
                    second = text1
                    body_start = i1 + 1

        # Prefer true TABLE-id banners as id when present.
        if self._has_table_marker(r0):
            table_id, title = first, second
        elif second and len(non_blank) > 1 and self._has_table_marker(non_blank[1][1]):
            table_id, title = second, first
        elif second:
            # Two leading banners without a TABLE marker: treat first as id-ish
            # label and second as the descriptive title.
            table_id, title = first, second
        else:
            # Single leading banner/row → descriptive title (not sheet name).
            # Leaving title empty would fall back to the worksheet name.
            table_id, title = "", first

        while body_start < len(block) and self._blank(block[body_start]):
            body_start += 1
        return table_id, title, body_start

    # ── LLM completion (provider-agnostic) ───────────────────────────────────

    def _remaining_seconds(self, deadline_monotonic: Optional[float]) -> Optional[float]:
        if deadline_monotonic is None:
            return None
        return deadline_monotonic - time.monotonic()

    def _require_call_budget(self, deadline_monotonic: Optional[float]) -> float:
        """Return HTTP timeout seconds, or raise if the deadline is exhausted."""
        remaining = self._remaining_seconds(deadline_monotonic)
        if remaining is None:
            return _MAX_HTTP_TIMEOUT_SEC
        if remaining < _MIN_CALL_BUDGET_SEC:
            raise LlmDeadlineExceeded(
                f"Autofill deadline expired ({remaining:.1f}s left); skipping further attempts."
            )
        return min(_MAX_HTTP_TIMEOUT_SEC, remaining)

    def _openai_client_for_timeout(self, timeout: float):
        from app.services.llm_client import make_openai_client

        return make_openai_client(
            self._api_key, base_url=self.base_url, timeout=timeout,
        )

    @staticmethod
    def _response_format_for_level(level: str, schema_format: Optional[dict]) -> Optional[dict]:
        if level == "json_schema":
            return schema_format
        if level == "json_object":
            return {"type": "json_object"}
        return None

    def _complete(
        self,
        prompt: str,
        max_tokens: int,
        *,
        response_format: Optional[dict] = None,
        temperature: Optional[float] = None,
        deadline_monotonic: Optional[float] = None,
    ) -> str:
        """Single-turn completion with optional JSON format + deadline-aware retries.

        When ``response_format`` is a json_schema request, OpenAI-compatible
        servers may reject it: we step down to json_object then none only when
        the error looks format-related. Context-length errors fail fast.
        """
        if self.provider == "openai":
            return self._complete_openai(
                prompt,
                max_tokens,
                response_format=response_format,
                temperature=temperature,
                deadline_monotonic=deadline_monotonic,
            )
        self._require_call_budget(deadline_monotonic)
        resp = _call_with_retry(lambda: self.client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        ))
        return resp.content[0].text.strip()

    def _complete_openai(
        self,
        prompt: str,
        max_tokens: int,
        *,
        response_format: Optional[dict] = None,
        temperature: Optional[float] = None,
        deadline_monotonic: Optional[float] = None,
    ) -> str:
        from app.services.llm_client import resolve_chat_model
        from app.services.llm_errors import (
            CONTEXT_LENGTH_USER_MESSAGE,
            classify_llm_api_error,
        )

        chat_model = resolve_chat_model(
            provider="self-hosted" if self._self_hosted else "openai",
            model=self.model_override,
            base_url=self.base_url,
        )

        wants_schema = bool(
            response_format
            and isinstance(response_format, dict)
            and response_format.get("type") == "json_schema"
        )
        format_cache_hit = False
        if wants_schema:
            cached = get_cached_format_level(self.base_url, chat_model)
            format_cache_hit = cached in _FORMAT_LEVELS
            start_level = cached if cached in _FORMAT_LEVELS else "json_schema"
            levels = list(_FORMAT_LEVELS[_FORMAT_LEVELS.index(start_level):])
        elif response_format:
            levels = ["custom"]
            start_level = "custom"
        else:
            levels = ["none"]
            start_level = "none"

        keep_alive = ollama_keep_alive() if self._self_hosted else None
        last_err: Optional[BaseException] = None
        format_step_down = False
        t_req = time.monotonic()
        for level in levels:
            timeout = self._require_call_budget(deadline_monotonic)
            client = self._openai_client_for_timeout(timeout)
            if level == "custom":
                fmt = response_format
            else:
                fmt = self._response_format_for_level(level, response_format)

            kwargs: Dict[str, Any] = {
                "model": chat_model,
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            if fmt is not None:
                kwargs["response_format"] = fmt
            if temperature is not None:
                kwargs["temperature"] = temperature
            if keep_alive:
                kwargs["extra_body"] = {"keep_alive": keep_alive}

            try:
                resp = _call_with_retry(lambda k=kwargs, c=client: c.chat.completions.create(**k))
            except Exception as e:
                kind = classify_llm_api_error(e)
                if kind == "context":
                    raise LlmContextLengthExceeded(CONTEXT_LENGTH_USER_MESSAGE) from e
                if wants_schema and kind == "format" and level in ("json_schema", "json_object"):
                    _log.info(
                        "LLM rejected response_format level=%s; stepping down (%s)",
                        level,
                        e,
                    )
                    last_err = e
                    format_step_down = True
                    continue
                raise

            if wants_schema and level in _FORMAT_LEVELS:
                set_cached_format_level(self.base_url, chat_model, level)
                _log.info("LLM response_format level succeeded: %s (model=%s)", level, chat_model)

            content = (resp.choices[0].message.content or "").strip()
            finish = getattr(resp.choices[0], "finish_reason", None)
            truncation_retry = False
            usage_prompt = None
            usage_completion = None
            usage = getattr(resp, "usage", None)
            if usage is not None:
                usage_prompt = getattr(usage, "prompt_tokens", None)
                usage_completion = getattr(usage, "completion_tokens", None)
            if finish == "length":
                # One truncation retry with doubled tokens, only if deadline allows.
                try:
                    timeout2 = self._require_call_budget(deadline_monotonic)
                except LlmDeadlineExceeded:
                    self._record_complete_stats(
                        format_level=level,
                        format_cache_hit=format_cache_hit,
                        format_step_down=format_step_down,
                        truncation_retry=False,
                        start_level=start_level,
                        elapsed_sec=time.monotonic() - t_req,
                        prompt_tokens=usage_prompt,
                        completion_tokens=usage_completion,
                        max_tokens=max_tokens,
                    )
                    return content
                bigger = min(max_tokens * 2, 4000)
                if bigger <= max_tokens:
                    self._record_complete_stats(
                        format_level=level,
                        format_cache_hit=format_cache_hit,
                        format_step_down=format_step_down,
                        truncation_retry=False,
                        start_level=start_level,
                        elapsed_sec=time.monotonic() - t_req,
                        prompt_tokens=usage_prompt,
                        completion_tokens=usage_completion,
                        max_tokens=max_tokens,
                    )
                    return content
                truncation_retry = True
                client2 = self._openai_client_for_timeout(timeout2)
                kwargs2 = dict(kwargs)
                kwargs2["max_tokens"] = bigger
                try:
                    resp2 = _call_with_retry(
                        lambda k=kwargs2, c=client2: c.chat.completions.create(**k)
                    )
                    content = (resp2.choices[0].message.content or "").strip()
                    usage2 = getattr(resp2, "usage", None)
                    if usage2 is not None:
                        usage_prompt = getattr(usage2, "prompt_tokens", None)
                        usage_completion = getattr(usage2, "completion_tokens", None)
                except Exception as e:
                    kind = classify_llm_api_error(e)
                    if kind == "context":
                        raise LlmContextLengthExceeded(CONTEXT_LENGTH_USER_MESSAGE) from e
                    # Keep first (truncated) content for the tolerant parser.
                    _log.warning("Truncation retry failed; returning first reply: %s", e)
            self._record_complete_stats(
                format_level=level,
                format_cache_hit=format_cache_hit,
                format_step_down=format_step_down,
                truncation_retry=truncation_retry,
                start_level=start_level,
                elapsed_sec=time.monotonic() - t_req,
                prompt_tokens=usage_prompt,
                completion_tokens=usage_completion,
                max_tokens=max_tokens,
            )
            return content

        if last_err is not None:
            raise last_err
        raise RuntimeError("LLM completion failed with no response")

    def _record_complete_stats(
        self,
        *,
        format_level: str,
        format_cache_hit: bool,
        format_step_down: bool,
        truncation_retry: bool,
        start_level: str,
        elapsed_sec: float,
        prompt_tokens: Any,
        completion_tokens: Any,
        max_tokens: int,
    ) -> None:
        """Store per-call timing/format stats for Stage 4 measurement logs."""
        self._last_complete_stats = {
            "format_level": format_level,
            "format_cache_hit": bool(format_cache_hit),
            "format_step_down": bool(format_step_down),
            "truncation_retry": bool(truncation_retry),
            "start_level": start_level,
            "elapsed_sec": round(float(elapsed_sec), 3),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "max_tokens": max_tokens,
            # Non-streaming completions have no TTFB; callers may leave this None.
            "ttfb_sec": None,
        }

    # ─────────────────────────────────────────────────────────────────────────
    # STRATEGY A — Direct LLM (single prompt → single response)
    # ─────────────────────────────────────────────────────────────────────────

    def _direct_llm_structure(
        self, body: List[List[Any]], title: str, description: str, n_cols: int
    ) -> Dict:
        n_sample = min(10, len(body))
        lines = []
        for i, row in enumerate(body[:n_sample]):
            vals = "\t".join("" if v is None else str(v).strip() for v in row)
            lines.append(f"Row {i+1}:\t{vals}")
        grid_text = "\n".join(lines)

        prompt = excel_table_structure_prompt(
            title=title,
            description=description,
            n_cols=n_cols,
            n_rows=len(body),
            n_sample=n_sample,
            grid_text=grid_text,
        )

        text = self._complete(prompt, max_tokens=2048)
        text = re.sub(r"```[a-z]*\n?", "", text).strip().rstrip("`").strip()
        return json.loads(text)

    # ── LLM-based category metadata extraction ───────────────────────────────

    def extract_category_metadata(
        self,
        title: str,
        description: str,
        raw_header_rows: List[List],
        columns: List[str],
        sample_rows: List[Dict],
        raw_notes: List[str],
    ) -> List[Dict]:
        """
        Ask the LLM to semantically identify all categorical dimensions present in
        the table — e.g. Area Type (Rural/Urban), Care Setting (Institution/Domiciliary),
        Gender (Male/Female), Geography (State, District), Age Group, etc.
        Returns a list of category dicts: {name, description, values:[{value,code,description}]}
        """
        if self.skip_llm:
            return []

        # Format original header matrix so the LLM sees the raw multi-level structure
        header_lines = []
        for i, row in enumerate(raw_header_rows):
            deduped: List[str] = []
            seen_in_row: set = set()
            for v in row:
                sv = str(v).strip() if v is not None else ""
                if sv and sv not in seen_in_row:
                    deduped.append(sv)
                    seen_in_row.add(sv)
            if deduped:
                header_lines.append(f"  Header level {i+1}: {' | '.join(deduped)}")

        # Sample the first few data rows so the LLM can see row-dimension values
        data_sample_lines = []
        for row in sample_rows[:6]:
            vals = " | ".join(str(v) for v in list(row.values())[:6] if v is not None)
            if vals:
                data_sample_lines.append(f"  {vals}")

        header_block = (
            chr(10).join(header_lines) if header_lines else "  (single-level headers)"
        )
        columns_preview = f"{', '.join(columns[:30])}{'…' if len(columns) > 30 else ''}"
        data_sample_block = (
            chr(10).join(data_sample_lines) if data_sample_lines else "  (no sample)"
        )
        notes_line = (
            f"Source notes: {'; '.join(raw_notes[:4])}" if raw_notes else ""
        )
        prompt = excel_category_metadata_prompt(
            title=title,
            description=description,
            header_block=header_block,
            n_columns=len(columns),
            columns_preview=columns_preview,
            data_sample_block=data_sample_block,
            notes_line=notes_line,
        )

        text = self._complete(prompt, max_tokens=1000)
        parsed = _extract_json_with_key(text, "categories")
        if parsed is None:
            return []
        return parsed.get("categories", [])

    # ── DES Catalogue enrichment ──────────────────────────────────────────────

    def enrich_for_catalogue(self, table: dict) -> dict:
        """Use Claude to generate DES-catalogue-compatible metadata for one table."""
        if self.skip_llm:
            return {
                "short_description": table.get("title", "") or table.get("table_id", ""),
                "long_description": table.get("title", "") or table.get("table_id", ""),
                "units": "Count",
                "classifications": {},
                "age_column_keys": {},
            }

        columns = table.get("columns", [])
        sample_rows = table.get("rows", [])[:6]

        prompt = excel_catalogue_enrichment_prompt(
            table_id=table.get("table_id", ""),
            sheet=table.get("sheet", ""),
            columns=columns,
            sample_rows_json=json.dumps(sample_rows, default=str),
            title=table.get("title", ""),
        )

        text = self._complete(prompt, max_tokens=1500)
        # strip markdown fences
        text = re.sub(r"^```[a-z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
        try:
            result = json.loads(text)
        except json.JSONDecodeError:
            parsed = _extract_json_with_key(text, "short_description")
            result = parsed or {}

        return {
            "short_description": result.get("short_description", table.get("title", "")),
            "long_description": result.get("long_description", table.get("title", "")),
            "units": result.get("units", "Count"),
            "classifications": result.get("classifications", {}),
            "age_column_keys": result.get("age_column_keys", {}),
        }

    # ── Heuristic fallback ────────────────────────────────────────────────────

    @staticmethod
    def _heuristic_structure(body: List[List[Any]], n_cols: int) -> Dict:
        # Use the richer multi-row header flattener shared with metadata facts —
        # the local one-row heuristic left many scheme sheets under-extracted.
        from app.services.metadata.excel_facts import heuristic_structure as _better_heuristic
        return _better_heuristic(body, n_cols)
