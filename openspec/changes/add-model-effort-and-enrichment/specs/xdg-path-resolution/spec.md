## ADDED Requirements

### Requirement: Public metadata and effort use independent managed paths

The pure frozen resolver SHALL expose `models_dev_cache_file` under cache_home and `model_effort_file` under config_home, with existing XDG overrides and no filesystem side effects. Callers SHALL NOT reconstruct paths; existing model paths and retired-file exclusion SHALL remain unchanged. Effort SHALL retain private-config/file-tool/jail protections. The public cache SHALL hold normalized public metadata only, never configured private URLs, credentials or references.

#### Scenario: New default leaves follow their respective roots
- **GIVEN** XDG variables are unset
- **WHEN** `xdg_paths("piclaw")` resolves paths
- **THEN** the new leaves are `~/.cache/piclaw/models-dev-cache.json` and `~/.config/piclaw/model-effort.toml`
- **AND** no files/directories are created and existing model paths are unchanged

#### Scenario: Custom roots remain independent
- **GIVEN** custom XDG config and cache roots
- **WHEN** paths are resolved
- **THEN** effort state follows only config_home and public metadata follows only cache_home
- **AND** neither exposes a retired combined-settings path

#### Scenario: Deliberate effort cannot be mutated through agent file tools
- **GIVEN** the effort preference exists under protected config_home
- **WHEN** file tools or a shell jail access their allowed workspace
- **THEN** the preference is not exposed or mounted for mutation
- **AND** authorized `/effort` remains the deliberate mutation route
