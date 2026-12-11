"""Dark and light: the same page, two token sets, and a computed contrast floor.

A light theme is where a dark-first design usually breaks: the accent stays bright and unreadable,
the "muted" text becomes grey mush, the status colours keep their dark-mode luminance. Rather than
eyeball it, the test parses the two palettes out of the stylesheet and computes WCAG contrast.
"""

from __future__ import annotations

import re

import pytest

from qril_connect.control_center import ui


def _block(style: str, pattern: str) -> dict[str, str]:
    """Parse a token block. The pattern has to end in a group holding the declarations."""
    match = re.search(pattern, style, flags=re.DOTALL)
    assert match, f"{pattern} not found in the stylesheet"
    return dict(re.findall(r"(--[a-z-]+)\s*:\s*([^;]+);", match.group(1)))


def _luminance(hex_colour: str) -> float:
    value = hex_colour.strip().lstrip("#")
    assert len(value) == 6, hex_colour
    channels = [int(value[index : index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    first, second = _luminance(a), _luminance(b)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.fixture(scope="module")
def palettes() -> tuple[dict[str, str], dict[str, str]]:
    dark = _block(ui.STYLE, r":root\s*\{(.*?)\}")
    light = _block(ui.STYLE, r"@media \(prefers-color-scheme: light\)\s*\{\s*:root\s*\{(.*?)\}\s*\}")
    return dark, light


def test_both_schemes_are_declared(palettes):
    dark, light = palettes
    assert ui.STYLE.count("prefers-color-scheme: light") == 1
    assert "color-scheme: dark light" in ui.STYLE
    assert set(dark) == set(light), "a token missing in one scheme is a colour that breaks there"


@pytest.mark.parametrize("token", ["--fg", "--muted", "--ok", "--warn", "--bad", "--accent"])
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_every_foreground_meets_the_contrast_floor(palettes, scheme, token):
    dark, light = palettes
    palette = dark if scheme == "dark" else light
    ratio = _contrast(palette[token], palette["--bg"])
    assert ratio >= 4.5, f"{scheme} {token} on --bg is {ratio:.2f}:1"


def test_the_two_schemes_actually_differ(palettes):
    dark, light = palettes
    assert dark["--bg"] != light["--bg"]
    assert _luminance(light["--bg"]) > _luminance(dark["--bg"])


def test_the_page_announces_both_schemes():
    page = ui.limits_page("0.1.0.dev0")
    assert '<meta name="color-scheme" content="dark light">' in page
    assert "prefers-color-scheme: light" in page


def test_no_page_loads_anything_external():
    for page in (
        ui.limits_page("0.1.0.dev0"),
        ui.dataset_list([]),
    ):
        for forbidden in ("http://", "https://", "<script", "src="):
            assert forbidden not in page, forbidden
