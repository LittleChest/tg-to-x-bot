from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin

from twikit.errors import ClientTransactionError
from twikit.x_client_transaction import transaction as tx_mod

logger = logging.getLogger(__name__)

_IMPORTMAP_TAG_RE = re.compile(
    r"""<script[^>]*\btype\s*=\s*["']importmap["'][^>]*>(.*?)</script>""",
    re.IGNORECASE | re.DOTALL,
)

# Fallback matcher in case X minifies the signer dynamic import slightly differently
_FALLBACK_SIGNER_IMPORT_RE = re.compile(
    r"""import\(\s*[`"'](\.{1,2}/[\w./-]+\.js)[`"']\s*\)"""
)

_PATCHED = False
_IMPORTMAP_INDICES_CACHE: dict[str, tuple[int, list[int]]] = {}


def extract_importmap(home_page: Any) -> dict[str, str]:
    """Extracts the ES module `<script type="importmap">` imports mapping from an x.com HTML page."""
    if home_page is None:
        return {}

    raw_blocks: list[str] = []
    if hasattr(home_page, "find_all"):
        for tag in home_page.find_all("script", attrs={"type": "importmap"}):
            text = tag.string or tag.get_text() or ""
            if text.strip():
                raw_blocks.append(text)
    else:
        for match in _IMPORTMAP_TAG_RE.finditer(str(home_page)):
            if match.group(1).strip():
                raw_blocks.append(match.group(1))

    merged: dict[str, str] = {}
    for block in raw_blocks:
        try:
            parsed = json.loads(block)
        except json.JSONDecodeError:
            continue
        imports = parsed.get("imports") if isinstance(parsed, dict) else None
        if isinstance(imports, dict):
            for k, v in imports.items():
                if isinstance(k, str) and isinstance(v, str):
                    merged[k] = v
    return merged


def _cache_key(entry_url: str, importmap: dict[str, str]) -> str:
    if not importmap:
        return entry_url
    digest = hashlib.sha256(
        json.dumps(sorted(importmap.items()), separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return f"{entry_url}#im={digest}"


def apply_twifork_importmap_patch() -> None:
    """
    Patches `twikit.x_client_transaction.transaction.ClientTransaction` so x-web
    chunk and signer URLs are resolved through the page's `<script type="importmap">`.

    X's x-web frontend now remaps logical chunk URLs (which 404 directly on abs.twimg.com)
    to their hashed CDN URLs via an inline importmap in the HTML document.
    """
    global _PATCHED
    if _PATCHED:
        return

    orig_get_indices = tx_mod.ClientTransaction.get_indices

    async def patched_get_indices(self, home_page_response, session, headers):
        response = self.validate_response(home_page_response) or self.home_page_response
        self._x_web_importmap = extract_importmap(response)
        return await orig_get_indices(self, home_page_response, session, headers)

    async def patched_get_x_web_indices(self, entry_url, session, headers):
        importmap: dict[str, str] = getattr(self, "_x_web_importmap", None) or {}

        def resolve(url: str) -> str:
            return importmap.get(url, url)

        resolved_entry = resolve(entry_url)
        key = _cache_key(resolved_entry, importmap)
        cached = _IMPORTMAP_INDICES_CACHE.get(key)
        if cached is not None:
            return cached[0], list(cached[1])

        async def get(url: str) -> str:
            return (await session.request(method="GET", url=url, headers=headers)).text

        def indices_of(text: str) -> list[int]:
            return [int(m.group(1)) for m in tx_mod.INDICES_REGEX.finditer(text)]

        entry = await get(resolved_entry)

        # Preserve logical URL for relative urljoin AND fetch the importmap-resolved URL
        chunks: list[tuple[str, str]] = [(entry_url, resolved_entry)]
        seen_resolved: set[str] = {resolved_entry}
        for path in dict.fromkeys(tx_mod.X_WEB_STATIC_IMPORT_REGEX.findall(entry)):
            logical = urljoin(entry_url, path)
            resolved = resolve(logical)
            if resolved not in seen_resolved:
                seen_resolved.add(resolved)
                chunks.append((logical, resolved))

        indices: list[int] | None = None
        for logical_chunk_url, resolved_chunk_url in chunks:
            text = entry if resolved_chunk_url == resolved_entry else await get(resolved_chunk_url)
            if tx_mod.TRANSACTION_HEADER not in text:
                continue

            signer_paths = list(
                dict.fromkeys(tx_mod.X_WEB_SIGNER_IMPORT_REGEX.findall(text))
            )
            if not signer_paths:
                # Fallback: inspect dynamic imports within 1500 chars around the header reference
                for hit in re.finditer(re.escape(tx_mod.TRANSACTION_HEADER), text):
                    window = text[max(0, hit.start() - 1500) : min(len(text), hit.end() + 500)]
                    for p in _FALLBACK_SIGNER_IMPORT_RE.findall(window):
                        if p not in signer_paths:
                            signer_paths.append(p)

            for signer_path in signer_paths:
                logical_signer = urljoin(logical_chunk_url, signer_path)
                resolved_signer = resolve(logical_signer)
                found = indices_of(await get(resolved_signer))
                if len(found) >= 2:
                    indices = found
                    break
            if indices is not None:
                break

        if indices is None:
            raise ClientTransactionError(
                f"Couldn't find the X-Client-Transaction-Id signer behind "
                f"{entry_url} (importmap entries={len(importmap)})."
            )

        _IMPORTMAP_INDICES_CACHE[key] = (indices[0], indices[1:])
        return indices[0], indices[1:]

    tx_mod.ClientTransaction.get_indices = patched_get_indices
    tx_mod.ClientTransaction.get_x_web_indices = patched_get_x_web_indices
    _PATCHED = True
    logger.debug("已启用 twifork x-web importmap 兼容补丁")
