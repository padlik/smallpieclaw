"""Effective (enriched) catalog metadata on every presentation surface (task 5.3).

`/models` (verbose and compact layouts), the MODEL CATALOG prompt section and
the compact summary appended to model-aware tool descriptions all render the
same effective `ModelMetadata` from real registry views; no pricing and no
per-field provenance. Only discovery and the public-catalog fetch are doubles.
"""

from __future__ import annotations

import html
from pathlib import Path

import pytest

from model_registry import CatalogView, ModelMetadata, ModelRecord, ModelRegistry, ProviderState
from models_dev_schema import PublicModelMetadata, ReasoningControls, TokenBudget
from prompt_builder import (
    MODEL_AWARE_TOOL_NAMES,
    format_model_catalog_section,
    format_model_catalog_summary,
)
from telegram_formatter import (
    _COMPACT_LEGEND,
    TELEGRAM_RENDERED_LIMIT,
    render_models_catalog,
)
from tests.test_model_catalog_prompt_view import _prompt, _tool_description
from tests.test_model_enrichment import Conn, Discovery, Inventory, _build, _catalog

TYPICAL_CONTROLS = ReasoningControls(
    toggle=True,
    effort_values=("low", "medium", "high"),
    budgets=(TokenBudget(1024, 32000),),
)
TYPICAL_PUBLIC = PublicModelMetadata(
    input_modalities=("text", "image"),
    output_modalities=("text",),
    temperature=True,
    reasoning_controls=TYPICAL_CONTROLS,
)
PROVIDER_SIX = ModelMetadata(128000, 128000, 16384, True, True, True)


def _provider_record(connection: str, upstream: str, metadata: ModelMetadata = PROVIDER_SIX) -> ModelRecord:
    """A provider-reported inventory record with a short human display name."""
    return ModelRecord(f"{connection}/{upstream}", connection, upstream, upstream.upper(), metadata)


def _normal_twenty(tmp_path: Path) -> ModelRegistry:
    """Twenty openai models, six provider facts each, typical public enrichment."""
    records = tuple(_provider_record("openai", f"gpt-model-{i:02d}") for i in range(20))
    public = {record.upstream_id: TYPICAL_PUBLIC for record in records}
    registry, _, _ = _build(tmp_path, (Conn("openai", "openai"),), records, _catalog({"openai": public}))
    assert registry.select("openai/gpt-model-00").active_model_id == "openai/gpt-model-00"
    return registry


# ---------------------------------------------------------------------------
# /models normal-20 visibility (measured before production, §4a/§7)
# ---------------------------------------------------------------------------


def test_normal_twenty_typically_enriched_models_are_all_shown_with_real_values(tmp_path: Path) -> None:
    """All 20 capped entries stay visible, with actual modality/control/budget values."""
    view = _normal_twenty(tmp_path).view()

    result = render_models_catalog(view)

    assert result.shown_model_ids == tuple(model.id for model in view.models)
    assert len(result.shown_model_ids) == 20
    assert len(result.text) <= TELEGRAM_RENDERED_LIMIT
    assert "more models available" not in result.text
    assert result.text.count("rc:toggle+'low'+'medium'+'high'+budget:1024-32000") == 20
    assert result.text.count("im:text,image om:text tp:y") == 20


# ---------------------------------------------------------------------------
# /models per-field rendering (pure formatter over sanitized records)
# ---------------------------------------------------------------------------


def _view_of(*metadata: ModelMetadata) -> CatalogView:
    """A sanitized one-provider view whose models carry the given effective metadata."""
    models = tuple(
        ModelRecord(f"p/m{i}", "p", f"m{i}", f"M{i}", meta) for i, meta in enumerate(metadata)
    )
    return CatalogView(1, None, None, "no_selection", (ProviderState("p", "openai", None, "fresh"),), models)


def _compact_text(*metadata: ModelMetadata) -> str:
    """Render enough copies to force the compact layout; return the text."""
    wide = tuple(metadata) + tuple(ModelMetadata(1, 1, 1, True, True, True) for _ in range(19 - len(metadata)))
    text = render_models_catalog(_view_of(*wide)).text
    assert _COMPACT_LEGEND in text, "fixture must force the compact layout"
    return text


def _controls(names: int, budgets: int) -> ModelMetadata:
    """Metadata whose controls advertise ``names`` effort values and ``budgets`` budgets."""
    return ModelMetadata(
        reasoning_controls=ReasoningControls(
            toggle=False,
            effort_values=tuple(f"e{i}" for i in range(names)),
            budgets=tuple(TokenBudget(i, None) for i in range(budgets)),
        )
    )


def test_verbose_named_and_budget_caps_report_honest_overflow() -> None:
    """Verbose shows 6 names then ``+N more (see /effort)``, 3 budgets then ``+N more``."""
    text = render_models_catalog(_view_of(_controls(8, 5))).text

    assert "named: " + ", ".join(f"<code>e{i}</code>" for i in range(6)) + ", +2 more (see /effort)" in text
    assert "<code>e6</code>" not in text
    assert "token budget: 0–unbounded, 1–unbounded, 2–unbounded, +2 more (advisory only)" in text


def test_compact_named_and_budget_caps_report_honest_overflow() -> None:
    """Compact shows 3 names then ``+Nmore`` and 2 actual budgets then ``,+Nmore``."""
    text = _compact_text(_controls(5, 3))

    assert "rc:'e0'+'e1'+'e2'+2more+budget:0-u,1-u,+1more" in text


def test_whole_catalog_wording_says_effective_metadata_advisory_only() -> None:
    """Header and legend describe effective advisory values; inventory stays provider-discovered."""
    text = _compact_text(ModelMetadata())

    assert "<b>Models</b> (effective metadata, advisory only)" in text
    assert "provider-reported" not in text
    assert "(provider-discovered)" in text
    assert _COMPACT_LEGEND.endswith("· effective metadata, advisory only</i>")
    assert "\n" not in _COMPACT_LEGEND


UNKNOWN_NEW = ModelMetadata()
EMPTY_NEW = ModelMetadata(
    input_modalities=(), output_modalities=(), temperature=False, reasoning_controls=ReasoningControls()
)
POPULATED_NEW = ModelMetadata(
    input_modalities=("text", "image"),
    output_modalities=("audio",),
    temperature=True,
    reasoning_controls=ReasoningControls(True, ("low",), (TokenBudget(-1, 8000),)),
)


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (
            UNKNOWN_NEW,
            [
                "  input_modalities: unknown",
                "  output_modalities: unknown",
                "  temperature_param: unknown",
                "  reasoning_controls: unknown",
            ],
        ),
        (
            EMPTY_NEW,
            [
                "  input_modalities: none advertised",
                "  output_modalities: none advertised",
                "  temperature_param: known-no",
                "  reasoning_controls: none advertised",
            ],
        ),
        (
            POPULATED_NEW,
            [
                "  input_modalities: text, image",
                "  output_modalities: audio",
                "  temperature_param: known-yes",
                "  reasoning_controls: toggle: yes; named: <code>low</code>; "
                "token budget: -1–8,000 (advisory only)",
            ],
        ),
    ],
)
def test_verbose_new_fields_keep_unknown_false_and_empty_distinct(
    metadata: ModelMetadata, expected: list[str]
) -> None:
    """Each new field renders unknown / known-none / populated in dataclass order."""
    text = render_models_catalog(_view_of(metadata)).text

    assert "\n".join(expected) in text


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (UNKNOWN_NEW, "im:? om:? tp:? rc:?"),
        (EMPTY_NEW, "im:none om:none tp:n rc:none"),
        (POPULATED_NEW, "im:text,image om:audio tp:y rc:toggle+'low'+budget:-1-8000"),
    ],
)
def test_compact_new_fields_keep_unknown_false_and_empty_distinct(metadata: ModelMetadata, expected: str) -> None:
    """Compact rows carry the same three states with the short keys."""
    assert expected in _compact_text(metadata)


def test_compact_known_controls_without_budget_omit_the_budget_segment() -> None:
    """A known object with no budgets has no ``budget:`` segment, unlike ``rc:?``."""
    metadata = ModelMetadata(reasoning_controls=ReasoningControls(True, (), ()))

    assert "rc:toggle\n" in _compact_text(metadata)


def test_compact_old_six_fields_keep_their_values_under_short_keys() -> None:
    """The six original values survive compaction unchanged under the legend-mapped keys."""
    text = _compact_text(ModelMetadata(128000, 64000, 8192, False, None, True))

    assert "ctx:128000 in:64000 out:8192 vis:n tool:? rsn:y" in text


@pytest.mark.parametrize("compact", [False, True])
def test_dynamic_strings_are_bounded_before_escaping(compact: bool) -> None:
    """A long modality/effort name is cut before escaping, never mid-entity."""
    long_value = "&" * 300
    metadata = ModelMetadata(
        input_modalities=(long_value,), reasoning_controls=ReasoningControls(False, (long_value,), ())
    )
    text = _compact_text(metadata) if compact else render_models_catalog(_view_of(metadata)).text

    escaped = html.unescape(text)
    assert long_value not in escaped
    bound = 24 if compact else 60
    assert "&" * (bound - 1) + "…" in escaped
    assert "&amp;" * (bound - 1) + "…" in text
    assert "&am…" not in text and "&a…" not in text and "&…" not in text


def test_presentation_has_no_pricing_or_per_field_source_labels(tmp_path: Path) -> None:
    """Neither layout nor prompt surfaces name prices or a per-field source."""
    view = _normal_twenty(tmp_path).view()
    texts = [
        render_models_catalog(view).text,
        render_models_catalog(_view_of(POPULATED_NEW)).text,
        format_model_catalog_section(view),
        format_model_catalog_summary(view),
    ]
    for text in texts:
        lowered = text.lower()
        for word in ("price", "cost", "$", "models.dev", "source:", "provenance"):
            assert word not in lowered


# ---------------------------------------------------------------------------
# Prompt section, tool summary, loader and tool descriptions (plain text)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (
            UNKNOWN_NEW,
            "input_modalities: unknown; output_modalities: unknown; temperature param unknown; "
            "reasoning controls: unknown",
        ),
        (
            EMPTY_NEW,
            "input_modalities: none advertised; output_modalities: none advertised; "
            "temperature param unsupported; reasoning controls: none advertised",
        ),
        (
            POPULATED_NEW,
            "input_modalities: text, image; output_modalities: audio; temperature param supported; "
            "reasoning controls: toggle yes; named 'low'; token budget -1-8,000 advisory only",
        ),
    ],
)
@pytest.mark.parametrize("surface", ["section", "summary"])
def test_plain_surfaces_render_the_same_three_states_without_markup(
    metadata: ModelMetadata, expected: str, surface: str
) -> None:
    """Prompt section and tool summary carry the four fields after the six, no HTML."""
    view = _view_of(metadata)
    text = format_model_catalog_section(view) if surface == "section" else format_model_catalog_summary(view)

    assert f"reasoning unknown; {expected}" in text
    assert "<code>" not in text and "<" not in text


def test_plain_controls_caps_report_honest_overflow() -> None:
    """Plain text uses the verbose caps: 6 named, 3 budgets, overflow counted."""
    text = format_model_catalog_section(_view_of(_controls(8, 5)))

    assert (
        "reasoning controls: toggle no; named 'e0', 'e1', 'e2', 'e3', 'e4', 'e5', +2 more; "
        "token budget 0-unbounded, 1-unbounded, 2-unbounded, +2 more advisory only"
    ) in text


def test_plain_dynamic_strings_stay_one_line() -> None:
    """Whitespace in provider strings is collapsed so each entry stays one line."""
    metadata = ModelMetadata(
        input_modalities=("te\nxt",), reasoning_controls=ReasoningControls(False, ("very\n\thigh",), ())
    )
    section = format_model_catalog_section(_view_of(metadata))

    assert "input_modalities: te xt;" in section
    assert "named 'very high'" in section
    assert len(format_model_catalog_summary(_view_of(metadata)).splitlines()) == 1


def test_plain_dynamic_strings_are_bounded() -> None:
    """One oversized provider string cannot flood the prompt or tool description."""
    long_value = "x" * 500
    metadata = ModelMetadata(input_modalities=(long_value,), reasoning_controls=ReasoningControls(False, (long_value,), ()))
    section = format_model_catalog_section(_view_of(metadata))

    assert long_value not in section
    assert "x" * 59 + "…" in section


def test_pin_keeps_admission_controls_while_current_view_shows_new_ones(tmp_path: Path) -> None:
    """A re-listed pin keeps its admitted effective fields; current metadata is shown apart."""
    discovery = Discovery()
    registry, _, _ = _build(
        tmp_path,
        (Conn("openai", "openai"),),
        (_provider_record("openai", "m"),),
        _catalog({"openai": {"m": TYPICAL_PUBLIC}}),
        discovery,
    )
    pinned = registry.admit("openai/m")
    relisted = _provider_record("openai", "m", ModelMetadata(reasoning=False))
    discovery.responses["openai"] = Inventory("openai", "openai", (relisted,))
    registry.refresh()
    view = registry.view(pinned)

    section = format_model_catalog_section(view, max_models=5)

    pin_line = next(line for line in section.splitlines() if line.startswith("- Pinned execution model"))
    current_line = next(line for line in section.splitlines() if line.startswith("  openai/m"))
    assert "named 'low', 'medium', 'high'; token budget 1,024-32,000 advisory only" in pin_line
    assert "admission time" in pin_line
    assert "reasoning controls: none advertised" in current_line
    assert "'low'" not in current_line


@pytest.mark.parametrize("kind", ["direct", "jinja", "legacy", "sub-agent"])
def test_every_prompt_builder_path_carries_the_enriched_fields(tmp_path: Path, kind: str) -> None:
    """Direct, Jinja, legacy-fallback and sub-agent prompts reuse the one shared section."""
    view = _normal_twenty(tmp_path).view()

    prompt = _prompt(kind, model_catalog_view=view)

    assert prompt.count(format_model_catalog_section(view)) == 1
    assert "token budget 1,024-32,000 advisory only" in prompt


@pytest.mark.parametrize("name", sorted(MODEL_AWARE_TOOL_NAMES))
@pytest.mark.parametrize("surface", ["native", "text"])
def test_model_aware_tool_descriptions_carry_the_enriched_fields(tmp_path: Path, surface: str, name: str) -> None:
    """spawn_agent/schedule descriptions append the same summary on both tool surfaces."""
    view = _normal_twenty(tmp_path).view()

    description = _tool_description(surface, name, view)

    assert format_model_catalog_summary(view) in description
    assert "input_modalities: text, image; output_modalities: text; temperature param supported" in description


# ---------------------------------------------------------------------------
# Fix round 1: dynamic-name identity (§4b) and whole-field modality bound (§3)
# ---------------------------------------------------------------------------


def _names(*values: str, toggle: bool = False) -> ModelMetadata:
    """Metadata advertising exactly these named effort values (no budgets)."""
    return ModelMetadata(reasoning_controls=ReasoningControls(toggle, tuple(values), ()))


def _compact_rc(metadata: ModelMetadata) -> str:
    """The first compact row's raw ``rc:`` token for ``metadata``."""
    row = next(line for line in _compact_text(metadata).splitlines() if "<code>p/m0</code>" in line)
    return row.split(" rc:", 1)[1]


def _plain_rc(metadata: ModelMetadata) -> str:
    """The plain reasoning-controls value for ``metadata`` in the prompt section."""
    line = next(line for line in format_model_catalog_section(_view_of(metadata)).splitlines() if "p/m0" in line)
    return line.split("reasoning controls: ", 1)[1]


@pytest.mark.parametrize(
    ("name", "structural"),
    [
        (_names("none"), ModelMetadata(reasoning_controls=ReasoningControls())),
        (_names("toggle"), _names(toggle=True)),
        (_names("budget:0-8000"), ModelMetadata(reasoning_controls=ReasoningControls(False, (), (TokenBudget(0, 8000),)))),
        (_names("?"), ModelMetadata()),
        (_names("a+b"), _names("a", "b")),
    ],
)
def test_advertised_names_never_collide_with_structural_markers(
    name: ModelMetadata, structural: ModelMetadata
) -> None:
    """A real name spelled like a marker or delimiter renders differently in compact and plain."""
    assert _compact_rc(name) != _compact_rc(structural)
    assert _plain_rc(name) != _plain_rc(structural)


def test_plain_toggle_only_differs_from_a_real_name_none() -> None:
    """``named none`` (no names) and a real advertised ``"none"`` stay distinct."""
    assert _plain_rc(_names(toggle=True)) == "toggle yes; named none"
    assert _plain_rc(_names("none", toggle=True)) == "toggle yes; named 'none'"


@pytest.mark.parametrize(
    ("value", "compact", "plain"),
    [
        ("none", "'none'", "'none'"),
        ("it's", "'it\\'s'", "'it\\'s'"),
        ("a\\b", "'a\\\\b'", "'a\\\\b'"),
        ("x+y", "'x+y'", "'x+y'"),
        ("<&>", "'&lt;&amp;&gt;'", "'<&>'"),
        ('say "hi"', "'say \"hi\"'", "'say \"hi\"'"),
    ],
)
def test_names_are_quoted_with_backslash_and_quote_escaped(value: str, compact: str, plain: str) -> None:
    """Bound, escape backslash then quote, wrap; compact escapes only ``&<>`` for HTML."""
    assert _compact_rc(_names(value)) == compact
    assert _plain_rc(_names(value)) == f"toggle no; named {plain}"


def test_plain_quoted_names_keep_the_one_line_contract() -> None:
    """Control characters/newlines in a name still collapse; the summary stays one line."""
    metadata = _names("a\nb\r\tc")
    assert _plain_rc(metadata) == "toggle no; named 'a b c'"
    assert len(format_model_catalog_summary(_view_of(metadata)).splitlines()) == 1


def test_compact_modalities_are_bounded_as_one_whole_field() -> None:
    """500 short items are joined first, then the whole value is cut to 24 chars."""
    many = tuple(f"m{i}" for i in range(500))
    row = next(
        line for line in _compact_text(ModelMetadata(input_modalities=many)).splitlines()
        if "<code>p/m0</code>" in line
    )
    value = row.split(" im:", 1)[1].split(" om:", 1)[0]
    assert value == ",".join(many)[:23] + "…"


def test_compact_modality_bound_escapes_after_cutting() -> None:
    """The whole-field cut happens on raw text, so escaping never splits an entity."""
    row = next(
        line for line in _compact_text(ModelMetadata(input_modalities=("&" * 10,) * 5)).splitlines()
        if "<code>p/m0</code>" in line
    )
    value = row.split(" im:", 1)[1].split(" om:", 1)[0]
    assert html.unescape(value) == ",".join(("&" * 10,) * 5)[:23] + "…"


def test_pathological_modalities_on_every_model_keep_all_twenty_visible() -> None:
    """Twenty models each advertising 500 items still all fit in one message."""
    many = tuple(f"m{i}" for i in range(500))
    view = _view_of(*(ModelMetadata(1, 1, 1, True, True, True, many, many) for _ in range(20)))

    result = render_models_catalog(view)

    assert len(result.shown_model_ids) == 20
    assert len(result.text) <= TELEGRAM_RENDERED_LIMIT


def test_compact_legend_describes_the_quoting_convention() -> None:
    """The legend states that quoted values are literal advertised names."""
    assert "'name'=literal advertised value" in _COMPACT_LEGEND
    assert "\n" not in _COMPACT_LEGEND


# ---------------------------------------------------------------------------
# improve-log-quality 8.2 — /models shows the specific stale code
# ---------------------------------------------------------------------------

def test_models_shows_provider_stale_with_specific_discovery_code(tmp_path: Path) -> None:
    from model_discovery import ModelDiscoveryError

    class _Unauthorized(Discovery):
        def fetch(self, connection):
            raise ModelDiscoveryError(
                "provider_request_failed", http_status=401, cause="HTTPStatusError",
            )

    records = (_provider_record("openai", "gpt-model-00"),)
    registry, _, _ = _build(
        tmp_path, (Conn("openai", "openai"),), records,
        _catalog({"openai": {"gpt-model-00": TYPICAL_PUBLIC}}), _Unauthorized(),
    )

    registry.refresh()
    text = render_models_catalog(registry.view()).text

    assert "openai: stale (provider_request_failed)" in text
    assert "discovery_failed" not in text
