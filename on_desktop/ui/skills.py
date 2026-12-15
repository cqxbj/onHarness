"""Skills settings panel: one card per discovered user/project skill."""

from __future__ import annotations

from collections.abc import Callable, Mapping

import flet as ft

from .theme import MONO_FONT, Palette, mono_style
from .widgets import action_button, empty_status


def _section_label(text: str, palette: Palette) -> ft.Text:
    return ft.Text(
        text.upper(),
        size=palette.fs(10.5),
        weight=ft.FontWeight.W_600,
        color=palette.text_tertiary,
        style=ft.TextStyle(letter_spacing=1.0),
    )


def _skill_card(skill: Mapping[str, object], palette: Palette) -> ft.Container:
    is_project = str(skill["scope"]) == "project"
    scope_color = palette.green if is_project else palette.accent
    scope_bg = (
        ft.Colors.with_opacity(0.11, palette.green)
        if is_project
        else palette.accent_soft
    )
    return ft.Container(
        content=ft.Row(
            [
                ft.Container(
                    width=34,
                    height=34,
                    bgcolor=scope_bg,
                    border_radius=8,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(
                        ft.Icons.AUTO_AWESOME_ROUNDED,
                        size=16.5,
                        color=scope_color,
                    ),
                ),
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text(
                                    str(skill["name"]),
                                    size=palette.fs(13.5),
                                    weight=ft.FontWeight.W_600,
                                    color=palette.text,
                                    style=ft.TextStyle(letter_spacing=-0.15),
                                ),
                                ft.Container(
                                    content=ft.Text(
                                        str(skill["scope"]),
                                        size=palette.fs(10.5),
                                        weight=ft.FontWeight.W_600,
                                        color=scope_color,
                                        style=ft.TextStyle(letter_spacing=0.15),
                                    ),
                                    bgcolor=scope_bg,
                                    border_radius=5,
                                    padding=ft.Padding.symmetric(
                                        horizontal=7, vertical=2
                                    ),
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Text(
                            str(skill["description"]),
                            size=palette.fs(12),
                            color=palette.text_secondary,
                            style=ft.TextStyle(height=1.48),
                            max_lines=4,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=5,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=13,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        bgcolor=(
            palette.surface if palette.is_dark else palette.surface_raised
        ),
        border_radius=10,
        padding=ft.Padding.all(15),
    )


def _skill_section(
    title: str,
    skills: list[Mapping[str, object]],
    palette: Palette,
    *,
    empty_text: str,
) -> list[ft.Control]:
    controls: list[ft.Control] = [
        _section_label(f"{title} · {len(skills)}", palette)
    ]
    if skills:
        controls.extend(_skill_card(skill, palette) for skill in skills)
    else:
        controls.append(
            ft.Container(
                content=ft.Text(
                    empty_text,
                    size=palette.fs(12),
                    color=palette.text_tertiary,
                ),
                bgcolor=(
                    palette.surface
                    if palette.is_dark
                    else palette.surface_raised
                ),
                border_radius=10,
                padding=ft.Padding.all(16),
            )
        )
    return controls


def SkillsPanel(
    palette: Palette,
    *,
    skills: tuple[Mapping[str, object], ...],
    user_skills_path: str,
    on_open_folder: Callable[[], None] | None = None,
    status: tuple[str, bool] = empty_status(),
) -> ft.Column:
    user_skills = [skill for skill in skills if skill["scope"] == "user"]
    project_skills = [skill for skill in skills if skill["scope"] == "project"]

    dir_row_controls: list[ft.Control] = [
        ft.Container(
            width=34,
            height=34,
            border_radius=8,
            bgcolor=palette.accent_soft,
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(
                ft.Icons.FOLDER_OPEN_ROUNDED,
                size=16,
                color=palette.accent,
            ),
        ),
        ft.Column(
            [
                ft.Text(
                    "User skills directory",
                    size=palette.fs(11),
                    weight=ft.FontWeight.W_600,
                    color=palette.text_tertiary,
                ),
                ft.Text(
                    user_skills_path or "~/.on-harness/skills",
                    size=palette.fs(11.5),
                    color=palette.text_secondary,
                    font_family=MONO_FONT,
                    style=mono_style(
                        palette,
                        size=11.5,
                        color=palette.text_secondary,
                    ),
                    selectable=True,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=2,
            tight=True,
            expand=True,
        ),
    ]
    if on_open_folder is not None:
        dir_row_controls.append(
            action_button(
                palette,
                "Open folder",
                icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                on_click=lambda _e: on_open_folder(),
            )
        )
    dir_card_controls: list[ft.Control] = [
        ft.Row(
            dir_row_controls,
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    ]
    status_text, status_error = status
    if status_text:
        dir_card_controls.append(
            ft.Text(
                status_text,
                size=palette.fs(11.5),
                weight=ft.FontWeight.W_500,
                color=palette.red if status_error else palette.green,
            )
        )

    intro: list[ft.Control] = [
        ft.Text(
            "Skills are reusable instruction packs the agent can load on demand.",
            size=palette.fs(13),
            color=palette.text_secondary,
        ),
        ft.Container(
            content=ft.Column(dir_card_controls, spacing=8, tight=True),
            bgcolor=(
                palette.surface if palette.is_dark else palette.surface_raised
            ),
            border_radius=10,
            padding=ft.Padding.all(15),
        ),
    ]
    body = [
        *intro,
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
        ft.Text(
            "Activate a skill from the composer with /skill/<name>.",
            size=palette.fs(11.5),
            font_family=MONO_FONT,
            style=mono_style(palette, size=11.5, color=palette.text_tertiary),
        )
    )
    return ft.Column(
        body,
        spacing=14,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )
