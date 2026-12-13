"""App root component and entry point: read state, compose widgets.

``App`` owns all display state (UI snapshot, transcript, configs, composer
seed) via ``ft.use_state`` and wires the host's setters once after the first
render. It contains no business logic -- commands and refreshes live in
``DesktopHost``; this file only reads state and builds the widget tree.
"""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import flet as ft

from on_core import Engine

from .config import DESKTOP_CONFIG_NAME, load_desktop_config
from .host import DesktopHost
from .restore import load_restored
from .state.transcript import Transcript
from .ui.browser import (
    BrowserView,
    display_browser_host,
)
from .ui.composer import ComposerView
from .ui.settings import SettingsView
from .ui.sidebar import SidebarView
from .ui.status_bar import status_pill
from .ui.theme import (
    content_width_for,
    input_max_lines_for,
    normalize_accent,
    normalize_appearance,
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
    brightness, set_brightness = ft.use_state(host.page.platform_brightness)
    # (nonce, text): a new nonce remounts the composer input, which is how the
    # host clears or fills it without patching live (IME-sensitive) text.
    seed, set_seed = ft.use_state((0, ""))

    palette = ft.use_memo(
        lambda: resolve_palette(
            normalize_appearance(desktop.appearance),
            normalize_accent(desktop.accent),
            brightness,
        ),
        [desktop.appearance, desktop.accent, brightness],
    )
    content_width = ft.use_memo(
        lambda: content_width_for(
            ui.viewport_width, sidebar_open=ui.sidebar_open
        ),
        [ui.viewport_width, ui.sidebar_open],
    )
    input_lines = ft.use_memo(
        lambda: input_max_lines_for(ui.viewport_height),
        [ui.viewport_height],
    )

    def setup() -> None:
        host.bind_ui(
            set_ui=set_ui,
            set_transcript=set_transcript,
            set_desktop=set_desktop,
            set_core=set_core,
            set_seed=set_seed,
            set_brightness=set_brightness,
        )
        host.after_bind()

    ft.use_effect(setup, [])

    def register_input(field: ft.TextField) -> None:
        host.composer_input = field

    def launch(handler: Callable[[], Awaitable[None]]) -> None:
        host._launch(handler)

    def pick_workspace() -> None:
        host.page.run_task(host.pick_workspace)

    def new_chat(workspace: str | None = None) -> None:
        host.page.run_task(host.new_chat, workspace)

    page = ui.page
    if page == "settings":
        content = SettingsView(
            palette,
            content_width=content_width,
            core=core,
            desktop=desktop,
            shell_backend=ui.shell_backend,
            shell_mode_choices=host.engine.shell_mode_choices,
            compact_percent_max=host.engine.compact_percent_max,
            mcp_transport_choices=host.engine.mcp_transport_choices,
            on_appearance=host.save_appearance,
            on_chat_options=host.save_chat_options,
            on_save_context=host.save_context,
            on_save_shell=host.save_shell,
            connections=ui.connections,
            provider_presets=host.engine.provider_presets(),
            on_save_connection=host.save_connection,
            on_delete_connection=host.delete_connection,
            on_set_default_connection=host.set_default_connection,
            skills=ui.skills,
            user_skills_path=ui.user_skills_path,
            config_dir=ui.config_dir,
            on_open_config_folder=host.open_config_folder,
            any_busy=ui.any_busy,
            mcp_servers=ui.mcp_servers,
            mcp_config_path=ui.mcp_config_path,
            on_save_mcp_server=host.save_mcp_server,
            on_toggle_mcp_server=host.toggle_mcp_server,
            on_delete_mcp_server=host.delete_mcp_server,
            on_reload_mcp=host.reload_mcp,
        )
        title, subtitle = (
            "Settings",
            "Appearance, connection, runtime, skills, and MCP",
        )
    elif page == "browser":
        bsnap = ui.browser
        content = BrowserView(
            palette,
            snapshot=bsnap,
            content_width=content_width,
            on_install=host.install_browser,
            on_cancel_install=host.cancel_browser_install,
            on_launch=host.launch_browser,
            on_navigate=host.navigate_browser,
            on_back=host.browser_back,
            on_forward=host.browser_forward,
            on_reload=host.browser_reload,
            on_home=host.browser_home,
            on_new_tab=host.browser_new_tab,
            on_activate_tab=host.browser_activate_tab,
            on_close_tab=host.browser_close_tab,
            on_focus=host.browser_focus,
            on_close_browser=host.close_browser,
            on_clear_data=host.clear_browser_data,
            on_dismiss_message=host.dismiss_browser_message,
            on_open_profile_folder=host.open_browser_profile_folder,
            on_open_browsers_folder=host.open_browser_binaries_folder,
        )
        if bsnap.running:
            title = bsnap.current_title or "Chromium"
            subtitle = display_browser_host(bsnap.current_url)
        else:
            title = "Browser"
            subtitle = (
                f"Chromium {bsnap.chromium_version}"
                if bsnap.installed and bsnap.chromium_version
                else "Managed Chromium"
            )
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
            on_prompt=host.fill_composer,
            configured=ui.configured,
            on_connect=host.open_settings,
            busy=ui.busy,
        )
        title, subtitle = ui.title, ui.workspace_name

    macos_inset = sys.platform == "darwin" and not ui.window_fullscreen

    is_browser = page == "browser"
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
            show_back=page != "chat",
            on_back=host.close_page,
            sidebar_open=ui.sidebar_open,
            on_toggle_sidebar=host.toggle_sidebar,
            on_new_chat=lambda: new_chat(None),
            macos_inset=macos_inset,
            full_width=is_browser,
        ),
        ft.Container(content=content, expand=True),
        # Hidden, not unmounted: the composer draft survives a trip through
        # settings.
        ft.Container(
            content=ComposerView(
                palette,
                content_width=content_width,
                max_input_lines=input_lines,
                on_mention=host.insert_mention,
                status=(
                    status_pill(
                        palette,
                        usage=ui.usage,
                        activity=ui.activity,
                        shell_backend=ui.shell_backend,
                    )
                    if ui.configured
                    else None
                ),
                busy=ui.busy,
                configured=ui.configured,
                agent_names=ui.agent_names,
                agent_name=ui.agent_name,
                effort=ui.effort,
                effort_choices=host.engine.effort_choices,
                web_search_enabled=ui.web_search_enabled,
                seed_nonce=seed[0],
                seed_text=seed[1],
                on_send=lambda: launch(host.send_current),
                on_stop=host._cancel_current,
                on_agent=host.set_agent,
                on_effort=host.set_reasoning_effort,
                on_web_search=host.set_web_search,
                on_change=host.on_composer_change,
                register_input=register_input,
                connection_name=ui.connection_name,
                connections=ui.connections,
                on_connection=host.set_session_connection,
                workspace_name=ui.workspace_name,
                workspace_path=ui.workspace_path,
                workspaces=tuple(
                    (tab.workspace_name, tab.workspace_path)
                    for tab in ui.sessions
                ),
                is_draft=ui.is_draft,
                on_select_workspace=new_chat,
                on_open_workspace=pick_workspace,
            ),
            visible=page == "chat",
        ),
    ]
    root_controls: list[ft.Control] = [
        ft.Container(
            content=SidebarView(
                palette,
                version=host.engine.display_version,
                busy=ui.busy,
                settings_selected=page == "settings",
                browser_selected=page == "browser",
                sessions=ui.sessions,
                active_workspace_path=ui.workspace_path,
                on_new_chat=new_chat,
                on_workspace=pick_workspace,
                on_browser=host.open_browser,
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
            border=ft.Border.all(1, palette.border),
            border_radius=12,
            margin=ft.Margin.only(
                top=8,
                right=8,
                bottom=8,
                left=0 if ui.sidebar_open else 8,
            ),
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

    async def app_main(page: ft.Page) -> None:
        # Restore the last stable sessions on startup (and on a page
        # reconnect); the host opens a fresh conversation when nothing is
        # restorable. Restore policy lives in .restore, lifecycle in .host.
        engine = Engine()
        desktop_path = engine.config_dir / DESKTOP_CONFIG_NAME
        desktop_config = load_desktop_config(desktop_path)

        workspace = Path.cwd()
        if desktop_config.workspace:
            saved = Path(desktop_config.workspace).expanduser()
            if saved.is_dir():
                workspace = saved
        if workspace == Path("/") and not desktop_config.workspace:
            workspace = Path.home()

        restored, warnings = load_restored(engine, workspace)
        host = DesktopHost(
            page,
            engine,
            desktop_config,
            desktop_path,
            restored=restored,
            startup_warnings=warnings,
            fallback_workspace=workspace,
        )
        await host.mount()
        page.render(App, host=host)

    ft.run(app_main)


if __name__ == "__main__":
    main()
