"""显式生成单个好友的画像，分批核对聊天原文，全部成功后才写入。"""

import sys
import os
import json
import re
import shutil
from collections import Counter
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from memory.profile import FriendProfile
from memory.vector_memory import VectorMemory
from memory.friend_history_reader import FriendHistoryReader
from llm.client import LLMClient
from utils.atomic_io import write_json_atomic
from memory.profile_reviews import load_reviews, reviewed_model
from memory.person_model import (
    analysis_batches, analysis_json, build_model_prompt, claim_text, normalize_person_response, person_messages,
    profile_cache_key, validate_model,
)

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PARTICLES = ("哈", "啊", "呢", "吧", "嘛", "哦", "嗯", "呗", "咯", "呀", "哇")


class ProfileBuilder:
    """好友画像生成器"""

    MAX_DATA_CHARS = 20000  # 包括消息元数据、JSON 转义、手工资料和辅助信息
    MAX_OUTPUT_TOKENS = 8192

    def __init__(self, friend_id: str, friend_name: str = "", progress=None):
        self.friend_id = friend_id
        self.friend_name = friend_name
        self.progress = progress
        self._report("open_memory", "打开已有画像和记忆库")
        self._vm = VectorMemory(friend_id)
        self._llm = LLMClient()
        self._history_reader = FriendHistoryReader(friend_id)

        profile_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "storage", "profiles"
        )
        os.makedirs(profile_dir, exist_ok=True)
        self._profile_path = os.path.join(profile_dir, f"{friend_id}.json")
        self.profile = self._load()

    def _report(self, stage, text):
        callback = getattr(self, "progress", None)
        if callback:
            callback(stage, text)

    def _load(self) -> FriendProfile:
        if os.path.exists(self._profile_path):
            try:
                with open(self._profile_path, "r", encoding="utf-8") as f:
                    return FriendProfile.from_dict(json.load(f))
            except (json.JSONDecodeError, IOError):
                pass
        return FriendProfile(friend_id=self.friend_id, name=self.friend_name)

    def _save(self, candidate=None):
        candidate = candidate or self.profile
        candidate.updated_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        candidate.memory_count = self._vm.count()
        if self.friend_name and not candidate.name:
            candidate.name = self.friend_name
        if candidate.model_version == 2 and os.path.isfile(self._profile_path):
            try:
                with open(self._profile_path, encoding="utf-8") as source:
                    prior = json.load(source)
                previous = os.path.join(os.path.dirname(self._profile_path), "backup", self.friend_id + "-previous.json")
                write_json_atomic(previous, prior)
                if prior.get("model_version", 1) < 2:
                    backup = os.path.join(os.path.dirname(self._profile_path), "backup", self.friend_id + "-before-v2.json")
                    os.makedirs(os.path.dirname(backup), exist_ok=True)
                    if not os.path.exists(backup):
                        shutil.copy2(self._profile_path, backup)
            except json.JSONDecodeError:
                pass
        write_json_atomic(self._profile_path, candidate.to_dict())
        self.profile = candidate

    def sync_from_storage(self, force: bool = False) -> FriendProfile | None:
        # Only the explicit generation action or an explicit forced sync may
        # send the complete conversation. Listening never grants this permission.
        return self.update_profile() if force else None

    def should_update(self, history_count: int = None) -> bool:
        """The listener checks this before scanning or submitting any history."""
        return False

    def _owner_context(self):
        folder = Path(self._profile_path).parent
        path = (folder.parent if folder.name == "profiles" else folder) / "friends.json"
        if not path.is_file():
            return {}
        friends = json.loads(path.read_text(encoding="utf-8-sig"))
        matches = [meta for meta in friends.values()
                   if isinstance(meta, dict) and meta.get("friend_id") == self.friend_id]
        if len(matches) > 1:
            raise ValueError("找到多份同一联系人 ID 的手工资料，请先核对")
        if not matches:
            return {}
        context = {}
        for key in ("relation", "tags", "notes"):
            value = matches[0].get(key)
            if not value:
                continue
            if key == "relation" and isinstance(value, str):
                context[key] = value
            elif key != "relation" and isinstance(value, list) and all(isinstance(v, str) for v in value):
                context[key] = value
            else:
                raise ValueError(f"联系人手工资料 {key} 格式错误")
        return context

    def _request(self, prompt, sources, label, coverage, *, partial):
        mode = "partial" if partial else "person"
        repair = ("上次结果格式或证据不合规，请重新分析。只给出完整 JSON，检查所有字段类型、"
                  "证据编号及逐字原话，时间和发送方须与对应来源完全一致。精简重复项，确保闭合。\n")
        prompts = [prompt, repair + prompt]
        # Cache only verified intermediate results. Final profiles are always
        # regenerated, and every hit is checked against this request's sources.
        if partial:
            folder = Path(self._profile_path).parent / "cache" / self.friend_id
            paths = [folder / (profile_cache_key(self._llm, p, self.MAX_OUTPUT_TOKENS) + ".json")
                     for p in prompts]
            for path in paths:
                if not path.is_file():
                    continue
                try:
                    model = validate_model(json.loads(path.read_text(encoding="utf-8")), sources, mode)
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
                coverage["cache_hits"] += 1
                self._report("prepare", f"{label}，已核对并复用本地归纳")
                return model

        for attempt, request in enumerate(prompts):
            step = label + ("，格式或证据不合规，重试 1/1" if attempt else "")
            self._report("model", step)
            response = self._llm.chat(request, task="profile", max_tokens=self.MAX_OUTPUT_TOKENS)
            self._report("validate", f"核对证据 · {step}")
            coverage["model_calls"] += 1
            if (isinstance(response, str) and response.startswith(("[错误]", "[配置错误]"))
                    and not response.startswith(("[错误] 模型输出超出长度限制", "[错误] 模型返回空内容"))):
                raise ValueError(f"{label}失败，{response}")
            try:
                data = self._safe_json(response)
                if not data:
                    raise ValueError("未返回完整的 JSON 画像")
                model = validate_model(normalize_person_response(data, sources), sources, mode)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                if attempt:
                    reason = str(exc) if isinstance(exc, ValueError) else "画像格式不正确"
                    raise ValueError(f"{label}重试后未通过核对，{reason}") from exc
                coverage["retries"] += 1
                continue
            if partial:
                try:
                    write_json_atomic(str(paths[attempt]), model)
                except OSError:
                    self._report("prepare", f"{label}未能写入缓存，继续分析")
            return model

    def _analyze_history(self, messages, stats, owner, coverage):
        # Budget the serialized input, not just the visible text. The fixed
        # reserve covers payload keys, coverage counters and stage labels.
        budget = self.MAX_DATA_CHARS - len(analysis_json([stats, owner])) - 768
        if budget < 4096:
            raise ValueError("手工资料和核对反馈过长，无法完整加入画像，请精简后重试")
        batches = analysis_batches(messages, budget, messages=True)
        coverage.update(batches=len(batches), model_calls=0, cache_hits=0, retries=0)
        # Keep volatile counters out of the model input and cache key. Partial
        # batches use only local data so later appends do not invalidate them.
        scope = {k: v for k, v in coverage.items() if k not in ("model_calls", "cache_hits", "retries")}

        def analyze(items, phase, label):
            merge = phase in ("reduce", "final")
            partial = phase in ("batch", "reduce")
            prompt, sources = build_model_prompt(
                [] if merge else items, {}, {"owner_feedback": stats["owner_feedback"]} if partial else stats,
                segments=items if merge else None, owner_context=owner, phase=phase,
                coverage={"sampled": False, "partial": True} if partial else scope)
            return self._request(prompt, sources, label, coverage, partial=partial)

        if len(batches) == 1:
            return analyze(batches[0], "full", f"分析全部 {len(messages)} 条双方消息（1/1）")

        segments = []
        for number, batch in enumerate(batches, 1):
            segment = analyze(batch, "batch", f"分析聊天记录 {number}/{len(batches)}，共 {len(messages)} 条消息")
            segments.append({key: value for key, value in segment.items() if value})

        # Every level consumes all previous summaries, with their original
        # quotes. A singleton can pass unchanged to the next level.
        level = 1
        while True:
            groups = analysis_batches(segments, budget)
            if len(groups) == 1:
                result = analyze(groups[0], "final", f"综合全部 {len(batches)} 个批次，生成好友画像")
                # Also recheck the final evidence directly against the JSONL
                # text, including any messages split across several requests.
                return validate_model(result, {row["source_id"]: row for row in messages})
            if len(groups) == len(segments):
                raise ValueError("分段结论过长，无法完整合并，请重新生成")
            segments = []
            for number, group in enumerate(groups, 1):
                if len(group) == 1:
                    segments.append(group[0])
                    continue
                segment = analyze(group, "reduce", f"第 {level} 层归纳 {number}/{len(groups)}")
                segments.append({key: value for key, value in segment.items() if value})
            level += 1

    def update_profile(
        self,
        recent_chat: list[dict] = None,
        collected: dict = None,
    ) -> FriendProfile | None:
        self.last_error = ""
        try:
            self._report("read_history", "读取所选联系人的全部本地聊天记录")
            if collected is None:
                collected = self._history_reader.collect()
            records = collected.get("analysis_history", collected.get("all_history", recent_chat or []))
            messages = person_messages(records, self.friend_id)
            friend_texts = [row["text"] for row in messages if row["sender"] == "friend"]
            if not friend_texts:
                raise ValueError("当前记录没有可核对的对方消息，请先提取该好友的聊天记录")

            self._report("read_memory", "读取该好友的手工资料、核对反馈和记忆提示")
            owner = self._owner_context()
            reviews = load_reviews(self._profile_path)
            hints = []
            for item in self._vm.list_all(limit=80):
                text = item.get("text")
                if text and text not in hints and len(analysis_json(hints + [text])) <= 1200:
                    hints.append(text)

            self._report("prepare", f"统计并分批处理 {len(messages)} 条双方消息")
            # Visible non-text placeholders still go through analysis, but
            # they are not examples of anyone's vocabulary.
            speech = [row["text"] for row in messages
                      if row["sender"] == "friend" and "type" not in row]
            stats = self._analyze_friend_stats(speech)
            stats.update(existing_memory_hints=hints, owner_feedback=reviews)
            total = collected.get("total_lines", len(records))
            coverage = {
                "available_records": total, "supplied_records": len(messages),
                "friend_records": len(friend_texts), "my_records": len(messages) - len(friend_texts),
                "skipped_records": total - len(messages), "sampled": False,
                "owner_fields": list(owner),
            }
            model = self._analyze_history(messages, stats, owner, coverage)
            style = [stats["length_hint"]] if stats.get("length_hint") else []
            if stats.get("particles"):
                style.append(f"常见语气词「{'」「'.join(stats['particles'][:2])}」")
            # Prepare a separate object so even a failed atomic write cannot
            # publish a partial profile via an already cached builder.
            candidate = replace(
                self.profile, model_version=2, analysis=model, history_coverage=coverage,
                history_records_seen=total, history_count=collected.get("unique_friend_count", len(set(speech))),
                data_source="storage/history", communication_style=style,
                voice_samples=self._pick_friend_samples(speech, stats.get("avg_length", 10)),
                summary=claim_text(model["person_profile"].get("summary")),
                relationship=claim_text(model["relationship_profile"].get("relationship")),
            )
            self._report("save", f"证据核对通过，保存画像（已处理 {len(messages)} 条双方消息）")
            self._save(candidate)
            return self.profile
        except Exception as exc:
            self.last_error = str(exc) or "好友画像生成失败"
            return None

    def get_profile_text(self) -> str:
        p = self.profile
        if p.analysis:
            return json.dumps(reviewed_model(p.analysis, load_reviews(self._profile_path)), ensure_ascii=False)
        if p.is_empty() and not p.voice_samples:
            return ""

        lines = ["【对 TA 的详细了解 — 基于真实聊天记录】"]
        name = p.name or self.friend_name
        if name:
            lines.append(f"姓名: {name}")

        if p.summary:
            lines.append(f"整体印象: {p.summary}")
        elif p.recent_summary:
            lines.append(f"最近: {p.recent_summary}")

        if p.relationship:
            lines.append(f"关系: {p.relationship}")
        if p.relationship_notes:
            lines.append(f"关系细节: {p.relationship_notes}")
        if p.background:
            lines.append(f"背景: {p.background}")
        if p.current_status:
            lines.append(f"当前状态: {p.current_status}")
        if p.key_facts:
            lines.append(f"关键信息: {'；'.join(p.key_facts)}")
        if p.interests:
            lines.append(f"兴趣: {'、'.join(p.interests)}")
        if p.personality:
            lines.append(f"性格: {'、'.join(p.personality)}")
        if p.communication_style:
            lines.append(f"说话风格: {'、'.join(p.communication_style)}")
        if p.common_topics:
            lines.append(f"常聊话题: {'、'.join(p.common_topics)}")
        if p.dislikes:
            lines.append(f"雷点/讨厌: {'、'.join(p.dislikes)}")
        if p.how_to_talk:
            lines.append(f"聊天注意: {'；'.join(p.how_to_talk)}")
        if p.voice_samples:
            lines.append("TA 真实说话举例:")
            for s in p.voice_samples[:4]:
                lines.append(f"  · {s}")
        lines.append("（以上信息聊天时自然带过，不要清单式罗列。）")
        return "\n".join(lines)

    # ========== 好友消息统计 ==========

    @staticmethod
    def _analyze_friend_stats(texts: list[str]) -> dict:
        if not texts:
            return {"message_count": 0}
        lengths = [len(t) for t in texts]
        avg = sum(lengths) / len(lengths)

        word_counter = Counter()
        particle_counter = Counter()
        for t in texts:
            for w in re.findall(r"[\u4e00-\u9fff]{2,4}", t):
                word_counter[w] += 1
            for p in PARTICLES:
                if p in t:
                    particle_counter[p] += t.count(p)

        return {
            "message_count": len(texts),
            "avg_length": round(avg, 1),
            "length_hint": (
                "短句为主" if avg < 12 else "中等长度" if avg < 28 else "有时发长消息"
            ),
            "common_words": [w for w, _ in word_counter.most_common(6)],
            "particles": [p for p, _ in particle_counter.most_common(4)],
        }

    @staticmethod
    def _pick_friend_samples(texts: list[str], avg_length: float, max_n: int = 8) -> list[str]:
        skip = {"哈哈", "嗯", "好的", "好", "在吗", "收到"}
        scored = []
        for t in texts:
            if t in skip or len(t) < 4:
                continue
            score = 10 - abs(len(t) - avg_length) * 0.3
            scored.append((score, t))
        scored.sort(key=lambda x: x[0], reverse=True)

        seen = set()
        samples = []
        for _, t in scored:
            if t not in seen:
                seen.add(t)
                samples.append(t)
            if len(samples) >= max_n:
                break
        return samples

    @staticmethod
    def _format_recent_chat(recent_chat: list[dict] | None) -> str:
        if not recent_chat:
            return ""
        lines = []
        for m in recent_chat:
            sender = m.get("sender", "")
            text = str(m.get("text") or m.get("content", "")).strip()
            if not text:
                continue
            who = "TA" if sender not in ("me", "我") else "我"
            lines.append(f"{who}: {text}")
        return "\n".join(lines)

    @staticmethod
    def _safe_json(text: str) -> dict | None:
        if not text:
            return None
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```\w*\n?", "", text)
            text = re.sub(r"\n?```$", "", text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None
