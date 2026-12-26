"""Demo mode: in-memory stand-ins for every Azure service, so Cortex runs with no Azure account.

Turned on with DEMO_MODE=true, or automatically when no Azure OpenAI endpoint is configured
(see config.py). Each fake implements only the subset of the SDK surface the app uses, so the
API, RBAC, audit and usage code paths run unchanged:

- Blob Storage      -> dict of bytes
- Cosmos DB         -> dict of documents, with a tiny evaluator for the few SQL shapes we use
- AI Search         -> keyword (BM25-style) ranking with the same OData category filter
- Document Intelligence -> plain text / DOCX / PDF text extraction with headings
- Azure OpenAI      -> deterministic embeddings and an extractive, cited answer from the
                       retrieved chunks (no generative model, so it never invents facts)
- Content Safety    -> everything passes

Data lives in process memory and is reset on restart. The sample documents in
sample-documents/ are loaded at startup (see seed_sample_documents).
"""

from __future__ import annotations

import hashlib
import io
import math
import re
import threading
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator
from xml.etree import ElementTree

from azure.cosmos.exceptions import CosmosResourceNotFoundError

_LOCK = threading.RLock()

# --------------------------------------------------------------------------- Blob Storage


class _DownloadStream:
    def __init__(self, data: bytes):
        self._data = data

    def readall(self) -> bytes:
        return self._data


class FakeBlobClient:
    def __init__(self, store: dict[str, bytes], name: str):
        self._store = store
        self._name = name

    def exists(self) -> bool:
        return self._name in self._store

    def download_blob(self) -> _DownloadStream:
        return _DownloadStream(self._store[self._name])

    def delete_blob(self) -> None:
        self._store.pop(self._name, None)


class FakeBlobContainer:
    def __init__(self) -> None:
        self._blobs: dict[str, bytes] = {}

    def exists(self) -> bool:
        return True

    def create_container(self) -> None:
        return None

    def upload_blob(self, name: str, data: bytes, **_: Any) -> None:
        self._blobs[name] = data if isinstance(data, bytes) else bytes(data)

    def get_blob_client(self, name: str) -> FakeBlobClient:
        return FakeBlobClient(self._blobs, name)


# --------------------------------------------------------------------------- Cosmos DB

_CONDITION = re.compile(
    r"^\s*(?:c\.(?P<field>\w+)\s*(?P<op>=|>=|<=)\s*(?P<param>@\w+)"
    r"|CONTAINS\(c\.(?P<cfield>\w+),\s*(?P<cparam>@\w+)\)"
    r"|c\.(?P<infield>\w+)\s+IN\s*\((?P<inparams>[^)]*)\))\s*$",
    re.IGNORECASE,
)


def _cosmos_filter(query: str, parameters: list[dict[str, Any]] | None):
    """Return (predicate, order_field, descending) for the small set of query shapes in use."""
    params = {p["name"]: p["value"] for p in (parameters or [])}
    order_field, descending = None, False
    order = re.search(r"ORDER BY c\.(\w+)(?:\s+(ASC|DESC))?", query, re.IGNORECASE)
    if order:
        order_field, descending = order.group(1), (order.group(2) or "").upper() == "DESC"
        query = query[: order.start()]

    where = re.search(r"WHERE (.*)$", query, re.IGNORECASE | re.DOTALL)
    checks = []
    if where:
        for clause in re.split(r"\s+AND\s+", where.group(1).strip(), flags=re.IGNORECASE):
            m = _CONDITION.match(clause)
            if not m:
                raise ValueError(f"Demo Cosmos cannot evaluate: {clause!r}")
            if m.group("field"):
                f, op, v = m.group("field"), m.group("op"), params.get(m.group("param"))
                if op == "=":
                    checks.append(lambda d, f=f, v=v: d.get(f) == v)
                elif op == ">=":
                    checks.append(lambda d, f=f, v=v: d.get(f) is not None and d.get(f) >= v)
                else:
                    checks.append(lambda d, f=f, v=v: d.get(f) is not None and d.get(f) <= v)
            elif m.group("cfield"):
                f, v = m.group("cfield"), params.get(m.group("cparam"))
                checks.append(lambda d, f=f, v=v: v is not None and str(v) in str(d.get(f, "")))
            else:
                f = m.group("infield")
                values = {params.get(p.strip()) for p in m.group("inparams").split(",") if p.strip()}
                checks.append(lambda d, f=f, values=values: d.get(f) in values)

    return (lambda d: all(c(d) for c in checks)), order_field, descending


class _PageIterator:
    def __init__(self, items: list[dict], page_size: int, start: int):
        self._items = items
        self._size = page_size
        self._pos = start
        self.continuation_token: str | None = None

    def __iter__(self) -> "_PageIterator":
        return self

    def __next__(self) -> Iterator[dict]:
        if self._pos >= len(self._items) and self._pos > 0:
            raise StopIteration
        page = self._items[self._pos : self._pos + self._size]
        self._pos += self._size
        self.continuation_token = str(self._pos) if self._pos < len(self._items) else None
        return iter(page)


class _ItemPaged(list):
    def __init__(self, items: list[dict], page_size: int):
        super().__init__(items)
        self._page_size = page_size

    def by_page(self, continuation_token: str | None = None) -> _PageIterator:
        start = int(continuation_token) if continuation_token and continuation_token.isdigit() else 0
        return _PageIterator(list(self), self._page_size, start)


class FakeCosmosContainer:
    def __init__(self, partition_key: str):
        self._pk = partition_key
        self._items: dict[tuple[Any, str], dict] = {}

    def _key(self, body: dict) -> tuple[Any, str]:
        return (body.get(self._pk), body["id"])

    def create_item(self, body: dict, **_: Any) -> dict:
        with _LOCK:
            self._items[self._key(body)] = dict(body)
        return body

    def upsert_item(self, body: dict, **_: Any) -> dict:
        return self.create_item(body)

    def read_item(self, item: str, partition_key: Any, **_: Any) -> dict:
        with _LOCK:
            doc = self._items.get((partition_key, item))
        if doc is None:
            raise CosmosResourceNotFoundError(message="Not found")
        return dict(doc)

    def delete_item(self, item: str, partition_key: Any, **_: Any) -> None:
        with _LOCK:
            if self._items.pop((partition_key, item), None) is None:
                raise CosmosResourceNotFoundError(message="Not found")

    def query_items(
        self,
        query: str,
        parameters: list[dict[str, Any]] | None = None,
        partition_key: Any = None,
        max_item_count: int | None = None,
        **_: Any,
    ) -> _ItemPaged:
        predicate, order_field, descending = _cosmos_filter(query, parameters)
        with _LOCK:
            docs = [dict(d) for d in self._items.values()]
        if partition_key is not None:
            docs = [d for d in docs if d.get(self._pk) == partition_key]
        docs = [d for d in docs if predicate(d)]
        if order_field:
            docs.sort(key=lambda d: (d.get(order_field) is None, d.get(order_field) or ""), reverse=descending)
        return _ItemPaged(docs, max_item_count or 100)


# --------------------------------------------------------------------------- AI Search

_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = set(
    "a an and are as at be by can do does for from has have how i in is it its of on or our "
    "should that the their there this to was we what when where which who will with you your "
    "my me us any about after before".split()
)


def _terms(text: str) -> list[str]:
    words = []
    for w in _WORD.findall(text.lower()):
        if w in _STOPWORDS or len(w) < 2:
            continue
        # light stemming so "policies" matches "policy" and "days" matches "day"
        for suffix in ("ies", "es", "s"):
            if w.endswith(suffix) and len(w) > len(suffix) + 2:
                w = w[: -len(suffix)] + ("y" if suffix == "ies" else "")
                break
        words.append(w)
    return words


def _odata_predicate(expr: str | None):
    """Supports the filters the app sends: `a eq 'x' or b eq 'y'`, `a eq 'x' and b eq 'y'`,
    and the always-false `document_category eq null and document_category ne null`."""
    if not expr:
        return lambda d: True
    if "eq null" in expr and "ne null" in expr:
        return lambda d: False

    def clause(text: str):
        m = re.match(r"^\s*(\w+)\s+eq\s+'((?:[^']|'')*)'\s*$", text)
        if not m:
            raise ValueError(f"Demo search cannot evaluate filter: {text!r}")
        name, value = m.group(1), m.group(2).replace("''", "'")
        return lambda d: d.get(name) == value

    alternatives = []
    for part in re.split(r"\s+or\s+", expr):
        clauses = [clause(c) for c in re.split(r"\s+and\s+", part)]
        alternatives.append(lambda d, clauses=clauses: all(c(d) for c in clauses))
    return lambda d: any(alt(d) for alt in alternatives)


class FakeSearchClient:
    def __init__(self) -> None:
        self._docs: dict[str, dict] = {}

    def upload_documents(self, documents: list[dict]) -> list:
        with _LOCK:
            for d in documents:
                self._docs[d["id"]] = dict(d)
        return []

    def merge_or_upload_documents(self, documents: list[dict]) -> list:
        with _LOCK:
            for d in documents:
                self._docs.setdefault(d["id"], {}).update(d)
        return []

    def delete_documents(self, documents: list[dict]) -> list:
        with _LOCK:
            for d in documents:
                self._docs.pop(d["id"], None)
        return []

    def search(
        self,
        search_text: str = "*",
        filter: str | None = None,  # noqa: A002 - mirrors the SDK keyword
        top: int = 50,
        select: list[str] | None = None,
        query_type: str | None = None,
        **_: Any,
    ) -> list[dict]:
        if query_type == "semantic":
            # Same as an index without a semantic configuration: the app falls back to hybrid.
            raise ValueError("Semantic ranking is not available in demo mode")
        predicate = _odata_predicate(filter)
        with _LOCK:
            docs = [d for d in self._docs.values() if predicate(d)]

        if search_text.strip() in ("", "*"):
            scored = [(1.0, d) for d in docs]
        else:
            query_terms = set(_terms(search_text))
            n_docs = max(1, len(docs))
            doc_freq: Counter[str] = Counter()
            doc_terms = {}
            for d in docs:
                terms = _terms(f"{d.get('section_heading') or ''} {d.get('content', '')}")
                doc_terms[d["id"]] = Counter(terms)
                doc_freq.update(set(terms))
            scored = []
            for d in docs:
                counts = doc_terms[d["id"]]
                length = sum(counts.values()) or 1
                score = 0.0
                for t in query_terms:
                    if counts[t]:
                        idf = math.log(1 + (n_docs - doc_freq[t] + 0.5) / (doc_freq[t] + 0.5))
                        tf = counts[t] * 2.2 / (counts[t] + 1.2 * (0.25 + 0.75 * length / 120))
                        score += idf * tf
                if score > 0:
                    scored.append((score, d))
            scored.sort(key=lambda pair: pair[0], reverse=True)

        results = []
        for score, d in scored[:top]:
            row = {k: v for k, v in d.items() if not select or k in select or k == "id"}
            row["@search.score"] = round(score, 4)
            results.append(row)
        return results


# --------------------------------------------------------------------------- Document Intelligence


@dataclass
class _Region:
    page_number: int


@dataclass
class _Paragraph:
    content: str
    role: str | None = None
    bounding_regions: list[_Region] = field(default_factory=list)


@dataclass
class _AnalyzeResult:
    content: str
    paragraphs: list[_Paragraph]
    pages: list[Any]
    tables: list[Any] = field(default_factory=list)


class _Poller:
    def __init__(self, result: _AnalyzeResult):
        self._result = result

    def result(self) -> _AnalyzeResult:
        return self._result


_HEADING_LINE = re.compile(r"^(#{1,6}\s+.+|[A-Z0-9][A-Z0-9 &/,.\-()']{3,80}:?|\d+(\.\d+)*\.?\s+[A-Z].{2,80})$")


def _paragraphs_from_text(text: str, page: int = 1) -> list[_Paragraph]:
    paragraphs = []
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block:
            continue
        lines = block.splitlines()
        first = lines[0].strip()
        if len(first) <= 90 and _HEADING_LINE.match(first) and not first.endswith("."):
            paragraphs.append(_Paragraph(first.lstrip("# ").rstrip(":"), "sectionHeading", [_Region(page)]))
            rest = " ".join(l.strip() for l in lines[1:]).strip()
            if rest:
                paragraphs.append(_Paragraph(rest, None, [_Region(page)]))
        else:
            paragraphs.append(_Paragraph(" ".join(l.strip() for l in lines), None, [_Region(page)]))
    return paragraphs


def _docx_paragraphs(data: bytes) -> list[_Paragraph]:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    paragraphs = []
    for p in root.iter(f"{{{ns['w']}}}p"):
        text = "".join(t.text or "" for t in p.iter(f"{{{ns['w']}}}t")).strip()
        if not text:
            continue
        style = p.find("w:pPr/w:pStyle", ns)
        style_name = style.get(f"{{{ns['w']}}}val", "") if style is not None else ""
        role = "title" if style_name == "Title" else "sectionHeading" if style_name.startswith("Heading") else None
        paragraphs.append(_Paragraph(text, role, [_Region(1)]))
    return paragraphs


def _pdf_paragraphs(data: bytes) -> tuple[list[_Paragraph], int]:
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - pypdf is in requirements.txt
        return [], 1
    reader = PdfReader(io.BytesIO(data))
    paragraphs: list[_Paragraph] = []
    for number, page in enumerate(reader.pages, start=1):
        paragraphs.extend(_paragraphs_from_text(page.extract_text() or "", number))
    return paragraphs, max(1, len(reader.pages))


class FakeDocumentIntelligence:
    def begin_analyze_document(self, model_id: str, body: bytes, **_: Any) -> _Poller:
        pages = 1
        if body[:4] == b"%PDF":
            paragraphs, pages = _pdf_paragraphs(body)
        elif body[:2] == b"PK":
            paragraphs = _docx_paragraphs(body)
        else:
            # Images need real OCR, which only Azure Document Intelligence provides.
            paragraphs = []
        content = "\n\n".join(p.content for p in paragraphs)
        return _Poller(_AnalyzeResult(content=content, paragraphs=paragraphs, pages=[None] * pages))


# --------------------------------------------------------------------------- Azure OpenAI


@dataclass
class _Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass
class _Embedding:
    embedding: list[float]


@dataclass
class _EmbeddingResponse:
    data: list[_Embedding]
    usage: _Usage


@dataclass
class _Delta:
    content: str | None


@dataclass
class _Choice:
    delta: _Delta


@dataclass
class _StreamChunk:
    choices: list[_Choice]
    usage: _Usage | None = None


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


class _Embeddings:
    def create(self, model: str, input: list[str], **_: Any) -> _EmbeddingResponse:  # noqa: A002
        vectors = []
        for text in input:
            digest = hashlib.sha256(text.encode()).digest()
            vectors.append(_Embedding([b / 255 for b in digest[:16]]))
        tokens = sum(_tokens(t) for t in input)
        return _EmbeddingResponse(vectors, _Usage(prompt_tokens=tokens, total_tokens=tokens))


_NO_ANSWER = "I don't have enough information to answer that."
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
_CHUNK_HEADER = re.compile(r"^### \[(\d+)\] (.+?)(?: p\.(\d+))?$", re.MULTILINE)


def _prose(body: str) -> str:
    """Keep running text only: drop bracketed labels, table rows and title-only paragraphs."""
    kept = []
    for block in re.split(r"\n\s*\n", body):
        lines = [l.strip() for l in block.splitlines() if l.strip() and not l.strip().startswith("|")]
        text = re.sub(r"^\[[^\]]*\]\s*", "", " ".join(lines))
        if re.search(r"[.!?](\s|$)", text):
            kept.append(text)
    return " ".join(kept)


def extractive_answer(question: str, context: str) -> str:
    """Pick the 2-3 context sentences that best match the question, each cited [n]."""
    query = set(_terms(question))
    if not query:
        return _NO_ANSWER
    headers = list(_CHUNK_HEADER.finditer(context))
    candidates: list[tuple[float, int, int, str]] = []
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(context)
        body = context[header.end() : end].strip()
        for position, sentence in enumerate(_SENTENCE.split(_prose(body))):
            sentence = sentence.strip(" -*|")
            words = set(_terms(sentence))
            if len(sentence) < 25 or not words:
                continue
            overlap = len(query & words)
            if overlap < (2 if len(query) >= 3 else 1):
                continue
            score = overlap / math.sqrt(len(words)) + (0.2 if i == 0 else 0)
            candidates.append((score, int(header.group(1)), position, sentence))
    if not candidates:
        return _NO_ANSWER
    candidates.sort(key=lambda c: c[0], reverse=True)
    best = candidates[0][0]
    picked = [c for c in candidates[:3] if c[0] >= best * 0.45]
    picked.sort(key=lambda c: (c[1], c[2]))
    parts = []
    for _, source, _, sentence in picked:
        if not sentence.endswith((".", "!", "?")):
            sentence += "."
        parts.append(f"{sentence} [{source}]")
    return " ".join(parts)


class _Completions:
    def create(self, model: str, messages: list[dict], stream: bool = False, **_: Any):
        user = messages[-1]["content"] if messages else ""
        context, _, question = user.partition("\n\nQuestion: ")
        answer = extractive_answer(question, context)
        prompt_tokens = sum(_tokens(m.get("content", "")) for m in messages)
        completion_tokens = _tokens(answer)

        def generator() -> Iterator[_StreamChunk]:
            for word in re.findall(r"\S+\s*", answer):
                yield _StreamChunk([_Choice(_Delta(word))])
            yield _StreamChunk([], _Usage(prompt_tokens, completion_tokens, prompt_tokens + completion_tokens))

        return generator()


class _Chat:
    def __init__(self) -> None:
        self.completions = _Completions()


class FakeOpenAI:
    def __init__(self) -> None:
        self.embeddings = _Embeddings()
        self.chat = _Chat()


# --------------------------------------------------------------------------- Content Safety


@dataclass
class _CategoryResult:
    category: str
    severity: int = 0


@dataclass
class _SafetyResult:
    categories_analysis: list[_CategoryResult]


class FakeContentSafety:
    def analyze_text(self, _options: Any) -> _SafetyResult:
        return _SafetyResult([_CategoryResult(c) for c in ("Hate", "SelfHarm", "Sexual", "Violence")])


# --------------------------------------------------------------------------- startup seed

SAMPLE_DIR = Path(__file__).resolve().parents[3] / "sample-documents"
_SEED_EXTENSIONS = {".txt": "text/plain"}


async def seed_sample_documents() -> int:
    """Upload and index the plain-text sample documents as the admin user, so the demo has
    something to search as soon as it starts. Returns the number of documents loaded."""
    from app.models.roles import DEMO_USERS
    from app.services.ingestion import extract_and_index, upload_document

    if not SAMPLE_DIR.is_dir():
        return 0
    owner = DEMO_USERS["admin"]["id"]
    count = 0
    for path in sorted(SAMPLE_DIR.glob("*/*")):
        content_type = _SEED_EXTENSIONS.get(path.suffix.lower())
        if content_type is None:
            continue
        doc = await upload_document(
            file_bytes=path.read_bytes(),
            filename=path.name,
            content_type=content_type,
            category=path.parent.name,
            user_id=owner,
        )
        await extract_and_index(doc["id"])
        count += 1
    return count


def seed_usage_history(days: int = 14) -> None:
    """Give the usage dashboards two weeks of plausible history for the three demo users."""
    import random
    from datetime import datetime, timedelta, timezone

    from app.core.azure_clients import get_usage_container
    from app.models.roles import DEMO_USERS

    rng = random.Random(42)  # same numbers on every start
    container = get_usage_container()
    today = datetime.now(timezone.utc).date()
    daily_queries = {"admin": 6, "analyst": 11, "viewer": 4}
    for key, user in DEMO_USERS.items():
        for offset in range(days, 0, -1):
            day = today - timedelta(days=offset)
            if day.weekday() >= 5 and rng.random() < 0.7:
                continue  # quieter weekends
            queries = max(1, int(daily_queries[key] * rng.uniform(0.5, 1.5)))
            prompt = queries * rng.randint(650, 1100)
            completion = queries * rng.randint(60, 160)
            container.upsert_item(
                body={
                    "id": f"{user['id']}_{day.isoformat()}",
                    "user_id": user["id"],
                    "date": day.isoformat(),
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "total_tokens": prompt + completion,
                    "embedding_tokens": 0,
                    "query_count": queries,
                }
            )
