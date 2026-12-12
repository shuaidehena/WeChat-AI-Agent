"""
消息处理总入口
协调 MemoryService + ChatAgent，实现完整处理链路
"""

import sys
from memory.memory_service import MemoryService
from knowledge.base import PersonalKnowledgeBase
from agent.agent import ChatAgent

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class MessageHandler:
    """消息处理总入口"""

    def __init__(self, profile: dict = None, style: dict = None):
        self.agent = ChatAgent(
            profile=profile or {},
            style=style or {},
            auto_send=False,
        )
        self._memory_service = MemoryService()
        self._knowledge = PersonalKnowledgeBase()

    def handle(self, message: dict) -> dict:
        friend_id = message.get("friend_id", "")
        friend_name = message.get("friend_name", "")
        text = message.get("text", "").strip()

        print(f"\n📨 [Handler] {friend_name}: \"{text[:50]}\"")

        if getattr(self, "_friend_id", None) != friend_id:
            self.agent.clear_context()
            self._memory_service.clear_session()
        self._friend_id = friend_id
        self._memory_service.bind_friend(friend_id, friend_name)
        from system.runner import gather_context
        context = gather_context(self._memory_service, friend_id, friend_name, text, self._knowledge,
                                 getattr(self.agent, "style", {}))
        memories, knowledge = context.get("memories", []), context.get("knowledge", [])

        # 生成回复
        try:
            store = getattr(self._memory_service, "store", None)
            info = store.get_friend_meta(friend_name, friend_id) if store and friend_id else {}
            self.agent.set_friend_info(friend_name, info or {})
            agent_result = self.agent.process_message(
                {"sender": "friend", "content": text},
                memories=memories,
                knowledge=knowledge,
                history_context=context.get("history_context", []),
                profile_text=context.get("profile_text", ""),
                style_context=context.get("style_context", {}),
            )
            reply = agent_result.get("reply", "")
        except Exception as e:
            print(f"  ⚠️ Agent异常: {e}")
            reply = ""

        # 后台提取
        self._memory_service.submit_extract(
            friend_id, friend_name,
            [{"content": text, "sender": "friend"}],
        )

        print(f"  💬 回复: \"{reply[:50]}\"")
        return {
            "reply": reply,
            "memory_saved": False,  # 异步，此处不等待
            "memories_used": len(memories),
            "knowledge_used": len(knowledge),
        }

    def shutdown(self):
        self._memory_service.shutdown()
