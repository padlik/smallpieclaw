"""Immutable value records shared by the provider model catalog."""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Callable, Literal, Mapping

import agent_logging
from model_effort import EffortIntent, EffortSaveResult, ModelEffortStore, NamedEffort, ToggleEffort
from models_dev_association import resolve_catalog_provider
from models_dev_schema import PublicModelMetadata, PublicProvider, ReasoningControls

if TYPE_CHECKING:
    from config_schema import ProviderConfig, ResolvedProviderConnection
    from model_discovery import ModelDiscovery, ProviderInventory
    from model_settings import ModelCache, ModelPreference
    from models_dev_cache import CachedSnapshot
    from models_dev_catalog import ModelsDevCatalog

_SHARED_METADATA_FIELDS = (
    "context_tokens",
    "input_tokens",
    "output_tokens",
    "tool_calling",
    "reasoning",
    "input_modalities",
    "output_modalities",
    "temperature",
    "reasoning_controls",
)
ProviderStatus = Literal["fresh", "stale"]
SelectionStatus = Literal["active", "no_selection", "saved_selection_unavailable"]
logger = logging.getLogger(__name__)


def _log_handled(msg: str, exc: BaseException, **fields: object) -> None:
    """Record a handled registry failure by cause class only (design D8).

    Registry causes may carry credential, path or provider detail, so the
    exception message is never logged.
    """
    agent_logging.log_failure(
        __name__, msg, agent_logging.classify_failure(exc, with_message=False), with_message=False, **fields
    )
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SECRETISH = re.compile(
    r"(?i)(?:\b(?:bearer|authorization|api[_ -]?key|secret|password|token)\b\s*[:= ]|"
    r"\bsk-[A-Za-z0-9_-]{8,}|\b(?:env|sec):[A-Za-z0-9_.-]+)"
)
# Codes raised by model discovery (ModelDiscoveryError.code) that refresh keeps
# as-is instead of collapsing into ``discovery_failed``.
_DISCOVERY_ERROR_CODES = frozenset(
    {
        "authentication_required",
        "clock_failed",
        "discovery_timeout",
        "duplicate_model",
        "incomplete_inventory",
        "invalid_connection",
        "invalid_endpoint",
        "invalid_inventory",
        "invalid_pagination",
        "invalid_response",
        "pagination_cycle",
        "pagination_limit",
        "provider_request_failed",
        "unsupported_adapter",
    }
)
_SAFE_ERROR_CODES = _DISCOVERY_ERROR_CODES | frozenset(
    {
        "connection_changed",
        "credential_resolution_failed",
        "discovery_failed",
        "incomplete_inventory",
        "invalid_connection",
        "invalid_inventory",
        "invalid_request",
        "malformed_selector",
        "model_not_found",
        "no_active_selection",
        "persistence_failed",
        "selection_changed",
        "settings_load_failed",
        "unknown_connection",
        "unsupported_effort",
    }
)
_ERROR_MESSAGES = {
    "malformed_selector": (
        "model selector must be '<connection>/<model>' with a non-empty connection and model"
    ),
    "unknown_connection": (
        "model selector names a connection that is not configured; the connection must match "
        "a [providers.<id>] entry exactly"
    ),
}
_SELECTOR_EVIDENCE_BOUND = 256
_CACHE_UNUSABLE_NOTICE = (
    "The model cache could not be read and is treated as empty; it is not rewritten at startup. "
    "Use /models to refresh it."
)
_SELECTION_INVALID_NOTICE = (
    "The saved model selection is invalid or unreadable; no model is active and none was chosen "
    "automatically. The file is left unchanged. Fix or delete it, or choose a model with /models."
)
_SELECTION_UNCONFIGURED_NOTICE = (
    "The saved model selection names a connection that is not configured; no model is active and "
    "none was chosen automatically. The file is left unchanged. Restore the connection in the "
    "configuration, or choose a model with /models."
)


def bounded_selector_evidence(raw: object, *, redact: Callable[[str], str] | None = None) -> str:
    """One bounded, redacted representation of a saved selector (task 12.22).

    ``inherit`` for absent, a classification label (never the contents) for
    blank and non-string values, and a length-bounded secret-redacted string
    for exact strings. The authoritative raw value stays in the document.
    """
    if raw is None:
        return "inherit"
    if not isinstance(raw, str):
        return "malformed (not a string)"
    if not raw.strip():
        return "blank"
    value = redact(raw) if redact is not None else raw
    if len(value) > _SELECTOR_EVIDENCE_BOUND:
        value = value[: _SELECTOR_EVIDENCE_BOUND - 3] + "..."
    return value


@dataclass(frozen=True)
class ModelMetadata:
    """Advisory model limits and display-only capabilities.

    Provider inventory records carry only the first six provider-reported
    fields (the only ones the inventory cache persists). The remaining
    fields are filled solely in effective records composed by
    :func:`effective_metadata` from the public models.dev catalog; ``None``
    is unknown throughout.
    """

    context_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    vision: bool | None = None
    tool_calling: bool | None = None
    reasoning: bool | None = None
    input_modalities: tuple[str, ...] | None = None
    output_modalities: tuple[str, ...] | None = None
    temperature: bool | None = None
    reasoning_controls: ReasoningControls | None = None


def effective_metadata(provider: ModelMetadata, public: PublicModelMetadata | None) -> ModelMetadata:
    """Compose immutable effective metadata; known provider values always win.

    Each unknown field takes the corresponding public value only (no limit
    arithmetic). Unknown vision derives from image membership of the
    effective input modalities (a known provider list wins over the public one). Provider ``reasoning=False`` suppresses public controls.
    Returns ``provider`` itself when there is no public entry.
    """
    if public is None:
        return provider

    filled = {
        name: getattr(public, name)
        for name in _SHARED_METADATA_FIELDS
        if getattr(provider, name) is None
    }
    # Resolve modality precedence first so derived vision never contradicts
    # the effective input list.
    input_modalities = filled.get("input_modalities", provider.input_modalities)
    if provider.vision is None and input_modalities is not None:
        filled["vision"] = "image" in input_modalities
    if provider.reasoning is False and filled.get("reasoning_controls") is not None:
        filled["reasoning_controls"] = ReasoningControls()
    return replace(provider, **filled)


DEFAULT_EFFORT_CHOICE = "default"
_ESCAPED_NAME_PREFIXES = ("toggle:", "level:")


def effort_choice_key(name: str) -> str:
    """Render a named effort; reserved-looking names are escaped as ``level:<name>``."""
    return f"level:{name}" if name.startswith(_ESCAPED_NAME_PREFIXES) else name


def effort_choices(adapter: str, metadata: ModelMetadata) -> Mapping[str, EffortIntent | None]:
    """Return the rendered choice map of currently encodable effort options.

    ``default`` (no key, ``None``) is always present. OpenAI offers the
    advertised named strings; Ollama the named strings plus ``toggle:on`` /
    ``toggle:off`` when a boolean toggle is advertised; other adapters, unknown
    or budget-only controls and ``reasoning=False`` offer default only. Lookups
    must be exact (never prefix stripping).
    """
    choices: dict[str, EffortIntent | None] = {DEFAULT_EFFORT_CHOICE: None}
    controls = metadata.reasoning_controls
    if controls is None or metadata.reasoning is False or adapter not in {"openai", "ollama"}:
        return MappingProxyType(choices)
    for name in controls.effort_values:
        choices[effort_choice_key(name)] = NamedEffort(name)
    if adapter == "ollama" and controls.toggle:
        choices["toggle:on"] = ToggleEffort(True)
        choices["toggle:off"] = ToggleEffort(False)
    return MappingProxyType(choices)


def _match(saved: EffortIntent | None, choices: Mapping[str, EffortIntent | None]) -> EffortIntent | None:
    """Return ``saved`` when it is exactly one current choice, else default (``None``)."""
    return saved if saved is not None and saved in choices.values() else None


@dataclass(frozen=True)
class ModelRecord:
    """One discovered model with canonical and exact upstream identity."""

    id: str
    provider_id: str
    upstream_id: str
    display_name: str
    metadata: ModelMetadata = field(default_factory=ModelMetadata)


@dataclass(frozen=True)
class ProviderState:
    """Persisted freshness and sanitized status for one provider connection."""

    provider_id: str
    adapter: str
    last_success_at: str | None
    status: ProviderStatus
    sanitized_last_error_code: str | None = None


@dataclass(frozen=True)
class CatalogDocument:
    """Versioned cached discovery catalog (the selection lives in the preference file)."""

    schema_version: int = 1
    revision: int = 0
    providers: tuple[ProviderState, ...] = ()
    models: tuple[ModelRecord, ...] = ()

    def __post_init__(self) -> None:
        """Copy nested record collections into immutable tuples."""
        object.__setattr__(self, "providers", tuple(self.providers))
        object.__setattr__(self, "models", tuple(self.models))


@dataclass(frozen=True)
class RunModel:
    """Admission-time model snapshot with a repr-hidden resolved connection."""

    model: ModelRecord
    connection: ResolvedProviderConnection = field(repr=False)
    catalog_revision: int
    selection_revision: int
    effort: EffortIntent | None = None  # admitted effective effort; None = default


@dataclass(frozen=True)
class EffortState:
    """Saved versus effective effort for one target, with its current choice map."""

    selector: str
    saved: EffortIntent | None
    effective: EffortIntent | None
    choices: Mapping[str, EffortIntent | None]
    #: Selection revision read under the same lock as ``choices``.
    selection_revision: int


@dataclass(frozen=True)
class ActiveModelDetails:
    """Read-only projection of the active selection for display surfaces.

    Read under one registry lock: the selector, its effective metadata and the
    effort a new run would be pinned with (``None`` is default).
    """

    selector: str
    metadata: ModelMetadata
    effective_effort: EffortIntent | None


@dataclass(frozen=True)
class CatalogView:
    """Sanitized immutable catalog state for authorized presentation surfaces."""

    revision: int
    remembered_model_id: str | None
    active_model_id: str | None
    selection_status: SelectionStatus
    providers: tuple[ProviderState, ...]
    models: tuple[ModelRecord, ...]
    pinned_model: ModelRecord | None = None
    selection_revision: int = 0


@dataclass(frozen=True)
class RefreshReport:
    """Safe summary of provider refresh outcomes and persistence durability.

    ``failures`` repeats each provider failure of ``error_codes`` with its
    safe facts (HTTP status, cause class) for structured logging.
    """

    refreshed_provider_ids: tuple[str, ...] = ()
    stale_provider_ids: tuple[str, ...] = ()
    discarded_provider_ids: tuple[str, ...] = ()
    error_codes: tuple[tuple[str, str], ...] = ()
    persisted: bool = True
    failures: tuple["RefreshFailure", ...] = ()


@dataclass(frozen=True)
class RefreshFailure:
    """One provider's refresh failure: code, HTTP status and cause class.

    ``code`` is the specific discovery code, or ``discovery_failed`` for a
    failure without one; ``cause`` is the exception class name (never its
    message), ``http_status`` the provider's status when it answered.
    """

    provider_id: str
    code: str
    http_status: int | None = None
    cause: str | None = None


def log_refresh_failures(report: RefreshReport, logger_name: str) -> None:
    """Log one warning per stale provider of *report* with its specific code (D8).

    Shared by startup discovery and ``/models`` refresh. ``error_type`` is the
    discovery code; a failure without one (``discovery_failed``) logs its
    exception class instead and keeps the generic code as ``code``. No
    exception message, body or URL is logged.
    """
    for failure in report.failures:
        if failure.provider_id not in report.stale_provider_ids:
            continue
        unclassified = failure.code == "discovery_failed" and failure.cause
        fields: dict[str, object] = {"provider": failure.provider_id}
        if failure.cause:
            fields["cause"] = failure.cause
        if unclassified:
            fields["code"] = failure.code
        agent_logging.log_failure(
            logger_name,
            "Model catalog refresh failed; keeping last-good entries as stale",
            agent_logging.FailureInfo(
                failure.cause if unclassified else failure.code, failure.http_status, "",
            ),
            with_message=False,
            **fields,
        )


class ModelRegistryError(ValueError):
    """A safe, categorized model selection or admission failure."""

    def __init__(self, code: str) -> None:
        """Expose a stable error code without selectors or secret details."""
        self.code = code if code in _SAFE_ERROR_CODES else "invalid_request"
        super().__init__(_ERROR_MESSAGES.get(self.code, f"model registry {self.code.replace('_', ' ')}"))


class ModelRegistry:
    """Own catalog inventory, persisted selection, refresh, and run admission."""

    def __init__(
        self,
        connections: Mapping[str, ProviderConfig],
        cache: ModelCache,
        discovery: ModelDiscovery,
        credential_resolver: Callable[[ProviderConfig], ResolvedProviderConnection],
        *,
        preference: ModelPreference,
        selector_redactor: Callable[[str], str] | None = None,
        public_catalog: ModelsDevCatalog | None = None,
        effort_store: ModelEffortStore | None = None,
    ) -> None:
        """Load the cache and preference and bind injected connection/discovery services.

        ``public_catalog`` optionally owns the independent public models.dev
        snapshot (already loaded from its own cache, no network); each
        ``refresh`` invocation fetches it once outside the registry lock.

        ``selector_redactor`` optionally redacts saved scheduled selector strings
        before they are bounded into a scheduled-selector warning.
        ``preference`` is the durable deliberate selection (ADR-0040) and the only
        selection source and sink; the cache never holds a selection. A
        corrupt preference leaves no remembered selection and its bytes are
        never rewritten except by a deliberate ``select``.

        ``effort_store`` optionally holds per-model effort intent; it is loaded
        once here (never written at load). Without it every pin uses default
        effort and ``set_effort`` fails ``persistence_failed``.
        """
        self._lock = threading.RLock()
        self._effort_store = effort_store
        if effort_store is not None:
            effort_store.load()
        self._selector_redactor = selector_redactor
        self._public_catalog = public_catalog
        self._cache = cache
        self._discovery = discovery
        self._credential_resolver = credential_resolver
        # Fixed for the process lifetime (ADR-0040): a read-only private copy;
        # connection edits take effect only when a restarted process rebuilds it.
        fixed = dict(connections)
        for provider_id, value in fixed.items():
            _validate_connection(provider_id, value)
        self._connections: Mapping[str, ProviderConfig] = MappingProxyType(fixed)
        self._refresh_generation = {key: 0 for key in self._connections}
        self._completed_generation: dict[str, int] = {}
        self._restore_called = False
        self._settings_error_code: str | None = None
        self._cache_notice: str | None = None
        self._selection_notice: str | None = None
        self._preference_status: str | None = None
        self._active_model_id: str | None = None
        self._selection_revision = 0
        document = CatalogDocument()
        try:
            loaded = cache.load()
        except (OSError, ValueError) as exc:
            self._settings_error_code = _safe_code(getattr(exc, "code", None), "settings_load_failed")
            _log_handled("Model catalog cache load failed", exc, code=self._settings_error_code)
        else:
            if getattr(loaded, "status", None) == "valid" and isinstance(getattr(loaded, "document", None), CatalogDocument):
                document = loaded.document
            elif getattr(loaded, "status", None) == "corrupt":
                self._cache_notice = _CACHE_UNUSABLE_NOTICE
            elif getattr(loaded, "status", None) != "missing":
                self._settings_error_code = "settings_load_failed"
        self._document = _filter_document_to_connections(document, self._connections)
        self._preference = preference
        saved = preference.load()
        self._preference_status = saved.status
        self._remembered_model_id = saved.model if saved.status == "valid" else None
        if saved.status == "corrupt":
            self._selection_notice = _SELECTION_INVALID_NOTICE
        elif saved.model is not None and saved.model.partition("/")[0] not in self._connections:
            self._selection_notice = _SELECTION_UNCONFIGURED_NOTICE
        self._models = {record.id: record for record in self._document.models}
        self._provider_states = {item.provider_id: item for item in self._document.providers}
        # The automatic choice is made from the cache as loaded (connection-filtered),
        # so a later refresh that replaces the catalog cannot change it.
        self._initial_automatic_choice: str | None = min(self._models) if self._models else None

    @property
    def cache_notice(self) -> str | None:
        """Bounded, content-free notice when the cache was unreadable at construction."""
        return self._cache_notice

    @property
    def selection_notice(self) -> str | None:
        """Bounded, content-free notice when the saved selection cannot be used.

        Set when the preference file is invalid/unreadable or names a connection
        that is not configured; never contains the saved text or a path.
        """
        return self._selection_notice

    @property
    def needs_first_start_discovery(self) -> bool:
        """Whether startup should run its single discovery pass (nothing is known).

        True only when no preference file exists (a corrupt or unreadable one
        counts as existing) and the connection-filtered cache loaded at
        construction had zero candidates (an unreadable cache counts as empty).
        """
        if self._preference_status != "missing":
            return False
        return self._remembered_model_id is None and self._initial_automatic_choice is None

    def public_snapshot(self) -> CachedSnapshot | None:
        """Return the current immutable public models.dev snapshot, if any (no I/O)."""
        if self._public_catalog is None:
            return None
        return self._public_catalog.snapshot()

    def view(self, pinned: RunModel | None = None) -> CatalogView:
        """Return immutable catalog data without connections or credentials."""
        with self._lock:
            # Honest selector: after a failed cache write the active choice can name
            # a candidate the (unsaved) discovery no longer lists.
            active_id = self._active_model_id
            remembered = self._remembered_model_id
            selection_status: SelectionStatus
            if active_id is not None:
                selection_status = "active"
            elif remembered is not None:
                selection_status = "saved_selection_unavailable"
            else:
                selection_status = "no_selection"
            providers = tuple(
                self._provider_states.get(
                    provider_id,
                    ProviderState(provider_id, _adapter(config), None, "stale"),
                )
                for provider_id, config in sorted(self._connections.items())
            )
            pinned_model = pinned.model if pinned is not None else None
            snapshot = self.public_snapshot()
            associations: dict[str, PublicProvider | None] = {}  # this view only
            return CatalogView(
                self._document.revision,
                remembered,
                active_id,
                selection_status,
                providers,
                tuple(
                    self._effective(self._models[key], snapshot, associations)
                    for key in sorted(self._models)
                ),
                pinned_model,
                self._selection_revision,
            )

    def _publish_document(self, document: CatalogDocument) -> None:
        """Publish a candidate and synchronize its indexed record views."""
        self._document = document
        self._models = {record.id: record for record in document.models}
        self._provider_states = {item.provider_id: item for item in document.providers}

    def select(self, canonical_id: str) -> CatalogView:
        """Persist a deliberate selection before making it active.

        Only the exact first-slash selector shape and a configured connection
        are validated (``malformed_selector`` / ``unknown_connection``); the
        cache is not a whitelist, so a candidate a later refresh removed still
        selects and no provider is contacted.
        """
        with self._lock:
            parse_selector(canonical_id, self._connections)
            # Durable before published: a failed write leaves prior bytes
            # and the prior active choice untouched.
            try:
                self._preference.write(canonical_id)
            except (OSError, ValueError) as exc:
                # ``ModelPreference.write`` validates before any I/O (any coded
                # ModelSettingsError other than ``write_failed`` is a bad selector);
                # everything else, including a code-less ValueError, is persistence.
                code = getattr(exc, "code", None)
                if isinstance(code, str) and code != "write_failed":
                    raise ModelRegistryError("malformed_selector") from None
                raise ModelRegistryError("persistence_failed") from None
            self._remembered_model_id = canonical_id
            self._active_model_id = canonical_id
            self._selection_revision += 1
            # A durable deliberate selection repairs a corrupt/unconfigured saved one.
            self._selection_notice = None
            self._preference_status = "valid"
            return self.view()

    def restore_selection(self) -> CatalogView:
        """Restore remembered selection once, only after the caller refreshes."""
        with self._lock:
            if self._restore_called:
                return self.view()
            self._restore_called = True
            remembered = self._remembered_model_id
            if self._selection_notice is not None:
                self._active_model_id = None  # actionable unset: never an automatic replacement
            elif remembered is not None:
                # Saved and configured: active as saved, independent of cache membership.
                self._active_model_id = remembered
            elif self._preference_status == "missing" and (self._initial_automatic_choice or self._models):
                # Deterministic in-memory choice (ordinal order); never saved. Taken from the
                # initially loaded cache; only an empty initial cache uses refreshed candidates.
                self._active_model_id = self._initial_automatic_choice or min(self._models)
            else:
                self._active_model_id = None
            return self.view()

    def admit(self, selector: str | None = None) -> RunModel:
        """Resolve one exact target and its credential once, without catalog membership.

        An explicit ``selector`` is split at its first ``/`` and resolved against
        the fixed connection map; it needs neither an active Main nor a cached
        candidate. ``None`` snapshots the active Main and fails with
        ``no_active_selection`` when none exists. Selectors are never trimmed,
        case-folded or aliased: a malformed shape fails ``malformed_selector``
        and an absent or padded connection ``unknown_connection``, both before
        any credential resolution or provider I/O. Credentials are resolved once
        outside the lock; no catalog, selection or Main recheck follows, so a
        concurrent refresh or ``select`` cannot invalidate the admitted target.
        """
        with self._lock:
            if selector is None:
                selector = self._active_model_id
                if selector is None:
                    raise ModelRegistryError("no_active_selection")
            model, config = self._route(selector)
            catalog_revision = self._document.revision
            selection_revision = self._selection_revision
            effort = self._effective_effort(model, config)
        return self._pin(model, config, catalog_revision, selection_revision, effort)

    def effort_state(self, selector: str) -> EffortState:
        """Return saved and effective effort plus the current rendered choices."""
        with self._lock:
            model, config = self._route(selector)
            choices = effort_choices(_adapter(config), model.metadata)
            saved = self._saved_effort(model.id)
            return EffortState(model.id, saved, _match(saved, choices), choices, self._selection_revision)

    def active_model_details(self) -> ActiveModelDetails | None:
        """Return the active selection's effective metadata and effort, or ``None``.

        One lock acquisition; never admits, resolves credentials, refreshes or
        writes. ``None`` when nothing is active or the active selector can no
        longer be routed (for example, its connection was removed).
        """
        with self._lock:
            active_id = self._active_model_id
            if active_id is None:
                return None
            try:
                model, config = self._route(active_id)
                effort = self._effective_effort(model, config)
            except ModelRegistryError:
                return None
            return ActiveModelDetails(model.id, model.metadata, effort)

    def set_effort(
        self, selector: str, choice: str, *, expected_selection_revision: int | None = None
    ) -> EffortSaveResult:
        """Validate and durably save one rendered choice atomically under the lock.

        The target and its current choices are rechecked and the choice is
        looked up exactly; ``default`` clears the saved key. A changed
        ``expected_selection_revision`` fails ``selection_changed``; an
        unadvertised choice ``unsupported_effort``; a failed write
        ``persistence_failed``. Effort saves never bump the selection revision.
        """
        with self._lock:
            # Bound (callback) saves must still target the current active Main.
            if expected_selection_revision is not None and (
                expected_selection_revision != self._selection_revision
                or self._active_model_id is None
                or selector != self._active_model_id
            ):
                raise ModelRegistryError("selection_changed")
            model, config = self._route(selector)
            choices = effort_choices(_adapter(config), model.metadata)
            if choice not in choices:
                raise ModelRegistryError("unsupported_effort")
            if self._effort_store is None:
                raise ModelRegistryError("persistence_failed")
            intent = choices[choice]
            try:
                if intent is None:
                    return self._effort_store.clear(model.id)
                return self._effort_store.set(model.id, intent)
            except (OSError, ValueError):
                raise ModelRegistryError("persistence_failed") from None

    def _saved_effort(self, canonical_id: str) -> EffortIntent | None:
        """Return saved intent for ``canonical_id`` (lock held; no I/O)."""
        if self._effort_store is None:
            return None
        return self._effort_store.preferences.get(canonical_id)

    def _effective_effort(self, model: ModelRecord, config: ProviderConfig) -> EffortIntent | None:
        """Saved intent if currently encodable for this target, else default (lock held)."""
        choices = effort_choices(_adapter(config), model.metadata)
        return _match(self._saved_effort(model.id), choices)

    def admit_scheduled(self, raw_selector: object = None) -> RunModel:
        """Pin a scheduled run to its saved selector exactly, or inherit Main.

        The saved value is inherited or exact, never substituted. ``None``
        snapshots the active Main once and fails with ``no_active_selection``
        when none exists. Any other value is routed exactly once and needs
        neither an active Main nor a cached candidate: a blank, whitespace-only
        or non-string value or any other malformed shape fails
        ``malformed_selector``, and an absent or padded connection
        ``unknown_connection``, before any credential resolution. A well-formed
        selector on a configured connection is used verbatim (the upstream
        id is never trimmed); a provider rejecting it is an ordinary run
        failure. Credentials are resolved once outside the lock and nothing is
        rechecked afterwards.
        """
        with self._lock:
            target = raw_selector
            if target is None:
                target = self._active_model_id
                if target is None:
                    raise ModelRegistryError("no_active_selection")
            model, config = self._route(target)
            catalog_revision = self._document.revision
            selection_revision = self._selection_revision
            effort = self._effective_effort(model, config)
        return self._pin(model, config, catalog_revision, selection_revision, effort)

    def _route(self, selector: object) -> tuple[ModelRecord, ProviderConfig]:
        """Resolve ``selector`` to its record and configured connection (lock held).

        A cached candidate supplies its provider-reported record; any other
        well-formed selector gets a minimal identity with unknown metadata.
        Either is then enriched from the current public snapshot by exact
        provider/model match. The cache is never consulted for permission
        and never written.
        """
        connection_id, upstream_id = parse_selector(selector, self._connections)
        canonical_id = f"{connection_id}/{upstream_id}"
        record = self._models.get(canonical_id)
        if record is None:
            record = ModelRecord(canonical_id, connection_id, upstream_id, upstream_id)
        return self._effective(record, self.public_snapshot()), self._connections[connection_id]

    def _effective(
        self,
        record: ModelRecord,
        snapshot: CachedSnapshot | None,
        associations: dict[str, PublicProvider | None] | None = None,
    ) -> ModelRecord:
        """Return ``record`` with effective metadata, never mutating the source record.

        The public entry is found only by exact association of the record's
        configured connection and its exact upstream id; without a match the
        source record itself is returned. ``associations`` memoizes each
        connection's resolved catalog provider for one operation over one
        ``snapshot`` only (never kept across operations).
        """
        config = self._connections.get(record.provider_id)
        if snapshot is None or config is None:
            return record
        if associations is None:
            associations = {}
        if record.provider_id not in associations:
            associations[record.provider_id] = resolve_catalog_provider(
                snapshot.catalog,
                _adapter(config),
                getattr(config, "base_url", None),
                getattr(config, "models_dev_provider", None),
            )
        provider = associations[record.provider_id]
        public = provider.models.get(record.upstream_id) if provider is not None else None
        if public is None:
            return record
        return replace(record, metadata=effective_metadata(record.metadata, public))

    def _pin(
        self,
        model: ModelRecord,
        config: ProviderConfig,
        catalog_revision: int,
        selection_revision: int,
        effort: EffortIntent | None = None,
    ) -> RunModel:
        """Resolve the connection credential once and return the immutable pin."""
        try:
            connection = self._credential_resolver(config)
        except Exception:
            raise ModelRegistryError("credential_resolution_failed") from None
        if not _resolved_connection_matches(model.provider_id, config, connection):
            raise ModelRegistryError("credential_resolution_failed")
        return RunModel(model, connection, catalog_revision, selection_revision, effort)

    def refresh(self) -> RefreshReport:
        """Fetch providers outside the lock and merge only validated current results.

        The public models.dev service, when injected, is fetched exactly once per
        invocation outside the registry lock, independently of provider
        outcomes; its failures (including any unexpected ordinary exception,
        logged with fixed text) are warning-only, keep the last good public
        snapshot and never enter the report.
        """
        if self._public_catalog is not None:
            try:
                self._public_catalog.refresh()
            except Exception as exc:  # advisory only: never abort provider refresh; BaseException propagates
                _log_handled("models.dev catalog refresh failed unexpectedly", exc)
        with self._lock:
            captures: list[tuple[str, ProviderConfig, int]] = []
            for provider_id, config in self._connections.items():
                generation = self._refresh_generation.get(provider_id, 0) + 1
                self._refresh_generation[provider_id] = generation
                captures.append((provider_id, config, generation))

        from model_discovery import ModelDiscoveryError  # noqa: PLC0415  (import cycle)

        outcomes: list[tuple[str, int, object | None, str | None]] = []
        failure_facts: dict[str, RefreshFailure] = {}
        for provider_id, config, generation in captures:
            try:
                connection = self._credential_resolver(config)
            except Exception as exc:
                _log_handled(
                    "Model credential resolution failed during refresh", exc, provider=provider_id
                )
                outcomes.append(
                    (provider_id, generation, None, "credential_resolution_failed")
                )
                continue
            if not _resolved_connection_matches(provider_id, config, connection):
                outcomes.append(
                    (provider_id, generation, None, "credential_resolution_failed")
                )
                continue
            try:
                inventory = self._discovery.fetch(connection)
                _validate_inventory(provider_id, _adapter(config), inventory)
                _reject_reflected_credential(connection, inventory)
                outcomes.append((provider_id, generation, inventory, None))
            except (OSError, ValueError, RuntimeError) as exc:
                code = _refresh_error_code(exc, ModelDiscoveryError)
                status = getattr(exc, "http_status", None) if code != "discovery_failed" else None
                failure_facts[provider_id] = RefreshFailure(
                    provider_id,
                    code,
                    status if isinstance(status, int) and not isinstance(status, bool) else None,
                    _cause_name(exc),
                )
                outcomes.append((provider_id, generation, None, code))
            except (AttributeError, TypeError, KeyError) as exc:
                _log_handled("Model inventory rejected", exc, provider=provider_id)
                outcomes.append((provider_id, generation, None, "invalid_inventory"))

        with self._lock:
            refreshed: list[str] = []
            stale: list[str] = []
            discarded: list[str] = []
            errors: list[tuple[str, str]] = []
            candidate_models = dict(self._models)
            candidate_states = dict(self._provider_states)
            for provider_id, generation, inventory, error in outcomes:
                # Concurrent refresh ordering only: a newer completed refresh
                # of the same fixed connection supersedes an older late result.
                if self._completed_generation.get(provider_id, 0) > generation:
                    discarded.append(provider_id)
                    continue
                self._completed_generation[provider_id] = generation
                config = self._connections[provider_id]
                if error is not None:
                    stale.append(provider_id)
                    errors.append((provider_id, error))
                    prior = candidate_states.get(provider_id)
                    candidate_states[provider_id] = ProviderState(
                        provider_id,
                        _adapter(config),
                        prior.last_success_at if prior is not None else None,
                        "stale",
                        error,
                    )
                    continue
                if inventory is None:
                    stale.append(provider_id)
                    errors.append((provider_id, "invalid_inventory"))
                    continue
                refreshed.append(provider_id)
                prior_models = {
                    model_id: record
                    for model_id, record in candidate_models.items()
                    if record.provider_id != provider_id
                }
                for model in inventory.models:
                    prior_models[model.id] = model
                candidate_models = prior_models
                candidate_states[provider_id] = ProviderState(
                    provider_id,
                    _adapter(config),
                    inventory.last_success_at,
                    "fresh",
                    None,
                )

            if refreshed or stale:
                candidate = replace(
                    self._document,
                    revision=self._document.revision + 1,
                    providers=tuple(candidate_states[key] for key in sorted(candidate_states)),
                    models=tuple(candidate_models[key] for key in sorted(candidate_models)),
                )
                try:
                    from model_settings import _validate_document

                    _validate_document(candidate)
                except (AttributeError, TypeError, ValueError) as exc:
                    _log_handled("Model catalog candidate rejected", exc)
                    self._settings_error_code = "invalid_inventory"
                    errors.append(("catalog", "invalid_inventory"))
                    persisted = False
                else:
                    # The cache is advisory and best-effort: a failed write is
                    # reported but never rolls back usable in-memory discovery,
                    # and never touches the preference or the active choice.
                    try:
                        self._cache.write(candidate)
                    except (OSError, ValueError) as exc:
                        _log_handled("Model catalog cache write failed", exc)
                        self._settings_error_code = "persistence_failed"
                        errors.append(("catalog", "persistence_failed"))
                        persisted = False
                    else:
                        self._settings_error_code = None
                        persisted = True
                    # Refresh never changes the selection or issued pins: an
                    # active choice missing from the new inventory stays as is
                    # and the view reports it truthfully.
                    self._publish_document(candidate)
            else:
                persisted = self._settings_error_code is None
            failures = tuple(
                failure_facts[provider_id]
                if provider_id in failure_facts and failure_facts[provider_id].code == code
                else RefreshFailure(provider_id, code)
                for provider_id, code in errors
            )
            return RefreshReport(
                tuple(refreshed), tuple(stale), tuple(discarded), tuple(errors), persisted,
                failures,
            )


def parse_selector(selector: object, connections: Mapping[str, object]) -> tuple[str, str]:
    """Split ``<connection>/<upstream>`` at the first slash against configured connections.

    The connection must equal a configured identifier exactly (no trimming or
    case folding); the upstream is every character after the first slash,
    preserved verbatim including slashes and whitespace. Raises
    ``malformed_selector`` for a non-string, a missing slash, or an empty part,
    and ``unknown_connection`` for a connection that is not configured.
    """
    if not isinstance(selector, str):
        raise ModelRegistryError("malformed_selector")
    connection_id, separator, upstream_id = selector.partition("/")
    if not separator or not connection_id or not upstream_id:
        raise ModelRegistryError("malformed_selector")
    if connection_id not in connections:
        raise ModelRegistryError("unknown_connection")
    return connection_id, upstream_id


def _reject_reflected_credential(connection: object, inventory: ProviderInventory) -> None:
    """Fail closed when provider-supplied text contains the resolved credential.

    Pattern heuristics cannot recognise an opaque credential, so the exact
    resolved value (any non-empty length) is compared with every string that
    would be published or persisted. The error is detail-free.
    """
    secret = getattr(connection, "api_key", None)
    if not isinstance(secret, str) or not secret:
        return
    texts = [inventory.provider_id, inventory.adapter, inventory.last_success_at]
    for record in inventory.models:
        texts.extend((record.id, record.provider_id, record.upstream_id, record.display_name))
    if any(secret in text for text in texts):
        raise ModelRegistryError("invalid_inventory")


def _validate_connection(provider_id: str, config: ProviderConfig) -> None:
    """Reject a structurally invalid connection entry with a detail-free error."""
    if not isinstance(provider_id, str) or not _SAFE_ID.fullmatch(provider_id):
        raise ModelRegistryError("invalid_connection")
    if getattr(config, "name", provider_id) != provider_id:
        raise ModelRegistryError("invalid_connection")
    _adapter(config)
    for attribute in ("api_key", "base_url", "request_timeout"):
        if not hasattr(config, attribute):
            raise ModelRegistryError("invalid_connection")


def _adapter(config: ProviderConfig) -> str:
    """Return a supported adapter name without exposing config values."""
    value = getattr(config, "type", None)
    if value not in {"openai", "anthropic", "google", "ollama"}:
        raise ModelRegistryError("invalid_connection")
    return value


def _resolved_connection_matches(
    provider_id: str, config: ProviderConfig, connection: object
) -> bool:
    """Ensure a resolved credential snapshot belongs to its configured route."""
    try:
        return (
            getattr(connection, "provider_id", None) == provider_id
            and getattr(connection, "adapter", None) == _adapter(config)
            and getattr(connection, "base_url", None) == getattr(config, "base_url", None)
            and getattr(connection, "request_timeout", None)
            == getattr(config, "request_timeout", None)
        )
    except Exception:
        return False


def _refresh_error_code(exc: BaseException, discovery_error: type) -> str:
    """Return the refresh code for a discovery-stage exception.

    A discovery error keeps its specific code; the registry's own inventory
    validation keeps ``incomplete_inventory``/``invalid_inventory``; every
    other failure is ``discovery_failed``.
    """
    code = getattr(exc, "code", None)
    if isinstance(exc, discovery_error) and code in _DISCOVERY_ERROR_CODES:
        return code
    if code in {"incomplete_inventory", "invalid_inventory"}:
        return code
    return "discovery_failed"


def _cause_name(exc: BaseException) -> str:
    """Return the discovery error's recorded cause, else the exception class name."""
    cause = getattr(exc, "cause", None)
    return cause if isinstance(cause, str) and cause else type(exc).__name__


def _safe_code(value: object, fallback: str) -> str:
    """Use only allowlisted error codes in registry state and reports."""
    if isinstance(value, str) and value in _SAFE_ERROR_CODES:
        return value
    return fallback


def _filter_document_to_connections(
    document: CatalogDocument, connections: Mapping[str, ProviderConfig]
) -> CatalogDocument:
    """Keep persisted inventory only for currently configured adapter identities."""
    valid_providers = {
        provider_id
        for provider_id, state in ((item.provider_id, item) for item in document.providers)
        if provider_id in connections and state.adapter == _adapter(connections[provider_id])
    }
    providers = tuple(item for item in document.providers if item.provider_id in valid_providers)
    models = tuple(item for item in document.models if item.provider_id in valid_providers)
    return replace(document, providers=providers, models=models)


def _validate_inventory(provider_id: str, adapter: str, inventory: ProviderInventory) -> None:
    """Validate complete provider inventory records before any merge occurs."""
    if (
        getattr(inventory, "provider_id", None) != provider_id
        or getattr(inventory, "adapter", None) != adapter
        or not isinstance(getattr(inventory, "models", None), tuple)
    ):
        raise ModelRegistryError("invalid_inventory")
    timestamp = getattr(inventory, "last_success_at", None)
    if not _valid_timestamp(timestamp):
        raise ModelRegistryError("invalid_inventory") from None
    model_ids: set[str] = set()
    for model in inventory.models:
        if not isinstance(model, ModelRecord) or model.provider_id != provider_id:
            raise ModelRegistryError("invalid_inventory")
        if (
            not _SAFE_ID.fullmatch(model.provider_id)
            or not _safe_catalog_text(model.upstream_id)
            or model.id != f"{provider_id}/{model.upstream_id}"
            or not _safe_catalog_text(model.id)
            or not _safe_catalog_text(model.display_name, presentation=True)
        ):
            raise ModelRegistryError("invalid_inventory")
        if model.id in model_ids:
            raise ModelRegistryError("invalid_inventory")
        model_ids.add(model.id)
        _validate_metadata(model.metadata)


def _validate_metadata(metadata: ModelMetadata) -> None:
    """Validate tri-state metadata types and positive limits."""
    if not isinstance(metadata, ModelMetadata):
        raise ModelRegistryError("invalid_inventory")
    for name in ("context_tokens", "input_tokens", "output_tokens"):
        value = getattr(metadata, name)
        if value is not None and (type(value) is not int or value <= 0):
            raise ModelRegistryError("invalid_inventory")
    for name in ("vision", "tool_calling", "reasoning"):
        value = getattr(metadata, name)
        if value is not None and type(value) is not bool:
            raise ModelRegistryError("invalid_inventory")


def _safe_catalog_text(value: object, *, presentation: bool = False) -> bool:
    """Reject unsafe strings before inventory can enter runtime catalog state."""
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    if "://" in value or value.lower().startswith(("www.", "env:", "sec:")) or _SECRETISH.search(value):
        return False
    if not presentation or not value.lstrip().startswith(("{", "[")):
        return True
    try:
        decoded, end = json.JSONDecoder().raw_decode(value.lstrip())
    except json.JSONDecodeError:
        return True
    except (RecursionError, ValueError):
        return False
    return not (isinstance(decoded, (dict, list)) and not value.lstrip()[end:].strip())


def _valid_timestamp(value: object) -> bool:
    """Validate an ISO timestamp without retaining parser error text."""
    if not isinstance(value, str) or not _safe_catalog_text(value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True
