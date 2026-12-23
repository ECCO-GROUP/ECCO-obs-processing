from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from typing import ClassVar

from pydantic import Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

DEFAULT_CONFIG = Path("ecco-obs.toml")
CONFIG_ENV = "ECCO_OBS_CONFIG"


class Settings(BaseSettings):
    """Operator settings, from a TOML file with ECCO_OBS_* environment overrides.

    The limits are placeholders until shadow running (07) shows what a routine run looks like.
    """

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_prefix="ECCO_OBS_", extra="forbid", frozen=True
    )

    db_path: Path
    store_dir: Path
    plans_dir: Path
    cache_dir: Path = Path("cache")
    workers: int = Field(default=4, ge=1)
    task_timeout: timedelta = timedelta(hours=2)
    download_timeout: timedelta = timedelta(minutes=5)
    max_rebuilds: int = Field(default=500, ge=0)
    max_rebuild_share: float = Field(default=0.10, ge=0, le=1)
    max_withdrawal_share: float = Field(default=0.05, ge=0, le=1)
    max_failures: int = Field(default=5, ge=1)
    stop_min_tasks: int = Field(default=20, ge=1)
    stop_share: float = Field(default=0.5, gt=0, le=1)

    @property
    def lock_path(self) -> Path:
        """The run lock, beside the database."""
        return self.db_path.with_name(self.db_path.name + ".lock")

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Arguments, then the environment, then the TOML file."""
        return init_settings, env_settings, TomlConfigSettingsSource(settings_cls)


def load(path: Path | None = None) -> Settings:
    """Read settings from path, else $ECCO_OBS_CONFIG, else ./ecco-obs.toml."""
    if path is None:
        path = Path(os.environ.get(CONFIG_ENV, DEFAULT_CONFIG))
    if not path.is_file():
        raise FileNotFoundError(f"settings file {path} not found; see ecco-obs.example.toml")

    class FromFile(Settings):
        model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(toml_file=path)

    # Relative paths in the file are relative to the file, not to wherever cron starts us.
    loaded = FromFile()  # type: ignore[call-arg]  # required fields come from the TOML file
    base = path.parent
    return Settings.model_validate(
        loaded.model_dump()
        | {
            name: base / value
            for name in ("db_path", "store_dir", "plans_dir", "cache_dir")
            if not (value := getattr(loaded, name)).is_absolute()
        }
    )
