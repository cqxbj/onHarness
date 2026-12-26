"""App root component and entry point: read state, compose widgets.

``App`` owns all display state (UI snapshot, transcript, configs, composer
seed) via ``ft.use_state`` and wires the host's setters once after the first
render. It contains no business logic -- commands and refreshes live in
``DesktopHost``; this file only reads state and builds the widget tree.
"""

from __future__ import annotations

import sys
from pathlib import Path

import flet as ft

from on_core import Engine

from .config import DESKTOP_CONFIG_NAME, DesktopConfig, load_desktop_config
from .host import DesktopHost, configure_window
from .restore import load_restored
from .state.transcript import Transcript
from .ui.composer import _MemoComposerView
from .ui.settings import SettingsView
from .ui.sidebar import SidebarView
from .ui.theme import (
    content_width_for,
    input_max_lines_for,
    normalize_font_size,
    resolve_palette,
)
from .ui.topbar import TopBarView
from .ui.transcript_view import TranscriptView


@ft.component
def App(host: DesktopHost):
    ui, set_ui = ft.use_state(host.snapshot)
    transcript, set_transcript = ft.use_state(Transcript([]))
    desktop, set_desktop = ft.use_state(host.desktop_config)
    core, set_core = ft.use_state(host.core_config)
    # (nonce, text): a new nonce remounts the composer input, which is how the
    # host clears or fills it without patching live (IME-sensitive) text.
    seed, set_seed = ft.use_state((0, ""))
    checklist_expanded, set_checklist_expanded = ft.use_state(False)
    tasks_expanded, set_tasks_expanded = ft.use_state(False)

    def _toggle_checklist() -> None:
        set_tasks_expanded(False)
        set_checklist_expanded(lambda cur: not cur)

    def _toggle_tasks() -> None:
        set_checklist_expanded(False)
        set_tasks_expanded(lambda cur: not cur)

    toggle_checklist_expanded = ft.use_callback(_toggle_checklist, [])
    toggle_tasks_expanded = ft.use_callback(_toggle_tasks, [])

    def _reset_checklist_expanded() -> None:
        set_checklist_expanded(False)

    def _reset_tasks_expanded() -> None:
        set_tasks_expanded(False)

    ft.use_effect(
        _reset_checklist_expanded,
        [ui.active_session_id, bool(ui.checklist), ui.page != "chat"],
    )
    ft.use_effect(
        _reset_tasks_expanded,
        [ui.active_session_id, bool(ui.tasks), ui.page != "chat"],
    )

    palette = ft.use_memo(
        lambda: resolve_palette(font_size=normalize_font_size(desktop.font_size)),
        [desktop.font_size],
    )
    content_width = ft.use_memo(
        lambda: content_width_for(ui.viewport_width, sidebar_open=ui.sidebar_open),
        [ui.viewport_width, ui.sidebar_open],
    )
    input_lines = ft.use_memo(
        lambda: input_max_lines_for(ui.viewport_height),
        [ui.viewport_height],
    )
    workspaces = ft.use_memo(
        lambda: tuple((project.name, project.path) for project in ui.projects),
        [ui.projects],
    )

    def setup() -> None:
        host.bind_ui(
            set_ui=set_ui,
            set_transcript=set_transcript,
            set_desktop=set_desktop,
            set_core=set_core,
            set_seed=set_seed,
        )
        host.after_bind()

    ft.use_effect(setup, [])

    register_input = ft.use_callback(
        lambda field: setattr(host, "composer_input", field),
        [host],
    )
    pick_workspace = ft.use_callback(
        lambda: host.page.run_task(host.pick_workspace),
        [host],
    )
    new_chat = ft.use_callback(
        lambda workspace=None: host.page.run_task(host.new_chat, workspace),
        [host],
    )
    open_sandbox_settings = ft.use_callback(
        lambda: host.open_settings(panel="permissions"),
        [host],
    )
    page = ui.page
    if page == "settings":
        content = SettingsView(
            palette,
            content_width=content_width,
            initial_panel=ui.settings_panel,
            core=core,
            desktop=desktop,
            compact_at_percent_max=host.engine.compact_at_percent_max,
            context_window_max=host.engine.context_window_max,
            mcp_transport_choices=host.engine.mcp_transport_choices,
            on_appearance=host.save_appearance,
            on_chat_options=host.save_chat_options,
            on_save_context=host.save_context,
            connections=ui.connections,
            provider_presets=host.engine.provider_presets(),
            on_save_connection=host.save_connection,
            on_delete_connection=host.delete_connection,
            on_set_default_connection=host.set_default_connection,
            on_pick_default_model=host.open_default_model_picker,
            skills=ui.skills,
            user_skills_path=ui.user_skills_path,
            on_open_skills_folder=host.open_skills_folder,
            on_refresh_skills=host.refresh_skills,
            config_dir=ui.config_dir,
            on_open_config_folder=host.open_config_folder,
            memories=ui.memories,
            memory_projects=ui.memory_projects,
            on_save_memory=host.save_memory,
            on_delete_memory=host.delete_memory,
            on_refresh_memories=host.refresh_memories,
            capabilities=ui.capabilities,
            mcp_servers=ui.mcp_servers,
            mcp_config_path=ui.mcp_config_path,
            on_save_mcp_server=host.save_mcp_server,
            on_set_mcp_server_enabled=host.set_mcp_server_enabled,
            on_delete_mcp_server=host.delete_mcp_server,
            on_reload_mcp=host.reload_mcp,
            permissions=ui.permissions,
            sandbox=ui.sandbox,
            sandbox_enabled=ui.sandbox_enabled,
            on_sandbox=host.set_sandbox,
            on_install_sandbox=host.install_sandbox,
            on_save_permissions=host.save_permissions,
            on_reload_permissions=host.reload_permissions,
            on_preview_shell_permission=host.preview_shell_permission,
            on_validate_shell_permission_rule=(host.validate_shell_permission_rule),
        )
        title, subtitle = ("Settings", "")
    else:
        # Remount per conversation: the scroll view's own "user scrolled
        # away" state must not leak into the next session, which always opens
        # pinned to the bottom.
        content = TranscriptView(
            transcript.items,
            palette,
            key=f"transcript-{ui.active_session_id}",
            content_width=content_width,
            markdown=desktop.markdown,
            preview_chars=desktop.tool_result_preview_chars,
            workspace_name=ui.workspace_name,
            has_projects=bool(ui.projects),
            on_prompt=host.fill_composer,
            configured=(ui.configured or bool(ui.connections)),
            on_connect=host.open_settings,
            on_open_project=pick_workspace,
            on_create_project=host.open_new_project_dialog,
            busy=ui.busy,
            activity=ui.activity,
            checklist=ui.checklist,
            pending_inputs=ui.pending_inputs,
            checklist_expanded=checklist_expanded,
            on_close_checklist=lambda: set_checklist_expanded(False),
            tasks=ui.tasks,
            tasks_now=ui.tasks_now,
            tasks_expanded=tasks_expanded,
            on_close_tasks=lambda: set_tasks_expanded(False),
            show_work=desktop.show_work,
        )
        title, subtitle = ui.title, ui.workspace_name

    macos_inset = sys.platform == "darwin" and not ui.window_fullscreen

    is_chat = page == "chat"
    has_project = bool(ui.workspace_name)
    has_projects = bool(ui.projects)
    if is_chat:
        back_handler = lambda: new_chat(None)  # noqa: E731
        back_tooltip = "Back to new session"
    else:
        back_handler = host.close_page
        back_tooltip = "Back to conversation"
    # STRETCH on every column in the chain: without it a Column sizes to
    # its widest child and left-aligns, which pins the shared content column
    # to the sidebar edge instead of centering it in the main area.
    # Explicit list[ft.Control]: list is invariant, so an inferred
    # list[Container | Column] would not match the controls parameter.
    main_controls: list[ft.Control] = [
        TopBarView(
            palette,
            content_width=content_width,
            title=title,
            subtitle=subtitle,
            show_back=(not is_chat) or (has_project and not ui.is_draft),
            on_back=back_handler,
            back_tooltip=back_tooltip,
            is_chat=is_chat,
            sidebar_open=ui.sidebar_open,
            on_toggle_sidebar=host.toggle_sidebar,
            on_open_settings=(None if page == "settings" else host.open_settings),
            on_new_session=lambda: new_chat(None),
            macos_inset=macos_inset,
        ),
        ft.Container(content=content, expand=True),
        # Hidden, not unmounted: the composer draft survives a trip through
        # settings.
        ft.Container(
            content=_MemoComposerView(
                palette,
                content_width=content_width,
                max_input_lines=input_lines,
                activity=ui.activity,
                usage=ui.usage,
                busy=ui.busy,
                configured=ui.configured,
                agent_names=ui.agent_names,
                agent_name=ui.agent_name,
                effort=ui.effort,
                effort_choices=host.engine.reasoning_effort_choices,
                web_search_enabled=ui.web_search_enabled,
                suggestions_open=ui.suggestions_open,
                seed_nonce=seed[0],
                seed_text=seed[1],
                on_send=host.submit_current,
                on_stop=host._cancel_current,
                on_agent=host.set_agent,
                on_effort=host.set_reasoning_effort,
                on_web_search=host.set_web_search,
                on_change=host.on_composer_change,
                register_input=register_input,
                connection_name=ui.connection_name,
                model_name=ui.model_name,
                context_window=ui.context_window,
                connections=ui.connections,
                on_open_model_picker=host.open_model_picker,
                workspace_name=ui.workspace_name,
                workspace_path=ui.workspace_path,
                workspaces=workspaces,
                is_draft=ui.is_draft,
                checklist=ui.checklist,
                checklist_expanded=checklist_expanded,
                on_toggle_checklist=toggle_checklist_expanded,
                tasks=ui.tasks,
                tasks_expanded=tasks_expanded,
                on_toggle_tasks=toggle_tasks_expanded,
                sandbox=ui.sandbox,
                sandbox_enabled=ui.sandbox_enabled,
                on_sandbox=host.set_sandbox,
                on_open_sandbox_settings=open_sandbox_settings,
                on_select_workspace=new_chat,
                on_open_workspace=pick_workspace,
                on_create_workspace=host.open_new_project_dialog,
            ),
            visible=(page == "chat" and (has_project or has_projects)),
        ),
    ]
    root_controls: list[ft.Control] = [
        ft.Container(
            content=SidebarView(
                palette,
                version=host.engine.version_label,
                settings_selected=page == "settings",
                projects=ui.projects,
                sessions=ui.sessions,
                active_workspace_path=ui.workspace_path,
                on_new_chat=new_chat,
                on_workspace=pick_workspace,
                on_create_project=host.open_new_project_dialog,
                on_remove_project=host.request_remove_project,
                on_reveal_project=host.open_project_folder,
                on_settings=host.open_settings,
                on_select_session=host.switch_session,
                on_close_session=host.request_close_session,
                on_toggle_sidebar=host.toggle_sidebar,
                macos_inset=macos_inset,
                framed=True,
            ),
            visible=ui.sidebar_open,
        ),
        ft.Container(
            expand=True,
            bgcolor=palette.bg,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=ft.Column(
                main_controls,
                expand=True,
                spacing=0,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        ),
    ]
    return ft.Container(
        bgcolor=palette.sidebar,
        expand=True,
        content=ft.Row(root_controls, expand=True, spacing=0),
    )


def main() -> None:
    """Launch the desktop app with the user-level config files."""
    boot_state: dict[int, tuple[Engine, Path, DesktopConfig]] = {}

    def _prepare_runtime() -> tuple[Engine, Path, DesktopConfig]:
        engine = Engine()
        desktop_path = Path(engine.config_dir) / DESKTOP_CONFIG_NAME
        desktop_config = load_desktop_config(desktop_path)
        return engine, desktop_path, desktop_config

    def before_main(page: ft.Page) -> None:
        engine, desktop_path, desktop_config = _prepare_runtime()
        configure_window(page, desktop_config)
        boot_state[id(page)] = (engine, desktop_path, desktop_config)

    async def app_main(page: ft.Page) -> None:
        # Restore the last stable sessions on startup (and on a page
        # reconnect); the host opens a fresh conversation when nothing is
        # restorable. Restore policy lives in .restore, lifecycle in .host.
        engine, desktop_path, desktop_config = boot_state.pop(id(page), None) or _prepare_runtime()

        # Only used by restore_sessions if a saved session's folder vanished;
        # launch never auto-opens or tracks a default project.
        fallback_workspace = Path.home()

        startup_warnings = list(await engine.start())
        restored, warnings = load_restored(engine, fallback_workspace)
        warnings = [*startup_warnings, *warnings]
        host = DesktopHost(
            page,
            engine,
            desktop_config,
            desktop_path,
            restored=restored,
            startup_warnings=warnings,
            fallback_workspace=fallback_workspace,
        )
        await host.mount()
        page.render(App, host=host)

    ft.run(app_main, before_main=before_main)


if __name__ == "__main__":
    main()
