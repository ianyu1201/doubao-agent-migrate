from __future__ import annotations

from . import pipeline
from .mcp_server import matching, object_schema
from .runtime import CONTEXT_LIMIT, SESSION_ID, Runtime

SESSION = matching(SESSION_ID)
SKILL = {"type": "string", "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$", "maxLength": 64}
RUNTIME_TOOLS = {
    "agent_catalog": ("列出已批准的技能和旧任务", object_schema()),
    "agent_session_start": ("创建新会话，返回已审核个人记忆及所选旧任务",
                            {**object_schema(task_id=matching(pipeline.IDENTIFIER)), "required": []}),
    "agent_session_context": ("读取本会话的记忆和旧任务进度", object_schema(session_id=SESSION)),
    "agent_skill_context": ("读取已批准的技能及所需参考资料",
                            object_schema(session_id=SESSION, skill=SKILL)),
    "agent_skill_invoke": ("调用已实现的本地技能适配器",
                           object_schema(session_id=SESSION, skill=SKILL,
                                         text={"type": "string", "maxLength": CONTEXT_LIMIT})),
    "agent_delivery_id": ("应用已审核个人记忆生成交付编号",
                          object_schema(session_id=SESSION,
                                        sequence={"type": "integer", "minimum": 1, "maximum": 999999})),
}


class RuntimeHost:
    def __init__(self, run):
        self.run = run
        Runtime(run)

    def call(self, name, args):
        runtime = Runtime(self.run)
        if name == "agent_catalog":
            return runtime.catalog()
        if name == "agent_session_start":
            return runtime.start(args.get("task_id"))
        session = args["session_id"]
        if name == "agent_session_context":
            return runtime.context(session)
        if name == "agent_skill_context":
            return runtime.skill_context(session, args["skill"])
        if name == "agent_skill_invoke":
            return runtime.invoke(session, args["skill"], args["text"])
        return runtime.delivery_id(session, args["sequence"])
