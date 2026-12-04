"""Shared classification matcher for profile=generic TaxonomySpec standards.

Does not use NCO aliases, NCO lexicon, or nco_2015_codes. Level names/count
come only from the pinned TaxonomySpec.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import Any

from app.services.classification.taxonomy_spec import TaxonomySpec, weights_for

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_OTHER_RE = re.compile(r"\b(other|others|nec|n\.e\.c\.?|not elsewhere classified)\b", re.I)

# Cache: (standard_id, version, content_hash) -> index
_INDEX_CACHE: dict[tuple, dict] = {}
_INDEX_CACHE_ORDER: list[tuple] = []
_MAX_CACHE = 4


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _norm_title(text: str) -> str:
    return " ".join(_tokens(text))


def clear_generic_index_cache() -> None:
    _INDEX_CACHE.clear()
    _INDEX_CACHE_ORDER.clear()


def build_generic_index(nodes: list[dict], spec: TaxonomySpec) -> dict[str, Any]:
    """Build searchable docs for every (level_key, code) node."""
    level_order = spec.level_keys()
    depth_of = {lv.key: lv.depth for lv in spec.levels}
    leaf = spec.leaf
    by_key_code: dict[tuple[str, str], dict] = {}
    for n in nodes:
        key = (str(n.get("level_key") or ""), str(n.get("code") or ""))
        if not key[0] or not key[1]:
            continue
        by_key_code[key] = n

    # Parent map for hierarchy reconstruction
    parent_of: dict[tuple[str, str], tuple[str, str] | None] = {}
    for (lk, code), n in by_key_code.items():
        depth = depth_of.get(lk)
        if depth is None or depth == 0:
            parent_of[(lk, code)] = None
            continue
        parent_code = n.get("parent_code")
        parent_key = level_order[depth - 1] if depth - 1 < len(level_order) else None
        if parent_key and parent_code:
            parent_of[(lk, code)] = (parent_key, str(parent_code))
        else:
            parent_of[(lk, code)] = None

    docs = []
    title_index: dict[str, list[int]] = defaultdict(list)
    for (lk, code), n in by_key_code.items():
        title = str(n.get("title") or code)
        # Ancestor titles for search_text
        chain_titles: list[str] = []
        chain_codes: dict[str, str] = {lk: code}
        walk = (lk, code)
        seen = set()
        path_nodes = [(lk, code, title)]
        while walk and walk not in seen:
            seen.add(walk)
            p = parent_of.get(walk)
            if not p:
                break
            pn = by_key_code.get(p)
            if not pn:
                break
            path_nodes.append((p[0], p[1], str(pn.get("title") or p[1])))
            chain_codes[p[0]] = p[1]
            walk = p
        path_nodes.reverse()  # shallow → deep
        shallow_titles = [t for _k, _c, t in path_nodes]
        deep_titles = list(reversed(shallow_titles))
        is_leaf = lk == leaf
        search_text = " | ".join(deep_titles if is_leaf else shallow_titles)
        tok = set(_tokens(title))
        depth = depth_of.get(lk, 0)
        idx = len(docs)
        docs.append({
            "level": lk,
            "level_key": lk,
            "code": code,
            "title": title,
            "norm_title": _norm_title(title),
            "search_text": search_text,
            "title_tokens": tok,
            "depth": depth,
            "is_leaf": is_leaf,
            "parent_code": n.get("parent_code"),
            "ancestors": {k: v for k, v in chain_codes.items()},
            "path": path_nodes,
            "row": n,
        })
        title_index[_norm_title(title)].append(idx)
        # Also index raw lower strip
        raw_l = title.strip().lower()
        if raw_l and raw_l != _norm_title(title):
            title_index[raw_l].append(idx)

    return {
        "docs": docs,
        "title_index": dict(title_index),
        "spec": spec,
        "by_key_code": by_key_code,
        "parent_of": parent_of,
        "built_at": time.time(),
    }


def get_generic_index(
    *,
    standard_id: int,
    version: int,
    content_hash: str | None,
    nodes: list[dict],
    spec: TaxonomySpec,
) -> dict[str, Any]:
    key = (int(standard_id), int(version), content_hash or "")
    hit = _INDEX_CACHE.get(key)
    if hit is not None:
        return hit
    index = build_generic_index(nodes, spec)
    _INDEX_CACHE[key] = index
    _INDEX_CACHE_ORDER.append(key)
    while len(_INDEX_CACHE_ORDER) > _MAX_CACHE:
        old = _INDEX_CACHE_ORDER.pop(0)
        _INDEX_CACHE.pop(old, None)
    return index


def _lexical_score(qset: set[str], title_tokens: set[str]) -> float:
    if not qset or not title_tokens:
        return 0.0
    overlap = qset & title_tokens
    if not overlap:
        return 0.0
    recall = len(overlap) / len(qset)
    precision = len(overlap) / len(title_tokens)
    return 0.65 * recall + 0.35 * precision


def _is_residual_title(title: str) -> bool:
    return bool(_OTHER_RE.search(title or ""))


def rank_generic(label: str, index: dict[str, Any]) -> dict | None:
    """Rank one label against a generic index. Confirm-only shaping applied by caller."""
    if not label or not str(label).strip():
        return None
    docs = index.get("docs") or []
    if not docs:
        return None
    spec: TaxonomySpec = index["spec"]
    raw = str(label).strip()
    norm = _norm_title(raw)
    qset = set(_tokens(raw))
    title_index = index.get("title_index") or {}

    # Exact title hit
    exact_idxs = title_index.get(norm) or title_index.get(raw.lower()) or []
    if exact_idxs:
        doc = docs[exact_idxs[0]]
        return _result_from_doc(
            doc,
            status="exact_match",
            score=1.0,
            reason="Exact title match",
            source_value=raw,
            alternatives=_alts(docs, doc, qset, limit=8),
            spec=spec,
        )

    scored = []
    query_residual = _is_residual_title(raw)
    for doc in docs:
        # Structural residual: prefer residual nodes only when query looks residual
        if _is_residual_title(doc["title"]) and not query_residual:
            if doc["title_tokens"] and doc["title_tokens"] <= (qset | {"other", "others", "nec"}):
                continue
        lex = _lexical_score(qset, doc["title_tokens"])
        if lex <= 0:
            continue
        # Prefer deeper when scores close
        score = lex + 0.02 * (doc.get("depth") or 0) / max(len(spec.levels), 1)
        scored.append((score, doc))
    if not scored:
        return {
            "level": None,
            "level_key": None,
            "code": None,
            "title": None,
            "score": 0.0,
            "confidence": "low",
            "confidence_score": 0.0,
            "auto_fill": False,
            "needs_manual_review": True,
            "source": "generic_pipeline",
            "status": "unmatched",
            "matching_method": ["lexical"],
            "reason": "No lexical match in pinned taxonomy version",
            "normalized_value": norm,
            "source_value": raw,
            "alternatives": [],
            "ancestors": {},
        }

    scored.sort(key=lambda x: x[0], reverse=True)
    best_score, best = scored[0]
    # Prefer non-residual when query is plain class name
    if not query_residual:
        for sc, doc in scored[:12]:
            if not _is_residual_title(doc["title"]) and sc >= best_score - 0.05:
                best_score, best = sc, doc
                break

    status = "auto_matched" if best_score >= 0.85 else "needs_review"
    return _result_from_doc(
        best,
        status=status,
        score=min(best_score, 1.0),
        reason="Lexical match against pinned taxonomy version",
        source_value=raw,
        alternatives=_alts_from_scored(scored, best, limit=8),
        spec=spec,
    )


def _alts(docs, chosen, qset, limit=8):
    scored = []
    for doc in docs:
        if doc is chosen:
            continue
        lex = _lexical_score(qset, doc["title_tokens"])
        if lex > 0:
            scored.append((lex, doc))
    scored.sort(key=lambda x: x[0], reverse=True)
    return _alts_from_scored(scored, chosen, limit=limit)


def _alts_from_scored(scored, chosen, limit=8):
    # Best-per-level first
    by_level = {}
    rest = []
    for sc, doc in scored:
        if doc.get("code") == chosen.get("code") and doc.get("level_key") == chosen.get("level_key"):
            continue
        lv = doc["level_key"]
        if lv not in by_level:
            by_level[lv] = (sc, doc)
        else:
            rest.append((sc, doc))
    ordered = list(by_level.values()) + rest
    ordered.sort(key=lambda x: x[0], reverse=True)
    alts = []
    seen = set()
    for sc, doc in ordered:
        key = (doc["level_key"], doc["code"])
        if key in seen:
            continue
        seen.add(key)
        alts.append({
            "level": doc["level_key"],
            "level_key": doc["level_key"],
            "code": doc["code"],
            "title": doc["title"],
            "score": round(float(sc), 3),
            "ancestors": dict(doc.get("ancestors") or {}),
        })
        if len(alts) >= limit:
            break
    return alts


def _result_from_doc(doc, *, status, score, reason, source_value, alternatives, spec: TaxonomySpec):
    high = status in ("exact_match", "auto_matched")
    ancestors = dict(doc.get("ancestors") or {})
    return {
        "level": doc["level_key"],
        "level_key": doc["level_key"],
        "code": doc["code"],
        "title": doc["title"],
        "nco_code": doc["code"] if doc.get("is_leaf") else None,
        "occupation_code": doc["code"] if doc.get("is_leaf") else None,
        "occupation_title": doc["title"] if doc.get("is_leaf") else None,
        "score": round(float(score), 3),
        "confidence_score": round(float(score), 3),
        "confidence": "high" if high else ("low" if status == "unmatched" else "medium"),
        "auto_fill": False,  # Confirm-only for generic; enrich_matches reinforces when flag on
        "needs_manual_review": True,
        "source": "generic_pipeline",
        "status": status,
        "matching_method": ["lexical"],
        "reason": reason,
        "normalized_value": _norm_title(source_value),
        "source_value": source_value,
        "alternatives": alternatives,
        "ancestors": ancestors,
        "profile": spec.profile,
        "taxonomy_leaf": spec.leaf,
        "needs_llm": False,
    }


def match_generic_values(
    labels: list[str],
    *,
    nodes: list[dict],
    spec: TaxonomySpec,
    standard_id: int,
    version: int,
    content_hash: str | None = None,
) -> dict[str, dict | None]:
    index = get_generic_index(
        standard_id=standard_id,
        version=version,
        content_hash=content_hash,
        nodes=nodes,
        spec=spec,
    )
    out = {}
    for text in labels:
        if text is None or not str(text).strip():
            out[text] = None
            continue
        out[text] = rank_generic(str(text).strip(), index)
    from app.services.classification.confirm_only import enrich_matches

    return enrich_matches(out)
