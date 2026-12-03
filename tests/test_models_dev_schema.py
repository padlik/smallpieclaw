"""Tests for the narrow models.dev public catalog decoder and its immutable types."""

import json
from dataclasses import FrozenInstanceError, fields
from pathlib import Path
from typing import Any

import pytest

from models_dev_schema import ModelsDevDecodeError, PublicModelMetadata, ReasoningControls, TokenBudget, decode_catalog

FIXTURES = Path(__file__).parent / "fixtures" / "models_dev"


def _load(name: str) -> Any:
    """Return a parsed checked-in fixture document."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("document", [[], "catalog", None, 3])
def test_non_object_top_level_is_rejected(document: object) -> None:
    """A top level that is not a JSON object is a refresh failure."""
    with pytest.raises(ModelsDevDecodeError):
        decode_catalog(document)


def test_empty_top_level_is_rejected() -> None:
    """An empty catalog object is a refresh failure, not a removal of everything."""
    with pytest.raises(ModelsDevDecodeError):
        decode_catalog({})


def _model(provider_id: str, model_id: str, name: str = "public_snapshot_2026-12-01.json") -> PublicModelMetadata:
    """Decode a fixture and return one model's public metadata by exact keys."""
    return decode_catalog(_load(name)).providers[provider_id].models[model_id]


def test_positive_limits_are_decoded_separately() -> None:
    """Context and output limits are kept as given; an absent input limit stays unknown."""
    metadata = _model("ollama-cloud", "deepseek-v4.1-flash")

    assert (metadata.context_tokens, metadata.input_tokens, metadata.output_tokens) == (1048576, None, 384000)


@pytest.mark.parametrize("value", [0, -5, True, 12.5, "4096", None])
def test_invalid_limit_value_stays_unknown(value: object) -> None:
    """A limit that is not a positive integer is unknown, without inferred arithmetic."""
    document = {"p": {"models": {"m": {"limit": {"context": value, "output": 2048}}}}}

    metadata = decode_catalog(document).providers["p"].models["m"]

    assert (metadata.context_tokens, metadata.output_tokens) == (None, 2048)


def test_modality_lists_are_decoded_in_source_order() -> None:
    """Input and output modality lists are kept as immutable tuples."""
    metadata = _model("openai", "gpt-4o")

    assert (metadata.input_modalities, metadata.output_modalities) == (("text", "image", "pdf"), ("text",))


@pytest.mark.parametrize("value", ["text", ["text", 3], ["text", ""], ["text", "  "], {"text": True}])
def test_malformed_modality_list_stays_unknown(value: object) -> None:
    """A non-array or an array with a non-string/blank entry invalidates only that list."""
    document = {"p": {"models": {"m": {"modalities": {"input": value, "output": ["text"]}}}}}

    metadata = decode_catalog(document).providers["p"].models["m"]

    assert (metadata.input_modalities, metadata.output_modalities) == (None, ("text",))


def test_explicit_false_capabilities_are_preserved() -> None:
    """Explicit false tool, reasoning and temperature values stay false, not unknown."""
    document = {"p": {"models": {"m": {"tool_call": False, "reasoning": False, "temperature": False}}}}

    metadata = decode_catalog(document).providers["p"].models["m"]

    assert (metadata.tool_calling, metadata.reasoning, metadata.temperature) == (False, False, False)


@pytest.mark.parametrize("value", ["true", 1, 0, None, []])
def test_non_boolean_capability_stays_unknown(value: object) -> None:
    """A capability flag that is not a JSON boolean is unknown, never coerced."""
    document = {"p": {"models": {"m": {"tool_call": value, "reasoning": True}}}}

    metadata = decode_catalog(document).providers["p"].models["m"]

    assert (metadata.tool_calling, metadata.reasoning) == (None, True)


def test_absent_fields_are_unknown() -> None:
    """A model with no decoded fields is entirely unknown, never false."""
    metadata = decode_catalog({"p": {"models": {"m": {}}}}).providers["p"].models["m"]

    assert metadata == PublicModelMetadata()
    assert metadata.reasoning_controls is None


def test_empty_reasoning_options_advertise_no_controls() -> None:
    """An empty array is known to advertise no caller controls, unlike an absent field."""
    metadata = _model("edge-provider", "known-empty-controls", "synthetic_edge_cases.json")

    assert metadata.reasoning_controls == ReasoningControls()
    assert metadata.reasoning is None


@pytest.mark.parametrize("value", [None, {"type": "toggle"}, "toggle", 1])
def test_null_or_non_array_reasoning_options_are_unknown(value: object) -> None:
    """A null or non-array options field is unknown rather than an empty control set."""
    document = {"p": {"models": {"m": {"reasoning_options": value}}}}

    assert decode_catalog(document).providers["p"].models["m"].reasoning_controls is None


def test_toggle_option_is_advertised() -> None:
    """A ``toggle`` object advertises a boolean on/off control."""
    document = {"p": {"models": {"m": {"reasoning_options": [{"type": "toggle"}]}}}}

    assert decode_catalog(document).providers["p"].models["m"].reasoning_controls == ReasoningControls(toggle=True)


def test_effort_values_are_kept_exactly_beside_a_toggle() -> None:
    """Toggle and named effort objects are additive; named values stay exact and ordered."""
    metadata = _model("ollama-cloud", "deepseek-v4.1-flash")

    assert metadata.reasoning_controls == ReasoningControls(toggle=True, effort_values=("low", "high", "max"))


def test_sentinel_and_blank_effort_entries_are_not_named_choices() -> None:
    """null, "null", "default", non-string and blank entries are dropped; others stay untrimmed."""
    metadata = _model("edge-provider", "mixed-controls", "synthetic_edge_cases.json")

    assert metadata.reasoning_controls is not None
    assert metadata.reasoning_controls.effort_values == ("off", "max", "none", " High ")


@pytest.mark.parametrize(
    "option",
    [
        {"type": "effort", "values": "high"},
        {"type": "effort"},
        {"type": "effort", "values": None},
    ],
)
def test_effort_option_without_values_array_supplies_no_control(option: dict[str, object]) -> None:
    """An effort object requires a ``values`` array; otherwise only that option is ignored."""
    document = {"p": {"models": {"m": {"reasoning_options": [option, {"type": "toggle"}]}}}}

    assert decode_catalog(document).providers["p"].models["m"].reasoning_controls == ReasoningControls(toggle=True)


def test_unbounded_budget_is_advisory() -> None:
    """A ``budget_tokens`` object without bounds is kept as an unbounded advisory budget."""
    metadata = _model("evroc", "evroc/roc")

    assert metadata.reasoning_controls == ReasoningControls(budgets=(TokenBudget(),))


@pytest.mark.parametrize(
    ("option", "expected"),
    [
        ({"type": "budget_tokens", "min": 1024}, TokenBudget(min_tokens=1024)),
        ({"type": "budget_tokens", "max": 262144}, TokenBudget(max_tokens=262144)),
        ({"type": "budget_tokens", "min": -1, "max": 0}, TokenBudget(min_tokens=-1, max_tokens=0)),
        ({"type": "budget_tokens", "min": 128, "max": 32768}, TokenBudget(min_tokens=128, max_tokens=32768)),
        ({"type": "budget_tokens", "min": 0.5, "max": 0.5}, TokenBudget(min_tokens=0.5, max_tokens=0.5)),
    ],
)
def test_valid_budget_bounds_are_kept(option: dict[str, object], expected: TokenBudget) -> None:
    """Finite numeric bounds within the public contract are kept unchanged."""
    document = {"p": {"models": {"m": {"reasoning_options": [option]}}}}

    controls = decode_catalog(document).providers["p"].models["m"].reasoning_controls

    assert controls == ReasoningControls(budgets=(expected,))


@pytest.mark.parametrize(
    "bounds",
    [
        {"min": -2},
        {"max": -1},
        {"min": 4096, "max": 1024},
        {"min": True},
        {"max": False},
        {"min": "1024"},
        {"max": None},
        {"min": float("nan")},
        {"max": float("inf")},
    ],
)
def test_invalid_budget_bounds_discard_only_that_option(bounds: dict[str, object]) -> None:
    """An out-of-contract bound discards that budget while a sibling toggle survives."""
    option = {"type": "budget_tokens", **bounds}
    document = {"p": {"models": {"m": {"reasoning_options": [option, {"type": "toggle"}]}}}}

    controls = decode_catalog(document).providers["p"].models["m"].reasoning_controls

    assert controls == ReasoningControls(toggle=True)


@pytest.mark.parametrize(
    "option",
    [
        {"type": "toggle", "default": True},
        {"type": "effort", "values": ["ultra"], "default": "ultra"},
        {"type": "budget_tokens", "min": 1, "step": 1},
    ],
)
def test_known_option_with_undocumented_key_is_ignored(option: dict[str, object]) -> None:
    """A known option carrying an undocumented key supplies no control; siblings survive."""
    document = {"p": {"models": {"m": {"reasoning_options": [option, {"type": "effort", "values": ["low"]}]}}}}

    controls = decode_catalog(document).providers["p"].models["m"].reasoning_controls

    assert controls == ReasoningControls(effort_values=("low",))


@pytest.mark.parametrize("option", [{"type": "mystery", "values": ["ultra"]}, "toggle", None, 3, {"values": ["low"]}])
def test_unknown_or_non_object_option_is_ignored(option: object) -> None:
    """An unknown type or a non-object option is ignored without erasing a valid sibling."""
    document = {"p": {"models": {"m": {"reasoning_options": [option, {"type": "toggle"}]}}}}

    assert decode_catalog(document).providers["p"].models["m"].reasoning_controls == ReasoningControls(toggle=True)


def test_repeated_effort_values_are_deduplicated_in_source_order() -> None:
    """Named values across additive effort objects keep their first source position."""
    options = [{"type": "effort", "values": ["low", "high"]}, {"type": "effort", "values": ["high", "xhigh", "low"]}]
    document = {"p": {"models": {"m": {"reasoning_options": options}}}}

    controls = decode_catalog(document).providers["p"].models["m"].reasoning_controls

    assert controls == ReasoningControls(effort_values=("low", "high", "xhigh"))


def test_identical_budgets_are_deduplicated_in_source_order() -> None:
    """Identical budget objects collapse to one; distinct budgets stay additive in order."""
    options = [
        {"type": "budget_tokens", "max": 8192},
        {"type": "budget_tokens"},
        {"type": "budget_tokens", "max": 8192},
    ]
    document = {"p": {"models": {"m": {"reasoning_options": options}}}}

    controls = decode_catalog(document).providers["p"].models["m"].reasoning_controls

    assert controls == ReasoningControls(budgets=(TokenBudget(max_tokens=8192), TokenBudget()))


def test_malformed_sibling_options_keep_valid_controls_and_model_fields() -> None:
    """The mixed malformed fixture keeps its valid controls and unrelated valid fields."""
    metadata = _model("edge-provider", "malformed-siblings", "synthetic_edge_cases.json")

    assert metadata.reasoning_controls == ReasoningControls(toggle=True, effort_values=("low", "high", "xhigh"))
    assert (metadata.context_tokens, metadata.output_tokens, metadata.tool_calling) == (4096, None, None)


def test_controls_do_not_infer_reasoning_support() -> None:
    """Advertised controls never make an absent reasoning flag true."""
    metadata = _model("edge-provider", "mixed-controls", "synthetic_edge_cases.json")
    unknown = decode_catalog({"p": {"models": {"m": {"reasoning_options": [{"type": "toggle"}]}}}})

    assert metadata.reasoning is True
    assert unknown.providers["p"].models["m"].reasoning is None


def test_public_reasoning_false_suppresses_advertised_controls() -> None:
    """Explicit public reasoning=false leaves no caller controls."""
    metadata = _model("edge-provider", "reasoning-off-with-controls", "synthetic_edge_cases.json")

    assert (metadata.reasoning, metadata.reasoning_controls) == (False, ReasoningControls())


@pytest.mark.parametrize("entry", [None, [], "model", 5])
def test_non_object_model_entry_is_skipped_without_dropping_siblings(entry: object) -> None:
    """A malformed model entry is omitted while sibling models still decode."""
    document = {"p": {"models": {"bad": entry, "good": {"tool_call": True}}}}

    models = decode_catalog(document).providers["p"].models

    assert set(models) == {"good"}
    assert models["good"].tool_calling is True


@pytest.mark.parametrize("entry", [None, [], "provider", {"models": []}, {"models": None}, {"id": "bad"}])
def test_malformed_provider_entry_is_skipped_without_dropping_siblings(entry: object) -> None:
    """A provider without an object ``models`` table is omitted; other providers still decode."""
    document = {"bad": entry, "good": {"models": {"m": {}}}}

    assert set(decode_catalog(document).providers) == {"good"}


def test_catalog_without_any_decodable_provider_is_rejected() -> None:
    """A nonempty object whose providers are all malformed is a refresh failure."""
    with pytest.raises(ModelsDevDecodeError):
        decode_catalog({"a": None, "b": {"models": []}})


def test_provider_api_is_kept_as_public_endpoint_association() -> None:
    """A provider ``api`` string is retained for later endpoint association."""
    providers = decode_catalog(_load("public_snapshot_2026-12-01.json")).providers

    assert (providers["ollama-cloud"].api, providers["openai"].api) == ("https://ollama.com/v1", None)


@pytest.mark.parametrize("api", [None, 3, "", "   ", ["https://a.example/v1"]])
def test_non_string_or_blank_provider_api_is_unknown(api: object) -> None:
    """A provider ``api`` that is not a non-blank string is unknown; its models still decode."""
    provider = decode_catalog({"p": {"api": api, "models": {"m": {}}}}).providers["p"]

    assert (provider.api, set(provider.models)) == (None, {"m"})


def test_same_model_key_is_decoded_per_exact_provider() -> None:
    """Identical model keys under different providers keep their own controls."""
    providers = decode_catalog(_load("public_snapshot_2026-12-01.json")).providers

    ollama = providers["ollama-cloud"].models["deepseek-v4.1-flash"].reasoning_controls
    cortecs = providers["cortecs"].models["deepseek-v4.1-flash"].reasoning_controls

    assert ollama == ReasoningControls(toggle=True, effort_values=("low", "high", "max"))
    assert cortecs == ReasoningControls(effort_values=("low", "medium", "high"))


def test_explicit_keys_identify_models_rather_than_id_fields() -> None:
    """Provider and model mapping keys are the identities; ``id``/``name`` fields are ignored."""
    document = {"key-p": {"id": "other-p", "models": {"key-m": {"id": "other-m", "name": "Other"}}}}

    providers = decode_catalog(document).providers

    assert (providers["key-p"].provider_id, set(providers["key-p"].models)) == ("key-p", {"key-m"})


def test_pricing_body_and_header_data_are_not_retained() -> None:
    """Pricing, env names, request bodies/headers and unknown fields leave no trace."""
    marker = "sk-public-fixture-marker"
    document = {
        "p": {
            "env": [marker],
            "npm": marker,
            "headers": {"Authorization": marker},
            "models": {
                "m": {
                    "cost": {"input": 3.0, "note": marker},
                    "provider": {"body": {"key": marker}, "headers": {"X-Key": marker}},
                    "canonical_model_id": marker,
                    "tool_call": True,
                }
            },
        }
    }

    catalog = decode_catalog(document)

    assert marker not in repr(catalog)
    assert {field.name for field in fields(PublicModelMetadata)} == {
        "context_tokens",
        "input_tokens",
        "output_tokens",
        "input_modalities",
        "output_modalities",
        "tool_calling",
        "reasoning",
        "temperature",
        "reasoning_controls",
    }


def test_decoded_catalog_is_immutable() -> None:
    """Decoded records are frozen and their provider/model mappings are read-only."""
    catalog = decode_catalog(_load("public_snapshot_2026-12-01.json"))
    provider = catalog.providers["evroc"]

    with pytest.raises(TypeError):
        catalog.providers["new"] = provider  # type: ignore[index]
    with pytest.raises(TypeError):
        provider.models["new"] = PublicModelMetadata()  # type: ignore[index]
    with pytest.raises(FrozenInstanceError):
        provider.models["evroc/roc"].reasoning = False  # type: ignore[misc]


def test_successful_replacement_snapshot_omits_removed_entries() -> None:
    """A later valid snapshot carries no removed model or option from an earlier one."""
    earlier = _load("public_snapshot_2026-12-01.json")
    later = _load("public_snapshot_2026-12-01.json")
    del later["cortecs"]
    later["ollama-cloud"]["models"]["deepseek-v4.1-flash"]["reasoning_options"] = [{"type": "toggle"}]

    decode_catalog(earlier)
    providers = decode_catalog(later).providers

    assert "cortecs" not in providers
    assert providers["ollama-cloud"].models["deepseek-v4.1-flash"].reasoning_controls == ReasoningControls(toggle=True)


def test_budget_bound_beyond_float_range_is_kept_as_a_finite_integer() -> None:
    """A very large JSON integer bound is finite and does not abort decoding."""
    document = {"p": {"models": {"m": {"reasoning_options": [{"type": "budget_tokens", "max": 10**400}]}}}}

    controls = decode_catalog(document).providers["p"].models["m"].reasoning_controls

    assert controls == ReasoningControls(budgets=(TokenBudget(max_tokens=10**400),))
