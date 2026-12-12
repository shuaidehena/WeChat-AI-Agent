"""Lazy embeddings and process-wide serialized Chroma collection access."""
import os
import hashlib
import threading
import warnings
import chromadb
from chromadb.config import Settings
from memory.embedding import get_embedding_model
from context.context_guard import ContextGuard

_chroma_lock = threading.RLock()
_chroma_clients = {}


def get_chroma_lock():
    return _chroma_lock


def get_chroma_client(persist_dir):
    path = os.path.normcase(os.path.realpath(persist_dir))
    with _chroma_lock:
        if path not in _chroma_clients:
            _chroma_clients[path] = chromadb.PersistentClient(
                path=path, settings=Settings(anonymized_telemetry=False))
        return _chroma_clients[path]


def _get_embedding():
    return get_embedding_model()


class EmbeddingDimensionGuard:
    """Fail closed on incompatible vectors; never reset or erase existing data."""
    def __init__(self):
        self.broken = False
        self._observed_dimension = None

    def trip(self, detail):
        if not self.broken:
            warnings.warn("Embedding dimension/model mismatch; vector lookup disabled until reindex/restart: " + str(detail), RuntimeWarning)
        self.broken = True

    def check(self, collection, vector, model=""):
        if self.broken:
            return False
        with get_chroma_lock():
            metadata = dict(collection.metadata or {})
            expected = metadata.get("embedding_dim", self._observed_dimension)
            if expected is None and collection.count():
                stored = collection.get(limit=1, include=["embeddings"]).get("embeddings")
                if stored is not None and len(stored):
                    expected = len(stored[0])
                    self._observed_dimension = expected
            stored_model = metadata.get("embedding_model", "")
            if ((expected is not None and int(expected) != len(vector))
                    or (model and stored_model and stored_model != model)):
                self.trip(f"stored={expected}/{stored_model}, query={len(vector)}/{model}")
                return False
            return True

    def record(self, collection, vector, model=""):
        with get_chroma_lock():
            metadata = dict(collection.metadata or {})
            changes = {"embedding_dim": len(vector)}
            if model:
                changes["embedding_model"] = model
            if any(metadata.get(k) != v for k, v in changes.items()):
                # Chroma rejects hnsw:space even if its value is unchanged.
                editable = {k: v for k, v in metadata.items() if not k.startswith("hnsw:")}
                collection.modify(metadata={**editable, **changes})


class VectorMemory:
    def __init__(self, friend_id: str, persist_dir: str = None):
        if not ContextGuard.require_friend_id(friend_id, "向量记忆"):
            raise ValueError("invalid friend_id")
        self.friend_id = friend_id
        self.collection_name = self._safe_name(f"friend_{friend_id}")
        self._persist_dir = persist_dir or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "storage", "vector_db", "chroma")
        self._client = get_chroma_client(self._persist_dir)
        with get_chroma_lock():
            self._collection = self._client.get_or_create_collection(
                name=self.collection_name, metadata={"friend_id": friend_id})
        self._embedding = None
        self._dimension_guard = EmbeddingDimensionGuard()

    def _encoder(self):
        if self._embedding is None:
            self._embedding = _get_embedding()
        return self._embedding

    def _model_name(self):
        return getattr(self._embedding, "name", "") if self._embedding is not None else ""

    def _write(self, ids, texts, metadatas, *, update=False):
        if self._dimension_guard.broken:
            raise ValueError("Embedding dimension circuit is open; reindex required")
        vectors = self._encoder().encode_batch(texts)
        with get_chroma_lock():
            if not all(self._dimension_guard.check(self._collection, vec, self._model_name()) for vec in vectors):
                raise ValueError("Embedding dimension/model mismatch")
            try:
                method = self._collection.update if update else self._collection.upsert
                method(ids=ids, documents=texts, embeddings=vectors,
                       metadatas=[m or {"type": "fact"} for m in metadatas])
                self._dimension_guard.record(self._collection, vectors[0], self._model_name())
            except Exception as exc:
                if "dimension" in str(exc).lower():
                    self._dimension_guard.trip(exc)
                raise

    def add(self, text: str, metadata: dict = None) -> str:
        mem_id = hashlib.md5(text.encode()).hexdigest()[:12]
        self._write([mem_id], [text], [metadata or {}])
        return mem_id

    def add_batch(self, texts: list[str], metadatas: list[dict] = None):
        if not texts:
            return
        if metadatas is not None and len(metadatas) != len(texts):
            raise ValueError("texts and metadatas must have equal lengths")
        unique = {hashlib.md5(text.encode()).hexdigest()[:12]: (text, meta)
                  for text, meta in zip(texts, metadatas or [{} for _ in texts])}
        self._write(list(unique), [v[0] for v in unique.values()], [v[1] for v in unique.values()])

    def search(self, query: str, limit: int = 5, *, query_embedding: list[float] | None = None) -> list[dict]:
        if limit <= 0 or self._dimension_guard.broken or self.count() == 0:
            return []
        vector = query_embedding if query_embedding is not None else self._encoder().encode(query)
        with get_chroma_lock():
            if not self._dimension_guard.check(self._collection, vector, self._model_name()):
                return []
            try:
                results = self._collection.query(query_embeddings=[vector], n_results=min(limit, self._collection.count()))
            except Exception as exc:
                if "dimension" in str(exc).lower():
                    self._dimension_guard.trip(exc)
                    return []
                raise
        items = []
        for i, doc in enumerate((results.get("documents") or [[]])[0]):
            items.append({"id": results["ids"][0][i], "text": doc,
                          "metadata": (results.get("metadatas") or [[]])[0][i] or {},
                          "score": round(1.0 - results["distances"][0][i] / 2, 3)})
        return items

    @staticmethod
    def _safe_name(name: str) -> str:
        return name if name.isascii() else "friend_" + hashlib.md5(name.encode()).hexdigest()[:8]

    def update(self, mem_id: str, text: str, metadata: dict = None) -> None:
        self._write([mem_id], [text], [metadata or {}], update=True)

    def delete(self, mem_id: str) -> None:
        with get_chroma_lock():
            self._collection.delete(ids=[mem_id])

    def list_all(self, limit: int = 100) -> list[dict]:
        if limit <= 0:
            return []
        with get_chroma_lock():
            raw = self._collection.get(limit=limit, include=["documents", "metadatas"])
        return [{"id": ident, "text": doc, "metadata": meta or {}}
                for ident, doc, meta in zip(raw.get("ids") or [], raw.get("documents") or [], raw.get("metadatas") or []) if doc]

    def count(self) -> int:
        with get_chroma_lock():
            return self._collection.count()

    def clear(self):
        with get_chroma_lock():
            ids = self._collection.get(include=[])["ids"]
            if ids:
                self._collection.delete(ids=ids)

    def delete_collection(self):
        with get_chroma_lock():
            self._client.delete_collection(self.collection_name)


# ========== 独立测试 ==========

if __name__ == "__main__":
    import tempfile

    # 用临时目录测试
    tmp = tempfile.mkdtemp()
    vm = VectorMemory("test_friend", persist_dir=tmp)

    vm.add("张三喜欢打篮球", {"type": "interest"})
    vm.add("张三正在准备考研数学", {"type": "fact"})
    vm.add("张三上周去了长沙旅游", {"type": "event"})

    print("\n查询: 喜欢什么运动")
    for r in vm.search("喜欢什么运动"):
        print(f"  [{r['score']}] {r['text']}")

    print("\n查询: 最近学习怎么样")
    for r in vm.search("最近学习怎么样"):
        print(f"  [{r['score']}] {r['text']}")

    print("\n查询: 最近去了哪里")
    for r in vm.search("最近去了哪里"):
        print(f"  [{r['score']}] {r['text']}")
