from __future__ import annotations

import json
import os
from typing import Any

import httpx

from ordax_core.orchestrator import OrchestratorStore
from ordax_dev_agent.actions import ActionRegistry
from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.computer_filesystem_actions import (
    computer_access_management_status,
    update_computer_access_policy,
)

from .blender_connection import prepare_blender_connection

APP_NAME = "ORDAX Studio"

_ASSISTANT_PROVIDER_CATALOG = (
    {
        "id": "openai",
        "label": "OpenAI",
        "models": ({"id": "gpt-4o", "label": "GPT-4o"},),
    },
    {
        "id": "xai",
        "label": "xAI",
        "models": ({"id": "grok", "label": "Grok"},),
    },
    {
        "id": "anthropic",
        "label": "Anthropic",
        "models": ({"id": "claude", "label": "Claude"},),
    },
)


class StudioApi:
    def __init__(self, agent: ActionRegistry | None = None):
        self.agent = agent or ActionRegistry(AgentConfig.from_env())
        self.store = self.agent._memory_store_instance()
        self.orchestrator = OrchestratorStore(self.store.db_path)
        # Opening Studio is not a project-selection signal. A persisted active
        # project belongs to the previous context; only an explicit request or
        # a user-selected default may establish the initial project here.
        requested = str(os.environ.get("ORDAX_STUDIO_OPEN_PROJECT") or "").strip()
        try:
            self._project: str | None = self.agent.select_available_project(requested or None)
        except ValueError:
            self._project = None
        self.session_id: int | None = None

    @property
    def project(self) -> str:
        if self._project is None:
            raise ValueError("select a project identified by the user's request before using project tools")
        return self._project

    @project.setter
    def project(self, slug: str) -> None:
        self._project = slug

    @staticmethod
    def _result(result) -> dict[str, Any]:
        return {"ok": result.ok, "summary": result.summary, "data": result.data}

    def _project_card(self, project) -> dict[str, Any]:
        card = project.public()
        card["preview_mode"] = self.agent._preview_mode(project)
        if not project.root.is_dir():
            card["repository"] = {"is_repository": False, "available": False}
            return card
        repository = self.agent.execute("git.repository_info", {"project": project.slug})
        card["repository"] = repository.data if repository.ok else {
            "is_repository": False, "error": repository.summary,
        }
        return card

    def projects_catalog(self) -> dict[str, Any]:
        result = self.agent.execute("workspace.repository_catalog", {})
        if not result.ok:
            return {"ok": False, "summary": result.summary, "projects": []}
        startup = self.startup_project()
        return {
            "ok": True,
            **result.data,
            "startup_project": startup.get("project") if startup.get("ok") else None,
        }

    def startup_project(self) -> dict[str, Any]:
        requested = str(os.environ.get("ORDAX_STUDIO_OPEN_PROJECT") or "").strip()
        if not requested:
            return {"ok": True, "project": None}
        try:
            selected = self.agent.select_available_project(requested)
        except Exception as error:
            return {"ok": False, "summary": f"{type(error).__name__}: {error}", "project": None}
        return {"ok": True, "project": selected}

    def _activate(self, slug: str) -> None:
        project = self.agent._project({"project": slug})
        self.project = slug
        self.store.set_active_project(slug, project.root)
        resumed = self.agent.execute("session.resume", {"project": slug})
        if resumed.ok:
            self.session_id = int(resumed.data["session_id"])

    def bootstrap(self) -> dict[str, Any]:
        # Studio must remain usable before the first project has been registered
        # or selected. The project catalog is the landing state, not a default.
        if self._project is None:
            return {
                "product": APP_NAME,
                "project": None,
                "projects": [self._project_card(item) for item in self.agent.projects.values()],
                "session_id": None,
                "memory": {"memories": [], "tasks": [], "checkpoints": []},
                "preview": {"ok": False, "summary": "Selecione um projeto para abrir o preview", "data": {}},
                "health": {"ok": False, "summary": "Selecione um projeto para consultar a sa?de", "data": {}},
                "modeling": {"ok": True, "data": None},
            }
        # bootstrap means a caller is actually entering this project context.
        if self.session_id is None:
            self._activate(self.project)
        project = self.agent.projects[self.project]
        context = self.store.context(project.slug, project.root)
        preview = self.agent.execute("project.preview_status", {"project": self.project})
        health = self.agent.execute("agent.project_health", {"project": self.project})
        modeling = (
            self.agent.execute("blender.live_modeling_schema", {"project": self.project})
            if "blender" in project.apps
            else None
        )
        return {
            "product": APP_NAME,
            "project": self._project_card(project),
            "projects": [self._project_card(item) for item in self.agent.projects.values()],
            "session_id": self.session_id,
            "memory": {
                "memories": context.get("memories", []),
                "tasks": context.get("tasks", []),
                "checkpoints": context.get("checkpoints", []),
            },
            "preview": self._result(preview),
            "health": self._result(health),
            "modeling": self._result(modeling) if modeling is not None else {"ok": True, "data": None},
        }

    def select_project(self, slug: str) -> dict[str, Any]:
        try:
            selected = self.agent.select_available_project(slug)
            self._activate(selected)
            return {"ok": True, "data": self.bootstrap()}
        except Exception as error:
            return {"ok": False, "summary": f"{type(error).__name__}: {error}"}

    def inventory(self) -> dict[str, Any]:
        return self._result(self.agent.execute("project.inventory", {
            "project": self.project, "max_depth": 5, "max_entries": 900,
        }))

    def read_file(self, path: str) -> dict[str, Any]:
        return self._result(self.agent.execute("project.text_read", {
            "project": self.project, "path": path,
        }))

    def save_file(self, path: str, content: str, expected_sha256: str) -> dict[str, Any]:
        return self._result(self.agent.execute("project.text_write", {
            "project": self.project, "path": path, "content": content,
            "expected_sha256": expected_sha256,
        }))

    def preview_status(self) -> dict[str, Any]:
        return self._result(self.agent.execute("project.preview_status", {"project": self.project}))

    def blender_prepare(self) -> dict[str, Any]:
        return prepare_blender_connection(self.agent, self.project, wait_seconds=4.0)

    def preview_start(self) -> dict[str, Any]:
        return self._result(self.agent.execute("project.preview_start", {"project": self.project}))

    def preview_stop(self) -> dict[str, Any]:
        return self._result(self.agent.execute("project.preview_stop", {"project": self.project}))

    def preview_capture(self) -> dict[str, Any]:
        captured = self.agent.execute("project.preview_capture", {"project": self.project})
        return self._result(captured)

    def preview_logs(self, max_bytes: int = 32768) -> dict[str, Any]:
        return self._result(self.agent.execute("project.preview_logs", {
            "project": self.project, "max_bytes": max_bytes,
        }))

    def preview_image(self) -> dict[str, Any]:
        status = self.agent.execute("project.preview_status", {"project": self.project})
        if not status.ok or not status.data.get("latest_image"):
            return {"ok": False, "summary": "Nenhuma imagem de preview disponível"}
        image = status.data["latest_image"]
        result = self.agent.execute("artifact.preview", {
            "project": self.project,
            **image["artifact_preview_payload"],
            "thumbnail": True,
            "max_width": 1600,
            "max_height": 1200,
        })
        if not result.ok:
            return self._result(result)
        return {
            "ok": True,
            "data": {
                "src": f"data:{result.data['mime_type']};base64,{result.data['base64']}",
                "artifact": image.get("path"),
                "revision": image.get("modified_at_ns"),
            },
        }

    def execution_status(self) -> dict[str, Any]:
        processes = self.agent.execute("process.list", {"project": self.project})
        browsers = self.agent.execute("browser.list", {"project": self.project})
        preview = self.agent.execute("project.preview_status", {"project": self.project})

        process_items: list[dict[str, Any]] = []
        if processes.ok:
            for item in processes.data.get("processes", []):
                if not isinstance(item, dict):
                    continue
                process_items.append({
                    key: item.get(key)
                    for key in (
                        "process_id",
                        "state",
                        "running",
                        "ownership_valid",
                        "manager_pid",
                        "child_pid",
                        "cwd",
                        "argv",
                        "started_at_unix",
                    )
                    if key in item
                })

        browser_items: list[dict[str, Any]] = []
        if browsers.ok:
            for item in browsers.data.get("sessions", []):
                if not isinstance(item, dict):
                    continue
                browser_items.append({
                    key: item.get(key)
                    for key in (
                        "session_id",
                        "running",
                        "ownership_valid",
                        "url",
                        "title",
                        "browser_pid",
                        "created_at_unix",
                    )
                    if key in item
                })

        preview_data = preview.data if preview.ok and isinstance(preview.data, dict) else {}
        runtime = preview_data.get("runtime") if isinstance(preview_data.get("runtime"), dict) else {}
        return {
            "ok": True,
            "data": {
                "project": self.project,
                "processes": process_items,
                "browsers": browser_items,
                "preview": {
                    "mode": preview_data.get("mode"),
                    "url": preview_data.get("url"),
                    "runtime": {
                        key: runtime.get(key)
                        for key in ("state", "running", "pid", "url_ready")
                        if key in runtime
                    },
                    "has_latest_image": bool(preview_data.get("latest_image")),
                },
            },
        }

    def task_add(self, title: str) -> dict[str, Any]:
        title = str(title or "").strip()
        if not title:
            return {"ok": False, "summary": "A tarefa não pode ficar vazia"}
        return self._result(self.agent.execute("memory.task_add", {
            "project": self.project, "title": title,
        }))

    def checkpoint(self, summary: str) -> dict[str, Any]:
        return self._result(self.agent.execute("memory.checkpoint", {
            "project": self.project, "summary": summary,
        }))

    def ai_sessions_status(self) -> dict[str, Any]:
        try:
            data = self.orchestrator.status(self.project)
            continuations = []
            for session in data.get("active_sessions", []):
                continuation = self.orchestrator.continuation_bundle(str(session["id"]))
                continuations.append(continuation)
            data["continuations"] = continuations
        except Exception as error:
            return {"ok": False, "summary": f"{type(error).__name__}: {error}", "data": {}}
        return {"ok": True, "data": data}

    def assistant_catalog(self) -> dict[str, Any]:
        """Return declarative assistant choices and truthful runtime capability."""
        try:
            orchestrator = self.orchestrator.status(self.project)
        except Exception:
            orchestrator = {}
        active_sessions = orchestrator.get("active_sessions") or []
        active_pairs = {
            (
                str(item.get("provider") or "").strip().lower(),
                str(item.get("model") or "").strip().lower(),
            )
            for item in active_sessions
            if isinstance(item, dict)
        }
        providers: list[dict[str, Any]] = []
        declared_pairs: set[tuple[str, str]] = set()
        for provider in _ASSISTANT_PROVIDER_CATALOG:
            models = []
            provider_id = str(provider["id"])
            for model in provider["models"]:
                model_id = str(model["id"])
                normalized_pair = (provider_id.lower(), model_id.lower())
                declared_pairs.add(normalized_pair)
                models.append({
                    "id": model_id,
                    "label": str(model["label"]),
                    "session_available": normalized_pair in active_pairs,
                    "can_send": False,
                })
            providers.append({
                "id": provider_id,
                "label": str(provider["label"]),
                "models": models,
            })
        for active_provider, active_model in sorted(active_pairs - declared_pairs):
            provider_entry = next(
                (
                    item for item in providers
                    if str(item.get("id") or "").lower() == active_provider
                ),
                None,
            )
            if provider_entry is None:
                provider_entry = {
                    "id": active_provider,
                    "label": active_provider,
                    "models": [],
                }
                providers.append(provider_entry)
            provider_entry["models"].append({
                "id": active_model,
                "label": active_model,
                "session_available": True,
                "can_send": False,
            })
        return {
            "ok": True,
            "data": {
                "accounts": [
                    {
                        "id": "local",
                        "label": "Sessão local",
                        "connected": True,
                    }
                ],
                "providers": providers,
                "send_supported": False,
                "send_summary": (
                    "O Runtime ainda não possui um adapter de envio direto para provedores. "
                    "O Studio persiste chats e seleção sem simular respostas."
                ),
            },
        }

    def _assistant_defaults(self) -> tuple[str, str, str]:
        return ("local", "openai", "gpt-4o")

    def _assistant_validate_identity(
        self,
        account_id: str,
        provider_id: str,
        model_id: str,
    ) -> tuple[str, str, str]:
        account_id = str(account_id or "").strip()
        provider_id = str(provider_id or "").strip()
        model_id = str(model_id or "").strip()
        catalog = self.assistant_catalog()
        if not catalog.get("ok"):
            raise ValueError("assistant catalog is unavailable")
        data = catalog.get("data") or {}
        account = next(
            (
                item for item in (data.get("accounts") or [])
                if str(item.get("id") or "") == account_id
            ),
            None,
        )
        if account is None:
            raise ValueError("assistant account is not declared by the Runtime")
        if account.get("connected") is False:
            raise ValueError("assistant account is not connected")
        provider = next(
            (
                item for item in (data.get("providers") or [])
                if str(item.get("id") or "") == provider_id
            ),
            None,
        )
        if provider is None:
            raise ValueError("assistant provider is not declared by the Runtime")
        model = next(
            (
                item for item in (provider.get("models") or [])
                if str(item.get("id") or "") == model_id
            ),
            None,
        )
        if model is None:
            raise ValueError("assistant model is not declared by the Runtime")
        return account_id, provider_id, model_id

    def assistant_state(self) -> dict[str, Any]:
        account_id, provider_id, model_id = self._assistant_defaults()
        try:
            conversations = self.orchestrator.assistant_conversations(self.project)
            state = self.orchestrator.assistant_project_state(
                self.project,
                default_account_id=account_id,
                default_provider_id=provider_id,
                default_model_id=model_id,
            )
            if not conversations:
                created = self.orchestrator.create_assistant_conversation(
                    self.project,
                    title="Chat 1",
                    account_id=state["account_id"] or account_id,
                    provider_id=state["provider_id"] or provider_id,
                    model_id=state["model_id"] or model_id,
                )
                conversations = [created]
                state = self.orchestrator.set_assistant_project_state(
                    self.project,
                    active_conversation_id=created["id"],
                    account_id=created["account_id"],
                    provider_id=created["provider_id"],
                    model_id=created["model_id"],
                )
            active_id = str(state.get("active_conversation_id") or "")
            if not any(str(item.get("id") or "") == active_id for item in conversations):
                active = conversations[0]
                state = self.orchestrator.set_assistant_project_state(
                    self.project,
                    active_conversation_id=str(active["id"]),
                    account_id=str(active["account_id"]),
                    provider_id=str(active["provider_id"]),
                    model_id=str(active["model_id"]),
                )
                active_id = str(active["id"])
            messages = self.orchestrator.assistant_messages(active_id)
        except Exception as error:
            return {
                "ok": False,
                "summary": f"{type(error).__name__}: {error}",
                "data": {},
            }
        catalog = self.assistant_catalog()
        return {
            "ok": True,
            "data": {
                "project": self.project,
                "selection": state,
                "conversations": conversations,
                "messages": messages,
                "catalog": catalog.get("data", {}),
            },
        }

    def assistant_create_chat(
        self,
        title: str = "",
        account_id: str = "",
        provider_id: str = "",
        model_id: str = "",
    ) -> dict[str, Any]:
        default_account, default_provider, default_model = self._assistant_defaults()
        try:
            existing = self.orchestrator.assistant_conversations(self.project)
            selected_account, selected_provider, selected_model = self._assistant_validate_identity(
                str(account_id or "").strip() or default_account,
                str(provider_id or "").strip() or default_provider,
                str(model_id or "").strip() or default_model,
            )
            created = self.orchestrator.create_assistant_conversation(
                self.project,
                title=str(title or "").strip() or f"Chat {len(existing) + 1}",
                account_id=selected_account,
                provider_id=selected_provider,
                model_id=selected_model,
            )
            state = self.orchestrator.set_assistant_project_state(
                self.project,
                active_conversation_id=str(created["id"]),
                account_id=str(created["account_id"]),
                provider_id=str(created["provider_id"]),
                model_id=str(created["model_id"]),
            )
        except Exception as error:
            return {"ok": False, "summary": f"{type(error).__name__}: {error}", "data": {}}
        return {"ok": True, "data": {"conversation": created, "selection": state}}

    def assistant_select_chat(self, conversation_id: str) -> dict[str, Any]:
        try:
            conversation = self.orchestrator.assistant_conversation(conversation_id)
            if conversation["project_slug"] != self.project or conversation.get("archived_at"):
                raise ValueError("assistant conversation is unavailable for this project")
            state = self.orchestrator.set_assistant_project_state(
                self.project,
                active_conversation_id=str(conversation["id"]),
                account_id=str(conversation["account_id"]),
                provider_id=str(conversation["provider_id"]),
                model_id=str(conversation["model_id"]),
            )
            messages = self.orchestrator.assistant_messages(str(conversation["id"]))
        except Exception as error:
            return {"ok": False, "summary": f"{type(error).__name__}: {error}", "data": {}}
        return {
            "ok": True,
            "data": {
                "conversation": conversation,
                "selection": state,
                "messages": messages,
            },
        }

    def assistant_update_chat(
        self,
        conversation_id: str,
        title: str | None = None,
        account_id: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            current = self.orchestrator.assistant_conversation(conversation_id)
            if current["project_slug"] != self.project or current.get("archived_at"):
                raise ValueError("assistant conversation is unavailable for this project")
            selected_account, selected_provider, selected_model = self._assistant_validate_identity(
                current["account_id"] if account_id is None else account_id,
                current["provider_id"] if provider_id is None else provider_id,
                current["model_id"] if model_id is None else model_id,
            )
            updated = self.orchestrator.update_assistant_conversation(
                conversation_id,
                title=title,
                account_id=selected_account,
                provider_id=selected_provider,
                model_id=selected_model,
            )
            state = self.orchestrator.assistant_project_state(self.project)
            if str(state.get("active_conversation_id") or "") == str(conversation_id):
                state = self.orchestrator.set_assistant_project_state(
                    self.project,
                    active_conversation_id=str(updated["id"]),
                    account_id=str(updated["account_id"]),
                    provider_id=str(updated["provider_id"]),
                    model_id=str(updated["model_id"]),
                )
        except Exception as error:
            return {"ok": False, "summary": f"{type(error).__name__}: {error}", "data": {}}
        return {"ok": True, "data": {"conversation": updated, "selection": state}}

    def assistant_close_chat(self, conversation_id: str) -> dict[str, Any]:
        try:
            current = self.orchestrator.assistant_conversation(conversation_id)
            if current["project_slug"] != self.project:
                raise ValueError("assistant conversation belongs to another project")
            self.orchestrator.archive_assistant_conversation(conversation_id)
            conversations = self.orchestrator.assistant_conversations(self.project)
            if not conversations:
                created = self.orchestrator.create_assistant_conversation(
                    self.project,
                    title="Chat 1",
                    account_id=str(current["account_id"]),
                    provider_id=str(current["provider_id"]),
                    model_id=str(current["model_id"]),
                )
                conversations = [created]
            active = conversations[0]
            state = self.orchestrator.set_assistant_project_state(
                self.project,
                active_conversation_id=str(active["id"]),
                account_id=str(active["account_id"]),
                provider_id=str(active["provider_id"]),
                model_id=str(active["model_id"]),
            )
            messages = self.orchestrator.assistant_messages(str(active["id"]))
        except Exception as error:
            return {"ok": False, "summary": f"{type(error).__name__}: {error}", "data": {}}
        return {
            "ok": True,
            "data": {
                "conversations": conversations,
                "selection": state,
                "messages": messages,
            },
        }

    def computer_access_settings(self) -> dict[str, Any]:
        try:
            data = computer_access_management_status(self.agent.config)
        except Exception as error:
            return {
                "ok": False,
                "summary": f"{type(error).__name__}: {error}",
                "data": {},
            }
        return {"ok": True, "summary": "Política local carregada", "data": data}

    def computer_activity_status(self) -> dict[str, Any]:
        return self._result(self.agent.execute("computer.activity_status", {}))

    def save_computer_access_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "summary": "Configuração de acesso inválida", "data": {}}
        try:
            data = update_computer_access_policy(self.agent.config, payload)
        except Exception as error:
            return {
                "ok": False,
                "summary": f"{type(error).__name__}: {error}",
                "data": {},
            }
        return {
            "ok": True,
            "summary": "Política local de acesso ao computador atualizada",
            "data": data,
        }

    def product_status(self) -> dict[str, Any]:
        config = self.agent.config
        resilience = self.agent.execute("agent.resilience_status", {"timeout_seconds": 5})
        resilience_data = resilience.data.get("resilience", {}) if resilience.ok else {}
        scheduled = resilience_data.get("scheduled_task") or {}
        local_health = resilience_data.get("local_health") or {}
        runtime_status: dict[str, Any] = {}
        try:
            local_response = httpx.get(
                "http://127.0.0.1:8765/status",
                timeout=1.5,
                follow_redirects=False,
            )
            local_payload = (
                local_response.json()
                if local_response.is_success
                and local_response.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            if isinstance(local_payload, dict) and isinstance(local_payload.get("runtime"), dict):
                runtime_status = dict(local_payload["runtime"])
        except (httpx.HTTPError, ValueError):
            runtime_status = {}

        transport_state = str(runtime_status.get("transport_state") or "unknown")
        runtime_state = str(runtime_status.get("state") or "unknown")
        product_dispatch_ready = runtime_status.get("product_dispatch_ready") is True
        product_readiness_code = str(
            runtime_status.get("product_readiness_code")
            or ("runtime_status_unavailable" if not runtime_status else "readiness_unreported")
        )
        device_agent = {
            "ok": bool(scheduled.get("exists")) and str(scheduled.get("state") or "").lower() == "running" and bool(local_health),
            "product_dispatch_ready": product_dispatch_ready,
            "product_readiness_code": product_readiness_code,
            "configured": bool(config.device_id),
            "scheduled_task_exists": bool(scheduled.get("exists")),
            "scheduled_task_state": scheduled.get("state"),
            "local_health": bool(local_health),
            "runtime_reachable": bool(runtime_status),
            "runtime_state": runtime_state,
            "paired": bool(runtime_status.get("paired")),
            "transport_state": transport_state,
            "last_transport_error": runtime_status.get("last_transport_error"),
            "last_transport_recovered_at": runtime_status.get("last_transport_recovered_at"),
            "summary": (
                "Device Agent pronto para despacho Product"
                if product_dispatch_ready
                else (
                    f"Processo local observado; despacho Product indisponível ({product_readiness_code})"
                    if local_health
                    else (resilience.summary if not resilience.ok else "Device Agent sem health local")
                )
            ),
        }

        base_url = str(config.product_mcp_url or "").rstrip("/")
        remote_mcp = {
            "ok": False,
            "endpoint": f"{base_url}/mcp" if base_url else None,
            "oauth": False,
            "typed_actions_v2": False,
            "summary": "Control Plane não configurado",
        }
        if base_url:
            try:
                response = httpx.get(f"{base_url}/health", timeout=4.0, follow_redirects=False)
                payload = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
                capabilities = payload.get("capabilities") if isinstance(payload, dict) else []
                capabilities = capabilities if isinstance(capabilities, list) else []
                remote_ok = bool(response.is_success and isinstance(payload, dict) and payload.get("ok") is True)
                remote_mcp.update({
                    "ok": remote_ok,
                    "oauth": bool(isinstance(payload, dict) and payload.get("product_auth_configured")),
                    "typed_actions_v2": "product_typed_actions_v2" in capabilities,
                    "summary": "Remote MCP online" if remote_ok else f"Remote MCP HTTP {response.status_code}",
                })
            except (httpx.HTTPError, ValueError) as error:
                remote_mcp["summary"] = f"Remote MCP indisponível: {type(error).__name__}"

        action_names = set(self.agent.names)
        desktop_actions = sorted(
            name for name in action_names
            if name.startswith(("computer.", "terminal.", "browser.", "process."))
        )
        core_desktop = {
            "computer.windows", "computer.active_window", "computer.screenshot",
            "computer.focus_window", "computer.click", "computer.scroll",
            "computer.type", "computer.hotkey", "computer.processes",
            "computer.access_status", "computer.directory_list", "computer.text_read",
            "computer.screen_info", "computer.mouse_move", "computer.drag",
            "computer.clipboard_read", "computer.clipboard_write", "computer.launch_app",
        }
        computer_control = {
            "ok": os.name == "nt" and core_desktop.issubset(action_names),
            "platform_supported": os.name == "nt",
            "action_count": len(desktop_actions),
            "screen_and_windows": all(name in action_names for name in (
                "computer.windows", "computer.active_window", "computer.screenshot",
                "computer.focus_window", "computer.screen_info",
            )),
            "input": all(name in action_names for name in (
                "computer.click", "computer.scroll", "computer.type",
                "computer.hotkey", "computer.mouse_move", "computer.drag",
            )),
            "filesystem": all(name in action_names for name in (
                "computer.access_status", "computer.directory_list", "computer.text_read",
            )),
            "clipboard_and_apps": all(name in action_names for name in (
                "computer.clipboard_read", "computer.clipboard_write", "computer.launch_app",
            )),
            "terminal": "terminal.exec" in action_names,
            "summary": (
                "Computer Control disponível via grants MCP"
                if os.name == "nt" and core_desktop.issubset(action_names)
                else "Computer Control parcial ou indisponível"
            ),
        }

        project_health = self.agent.execute("agent.project_health", {"project": self.project})
        adapters = project_health.data.get("adapters", {}) if project_health.ok else {}
        blender = adapters.get("blender") or {}
        blender_live = {
            "ok": bool(blender.get("enabled") and blender.get("state") == "ready"),
            "enabled": bool(blender.get("enabled")),
            "state": blender.get("state") or "disabled",
            "blender_version": blender.get("blender_version"),
            "file": blender.get("file"),
            "summary": blender.get("summary") or ("Blender não habilitado neste projeto" if not blender.get("enabled") else "Blender Live indispon?vel"),
        }
        return {
            "ok": True,
            "data": {
                "device_agent": device_agent,
                "remote_mcp": remote_mcp,
                "computer_control": computer_control,
                "blender_live": blender_live,
            },
        }

    def health(self) -> dict[str, Any]:
        return self._result(self.agent.execute("agent.project_health", {"project": self.project}))

    def briefing(self) -> dict[str, Any]:
        return self._result(self.agent.execute("agent.project_briefing", {"project": self.project}))

    def search(self, query: str, max_results: int = 50) -> dict[str, Any]:
        return self._result(self.agent.execute("project.search_text", {
            "project": self.project, "query": query, "max_results": max_results,
        }))

    def git_diff(self) -> dict[str, Any]:
        return self._result(self.agent.execute("git.diff", {"project": self.project}))

    def memory_context(self) -> dict[str, Any]:
        return self._result(self.agent.execute("memory.context", {"project": self.project}))


def main() -> int:
    raise SystemExit(
        "A interface historica 'ordax-studio-web' foi descontinuada. "
        "Abra o ORDAX Studio.exe instalado, que utiliza somente o Studio "
        "canonico de ordax-apps, fixado pelo Runtime no empacotamento Windows."
    )


if __name__ == "__main__":
    raise SystemExit(main())
