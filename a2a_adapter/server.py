"""A2A JSON-RPC server — exposes Hermes Agent via the A2A protocol."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

try:
    from hermes_cli import __version__ as HERMES_VERSION
except Exception:
    HERMES_VERSION = "0.0.0"

_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="a2a-agent")


def _build_agent_card(
    host: str = "localhost",
    port: int = 8080,
    name: Optional[str] = None,
    description: Optional[str] = None,
    skills: Optional[list] = None,
) -> dict:
    agent_name = name or os.getenv("A2A_AGENT_NAME", "hermes-agent")
    agent_description = description or os.getenv(
        "A2A_AGENT_DESCRIPTION",
        "A self-improving AI agent powered by Hermes",
    )

    return {
        "name": agent_name,
        "description": agent_description,
        "url": f"http://{host}:{port}",
        "version": HERMES_VERSION,
        "protocol": "a2a",
        "protocolVersion": "0.2.0",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "multiTurn": True,
        },
        "skills": skills or [
            {
                "id": "general",
                "name": "General Assistant",
                "description": "General-purpose AI assistant with tool use, web search, file operations, and more",
            }
        ],
        "authentication": {
            "schemes": ["bearer"] if _auth_enabled() else [],
        },
    }


def _auth_enabled() -> bool:
    from a2a_adapter.auth import get_a2a_auth_token
    return get_a2a_auth_token() is not None


class A2AServer:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ):
        self.host = host
        self.port = port
        self.name = name
        self.description = description

        from a2a_adapter.session import A2ASessionManager
        self.session_manager = A2ASessionManager()

    async def start(self) -> None:
        try:
            from aiohttp import web
        except ImportError:
            logger.error("aiohttp is required for A2A server. Install with: pip install aiohttp")
            raise

        app = web.Application(middlewares=[self._auth_middleware])
        app.router.add_get("/.well-known/agent.json", self._handle_agent_card)
        app.router.add_post("/", self._handle_jsonrpc)
        app.router.add_get("/health", self._handle_health)

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self.port)
        await site.start()

        logger.info("A2A server listening on http://%s:%d", self.host, self.port)

        try:
            while True:
                await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass
        finally:
            await runner.cleanup()

    @staticmethod
    async def _auth_middleware(app, handler):
        from aiohttp import web

        async def middleware(request: web.Request) -> web.Response:
            if request.path in ("/.well-known/agent.json", "/health"):
                return await handler(request)

            from a2a_adapter.auth import verify_bearer_token
            if not verify_bearer_token(request.headers.get("Authorization")):
                return web.json_response(
                    {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Unauthorized"}, "id": None},
                    status=401,
                )

            from a2a_adapter.security import inbound_limiter, audit
            client_id = request.remote or "unknown"
            if not inbound_limiter.allow(client_id):
                audit.log("rate_limited", {"client": client_id})
                return web.json_response(
                    {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Rate limit exceeded"}, "id": None},
                    status=429,
                )

            return await handler(request)

        return middleware

    async def _handle_agent_card(self, request) -> Any:
        from aiohttp import web
        card = _build_agent_card(host=self.host, port=self.port, name=self.name, description=self.description)
        return web.json_response(card)

    async def _handle_health(self, request) -> Any:
        from aiohttp import web
        return web.json_response({
            "status": "ok",
            "agent": self.name or "hermes-agent",
            "version": HERMES_VERSION,
            "active_tasks": self.session_manager.active_count,
        })

    async def _handle_jsonrpc(self, request) -> Any:
        from aiohttp import web
        from a2a_adapter.security import audit

        try:
            body = await request.json()
        except (json.JSONDecodeError, Exception):
            return web.json_response(
                {"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}, "id": None},
                status=400,
            )

        method = body.get("method", "")
        params = body.get("params", {})
        rpc_id = body.get("id")

        audit.log("rpc_request", {"method": method, "client": request.remote, "task_id": params.get("id")})

        if method == "tasks/send":
            result = await self._handle_task_send(params)
        elif method == "tasks/get":
            result = await self._handle_task_get(params)
        elif method == "tasks/cancel":
            result = await self._handle_task_cancel(params)
        else:
            return web.json_response({
                "jsonrpc": "2.0",
                "error": {"code": -32601, "message": f"Method not found: {method}"},
                "id": rpc_id,
            })

        return web.json_response({"jsonrpc": "2.0", "result": result, "id": rpc_id})

    async def _handle_task_send(self, params: dict) -> dict:
        from a2a_adapter.security import sanitize_inbound_message, filter_outbound_response, audit

        task_id = params.get("id", str(uuid.uuid4()))
        message = params.get("message", {})

        text_parts = []
        for part in message.get("parts", []):
            if part.get("type") == "text":
                text_parts.append(part.get("text", ""))
        user_text = "\n".join(text_parts)

        if not user_text.strip():
            return {
                "id": task_id,
                "status": {"state": "failed"},
                "messages": [{"role": "agent", "parts": [{"type": "text", "text": "Empty message received"}]}],
            }

        user_text = sanitize_inbound_message(user_text)

        task_state = self.session_manager.get_task(task_id)
        if not task_state:
            task_state = self.session_manager.create_task(task_id)

        self.session_manager.update_state(task_id, "working")

        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(_executor, self._run_agent_sync, task_state, user_text)
        except Exception as e:
            logger.exception("A2A task %s failed: %s", task_id, e)
            self.session_manager.update_state(task_id, "failed")
            return {
                "id": task_id,
                "status": {"state": "failed"},
                "messages": [{"role": "agent", "parts": [{"type": "text", "text": f"Agent error: {type(e).__name__}"}]}],
            }

        response = filter_outbound_response(response)
        self.session_manager.update_state(task_id, "completed")
        audit.log("task_completed", {"task_id": task_id, "response_length": len(response)})

        return {
            "id": task_id,
            "status": {"state": "completed"},
            "artifacts": [{"parts": [{"type": "text", "text": response}], "index": 0}],
        }

    def _run_agent_sync(self, task_state: Any, user_text: str) -> str:
        agent = task_state.agent
        try:
            return agent.chat(user_text)
        except Exception as e:
            logger.error("AIAgent error in task %s: %s", task_state.task_id, e)
            raise

    async def _handle_task_get(self, params: dict) -> dict:
        task_id = params.get("id", "")
        task_state = self.session_manager.get_task(task_id)

        if not task_state:
            return {
                "id": task_id,
                "status": {"state": "failed"},
                "messages": [{"role": "agent", "parts": [{"type": "text", "text": "Task not found"}]}],
            }

        return {"id": task_id, "status": {"state": task_state.state}, "artifacts": task_state.artifacts}

    async def _handle_task_cancel(self, params: dict) -> dict:
        task_id = params.get("id", "")
        task_state = self.session_manager.get_task(task_id)

        if not task_state:
            return {"id": task_id, "status": {"state": "failed"}}

        if task_state.cancel_event:
            task_state.cancel_event.set()

        self.session_manager.update_state(task_id, "canceled")
        return {"id": task_id, "status": {"state": "canceled"}}
