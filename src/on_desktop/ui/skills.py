"""Skills settings panel: discovered user/project skill packs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import flet as ft

from ..formatting import format_workspace
from .theme import (
    MONO_FONT,
    RADIUS_CARD,
    RADIUS_CONTROL,
    Palette,
    mono_style,
)
from .widgets import (
    card_surface,
    empty_status,
    icon_action_button,
    icon_tile,
    section_label,
    settings_header,
)


def _skill_row(
    skill: Any,
    palette: Palette,
) -> ft.Container:
    is_project = str(skill.scope or "user") == "project"
    return ft.Container(
        data=f"skill-card-{skill.name}",
        content=ft.Row(
            [
                icon_tile(
                    palette,
                    (ft.Icons.FOLDER_OUTLINED if is_project else ft.Icons.PERSON_OUTLINE),
                    size=28,
                ),
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text(
                                    str(skill.name),
                                    size=palette.fs(13),
                                    weight=ft.FontWeight.W_600,
                                    color=palette.text,
                                    style=ft.TextStyle(letter_spacing=-0.1),
                                ),
                                ft.Text(
                                    "Project" if is_project else "User",
                                    size=palette.fs(10.5),
                                    weight=ft.FontWeight.W_500,
                                    color=palette.text_secondary,
                                ),
                            ],
                            spacing=8,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Text(
                            str(skill.description),
                            size=palette.fs(12),
                            color=palette.text_secondary,
                            style=ft.TextStyle(height=1.45),
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=3,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        padding=ft.Padding.symmetric(horizontal=14, vertical=11),
    )


def _skill_section(
    title: str,
    skills: list[Any],
    palette: Palette,
    *,
    empty_text: str,
) -> list[ft.Control]:
    controls: list[ft.Control] = [section_label(f"{title} · {len(skills)}", palette)]
    if not skills:
        controls.append(
            ft.Container(
                content=ft.Row(
                    [
                        icon_tile(
                            palette,
                            ft.Icons.AUTO_AWESOME_OUTLINED,
                            size=28,
                        ),
                        ft.Text(
                            empty_text,
                            size=palette.fs(12),
                            color=palette.text_secondary,
                            style=ft.TextStyle(height=1.45),
                            expand=True,
                        ),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=card_surface(palette),
                border=ft.Border.all(1, palette.border),
                border_radius=RADIUS_CARD,
                padding=ft.Padding.all(14),
            )
        )
        return controls

    rows: list[ft.Control] = []
    for index, skill in enumerate(skills):
        if index:
            rows.append(
                ft.Container(
                    height=1,
                    bgcolor=palette.border,
                    margin=ft.Margin.only(left=52, right=14),
                )
            )
        rows.append(_skill_row(skill, palette))
    controls.append(
        ft.Container(
            content=ft.Column(rows, spacing=0, tight=True),
            bgcolor=card_surface(palette),
            border=ft.Border.all(1, palette.border),
            border_radius=RADIUS_CARD,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )
    )
    return controls


def SkillsPanel(
    palette: Palette,
    *,
    skills: tuple[Any, ...],
    user_skills_path: str,
    on_refresh: Callable[[], None] | None = None,
    on_open_folder: Callable[[], None] | None = None,
    status: tuple[str, bool] = empty_status(),
) -> ft.Column:
    user_skills = [skill for skill in skills if skill.scope == "user"]
    project_skills = [skill for skill in skills if skill.scope == "project"]

    actions: list[ft.Control] = []
    if on_refresh is not None:
        actions.append(
            icon_action_button(
                palette,
                ft.Icons.REFRESH_ROUNDED,
                tooltip="Refresh skills",
                data="Refresh skills",
                on_click=lambda _e: on_refresh(),
            )
        )
    if on_open_folder is not None:
        actions.append(
            icon_action_button(
                palette,
                ft.Icons.FOLDER_OPEN_ROUNDED,
                tooltip="Open skills folder",
                data="Open folder",
                on_click=lambda _e: on_open_folder(),
            )
        )

    status_text, status_error = status
    path_display = format_workspace(user_skills_path or "~/.on-harness/skills")
    body: list[ft.Control] = [
        settings_header(
            palette,
            icon=ft.Icons.EXTENSION_ROUNDED,
            title="Skills",
            meta=(f"{len(skills)} available" if skills else ""),
            description="Instruction packs loaded on demand.",
            actions=actions,
            notice=(
                (status_text, palette.red if status_error else palette.green)
                if status_text
                else None
            ),
            children=[
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.FOLDER_OUTLINED,
                                size=13.5,
                                color=palette.text_tertiary,
                            ),
                            ft.Text(
                                path_display,
                                size=palette.fs(11),
                                color=palette.text_tertiary,
                                font_family=MONO_FONT,
                                style=mono_style(
                                    palette,
                                    size=11,
                                    color=palette.text_tertiary,
                                ),
                                selectable=True,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                expand=True,
                            ),
                        ],
                        spacing=7,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=(palette.code_bg if palette.is_dark else palette.surface),
                    border_radius=RADIUS_CONTROL,
                    padding=ft.Padding.symmetric(horizontal=11, vertical=7),
                )
            ],
        ),
        *_skill_section(
            "User skills",
            user_skills,
            palette,
            empty_text=(
                "No user skills installed yet. Add a SKILL.md under the "
                "directory above, then start a new session."
            ),
        ),
    ]
    if project_skills:
        body.extend(
            _skill_section(
                "Project skills",
                project_skills,
                palette,
                empty_text="",
            )
        )
    body.append(
        ft.Row(
            [
                ft.Icon(
                    ft.Icons.TERMINAL_ROUNDED,
                    size=13,
                    color=palette.text_tertiary,
                ),
                ft.Text(
                    "Activate from the composer with /skill/<name>.",
                    size=palette.fs(11.5),
                    color=palette.text_tertiary,
                ),
            ],
            spacing=6,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    )
    return ft.Column(
        body,
        spacing=14,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
