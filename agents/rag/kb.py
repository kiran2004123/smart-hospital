"""RAG Knowledge Base: Azure AI Search when configured, with local BM25/keyword fallback."""
from __future__ import annotations

import os
import re
import httpx
from data.seed_synthetic import KB_DOCUMENTS


def retrieve_kb_passages(query: str, category: str | None = None, top_k: int = 2) -> list[dict]:
    """Query Azure AI Search when SEARCH_ENDPOINT & SEARCH_KEY are set; otherwise use local KB."""
    search_ep = os.getenv("SEARCH_ENDPOINT", "").rstrip("/")
    search_key = os.getenv("SEARCH_KEY", "")
    search_index = os.getenv("SEARCH_INDEX", "hospital-kb")
    if search_ep and search_key:
        try:
            url = f"{search_ep}/indexes/{search_index}/docs/search?api-version=2024-07-01"
            body: dict = {"search": query, "top": top_k}
            if category:
                body["filter"] = f"category eq '{category}'"
            resp = httpx.post(url, headers={"api-key": search_key, "Content-Type": "application/json"}, json=body, timeout=5.0)
            if resp.status_code == 200:
                hits = resp.json().get("value", [])
                if hits:
                    return [
                        {
                            "id": h["id"],
                            "title": h["title"],
                            "content": h["content"],
                            "citation": f"[{h['id']}] {h['title']}",
                        }
                        for h in hits
                    ]
        except Exception:
            pass

    terms = set(re.findall(r"[a-z0-9]+", query.lower()))
    scored: list[tuple[int, dict]] = []
    for doc in KB_DOCUMENTS:
        if category and doc["category"] != category:
            continue
        haystack = f"{doc['title']} {doc['content']}".lower()
        score = sum(1 for t in terms if len(t) > 2 and t in haystack)
        if score > 0 or category == doc["category"]:
            scored.append((score, {"id": doc["id"], "title": doc["title"], "content": doc["content"], "citation": f"[{doc['id']}] {doc['title']}"}))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:top_k]]
