import base64
import mimetypes
import platform
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence, cast

from nanobot.agent.memory import MemoryStore
from nanobot.agent.skills import SkillsLoader
from nanobot.agent.tools import mcp as mcp_tools
from nanobot.agent.tools import sessions as session_tools
from nanobot.apps.cli import utils as cli_app_utils
from nanobot.context_sources import record_source, system_source_scope
from nanobot.runtime_context import (
    RUNTIME_CONTEXT_MESSAGE_META,
    RuntimeContextBlock,
    append_runtime_context,
)
from nanobot.security.workspace_access import WorkspaceScopeResolver
from nanobot.session.manager import Session
from nanobot.session.summary import SessionSummary
from nanobot.utils.helpers import detect_image_mime, load_bundled_template
from nanobot.utils.prompt_templates import render_template

_BACKGROUND_SYSTEM_PROMPT: ContextVar[str | None] = ContextVar(
    "background_system_prompt",
    default=None,
)


@contextmanager
def background_system_prompt(prompt: str) -> Generator[None, None, None]:
    """Use a dedicated system prompt for one task-local background model run."""
    token = _BACKGROUND_SYSTEM_PROMPT.set(prompt)
    try:
        yield
    finally:
        _BACKGROUND_SYSTEM_PROMPT.reset(token)


def session_extra(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return persisted kwargs for turn-attached capabilities."""
    return (
        cli_app_utils.session_extra(metadata)
        | mcp_tools.session_extra(metadata)
        | session_tools.session_extra(metadata)
    )


@dataclass(frozen=True, slots=True)
class PersistedPromptContextResolver:
    """Restore prompt routing context when no inbound message is available."""

    workspace_scopes: WorkspaceScopeResolver

    def __call__(self, session: Session) -> tuple[str | None, Path]:
        channel = session.key.split(":", 1)[0] if ":" in session.key else None
        scope = self.workspace_scopes.for_turn(
            channel=channel,
            message_metadata=None,
            session_metadata=session.metadata,
        )
        return channel, scope.project_path


@dataclass(frozen=True, slots=True)
class TranscriptInput:
    """Raw turn inputs from which ``ContextBuilder`` assembles a transcript."""

    history: list[dict[str, Any]]
    current_message: str | None
    media: Sequence[str] | None = None
    current_role: str = "user"
    session_summary: SessionSummary | None = None
    runtime_context_blocks: Sequence[RuntimeContextBlock] | None = None
    input_metadata: Mapping[str, Any] | None = None

    @property
    def message_count(self) -> int:
        """Number of boundary-preserving messages in the assembled transcript."""
        return 1 + len(self.history) + (self.current_message is not None)


@dataclass(frozen=True, slots=True)
class BotPromptMemory:
    """Scoped memory sources for a Bot workspace within its shared parent workspace."""

    shared_workspace: Path
    global_store: MemoryStore | None
    local_store: MemoryStore | None


class ContextBuilder:
    """Builds the context (system prompt + messages) for the agent."""

    BOOTSTRAP_FILES = ["AGENTS.md", "SOUL.md", "USER.md"]
    _SKIPPABLE_DEFAULTS = {"AGENTS.md", "USER.md"}
    _MEMORY_SKILLS = frozenset({"memory"})

    def __init__(
        self,
        workspace: Path,
        timezone: str | None = None,
        disabled_skills: list[str] | None = None,
        *,
        bot_memory: BotPromptMemory | None = None,
        memory_store: MemoryStore | None = None,
    ):
        self.workspace = workspace
        self.timezone = timezone
        self.bot_memory = bot_memory
        if memory_store is not None:
            self.memory = memory_store
        elif bot_memory is None:
            self.memory = MemoryStore(workspace)
        else:
            self.memory = None
        skill_workspace = bot_memory.shared_workspace if bot_memory is not None else workspace
        self.skills = SkillsLoader(
            skill_workspace,
            disabled_skills=set(disabled_skills) if disabled_skills else None,
            bot_skills_dir=workspace / "skills" if bot_memory is not None else None,
        )

    def build_system_prompt(
        self,
        *,
        channel: str | None = None,
        session_summary: SessionSummary | None = None,
        workspace: Path | None = None,
        include_persona: bool = True,
        include_memory: bool = True,
        has_cron: bool = True,
    ) -> str:
        """Build the system prompt from identity, bootstrap files, memory, and skills."""
        background_prompt = _BACKGROUND_SYSTEM_PROMPT.get()
        if background_prompt is not None:
            return background_prompt

        root = workspace or self.workspace
        parts = [self._get_identity(channel=channel, workspace=root, include_memory=include_memory)]

        if self.bot_memory is not None:
            bootstrap = self._load_bot_persona(include_persona=include_persona)
        else:
            bootstrap = self._load_bootstrap_files(
                root,
                include_persona=include_persona,
                include_memory=include_memory,
            )
        if bootstrap:
            parts.append(bootstrap)

        parts.append(render_template(
            "agent/tool_contract.md", track_source=True, has_cron=has_cron, include_memory=include_memory,
        ))

        project_path = root.expanduser().resolve()
        if project_path != self.workspace.expanduser().resolve():
            parts.append(
                "# Current Project\n\n"
                f"Working directory: {project_path}\n"
                "Use it as the default root for project files and relative tool paths."
            )

        if self.bot_memory is not None:
            if include_memory:
                parts.extend(self._load_bot_memory_sections())
        elif include_memory and self.memory is not None:
            memory = self.memory.read_memory()
            if memory and not self._is_template_content(memory, "memory/MEMORY.md"):
                parts.append(memory)
                record_source(self.memory.memory_file, memory)
            elif self.memory.memory_file.is_file():
                record_source(self.memory.memory_file, "", loaded=False)

        excluded_skills = self._excluded_skills(include_memory=include_memory, has_cron=has_cron)
        with self.skills.snapshot():
            active_skills = self.skills.get_always_skills(exclude=excluded_skills, channel=channel)
            if active_skills:
                active_content = self.skills.load_skills_for_context(active_skills, channel=channel)
                if active_content:
                    parts.append(f"# Active Skills\n\n{active_content}")

            skills_summary = self.skills.build_skills_summary(
                exclude=set(active_skills).union(excluded_skills),
                workspace=root,
                channel=channel,
            )
        if skills_summary:
            parts.append(render_template("agent/skills_section.md", skills_summary=skills_summary, track_source=True))

        if session_summary and session_summary["text"] != "(nothing)":
            parts.append(
                "[Archived Context Summary]\n\n"
                f"Previous conversation summary (last active {session_summary['last_active']}):\n"
                f"{session_summary['text']}"
            )

        return "\n\n---\n\n".join(parts)

    def _get_identity(
        self, channel: str | None = None, workspace: Path | None = None, *, include_memory: bool = True,
    ) -> str:
        root = workspace or self.workspace
        workspace_path = str(root.expanduser().resolve())
        agent_workspace_path = str(self.workspace.expanduser().resolve())
        system = platform.system()
        runtime = f"{'macOS' if system == 'Darwin' else system} {platform.machine()}, Python {platform.python_version()}"

        bot_memory = self.bot_memory
        global_store = (
            bot_memory.global_store
            if include_memory and bot_memory is not None
            else None
        )
        local_store = (
            bot_memory.local_store
            if include_memory and bot_memory is not None
            else None
        )
        has_global_memory = global_store is not None
        has_local_memory = local_store is not None
        bot_workspace_path = str(self.workspace.expanduser().resolve())
        shared_workspace_path = (
            str(bot_memory.shared_workspace.expanduser().resolve())
            if bot_memory is not None
            else ""
        )
        global_memory_dir = (
            str(global_store.memory_dir.expanduser().resolve())
            if global_store is not None
            else ""
        )
        global_wiki_index = (
            str((global_store.wiki_dir / "index.md").expanduser().resolve())
            if global_store is not None
            else ""
        )
        local_memory_dir = (
            str(local_store.memory_dir.expanduser().resolve())
            if local_store is not None
            else ""
        )
        local_wiki_index = (
            str((local_store.wiki_dir / "index.md").expanduser().resolve())
            if local_store is not None
            else ""
        )
        global_memory_file = (
            str(global_store.memory_file.expanduser().resolve())
            if global_store is not None
            else ""
        )
        global_user_file = (
            str(global_store.user_file.expanduser().resolve())
            if global_store is not None
            else ""
        )
        global_history_file = (
            str(global_store.history_file.expanduser().resolve())
            if global_store is not None
            else ""
        )
        local_memory_file = (
            str(local_store.memory_file.expanduser().resolve())
            if local_store is not None
            else ""
        )
        local_user_file = (
            str(local_store.user_file.expanduser().resolve())
            if local_store is not None
            else ""
        )
        local_history_file = (
            str(local_store.history_file.expanduser().resolve())
            if local_store is not None
            else ""
        )
        local_persona_file = (
            str(local_store.persona_file.expanduser().resolve())
            if local_store is not None and local_store.persona_file is not None
            else ""
        )
        agent_root = Path(agent_workspace_path)
        legacy_memory_file = str((agent_root / "memory" / "MEMORY.md").resolve())
        legacy_user_file = str((agent_root / "USER.md").resolve())
        legacy_wiki_index = str((agent_root / "memory" / "wiki" / "index.md").resolve())
        legacy_history_file = str((agent_root / "memory" / "history.jsonl").resolve())
        legacy_persona_file = str((agent_root / "SOUL.md").resolve())
        return render_template(
            "agent/identity.md",
            track_source=True,
            workspace_path=workspace_path,
            agent_workspace_path=agent_workspace_path,
            bot_memory=bot_memory is not None,
            bot_workspace_path=bot_workspace_path,
            shared_workspace_path=shared_workspace_path,
            has_global_memory=has_global_memory,
            has_local_memory=has_local_memory,
            has_any_memory=has_global_memory or has_local_memory,
            has_both_memories=has_global_memory and has_local_memory,
            global_memory_dir=global_memory_dir,
            global_wiki_index=global_wiki_index,
            local_memory_dir=local_memory_dir,
            local_wiki_index=local_wiki_index,
            global_memory_file=global_memory_file,
            global_user_file=global_user_file,
            global_history_file=global_history_file,
            local_memory_file=local_memory_file,
            local_user_file=local_user_file,
            local_history_file=local_history_file,
            local_persona_file=local_persona_file,
            legacy_memory_file=legacy_memory_file,
            legacy_user_file=legacy_user_file,
            legacy_wiki_index=legacy_wiki_index,
            legacy_history_file=legacy_history_file,
            legacy_persona_file=legacy_persona_file,
            include_memory=include_memory,
            runtime=runtime,
            platform_policy=render_template("agent/platform_policy.md", system=system),
            channel=channel or "",
        )

    @staticmethod
    def _merge_message_content(left: Any, right: Any) -> str | list[dict[str, Any]]:
        if isinstance(left, str) and isinstance(right, str):
            if not left:
                return right
            if not right:
                return left
            return f"{left}\n\n{right}"

        def _to_blocks(value: Any) -> list[dict[str, Any]]:
            if isinstance(value, list):
                return [
                    cast(dict[str, Any], item)
                    if isinstance(item, dict)
                    else {"type": "text", "text": str(item)}
                    for item in cast(list[Any], value)
                ]
            if value is None:
                return []
            return [{"type": "text", "text": str(value)}]

        return _to_blocks(left) + _to_blocks(right)

    def _load_bootstrap_files(
        self,
        workspace: Path | None = None,
        *,
        include_persona: bool = True,
        include_memory: bool = True,
    ) -> str:
        parts: list[str] = []
        sources = [("AGENTS.md", workspace or self.workspace)] if include_persona else []
        if include_memory:
            sources.extend([("SOUL.md", self.workspace), ("USER.md", self.workspace)])

        for filename, root in sources:
            file_path = root / filename
            if file_path.exists():
                content = file_path.read_text(encoding="utf-8")
                if filename == "SOUL.md" and self._is_template_content(
                    content,
                    "legacy/SOUL.md",
                ):
                    content = load_bundled_template("SOUL.md") or content
                if not content.strip():
                    record_source(file_path, "", loaded=False)
                    continue
                if filename in self._SKIPPABLE_DEFAULTS and self._is_template_content(
                    content, filename
                ):
                    record_source(file_path, "", loaded=False)
                    continue
                parts.append(f"## {filename}\n\n{content}")
                record_source(file_path, content)

        return "\n\n".join(parts) if parts else ""

    def _bot_persona_file(self) -> Path:
        if self.bot_memory is not None and self.bot_memory.local_store is not None:
            persona_file = getattr(self.bot_memory.local_store, "persona_file", None)
            if persona_file is not None:
                return Path(persona_file)
        return self.workspace / "AGENTS.md"

    def _load_bot_persona(self, *, include_persona: bool) -> str:
        if not include_persona or self.bot_memory is None:
            return ""
        file_path = self._bot_persona_file()
        if not file_path.exists():
            return ""
        content = file_path.read_text(encoding="utf-8")
        if not content.strip():
            record_source(file_path, "", loaded=False)
            return ""
        record_source(file_path, content)
        return f"## AGENTS.md\n\n{content}"

    def _load_bot_memory_sections(self) -> list[str]:
        if self.bot_memory is None:
            return []

        parts: list[str] = []
        scoped_files = (
            (self.bot_memory.global_store, "user_file", "USER.md", "Global User Profile"),
            (self.bot_memory.global_store, "memory_file", "memory/MEMORY.md", "Global Long-term Memory"),
            (self.bot_memory.local_store, "user_file", "USER.md", "Bot User Profile"),
            (self.bot_memory.local_store, "memory_file", "memory/MEMORY.md", "Bot Long-term Memory"),
        )
        for store, attr, template_path, heading in scoped_files:
            if store is None:
                continue
            file_path = Path(getattr(store, attr))
            if not file_path.is_file():
                continue
            content = store.read_file(file_path)
            if not content.strip() or self._is_template_content(content, template_path):
                record_source(file_path, "", loaded=False)
                continue
            record_source(file_path, content)
            parts.append(f"## {heading}\n\n{content}")

        if self.bot_memory.global_store is not None and self.bot_memory.local_store is not None:
            parts.append(
                "## Memory Precedence\n\n"
                "Global memory contains cross-Bot user facts and preferences. "
                "Bot memory and `AGENTS.md` describe this Bot's specific relationship, forms of address, "
                "and rules. If global and Bot-specific settings conflict, the current Bot's settings take precedence."
            )
        return parts

    @staticmethod
    def _is_template_content(content: str, template_path: str) -> bool:
        """Check if *content* is identical to the bundled template (user hasn't customized it)."""
        tpl = load_bundled_template(template_path)
        if tpl is not None:
            return content.strip() == tpl.strip()
        return False

    def build_messages(
        self,
        history: list[dict[str, Any]],
        current_message: str | None,
        *,
        media: list[str] | None = None,
        channel: str | None = None,
        current_role: str = "user",
        session_summary: SessionSummary | None = None,
        runtime_context_blocks: Sequence[RuntimeContextBlock] | None = None,
        workspace: Path | None = None,
        include_persona: bool = True,
        include_memory: bool = True,
        has_cron: bool = True,
    ) -> list[dict[str, Any]]:
        """Compatibility wrapper for callers that need merged adjacent roles."""
        messages = self.build_transcript(
            TranscriptInput(
                history=history,
                current_message=current_message,
                media=media,
                current_role=current_role,
                session_summary=session_summary,
                runtime_context_blocks=runtime_context_blocks,
            ),
            channel=channel,
            workspace=workspace,
            include_persona=include_persona,
            include_memory=include_memory,
            has_cron=has_cron,
        )
        if current_message is None:
            return messages
        current = messages[-1]
        if len(messages) < 2 or messages[-2].get("role") != current.get("role"):
            return messages

        merged = dict(messages[-2])
        merged["content"] = self._merge_message_content(
            merged.get("content"),
            current.get("content"),
        )
        current_meta = current.get("_meta")
        if current.get("role") == "user" and isinstance(current_meta, dict):
            internal_meta = dict(merged.get("_meta") or {})
            internal_meta.update(cast(dict[str, Any], current_meta))
            merged["_meta"] = internal_meta
        return [*messages[:-2], merged]

    def build_transcript(
        self,
        transcript: TranscriptInput,
        *,
        channel: str | None = None,
        workspace: Path | None = None,
        include_persona: bool = True,
        include_memory: bool = True,
        has_cron: bool = True,
    ) -> list[dict[str, Any]]:
        """Build a model transcript while preserving the fresh-turn boundary."""
        root = workspace or self.workspace
        with self.skills.snapshot():
            with system_source_scope():
                system_prompt = self.build_system_prompt(
                    channel=channel,
                    session_summary=transcript.session_summary,
                    workspace=root,
                    include_persona=include_persona,
                    include_memory=include_memory,
                    has_cron=has_cron,
                )
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": system_prompt},
                *transcript.history,
            ]
            if transcript.current_message is None:
                return messages

            current = self.build_current_message(
                transcript.current_message,
                channel=channel,
                media=list(transcript.media) if transcript.media else None,
                current_role=transcript.current_role,
                runtime_context_blocks=transcript.runtime_context_blocks,
                include_memory=include_memory,
                has_cron=has_cron,
            )
            if transcript.input_metadata:
                current["_meta"] = {**current.get("_meta", {}), **transcript.input_metadata}
            messages.append(current)
            return messages

    def _excluded_skills(self, *, include_memory: bool, has_cron: bool) -> set[str]:
        memory_available = include_memory and (
            self.bot_memory is None
            or self.bot_memory.global_store is not None
            or self.bot_memory.local_store is not None
        )
        excluded: set[str] = set() if memory_available else set(self._MEMORY_SKILLS)
        if not has_cron:
            excluded.add("cron")
        return excluded

    def build_explicit_skill_context(
        self, text: str, *, include_memory: bool, has_cron: bool, channel: str | None = None,
    ) -> RuntimeContextBlock | None:
        if _BACKGROUND_SYSTEM_PROMPT.get() is not None:
            return None
        return self.skills.build_explicit_skill_runtime_context(
            text, exclude=self._excluded_skills(include_memory=include_memory, has_cron=has_cron),
            channel=channel,
        )

    def build_current_message(
        self,
        current_message: str,
        *,
        channel: str | None = None,
        media: list[str] | None = None,
        current_role: str = "user",
        runtime_context_blocks: Sequence[RuntimeContextBlock] | None = None,
        include_memory: bool = True,
        has_cron: bool = True,
    ) -> dict[str, Any]:
        """Build only the fresh turn message without merging it into history."""
        content = self.build_user_content(current_message, image_paths=media)
        blocks: list[RuntimeContextBlock] = []
        if current_role == "user":
            blocks.extend(runtime_context_blocks or ())
            skill_context = self.build_explicit_skill_context(
                current_message, include_memory=include_memory, has_cron=has_cron, channel=channel,
            )
            if skill_context is not None and skill_context not in blocks:
                blocks.append(skill_context)
        merged, runtime_context_meta = append_runtime_context(content, blocks)
        current: dict[str, Any] = {"role": current_role, "content": merged}
        if current_role == "user" and runtime_context_meta is not None:
            current["_meta"] = {
                RUNTIME_CONTEXT_MESSAGE_META: runtime_context_meta,
            }
        return current

    def build_user_content(
        self,
        text: str,
        image_paths: list[str] | None,
    ) -> str | list[dict[str, Any]]:
        """Build user message content from prefiltered image paths."""
        media_blocks: list[dict[str, Any]] = []
        for path in image_paths or ():
            p = Path(path)
            try:
                if not p.is_file():
                    continue
                raw = p.read_bytes()
            except OSError:
                continue
            mime = detect_image_mime(raw) or mimetypes.guess_type(path)[0]
            if not mime or not mime.startswith("image/"):
                continue
            b64 = base64.b64encode(raw).decode()
            media_blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            })

        if not media_blocks:
            return text
        if text:
            media_blocks.append({"type": "text", "text": text})
        return media_blocks
