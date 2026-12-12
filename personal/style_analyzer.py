"""Personal voice statistics and optional evidence-backed, full-history synthesis."""

import re
from collections import Counter
from pathlib import Path
from statistics import median

from memory.profile_reviews import claims_in
from personal.style_schema import PersonalStyle
from personal.style_storage import StyleStorage
from personal.example_selector import ExampleSelector
from personal.full_history import FullHistoryAnalysis, fingerprint
from personal.history_reader import chat_text

PARTICLES = ("哈", "啊", "呢", "吧", "嘛", "哦", "嗯", "呗", "咯", "呀", "哇", "勒")
EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF]")


class StyleAnalyzer:
    """Only explicit model analysis sends the owner's texts to the profile provider."""

    def __init__(self, storage: StyleStorage = None, use_llm: bool = True, *, progress=None, cache_dir=None):
        self._storage = storage or StyleStorage()
        self._selector = ExampleSelector()
        self._llm = None
        self._use_llm = use_llm
        self.progress = progress
        self.cache_dir = cache_dir

    def analyze(self, messages: list[dict], history_for_examples: list[dict] = None, *,
                stats_only: bool = False) -> PersonalStyle:
        """Analyze every valid outgoing text. Other speakers are used only for local examples."""
        own = [{**row, "text": text, "time": str(row.get("time") or row.get("timestamp") or "")}
               for row in messages if row.get("sender") in ("me", "我") and (text := chat_text(row))]
        if not own:
            return PersonalStyle()

        texts = [row["text"] for row in own]
        stats = self._compute_stats(texts)
        counts = Counter(row.get("friend_id") or "" for row in own)
        stats["distribution"]["largest_chat_share"] = round(max(counts.values()) / len(own), 3)
        style = PersonalStyle(**stats, history_fingerprint=fingerprint(own))
        if self._use_llm and not stats_only:
            llm = self._get_llm()
            if not llm.config.is_configured("profile"):
                raise ValueError("请先配置画像模型，或选择仅做本地统计")
            result = FullHistoryAnalysis(llm, self.progress, self.cache_dir).run(own, stats)
            style.my_global_style = result["my_global_style"]
            style.evidence = result["evidence"]
            style.uncertainty = result["uncertainty"]
            style.analysis_coverage = {**result["analysis_coverage"], "fingerprint": style.history_fingerprint}
            style.model_version = 2
            overview = style.my_global_style.get("summary", style.my_global_style)
            style.summary = "\n".join(item["statement"] for item in claims_in(overview))
        else:
            style.summary = f"共 {len(texts)} 条本人文本，平均每条 {style.avg_length:.1f} 字"
            style.reply_patterns = [style.punctuation_style]
            if style.sentence_style == "short":
                style.reply_patterns.append("平均消息较短")

        history = history_for_examples if history_for_examples is not None else messages
        style.examples = self._selector.select(history, avg_length=style.avg_length, max_n=8)
        style.voice_samples = self._pick_voice_samples(texts, [], max_n=8)
        return style

    def analyze_from_history(self, history_dir: str = None, force: bool = False) -> PersonalStyle:
        return self.sync_from_storage(history_dir=history_dir, force=force)

    def sync_from_storage(self, history_dir: str = None, force: bool = False, *,
                          stats_only: bool = False) -> PersonalStyle:
        """Rebuild on content changes, including edits and deletions with unchanged counts."""
        from personal.history_reader import HistoryReader

        collected = HistoryReader(history_dir).collect()
        rows = collected["my_messages"]
        current = self._storage.load()
        if not rows:
            if self.progress:
                self.progress("read_history", "没有可用的本人文本，保留现有画像")
            return current
        if self.progress:
            self.progress("read_history", f"读取 {collected['files_read']} 份聊天记录，"
                          f"去除 {collected['raw_count'] - len(rows)} 条重复导出，"
                          f"跳过 {collected.get('malformed', 0)} 条格式错误的记录")
        local = stats_only or not self._use_llm
        signature = fingerprint(rows)
        if (not force and current.history_fingerprint == signature
                and current.message_count == len(rows)
                and current.raw_count == collected["raw_count"]
                and current.files_read == collected["files_read"]
                and (local or current.analysis_coverage.get("fingerprint") == signature)):
            return current

        if not local and self.cache_dir is None:
            self.cache_dir = Path(self._storage.filepath).parent / "analysis_cache"
        style = self.analyze(rows, history_for_examples=collected["all_history"], stats_only=local)
        if not style.message_count:
            return current
        style.sources = collected["sources"]
        style.raw_count = collected["raw_count"]
        style.files_read = collected["files_read"]
        if not self._storage.save(style, stats_only=local, preserve_previous=stats_only):
            raise OSError("个人画像保存失败")
        return self._storage.load()

    def bootstrap_if_needed(self, min_messages: int = 5) -> PersonalStyle:
        """Startup may refresh measurements, never start a provider job."""
        return self.sync_from_storage(stats_only=True)

    def update_style(self, message: dict) -> PersonalStyle:
        """
        实时增量更新（sender=me 的新消息）

        Args:
            message: {"sender":"me", "text":"..."}
        """
        sender = message.get("sender", "")
        if sender not in ("me", "我"):
            return self._storage.load()

        text = chat_text(message)
        if not text:
            return self._storage.load()

        style = self._storage.load()

        # 增量更新平均长度
        n = style.message_count
        style.avg_length = (style.avg_length * n + len(text)) / (n + 1)
        style.message_count = n + 1

        # 更新 sentence_style
        style.sentence_style = self._length_to_style(style.avg_length)

        # A top-word list contains no historical frequencies. Keep it intact;
        # full-history analysis is the only reliable way to recompute it.
        style.emoji_usage = (style.emoji_usage * n + float(bool(EMOJI_RE.search(text)))) / style.message_count
        self._storage.save(style, stats_only=True, preserve_previous=True)
        return style

    # ========== 统计层 ==========

    def _compute_stats(self, texts: list[str]) -> dict:
        lengths = sorted(len(t) for t in texts)
        avg = sum(lengths) / len(lengths)

        # Count once per message so a single long paste cannot dominate the vocabulary.
        word_counter = Counter()
        for t in texts:
            for w in dict.fromkeys(self._extract_words(t)):
                word_counter[w] += 1

        # 语气词
        particle_counter = Counter()
        for t in texts:
            for p in PARTICLES:
                if p in t:
                    particle_counter[p] += 1

        # 标点风格
        period_ratio = sum(t.rstrip().endswith(("。", ".")) and not t.rstrip().endswith("...")
                           for t in texts) / len(texts)
        ellipsis_ratio = sum("…" in t or "..." in t for t in texts) / len(texts)
        question_ratio = sum("？" in t or "?" in t for t in texts) / len(texts)

        if ellipsis_ratio > 0.3:
            punct_style = "较常使用省略号"
        elif question_ratio > 0.4:
            punct_style = "较常使用问号"
        elif period_ratio < 0.2:
            punct_style = "较少使用句号"
        else:
            punct_style = "有使用句号的习惯"

        emoji_msgs = sum(1 for t in texts if EMOJI_RE.search(t))

        return {
            "avg_length": round(avg, 1),
            "sentence_style": self._length_to_style(avg),
            "common_words": [w for w, n in word_counter.most_common(8) if n >= 2],
            "particle_words": [p for p, n in particle_counter.most_common(5) if n >= 2],
            "emoji_usage": round(emoji_msgs / len(texts), 3),
            "punctuation_style": punct_style,
            "message_count": len(texts),
            "distribution": {
                "median_length": median(lengths), "p90_length": lengths[(9 * len(lengths) - 1) // 10],
                "up_to_three_chars": round(sum(n <= 3 for n in lengths) / len(lengths), 3),
                "question_mark_share": round(question_ratio, 3),
            },
        }

    @staticmethod
    def _pick_voice_samples(
        texts: list[str],
        llm_samples: list[str],
        max_n: int = 8,
    ) -> list[str]:
        """从真实消息中选取代表性发言（LLM 摘选 + 程序兜底）"""
        text_set = set(texts)
        picked: list[str] = []
        seen: set[str] = set()

        for s in llm_samples:
            s = str(s).strip()
            if s in text_set and s not in seen:
                seen.add(s)
                picked.append(s[:80])
            if len(picked) >= max_n:
                return picked

        # 程序兜底：按长度/多样性选取
        candidates = sorted(dict.fromkeys(texts), key=len)
        buckets = [
            candidates[: max(1, len(candidates) // 4)],
            candidates[len(candidates) // 3: len(candidates) // 3 + 3] if candidates else [],
            candidates[-max(1, len(candidates) // 4):],
        ]
        for bucket in buckets:
            for s in bucket:
                if s not in seen and len(s) >= 3:
                    seen.add(s)
                    picked.append(s[:80])
                if len(picked) >= max_n:
                    return picked

        for s in texts:
            if s not in seen:
                seen.add(s)
                picked.append(s[:80])
            if len(picked) >= max_n:
                break
        return picked

    def _refresh_llm_and_examples(self, style: PersonalStyle):
        """Explicit refresh for legacy callers. Never invoked during incremental updates."""
        updated = self.sync_from_storage(force=True)
        style.__dict__.update(updated.to_dict())

    @staticmethod
    def _length_to_style(avg: float) -> str:
        if avg < 12:
            return "short"
        if avg < 28:
            return "medium"
        return "long"

    @staticmethod
    def _extract_words(text: str) -> list[str]:
        """提取 2~4 字的常见词片段"""
        words = []
        # 2-3 字中文片段
        for n in (2, 3):
            for i in range(len(text) - n + 1):
                seg = text[i:i + n]
                if all("\u4e00" <= c <= "\u9fff" for c in seg):
                    words.append(seg)
        # 整句中的明显词
        for w in re.findall(r"[\u4e00-\u9fff]{2,4}", text):
            words.append(w)
        return words

    def _get_llm(self):
        if self._llm is None:
            from llm.client import LLMClient
            self._llm = LLMClient()
        return self._llm
