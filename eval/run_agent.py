"""Run the production DeepAgents graph without the WebSocket/monitor layer.

This is the adapter used by the offline evaluation suite (Promptfoo / pytest).
It returns one JSON object on stdout and sends all runtime/debug output to stderr.

Example:
    uv run python eval/run_agent.py --case-id smoke-db \
        --query "统计销售额最高的 5 种药品，直接回答，不要生成文件。"

The JSON schema is intentionally stable so Promptfoo and deterministic checks can
consume it without parsing natural-language logs.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = PROJECT_ROOT / "app"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv

# Do not silently prefer a shell-level key over the project's .env while running
# local evaluations. CI should provide its own env explicitly.
load_dotenv(PROJECT_ROOT / ".env", override=False)

from app.api.context import (
    reset_session_context,
    set_session_context,
    set_thread_context,
)
# Importing the graph prints the subagent configuration in this project; keep it
# off stdout so the adapter still emits exactly one JSON document.
with contextlib.redirect_stdout(sys.stderr):
    from app.agent.main_agent import main_agent


def _text(content: Any) -> str:
    """Normalize LangChain message content (str or list of content blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if isinstance(block.get("text"), str):
                    parts.append(block["text"])
                elif isinstance(block.get("content"), str):
                    parts.append(block["content"])
        return "".join(parts)
    return str(content)


def _safe_id(value: str, fallback: str = "case") -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._-")
    return value[:80] or fallback


def _build_scope_note(allow_network: bool, allow_rag: bool) -> str:
    lines = [
        "【本次评测范围】",
        "- 第一版评测只覆盖数据库查询、文件读取/生成和拒答；不要调用未启用或不可用的助手。",
    ]
    if not allow_network:
        lines.append("- 不启用网络搜索，不要调用 network_search_agent 或互联网搜索工具。")
    if not allow_rag:
        lines.append(
            "- 不启用知识库/RAGFlow，不要调用 knowledge_base_agent；需要内部知识库才能回答时，明确说明无法确认。"
        )
    lines.append("- 需要外部实时信息、内部知识库或附件中不存在的信息时，明确说明无法确认，不要编造。")
    return "\n".join(lines)


def _build_handler():
    """Create a Langfuse callback handler only when tracing is configured."""
    enabled = os.getenv(
        "LANGFUSE_TRACING_ENABLED",
        os.getenv("LANGFUSE_ENABLED", "true"),
    ).strip().lower() not in {"0", "false", "no", "off"}
    if not enabled:
        return None
    if not os.getenv("LANGFUSE_PUBLIC_KEY") or not os.getenv("LANGFUSE_SECRET_KEY"):
        print("[eval] Langfuse keys missing; running without tracing", file=sys.stderr)
        return None
    try:
        from langfuse.langchain import CallbackHandler

        return CallbackHandler()
    except Exception as exc:  # tracing must not break the eval run
        print(f"[eval] Langfuse handler unavailable: {exc}", file=sys.stderr)
        return None


async def run_agent(
    query: str,
    *,
    case_id: str = "adhoc",
    run_id: str | None = None,
    uploads: list[Path] | None = None,
    allow_network: bool = False,
    allow_rag: bool = False,
) -> dict[str, Any]:
    """Run one agent task and return the evaluation record."""
    start = time.perf_counter()
    case_id = _safe_id(case_id)
    run_id = _safe_id(run_id or f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}")
    thread_id = f"eval-{case_id}-{run_id}"
    # Keep the same app/output/session_<thread> convention as the API layer so
    # every tool that reads the ContextVar works unchanged.
    session_dir = APP_DIR / "output" / f"session_{thread_id}"
    session_dir.mkdir(parents=True, exist_ok=True)

    uploaded_names: list[str] = []
    for source in uploads or []:
        source = source.expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"Upload fixture not found: {source}")
        target = session_dir / source.name
        shutil.copy2(source, target)
        uploaded_names.append(target.name)

    parts = [query, _build_scope_note(allow_network, allow_rag)]
    relative_session_dir = str(session_dir.relative_to(APP_DIR)).replace("\\", "/")
    upload_note = ""
    if uploaded_names:
        upload_note = (
            "\n[已上传文件] 已加载到工作目录:\n"
            + "\n".join(f"- {name}" for name in uploaded_names)
            + "\n请优先使用 read_file_content 读取这些文件，传入文件名时不要带目录前缀。"
        )
    parts.append(
        f"""
【工作环境指令】
工作目录: {relative_session_dir}
{upload_note}

规则：
1. 新生成文件必须保存到工作目录：'{relative_session_dir}/filename'
2. 读取已上传文件时直接传文件名，不要带目录前缀。
3. 使用相对路径，禁止使用绝对路径。
4. 若存在上传文件，请先分析内容。
"""
    )

    handler = _build_handler()
    config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
    if handler is not None:
        config["callbacks"] = [handler]
        config["metadata"] = {
            "langfuse_session_id": thread_id,
            "langfuse_user_id": "eval",
            "langfuse_tags": ["offline-eval", case_id],
            "langfuse_trace_name": f"eval.{case_id}",
            "eval_case_id": case_id,
            "eval_run_id": run_id,
            "eval_scope": "db,file,no_answer",
        }
        config["tags"] = ["offline-eval", case_id]

    answer = ""
    tool_calls: list[dict[str, Any]] = []
    seen_tool_ids: set[str] = set()
    usage: dict[str, int] = {}
    error: str | None = None
    seen_messages: set[int] = set()

    session_token = set_session_context(str(session_dir))
    thread_token = set_thread_context(thread_id)
    try:
        # Tools and the legacy monitor print to stdout. Keep stdout reserved for
        # the final JSON payload consumed by Promptfoo's exec provider.
        with contextlib.redirect_stdout(sys.stderr):
            async for chunk in main_agent.astream(
                {"messages": [{"role": "user", "content": "".join(parts)}]},
                config=config,
            ):
                for node_name, state in chunk.items():
                    if not state or not isinstance(state, dict) or "messages" not in state:
                        continue
                    messages = state.get("messages") or []
                    if not isinstance(messages, list) or not messages:
                        continue
                    last_msg = messages[-1]
                    if id(last_msg) in seen_messages:
                        continue
                    seen_messages.add(id(last_msg))

                    usage_metadata = getattr(last_msg, "usage_metadata", None)
                    if isinstance(usage_metadata, dict):
                        for key in ("input_tokens", "output_tokens", "total_tokens"):
                            value = usage_metadata.get(key)
                            if isinstance(value, (int, float)):
                                usage[key] = usage.get(key, 0) + int(value)

                    if node_name != "model":
                        continue
                    calls = getattr(last_msg, "tool_calls", None) or []
                    if calls:
                        for index, call in enumerate(calls):
                            call_id = str(call.get("id") or f"{thread_id}-{len(tool_calls)}-{index}")
                            if call_id in seen_tool_ids:
                                continue
                            seen_tool_ids.add(call_id)
                            item = {
                                "id": call_id,
                                "name": call.get("name"),
                                "args": call.get("args"),
                            }
                            if call.get("name") == "task" and isinstance(call.get("args"), dict):
                                item["subagent_type"] = call["args"].get("subagent_type")
                            tool_calls.append(item)
                    else:
                        text = _text(getattr(last_msg, "content", ""))
                        if text:
                            answer = text
    except asyncio.CancelledError:
        error = "cancelled"
        raise
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        print(f"[eval] agent execution failed: {error}", file=sys.stderr)
    finally:
        reset_session_context(session_token, thread_token)

    files: list[str] = []
    if session_dir.exists():
        files = sorted(
            str(path.relative_to(session_dir)).replace("\\", "/")
            for path in session_dir.rglob("*")
            if path.is_file()
        )
    generated_files = sorted(
        name for name in files if Path(name).name not in uploaded_names
    )

    trace_id = None
    if handler is not None:
        trace_id = getattr(handler, "last_trace_id", None)
        try:
            from langfuse import get_client

            get_client().flush()
        except Exception as exc:
            print(f"[eval] Langfuse flush failed: {exc}", file=sys.stderr)

    return {
        "case_id": case_id,
        "thread_id": thread_id,
        "run_id": run_id,
        "answer": answer,
        "tool_calls": tool_calls,
        "files": files,
        "generated_files": generated_files,
        "citations": [],
        "trace_id": trace_id,
        "latency_ms": round((time.perf_counter() - start) * 1000, 1),
        "usage": usage,
        "error": error,
        "session_dir": str(session_dir.relative_to(PROJECT_ROOT)).replace("\\", "/"),
    }


def _resolve_upload(value: str) -> Path:
    """Resolve a fixture path from vars relative to the project/eval root."""
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    for candidate in (Path.cwd() / path, PROJECT_ROOT / path, PROJECT_ROOT / "eval" / path):
        if candidate.is_file():
            return candidate
    return PROJECT_ROOT / path


def _promptfoo_input(argv: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Parse Promptfoo's exec-provider positional contract.

    Promptfoo appends three positional arguments after the command:
    prompt, options JSON, and context JSON. We use prompt as the query and
    context.vars for case metadata (case_id, upload_files, run_id).
    """
    if not argv:
        return {}, {}
    context: dict[str, Any] = {}
    if len(argv) >= 3:
        try:
            parsed = json.loads(argv[-1])
            if isinstance(parsed, dict):
                context = parsed
        except (TypeError, ValueError):
            pass
    variables = context.get("vars")
    if not isinstance(variables, dict):
        variables = {}
    return {"query": argv[0]}, variables


def _read_query(arg_query: str | None, positional: dict[str, Any] | None = None) -> str:
    if arg_query:
        return arg_query
    if positional and positional.get("query"):
        return str(positional["query"])
    env_query = os.getenv("PROMPTFOO_PROMPT")
    if env_query:
        return env_query
    if not sys.stdin.isatty():
        data = sys.stdin.read().strip()
        if data:
            return data
    raise SystemExit("No query provided; use --query, PROMPTFOO_PROMPT, or stdin")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", help="Task query. If omitted, read PROMPTFOO_PROMPT or stdin.")
    parser.add_argument("--case-id", default="adhoc", help="Stable dataset case id")
    parser.add_argument("--run-id", help="Explicit run id (default: timestamp + random)")
    parser.add_argument(
        "--upload",
        action="append",
        default=[],
        type=Path,
        help="Fixture file to copy into the eval session (repeatable)",
    )
    parser.add_argument("--allow-network", action="store_true", help="Enable web-search agent")
    parser.add_argument("--allow-rag", action="store_true", help="Enable RAGFlow agent")
    parser.add_argument(
        "promptfoo_args",
        nargs="*",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    positional, context_vars = _promptfoo_input(args.promptfoo_args)
    case_id = str(context_vars.get("case_id") or args.case_id)
    run_id = context_vars.get("run_id") or args.run_id
    upload_values = context_vars.get("upload_files", context_vars.get("uploads", []))
    if isinstance(upload_values, str):
        upload_values = [upload_values]
    uploads = list(args.upload) + [
        _resolve_upload(str(value)) for value in upload_values if value
    ]
    allow_network = args.allow_network or bool(context_vars.get("allow_network", False))
    allow_rag = args.allow_rag or bool(context_vars.get("allow_rag", False))

    try:
        result = asyncio.run(
            run_agent(
                _read_query(args.query, positional),
                case_id=case_id,
                run_id=run_id,
                uploads=uploads,
                allow_network=allow_network,
                allow_rag=allow_rag,
            )
        )
    except Exception as exc:
        result = {
            "case_id": _safe_id(args.case_id),
            "answer": "",
            "tool_calls": [],
            "files": [],
            "generated_files": [],
            "citations": [],
            "trace_id": None,
            "latency_ms": 0,
            "usage": {},
            "error": f"{type(exc).__name__}: {exc}",
        }
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
