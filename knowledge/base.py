"""本地个人知识库。

资料位于 ``storage/knowledge/sources``，访问策略位于
``storage/knowledge/access.json``。文档只在策略明确授权后才会进入回复。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from memory.vector_memory import get_chroma_client, get_chroma_lock, EmbeddingDimensionGuard
from memory.style_context import file_signature
from utils.atomic_io import write_json_atomic, write_text_atomic

from memory.embedding import get_embedding_model


_knowledge_locks = {}


SUPPORTED_SUFFIXES = {".md", ".txt", ".json"}
DEFAULT_POLICY = {
    "default_access": "private",
    "default_allowed_contacts": [],
    "files": {},
}


class PersonalKnowledgeBase:
    """独立于好友记忆的个人知识库。"""

    COLLECTION_NAME = "personal_knowledge"

    def __init__(
        self,
        storage_dir: str = "storage",
        embedding_model=None,
        chunk_size: int = 500,
        chunk_overlap: int = 80,
    ):
        root = Path(storage_dir).resolve()
        self.root = root / "knowledge"
        self.source_dir = self.root / "sources"
        self.policy_path = self.root / "access.json"
        self.persist_dir = root / "vector_db" / "chroma"
        self.chunk_size = max(100, int(chunk_size))
        self.chunk_overlap = max(0, min(int(chunk_overlap), self.chunk_size // 2))
        self._embedding = embedding_model
        self._collection = None
        with get_chroma_lock():
            self._lock = _knowledge_locks.setdefault(str(self.root), threading.RLock())
        self._policy_cache = None
        self._dimension_guard = EmbeddingDimensionGuard()

    def ensure_layout(self) -> None:
        with get_chroma_lock():
            self.source_dir.mkdir(parents=True, exist_ok=True)
            self.persist_dir.mkdir(parents=True, exist_ok=True)
            if not self.policy_path.exists():
                write_json_atomic(str(self.policy_path), DEFAULT_POLICY)

    @property
    def collection(self):
        with get_chroma_lock():
            if self._collection is None:
                self.ensure_layout()
                client = get_chroma_client(self.persist_dir)
                self._collection = client.get_or_create_collection(
                    name=self.COLLECTION_NAME,
                    metadata={"kind": "personal_knowledge", "hnsw:space": "cosine"})
            return self._collection

    @property
    def embedding(self):
        if self._embedding is None:
            self._embedding = get_embedding_model()
        return self._embedding

    def load_policy(self) -> dict:
        with self._lock:
            self.ensure_layout()
            signature = file_signature(self.policy_path)
            if self._policy_cache and self._policy_cache[0] == signature:
                return deepcopy(self._policy_cache[1])
            try:
                raw = json.loads(self.policy_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"知识库权限配置无效: {self.policy_path}: {exc}") from exc
            result = self._validate_policy(raw)
            self._policy_cache = (signature, result)
            return deepcopy(result)

    def _validate_policy(self, raw):
        if not isinstance(raw, dict):
            raise ValueError("知识库权限配置必须是 JSON 对象")
        result = {**deepcopy(DEFAULT_POLICY), **deepcopy(raw)}
        if result["default_access"] not in {"private", "allowlist", "all"}:
            raise ValueError("default_access 只能是 private、allowlist 或 all")
        if not isinstance(result["files"], dict):
            raise ValueError("files 必须是 JSON 对象")
        self._file_policy(result, "")
        for source in result["files"]:
            self._source_path(source)
            self._file_policy(result, source)
        return result

    def _source_path(self, rel_path):
        if not isinstance(rel_path, str) or not rel_path or "\\" in rel_path or ":" in rel_path:
            raise ValueError("文档路径无效")
        relative = Path(rel_path)
        base = self.source_dir.resolve()
        path = (base / relative).resolve()
        if relative.is_absolute() or ".." in relative.parts or not path.is_relative_to(base) or path == base:
            raise ValueError("文档必须位于 sources 目录内")
        if path.suffix.lower() not in SUPPORTED_SUFFIXES or path.name.lower().endswith(".meta.json"):
            raise ValueError("不支持的文档类型")
        return path

    def _source_files(self):
        if not self.source_dir.exists():
            return []
        root = self.source_dir.resolve()
        return sorted(path for path in root.rglob("*") if path.is_file()
                      and path.resolve().is_relative_to(root)
                      and path.suffix.lower() in SUPPORTED_SUFFIXES
                      and not path.name.lower().endswith(".meta.json"))

    def allowed_sources(self, friend_id, friend_name=""):
        policy = self.load_policy()
        return [path.relative_to(self.source_dir.resolve()).as_posix() for path in self._source_files()
                if self.is_allowed(self._file_policy(policy, path.relative_to(self.source_dir.resolve()).as_posix()), friend_id, friend_name)]

    def has_authorized_documents(self, friend_id, friend_name=""):
        sources = self.allowed_sources(friend_id, friend_name)
        if not sources:
            return False
        with get_chroma_lock():
            return bool(self.collection.get(where={"source": {"$in": sources}}, limit=1, include=[])["ids"])

    def save_policy(self, policy: dict) -> dict:
        result = self._validate_policy(policy)
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with get_chroma_lock():
                write_json_atomic(str(self.policy_path), result)
            self._policy_cache = None
        return deepcopy(result)

    def save_document(self, rel_path: str, content: str) -> Path:
        path = self._source_path(rel_path)
        if not isinstance(content, str):
            raise ValueError("文档内容必须是文本")
        if path.suffix.lower() == ".json":
            json.loads(content)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(str(path), content)
        return path

    def delete_document(self, rel_path: str) -> bool:
        path = self._source_path(rel_path)
        with self._lock:
            if not path.is_file():
                return False
            with get_chroma_lock():
                self.collection.delete(where={"source": path.relative_to(self.source_dir.resolve()).as_posix()})
            path.unlink()
            return True

    def list_documents(self) -> list[dict]:
        policy = self.load_policy()
        with get_chroma_lock():
            rows = self.collection.get(include=["metadatas"])
        counts = {}
        for metadata in rows.get("metadatas") or []:
            source = (metadata or {}).get("source", "")
            counts[source] = counts.get(source, 0) + 1
        result = []
        for path in self._source_files():
            source = path.relative_to(self.source_dir.resolve()).as_posix()
            stat = path.stat()
            result.append({"source": source, "rel_path": source, "name": source, "filename": source,
                           "policy": self._file_policy(policy, source), "chunk_count": counts.get(source, 0),
                           "chunks": counts.get(source, 0), "size": stat.st_size, "mtime": stat.st_mtime})
        return result

    def import_all(self) -> dict:
        """增量索引 sources 文件，保留未变化向量并清理删除的源。"""
        with self._lock:
            policy = self.load_policy()
            files = self._source_files()

            imported_sources: set[str] = set()
            chunk_total = 0
            for path in files:
                source = path.relative_to(self.source_dir).as_posix()
                text = self._read_document(path)
                chunks = self.chunk_text(text, self.chunk_size, self.chunk_overlap)
                imported_sources.add(source)
                self._replace_source(source, chunks, self._file_policy(policy, source))
                chunk_total += len(chunks)

            with get_chroma_lock():
                existing = self.collection.get(include=["metadatas"])
                deleted = {str((metadata or {}).get("source", "")) for metadata in existing.get("metadatas") or []}
                for source in deleted - imported_sources - {""}:
                    self.collection.delete(where={"source": source})

            return {"files": len(files), "chunks": chunk_total}

    def search(
        self,
        query: str,
        friend_id: str,
        friend_name: str = "",
        limit: int = 4,
        min_score: float | None = None,
        *, query_embedding: list[float] | None = None,
    ) -> list[dict]:
        """检索当前联系人获准使用的知识片段。"""
        query = (query or "").strip()
        if not query or limit <= 0 or self._dimension_guard.broken:
            return []
        sources = self.allowed_sources(friend_id, friend_name)
        if not sources:
            return []
        with get_chroma_lock():
            count = self.collection.count()
            has_index = count and self.collection.get(where={"source": {"$in": sources}}, limit=1, include=[])["ids"]
        if not has_index:
            return []
        if min_score is None:
            min_score = float(os.getenv("WECHAT_KNOWLEDGE_MIN_SCORE", "0.35"))
        min_score = max(0.0, min(1.0, float(min_score)))

        vector = query_embedding if query_embedding is not None else self.embedding.encode(query)
        model = getattr(self._embedding, "name", "") if self._embedding is not None else ""
        with get_chroma_lock():
            if not self._dimension_guard.check(self.collection, vector, model):
                return []
            try:
                result = self.collection.query(query_embeddings=[vector], n_results=min(count, limit),
                    where={"source": {"$in": sources}}, include=["documents", "metadatas", "distances"])
            except Exception as exc:
                if "dimension" in str(exc).lower():
                    self._dimension_guard.trip(exc)
                    return []
                raise
        # Recheck policy after I/O, including revocations while encoding/querying.
        live_policy = self.load_policy()
        live_sources = set(self.allowed_sources(friend_id, friend_name))
        items: list[dict] = []
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        for index, document in enumerate(documents):
            metadata = metadatas[index] if index < len(metadatas) else {}
            source = (metadata or {}).get("source", "")
            if source not in live_sources or not self.is_allowed(self._file_policy(live_policy, source), friend_id, friend_name):
                continue
            distance = distances[index] if index < len(distances) else 2.0
            score = max(0.0, min(1.0, 1.0 - float(distance)))
            if score < min_score:
                continue
            items.append({
                "text": document,
                "source": (metadata or {}).get("source", ""),
                "score": round(score, 3),
                "sensitivity": self._file_policy(live_policy, source)["sensitivity"],
            })
            if len(items) >= limit:
                break
        return items

    @staticmethod
    def is_allowed(metadata: dict, friend_id: str, friend_name: str = "") -> bool:
        access = str(metadata.get("access", "private")).lower()
        allowed = PersonalKnowledgeBase._decode_contacts(
            metadata.get("allowed_contacts", "[]")
        )
        identities = {
            value.strip().casefold()
            for value in (friend_id, friend_name)
            if value and value.strip()
        }
        explicitly_allowed = "*" in allowed or bool(identities.intersection(allowed))
        if str(metadata.get("sensitivity", "normal")).lower() == "sensitive":
            return explicitly_allowed
        if access == "all":
            return True
        if access == "allowlist":
            return explicitly_allowed
        return False

    @staticmethod
    def chunk_text(text: str, size: int = 500, overlap: int = 80) -> list[str]:
        text = "\n".join(line.rstrip() for line in (text or "").splitlines()).strip()
        if not text:
            return []
        size = max(100, int(size))
        overlap = max(0, min(int(overlap), size // 2))
        chunks: list[str] = []
        start = 0
        while start < len(text):
            end = min(len(text), start + size)
            if end < len(text):
                candidates = [text.rfind(mark, start + size // 2, end) for mark in ("\n\n", "\n", "。", "！", "？", ";", "；")]
                boundary = max(candidates)
                if boundary > start:
                    end = boundary + (2 if text.startswith("\n\n", boundary) else 1)
            chunk = text[start:end].strip()
            if chunk and (not chunks or chunk != chunks[-1]):
                chunks.append(chunk)
            if end >= len(text):
                break
            start = max(start + 1, end - overlap)
        return chunks

    def _replace_source(self, source: str, chunks: list[str], file_policy: dict) -> None:
        source_hash = hashlib.sha256("\n".join(chunks).encode("utf-8")).hexdigest()
        metadata = {"source": source, "source_hash": source_hash, "access": file_policy["access"],
                    "allowed_contacts": json.dumps(file_policy["allowed_contacts"], ensure_ascii=False),
                    "sensitivity": file_policy["sensitivity"]}
        with get_chroma_lock():
            existing = self.collection.get(where={"source": source}, include=["metadatas"])
        old_meta = existing.get("metadatas") or []
        if len(old_meta) == len(chunks) and all(all((m or {}).get(k) == v for k, v in metadata.items()) for m in old_meta):
            return
        if not chunks:
            with get_chroma_lock():
                self.collection.delete(where={"source": source})
            return
        if self._dimension_guard.broken:
            raise ValueError("Embedding dimension circuit is open; reindex required")
        # Policy-only changes need no new embeddings either.
        if len(old_meta) == len(chunks) and all((m or {}).get("source_hash") == source_hash for m in old_meta):
            with get_chroma_lock():
                self.collection.update(ids=existing["ids"], metadatas=[dict(metadata, chunk_index=m.get("chunk_index", i)) for i, m in enumerate(old_meta)])
            return
        vectors = self.embedding.encode_batch(chunks)
        model = getattr(self.embedding, "name", "")
        ids = [hashlib.sha256(f"{source}:{i}:{source_hash}".encode()).hexdigest()[:24] for i in range(len(chunks))]
        with get_chroma_lock():
            if not all(self._dimension_guard.check(self.collection, vector, model) for vector in vectors):
                raise ValueError("Embedding dimension/model mismatch")
            self.collection.upsert(ids=ids, documents=chunks, embeddings=vectors,
                                   metadatas=[dict(metadata, chunk_index=i) for i in range(len(chunks))])
            self._dimension_guard.record(self.collection, vectors[0], model)
            stale = list(set(existing["ids"]) - set(ids))
            if stale:
                self.collection.delete(ids=stale)

    def _file_policy(self, policy: dict, source: str) -> dict:
        override = policy.get("files", {}).get(source, {})
        if not isinstance(override, dict):
            raise ValueError(f"文件权限必须是对象: {source}")
        access = override.get("access", policy.get("default_access", "private"))
        if access not in {"private", "allowlist", "all"}:
            raise ValueError(f"无效 access: {source}: {access}")
        contacts = override.get(
            "allowed_contacts", policy.get("default_allowed_contacts", [])
        )
        if not isinstance(contacts, list) or not all(isinstance(x, str) for x in contacts):
            raise ValueError(f"allowed_contacts 必须是字符串数组: {source}")
        sensitivity = str(override.get("sensitivity", "normal")).lower()
        if sensitivity not in {"normal", "sensitive"}:
            raise ValueError(f"无效 sensitivity: {source}: {sensitivity}")
        return {
            "access": access,
            "allowed_contacts": contacts,
            "sensitivity": sensitivity,
        }

    @staticmethod
    def _decode_contacts(value: Any) -> set[str]:
        if isinstance(value, list):
            contacts = value
        else:
            try:
                contacts = json.loads(str(value or "[]"))
            except json.JSONDecodeError:
                contacts = []
        return {
            str(item).strip().casefold()
            for item in contacts
            if str(item).strip()
        }

    def _read_document(self, path: Path) -> str:
        raw = self._read_text(path)
        if path.suffix.lower() != ".json":
            return raw
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 文档无效: {path}: {exc}") from exc
        lines: list[str] = []
        self._flatten_json(data, lines)
        return "\n".join(lines)

    @staticmethod
    def _read_text(path: Path) -> str:
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                return path.read_text(encoding=encoding)
            except UnicodeDecodeError:
                continue
        raise ValueError(f"无法识别文件编码: {path}")

    @classmethod
    def _flatten_json(cls, value: Any, lines: list[str], prefix: str = "") -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                cls._flatten_json(item, lines, f"{prefix}.{key}" if prefix else str(key))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                cls._flatten_json(item, lines, f"{prefix}[{index}]")
        elif value is not None:
            lines.append(f"{prefix}: {value}" if prefix else str(value))
