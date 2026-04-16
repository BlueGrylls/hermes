"""A2A session manager — maps A2A tasks to Hermes AIAgent instances."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class TaskState:
    task_id: str
    agent: Any
    state: str = "submitted"
    history: List[Dict[str, Any]] = field(default_factory=list)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    cancel_event: Any = None


class A2ASessionManager:
    def __init__(self, agent_factory=None):
        self._tasks: Dict[str, TaskState] = {}
        self._lock = Lock()
        self._agent_factory = agent_factory

    def _create_agent(self, session_id: str = None) -> Any:
        if self._agent_factory:
            return self._agent_factory()

        import os
        from run_agent import AIAgent

        # Use the same runtime resolution as the API server adapter
        # so the A2A agent gets the real model, API key, and toolsets.
        try:
            from gateway.run import _resolve_runtime_agent_kwargs, _resolve_gateway_model, _load_gateway_config
            from hermes_cli.tools_config import _get_platform_tools
            from gateway.run import GatewayRunner

            runtime_kwargs = _resolve_runtime_agent_kwargs()
            model = _resolve_gateway_model()
            user_config = _load_gateway_config()
            enabled_toolsets = sorted(_get_platform_tools(user_config, "cli"))
            max_iterations = int(os.getenv("HERMES_MAX_ITERATIONS", "90"))
            fallback_model = GatewayRunner._load_fallback_model()

            return AIAgent(
                model=model,
                **runtime_kwargs,
                max_iterations=max_iterations,
                quiet_mode=True,
                verbose_logging=False,
                enabled_toolsets=enabled_toolsets,
                session_id=session_id,
                platform="a2a",
                fallback_model=fallback_model,
            )
        except ImportError:
            logger.warning("Gateway runtime not available, falling back to basic AIAgent")
            return AIAgent(quiet_mode=True)

    def create_task(self, task_id: Optional[str] = None) -> TaskState:
        import threading

        if not task_id:
            task_id = str(uuid.uuid4())

        agent = self._create_agent(session_id=task_id)
        state = TaskState(
            task_id=task_id,
            agent=agent,
            cancel_event=threading.Event(),
        )

        with self._lock:
            self._tasks[task_id] = state

        logger.info("Created A2A task session: %s", task_id)
        return state

    def get_task(self, task_id: str) -> Optional[TaskState]:
        with self._lock:
            return self._tasks.get(task_id)

    def update_state(self, task_id: str, state: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task:
                task.state = state

    def add_artifact(self, task_id: str, artifact: dict) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task:
                task.artifacts.append(artifact)

    def remove_task(self, task_id: str) -> bool:
        with self._lock:
            return self._tasks.pop(task_id, None) is not None

    def list_tasks(self) -> List[Dict[str, str]]:
        with self._lock:
            return [
                {"task_id": t.task_id, "state": t.state}
                for t in self._tasks.values()
            ]

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._tasks)
