"""Client profiles, environment resolution and token loading."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

DEFAULT_HIERARCHY_DIMENSIONS = {"product": "product", "store": "store"}


@dataclass(frozen=True)
class Client:
    name: str
    env: str
    base_url: str
    application_code: str
    verify_tls: bool = True
    timeline_type: str = "std"
    screen_name: str = "Overview"
    kpi_category_exclusions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    hierarchy_dimensions: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_HIERARCHY_DIMENSIONS)
    )


def _parse_hierarchy_dimensions(profile: dict[str, Any], name: str) -> dict[str, str]:
    raw = profile.get("hierarchy_dimensions")
    if raw is None:
        return dict(DEFAULT_HIERARCHY_DIMENSIONS)
    if not isinstance(raw, dict) or not all(
        isinstance(key, str) and key.strip() and isinstance(value, str) and value.strip()
        for key, value in raw.items()
    ):
        raise ValueError(
            f"Client profile '{name}' hierarchy_dimensions must map hierarchy names "
            "to filter dimension names"
        )
    merged = dict(DEFAULT_HIERARCHY_DIMENSIONS)
    merged.update({key.strip(): value.strip() for key, value in raw.items()})
    return merged


def _parse_kpi_category_exclusions(profile: dict[str, Any], name: str) -> dict[str, tuple[str, ...]]:
    raw = profile.get("kpi_category_exclusions") or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Client profile '{name}' kpi_category_exclusions must be an object")
    policy: dict[str, tuple[str, ...]] = {}
    for component, categories in raw.items():
        if not isinstance(categories, list) or not all(
            isinstance(category, str) for category in categories
        ):
            raise ValueError(
                f"Client profile '{name}' kpi_category_exclusions['{component}'] must be a list of strings"
            )
        policy[str(component).strip().lower()] = tuple(
            category.strip() for category in categories if category.strip()
        )
    return policy


def clients_dir() -> Path:
    override = os.getenv("CORTEXEYE_CLIENTS_DIR")
    if override:
        return Path(override)
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / "clients"
    if candidate.is_dir():
        return candidate
    return Path("clients")


def list_clients(directory: Path | None = None) -> list[str]:
    base = directory or clients_dir()
    if not base.is_dir():
        return []
    return sorted(
        folder.name
        for folder in base.iterdir()
        if folder.is_dir() and (folder / "profile.json").is_file()
    )


def _load_profile(name: str, directory: Path | None = None) -> dict[str, Any]:
    base = directory or clients_dir()
    path = base / name.lower() / "profile.json"
    if not path.is_file():
        known = ", ".join(list_clients(base)) or "(none)"
        raise ValueError(f"Unknown client '{name}'. Known clients: {known}")
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid client profile {path}: {exc}") from exc
    if not isinstance(profile, dict):
        raise ValueError(f"Client profile {path} must be a JSON object")
    return profile


def resolve_client(name: str = "cna", env: str = "prod") -> Client:
    load_dotenv()
    profile = _load_profile(name)
    hosts = profile.get("hosts")
    if not isinstance(hosts, dict) or not hosts:
        raise ValueError(f"Client profile for '{name}' is missing a hosts mapping")
    env_key = env.lower()
    base_url = hosts.get(env_key)
    if not isinstance(base_url, str) or not base_url:
        known = ", ".join(sorted(hosts))
        raise ValueError(f"Unknown env '{env}' for client '{name}'. Known envs: {known}")
    application_code = profile.get("application_code")
    if application_code is None or isinstance(application_code, bool):
        raise ValueError(f"Client profile for '{name}' is missing application_code")
    verify_default = bool(profile.get("verify_tls", True))
    verify_tls_env = os.getenv("CORTEXEYE_VERIFY_TLS")
    verify_tls = (
        verify_default
        if verify_tls_env is None
        else verify_tls_env.strip().lower() in {"1", "true", "yes", "on"}
    )
    return Client(
        name=name.lower(),
        env=env_key,
        base_url=base_url.rstrip("/"),
        application_code=str(application_code),
        verify_tls=verify_tls,
        timeline_type=str(profile.get("timeline_type") or "std"),
        screen_name=str(profile.get("screen_name") or "Overview"),
        kpi_category_exclusions=_parse_kpi_category_exclusions(profile, name),
        hierarchy_dimensions=_parse_hierarchy_dimensions(profile, name),
    )


def load_token(client: str, token_file: str | Path | None = None) -> str:
    load_dotenv()
    path = Path(token_file) if token_file else Path("auth") / f"{client}.token"
    if path.exists():
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise FileNotFoundError(f"Cannot read token file {path}: {exc.strerror or exc}") from exc
        if token:
            return token
    env_token = os.getenv("CORTEXEYE_TOKEN", "").strip()
    if env_token:
        return env_token
    raise FileNotFoundError(
        f"No token found. Provide --token-file ({path}) or set CORTEXEYE_TOKEN."
    )
