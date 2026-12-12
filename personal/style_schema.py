"""
PersonalStyle 数据结构 — 个人语言风格 / 自我画像
"""

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any
import json
import re

from memory.profile_reviews import claims_in


SECTION_NAMES = {
    "summary": "整体观察", "expression": "语言和节奏", "interaction": "沟通习惯",
    "emotion": "情绪表达", "interests": "兴趣和关注", "personal_context": "本人自述与边界",
    "changes": "变化和例外", "reply_style": "回复时可参考的表达方式",
}


@dataclass
class PersonalStyle:
    """个人语言风格模型（从 storage/history 中 me 消息学习）"""

    # ---- 程序统计 ----
    avg_length: float = 0.0
    sentence_style: str = "short"       # short | medium | long
    common_words: list[str] = field(default_factory=list)
    emoji_usage: float = 0.0            # 0~1，含 emoji 的消息占比
    punctuation_style: str = ""
    particle_words: list[str] = field(default_factory=list)
    distribution: dict = field(default_factory=dict)

    # ---- LLM 归纳（详细画像）----
    summary: str = ""
    tone: list[str] = field(default_factory=list)
    personality: list[str] = field(default_factory=list)
    communication_style: list[str] = field(default_factory=list)
    reply_patterns: list[str] = field(default_factory=list)
    avoid_words: list[str] = field(default_factory=list)      # 应避免使用的词/腔调
    how_to_reply: list[str] = field(default_factory=list)     # 回复时注意点
    topics_often_mentioned: list[str] = field(default_factory=list)
    self_description_hints: str = ""    # 从聊天中推断的身份/生活状态
    my_global_style: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    uncertainty: list = field(default_factory=list)
    model_version: int = 1

    # ---- 样例 ----
    examples: list[dict] = field(default_factory=list)        # [{question, answer}]
    voice_samples: list[str] = field(default_factory=list)    # 真实发言样例

    # ---- 元数据 ----
    message_count: int = 0
    sources: dict = field(default_factory=dict)
    raw_count: int = 0
    files_read: int = 0
    data_source: str = "storage/history"
    history_fingerprint: str = ""
    analysis_coverage: dict = field(default_factory=dict)
    updated_time: str = field(
        default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "PersonalStyle":
        fields = cls.__dataclass_fields__
        return cls(**{k: v for k, v in data.items() if k in fields})

    def is_empty(self) -> bool:
        return self.message_count == 0 and not self.common_words and not self.examples and not self.my_global_style

    def _measurements(self) -> str:
        particles = "、".join(self.particle_words)
        shape = self.distribution
        detail = ""
        if shape:
            detail = (f"最近一次全量统计的字数中位数为 {shape['median_length']:g}，"
                      f"90% 的消息不超过 {shape['p90_length']} 字，"
                      f"3 字以内占 {shape['up_to_three_chars']:.1%}，"
                      f"含问号的消息占 {shape['question_mark_share']:.1%}。")
        return (f"本人文本 {self.message_count} 条，平均每条 {self.avg_length:.1f} 字，"
                f"含表情符号的消息占 {self.emoji_usage:.1%}。{self.punctuation_style}。"
                + detail
                + (f"常见语气字有{particles}。" if particles else ""))

    def _reply_guidance(self):
        """Only supported, reusable style observations may cross chat boundaries."""
        by_id = {item["id"]: item for item in self.evidence if isinstance(item, dict)
                 and item.get("id") and item.get("source_id") and isinstance(item.get("quote"), str)}
        contacts = self.analysis_coverage.get("evidence_contacts", {})
        for claim in claims_in(self.my_global_style.get("reply_style", [])):
            if claim.get("judgment_type") != "重复行为" or claim.get("confidence") not in ("高", "中"):
                continue
            refs = claim["evidence_ids"]
            if any(ref not in by_id for ref in refs) or len({by_id[ref]["source_id"] for ref in refs}) < 2:
                continue
            if self.analysis_coverage.get("contacts", 1) > 1:
                if len({contacts[ref] for ref in refs if ref in contacts}) < 2:
                    continue
            text = claim["statement"].strip()
            if re.search(r'[\r\n<>"“”「」@]|https?://|wxid_|b\d+e\d+|c\d+:\d+|\d{5,}', text, re.I):
                continue
            if any(len(e["quote"]) >= 4 and e["quote"] in text for e in by_id.values()):
                continue
            if any(len(name) >= 3 and name in text for name in self.sources):
                continue
            yield text

    def _owner_report(self):
        """Human-readable local report. Raw quotes and private sections stay here."""
        info = self.analysis_coverage
        lines = ["【我的个人画像】", self._measurements()]
        if self.files_read:
            lines.append(f"读取 {self.files_read} 份记录，按消息编号去除 {max(0, self.raw_count - self.message_count)} 条重复导出。")
            if self.distribution:
                lines.append(f"消息最多的单个会话占本人文本的 {self.distribution['largest_chat_share']:.1%}。")
        if info:
            lines.append(f"模型分析覆盖 {info['contacts']} 个会话、{info['messages']} 条本人文本，"
                         f"共 {info['batches']} 批、{info['merge_levels']} 层汇总，复用 {info['cache_hits']} 份归纳。")
            if info.get("fingerprint") != self.history_fingerprint or info["messages"] != self.message_count:
                lines.append("本地统计和上次模型分析的记录范围不同，以下归纳来自上次模型分析。")
            for topic, values in self.my_global_style.items():
                observations = list(claims_in(values))
                if observations:
                    lines.extend(["", SECTION_NAMES.get(topic, topic)])
                for claim in observations:
                    refs = "、".join(claim["evidence_ids"])
                    lines.append(f"• {claim['statement']} 〔{claim['judgment_type']}，置信度{claim['confidence']}，{refs}〕")
            if self.uncertainty:
                lines.extend(["", "不确定信息和适用限制"])
                for item in self.uncertainty:
                    lines.append("• " + (item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)))
            lines.extend(["", "本人原话与来源（仅本地展示）"])
            for entry in self.evidence:
                lines.append(f"〔{entry['id']}〕{entry['time'] or '时间未知'} · {entry['source_id']}\n{entry['quote']}")
        else:
            lines.append("仅做本地统计，尚无模型归纳。")
            if self.common_words:
                lines.append("常见文字片段有" + "、".join(self.common_words) + "。")
        return "\n".join(lines)

    def get_profile_text(self, include_samples: bool = False) -> str:
        """Default to reply guidance. Only a local owner view should request samples."""
        if (self.analysis_coverage or (self.history_fingerprint and not self.my_global_style)
                or (not include_samples and "reply_style" in self.my_global_style)):
            if include_samples:
                return self._owner_report()
            return "\n".join(["【我的通用聊天风格】", self._measurements(),
                              *self._reply_guidance(), "结合当前会话选择说法和长度，不照搬其他聊天的内容。"])
        if self.my_global_style:
            def scrub(value):
                if isinstance(value, dict):
                    private = {"quote", "examples", "voice_samples", "samples", "evidence_ids",
                               "personal_context", "interests", "changes", "uncertainty", "evidence"}
                    return {k: scrub(v) for k, v in value.items() if k not in private}
                if isinstance(value, list):
                    return [scrub(item) for item in value]
                return value
            text = "【我的通用聊天风格】\n" + json.dumps(self.my_global_style if include_samples else scrub(self.my_global_style), ensure_ascii=False)
            if include_samples:
                text += "\n证据与不确定信息：\n" + json.dumps({"evidence":self.evidence,"uncertainty":self.uncertainty}, ensure_ascii=False)
            return text
        if self.is_empty() and not self.summary:
            return ""

        lines = ["【我的聊天风格 — 必须像本人说话】"]

        if self.summary:
            lines.append(f"整体印象: {self.summary}")

        length_map = {"short": "短句（1-2句）", "medium": "中等长度", "long": "有时稍长"}
        lines.append(
            f"句长: 平均约 {self.avg_length:.0f} 字，"
            f"{length_map.get(self.sentence_style, '短句')}。"
        )

        if self.personality:
            lines.append(f"性格体现: {'、'.join(self.personality[:6])}。")
        if self.tone:
            lines.append(f"语气: {'、'.join(self.tone[:6])}。")
        if self.communication_style:
            lines.append(f"说话方式: {'、'.join(self.communication_style[:6])}。")
        if include_samples and self.common_words:
            lines.append(f"常用词: {'、'.join(self.common_words[:8])}。")
        if self.particle_words:
            lines.append(f"语气词: {'、'.join(self.particle_words[:5])}。")
        if self.punctuation_style:
            lines.append(f"标点习惯: {self.punctuation_style}。")
        if self.reply_patterns:
            lines.append(f"回复模式: {'、'.join(self.reply_patterns[:6])}。")
        if include_samples and self.topics_often_mentioned:
            lines.append(f"常聊话题: {'、'.join(self.topics_often_mentioned[:6])}。")
        if include_samples and self.self_description_hints:
            lines.append(f"身份/生活线索: {self.self_description_hints}")

        emoji_pct = self.emoji_usage
        if emoji_pct > 0.15:
            lines.append("表情: 偶尔会用。")
        elif emoji_pct < 0.05:
            lines.append("表情: 基本不用。")

        if self.avoid_words:
            lines.append(f"避免使用: {'、'.join(self.avoid_words[:8])}。")
        if self.how_to_reply:
            lines.append(f"回复注意: {'；'.join(self.how_to_reply[:5])}。")

        if include_samples and self.voice_samples:
            lines.append("我平时的原话（照着这个味）:")
            for s in self.voice_samples[:6]:
                lines.append(f"  - {s}")

        if include_samples and self.examples:
            lines.append("典型问答（问→答）:")
            for ex in self.examples[:5]:
                q = ex.get("question", "")
                a = ex.get("answer", "")
                if q and a:
                    lines.append(f"  问: {q}")
                    lines.append(f"  我: {a}")

        lines.extend([
            "",
            "【历史风格参考】",
            f"历史平均句长约 {self.avg_length:.0f} 字；结合当前消息选择长度，不机械套用。",
            "优先使用已观察到的表达习惯，当前关系和近期上下文优先于旧统计。",
        ])
        return "\n".join(lines)
