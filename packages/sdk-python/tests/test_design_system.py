"""The design system is data plus a generator; these tests keep it that way.

Three failure modes this file is built to catch, all of which look fine on one screen and wrong on
another:

1. **A colour that exists twice.** Two views pick "almost" the same blue, both look intentional,
   and the product loses the one thing the mock-ups have (a single, consistent surface hierarchy).
   Rule enforced: no raw hex value outside the generated token dictionaries.
2. **A contrast that was eyeballed.** The order asks for WCAG AA. Rather than trust the palette,
   every declared foreground/background pair is computed here — for the dark *and* the light
   palette, because a light theme is where a dark-first design breaks.
3. **A token nobody generates.** A `StaticResource` that resolves to nothing renders an unstyled
   control, and WPF does not fail the build for it. Every referenced key is checked against the
   keys the app actually defines.

The generator itself is exercised too: `gen_theme.py` is imported and its output compared byte for
byte with what is committed, so "the XAML is generated" cannot turn into "the XAML was generated
once, in March".
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
TOKENS = REPO / "design" / "tokens" / "qril-connect.tokens.json"
STRINGS = REPO / "design" / "i18n" / "strings.json"
GENERATOR = REPO / "design" / "tools" / "gen_theme.py"
CONTROL_CENTER = REPO / "apps" / "control-center"
THEMES = CONTROL_CENTER / "QRIL.Connect.DesignSystem" / "Themes"

XAML_KEY = re.compile(r'x:Key="([^"]+)"')
RESOURCE_REF = re.compile(r"\{(?:Static|Dynamic)Resource\s+([A-Za-z0-9_.]+)\s*\}")
RAW_HEX = re.compile(r"#[0-9A-Fa-f]{3,8}\b")
XML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def _tokens() -> dict:
    return json.loads(TOKENS.read_text(encoding="utf-8"))


def _strings() -> dict:
    payload = json.loads(STRINGS.read_text(encoding="utf-8"))
    payload.pop("meta", None)
    return payload


def _generator():
    spec = importlib.util.spec_from_file_location("qcn_gen_theme", GENERATOR)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _luminance(colour: str) -> float:
    value = colour.strip().lstrip("#")
    assert len(value) == 6, colour
    channels = [int(value[index : index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    a, b = _luminance(first), _luminance(second)
    lighter, darker = max(a, b), min(a, b)
    return (lighter + 0.05) / (darker + 0.05)


def _xaml_files() -> list[pathlib.Path]:
    return sorted(CONTROL_CENTER.rglob("*.xaml"))


def _defined_keys() -> set[str]:
    keys: set[str] = set()
    for path in _xaml_files():
        keys.update(XAML_KEY.findall(path.read_text(encoding="utf-8")))
    return keys


# ── the token file ───────────────────────────────────────────────────────────


def test_both_palettes_are_complete_and_named_alike():
    themes = _tokens()["themes"]
    assert set(themes) == {"dark", "light"}
    assert set(themes["dark"]) == set(themes["light"]), (
        "a token missing in one palette is a colour that breaks there"
    )
    for theme, colours in themes.items():
        for token, value in colours.items():
            assert re.fullmatch(r"#[0-9A-F]{6}", value), f"{theme}/{token} = {value!r}"
            assert token.split(".")[0] in {"bg", "fg", "border", "accent", "ok", "warn", "bad",
                                           "unknown", "info", "data", "state"}, token


@pytest.mark.parametrize("pair", _tokens()["contrast_pairs"], ids=lambda pair: f"{pair['fg']}-on-{pair['bg']}")
def test_every_declared_pair_meets_its_floor(pair):
    themes = _tokens()["themes"]
    for theme, colours in themes.items():
        ratio = _contrast(colours[pair["fg"]], colours[pair["bg"]])
        assert ratio >= pair["min"], f"{theme}: {pair['fg']} on {pair['bg']} is {ratio:.2f}:1"


def test_the_floor_is_aa_and_not_aspirational():
    """4.5:1 for text, 3:1 for a focus ring. Anything lower would be a palette that only looks right."""
    pairs = _tokens()["contrast_pairs"]
    text = [pair for pair in pairs if pair["kind"] == "text"]
    ui = [pair for pair in pairs if pair["kind"] == "ui"]
    assert text and ui
    assert all(pair["min"] >= 4.5 for pair in text)
    assert all(pair["min"] >= 3.0 for pair in ui)


def test_every_status_family_has_a_tint_a_text_colour_and_a_word():
    """A status that is only a colour fails the order (§2) and a colour-blind reader."""
    colours = _tokens()["themes"]["dark"]
    strings = _strings()
    for family, word in (
        ("ok", "State.Success"),
        ("warn", "State.Warning"),
        ("bad", "State.Error"),
        ("unknown", "State.Unknown"),
    ):
        for part in (f"{family}.fg", f"{family}.bg", f"{family}.onTint"):
            assert part in colours, part
        assert word in strings, word
    # And a glyph for each, so the icon is not improvised per view.
    glyphs = _tokens()["glyphs"]
    for glyph in ("glyph.ok", "glyph.warn", "glyph.error", "glyph.unknown", "glyph.offline"):
        assert glyph in glyphs, glyph


# ── localisation ────────────────────────────────────────────────────────────


def test_every_string_has_both_languages():
    for key, entry in _strings().items():
        assert entry.get("en", "").strip(), f"{key} has no English text"
        assert entry.get("de", "").strip(), f"{key} has no German text"


def test_the_english_default_is_not_a_placeholder():
    """English is the shipped default; a German word in there means nobody read it."""
    suspicious = ("Wird geladen", "Nicht erreichbar", "Unbekannt", "Einstellungen")
    english = " ".join(entry["en"] for entry in _strings().values())
    for word in suspicious:
        assert word not in english, word


# ── generation is reproducible ──────────────────────────────────────────────


def test_the_committed_dictionaries_match_the_generator():
    module = _generator()
    outputs = module.build()
    assert len(outputs) == 5
    for path, expected in outputs.items():
        assert path.exists(), f"{path.relative_to(REPO)} was never generated"
        assert path.read_text(encoding="utf-8") == expected, (
            f"{path.relative_to(REPO)} differs from the generator output — run design/tools/gen_theme.py"
        )


def test_the_generator_output_is_stable():
    module = _generator()
    first = {path.name: text for path, text in module.build().items()}
    second = {path.name: text for path, text in module.build().items()}
    assert first == second, "two runs produced different bytes"


# ── the app's XAML ──────────────────────────────────────────────────────────


def test_no_view_carries_a_raw_colour():
    offenders = []
    for path in _xaml_files():
        if path.parent == THEMES and path.name.startswith("Tokens."):
            continue  # the token dictionaries *are* the colours; that is their whole job
        text = XML_COMMENT.sub("", path.read_text(encoding="utf-8"))
        for match in RAW_HEX.findall(text):
            offenders.append(f"{path.relative_to(REPO)}: {match}")
    assert offenders == [], offenders


def test_every_referenced_resource_key_exists():
    """WPF renders an unresolved StaticResource as an unstyled control, not as a build error."""
    defined = _defined_keys()
    missing: list[str] = []
    for path in _xaml_files():
        text = XML_COMMENT.sub("", path.read_text(encoding="utf-8"))
        for key in RESOURCE_REF.findall(text):
            if key not in defined:
                missing.append(f"{path.relative_to(REPO)}: {key}")
    assert missing == [], missing


def test_every_navigation_label_string_exists():
    """The cockpit's navigation is data: a label key with no string renders as a key."""
    strings = _strings()
    label_keys = [key for key in strings if key.startswith("Nav.")]
    assert len(label_keys) >= 10, label_keys
    design = (REPO / "docs" / "ui" / "UI-00-AUDIT-IA.md").read_text(encoding="utf-8")
    for key in label_keys:
        assert strings[key]["en"] in design or key in {
            "Nav.Orders",
            "Nav.Quotes",
            "Nav.Qril",
            "Nav.Developer",
            "Nav.Health",
            "Nav.Settings",
        }, f"{key} labels a screen the audit does not have"
