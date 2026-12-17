"""固定单轮 LangGraph 拓扑（可按开关注入 checkpointer，支持暂停/恢复）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.graph import END, START, StateGraph

from .runtime import ChatRuntime
from .state import ChatState


def build_graph(runtime: ChatRuntime, checkpointer: Any | None = None) -> Any:
    """构建固定拓扑。

    - ``checkpointer=None``：旧行为（无持久化，澄清为一次性回答）；
    - 注入 checkpointer：每次调用需带 ``config={"configurable": {"thread_id": turn_id}}``，
      支持暂停续跑与 ``interrupt`` 澄清挂起。

    节点出口统一把运行时事件快照写回 state，保证恢复后时间线不丢。
    """
    graph = StateGraph(ChatState)

    def _node(
        fn: Callable[[ChatState], Awaitable[dict[str, Any]]],
    ) -> Any:
        async def _wrapped(state: ChatState) -> dict[str, Any]:
            patch = await fn(state)
            patch["events"] = runtime.events_snapshot()
            patch["event_seq"] = runtime.event_seq
            patch["graph_version"] = runtime.settings.chat_graph_version
            return patch

        return _wrapped

    graph.add_node("load_context", _node(runtime.load_context))
    graph.add_node("understand", _node(runtime.understand))
    graph.add_node("execute_tools", _node(runtime.execute_tools))
    graph.add_node("compose", _node(runtime.compose))
    graph.add_node("answer", _node(runtime.answer))
    graph.add_node("validate", _node(runtime.validate))
    graph.add_node("fallback", _node(runtime.fallback))
    graph.add_node("persist", _node(runtime.persist))

    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "understand")

    if runtime.checkpointer_enabled:
        graph.add_node("await_clarification", _node(runtime.await_clarification))
        graph.add_conditional_edges(
            "understand",
            runtime.route_after_understand,
            {"clarify": "await_clarification", "tools": "execute_tools"},
        )
        graph.add_conditional_edges(
            "await_clarification",
            runtime.route_after_clarification,
            {"understand": "understand", "persist": "persist"},
        )
    else:
        graph.add_conditional_edges(
            "understand",
            runtime.route_after_understand,
            {"clarify": "compose", "tools": "execute_tools"},
        )

    graph.add_edge("execute_tools", "compose")
    graph.add_conditional_edges(
        "compose",
        runtime.route_after_compose,
        {"answer": "answer", "validate": "validate", "persist": "persist"},
    )
    graph.add_edge("answer", "validate")
    graph.add_conditional_edges(
        "validate",
        runtime.route_after_validate,
        {"persist": "persist", "retry": "answer", "fallback": "fallback"},
    )
    graph.add_edge("fallback", "persist")
    graph.add_edge("persist", END)
    return graph.compile(checkpointer=checkpointer)
