"""Profile Docker Compose: the services at a glance. Values of environment variables are never shown here."""
from __future__ import annotations

import re
from typing import Any

_FILE_NAME = re.compile(r"^(?:docker-)?compose.*\.ya?ml$", re.I)
_SHOWN = {"image", "build", "ports", "expose", "volumes", "networks", "depends_on", "environment", "env_file",
          "profiles", "extends", "container_name"}
PAD = "  "


def matches(name: str, data: Any) -> bool:
    """By structure: top-level `services` whose entries are mappings. The file name alone is not enough,
    and without the name at least one service must have an image or a build."""
    if not isinstance(data, dict) or not isinstance(data.get("services"), dict) or not data["services"]:
        return False
    services = [service for service in data["services"].values() if isinstance(service, dict)]
    if not services:
        return False
    return bool(_FILE_NAME.match(name)) or any("image" in service or "build" in service for service in services)


def _names(value: Any) -> list[str]:
    """Names of a list or mapping, e.g. networks or depends_on."""
    if isinstance(value, dict):
        return [str(key) for key in value]
    if isinstance(value, list):
        return [str(item) for item in value if not isinstance(item, (dict, list))]
    return [str(value)] if value not in (None, "") else []


def _build(value: Any) -> str:
    if isinstance(value, dict):
        text = str(value.get("context", "."))
        extra = [f"{key}: {value[key]}" for key in ("dockerfile", "target") if value.get(key)]
        if value.get("args"):
            extra.append(f"args: {', '.join(_env_names(value['args']))}")
        return text + (f" ({'; '.join(extra)})" if extra else "")
    return str(value)


def _port(value: Any) -> str:
    if isinstance(value, dict):
        text = f"{value.get('published', '')}:{value.get('target', '')}".strip(":")
        if value.get("host_ip"):
            text = f"{value['host_ip']}:{text}"
        return text + (f"/{value['protocol']}" if value.get("protocol") else "")
    return str(value)


def _volume(value: Any) -> str:
    if isinstance(value, dict):
        text = f"{value.get('source', '')}:{value.get('target', '')}".strip(":")
        return text + (":ro" if value.get("read_only") else "") + (f" ({value['type']})" if value.get("type") else "")
    return str(value)


def _depends(value: Any) -> list[str]:
    if isinstance(value, dict):
        out = []
        for name, how in value.items():
            condition = how.get("condition") if isinstance(how, dict) else None
            out.append(f"{name} ({condition})" if condition else str(name))
        return out
    return _names(value)


def _env_names(value: Any) -> list[str]:
    """Only the names: `KEY=value` entries are cut at the equals sign."""
    if isinstance(value, dict):
        return [str(key) for key in value]
    if isinstance(value, list):
        return [str(item).split("=", 1)[0].strip() for item in value if not isinstance(item, (dict, list))]
    return []


def overview(data: dict) -> list[str]:
    services = data["services"]
    lines: list[str] = []
    for name, service in services.items():
        lines.append(str(name))
        if not isinstance(service, dict):
            lines.append(f"{PAD}(not an object)")
            continue
        if "image" in service:
            lines.append(f"{PAD}image: {service['image']}")
        if "build" in service:
            lines.append(f"{PAD}build: {_build(service['build'])}")
        for key, convert in (("ports", _port), ("expose", str), ("volumes", _volume)):
            if isinstance(service.get(key), list) and service[key]:
                lines.append(f"{PAD}{key}: {', '.join(convert(item) for item in service[key])}")
        if service.get("networks"):
            lines.append(f"{PAD}networks: {', '.join(_names(service['networks']))}")
        if service.get("depends_on"):
            lines.append(f"{PAD}depends_on: {', '.join(_depends(service['depends_on']))}")
        env = _env_names(service.get("environment"))
        if env:
            lines.append(f"{PAD}environment ({len(env)}, names only): {', '.join(env)}")
        if service.get("env_file"):
            lines.append(f"{PAD}env_file: {', '.join(_names(service['env_file']))}")
        for key in ("profiles", "container_name"):
            if service.get(key):
                lines.append(f"{PAD}{key}: {', '.join(_names(service[key]))}")
        if service.get("extends"):
            extends = service["extends"]
            lines.append(f"{PAD}extends: {extends.get('service', '?') if isinstance(extends, dict) else extends}")
        rest = [str(key) for key in service if key not in _SHOWN]
        if rest:
            lines.append(f"{PAD}also: {', '.join(rest)}")
    for key, title in (("volumes", "Volumes"), ("networks", "Networks"), ("secrets", "Secrets"), ("configs", "Configs")):
        if isinstance(data.get(key), dict) and data[key]:
            lines.append(f"{title}: {', '.join(str(name) for name in data[key])}")
    rest = [str(key) for key in data if key not in ("services", "volumes", "networks", "secrets", "configs")]
    if rest:
        lines.append(f"Other top-level keys: {', '.join(rest)}")
    lines.append("One service in detail (environment values redacted where they look like secrets): --path services.<name>")
    return lines


def kind(data: dict) -> str:
    count = len(data["services"])
    return f"profile Docker Compose, {count} {'service' if count == 1 else 'services'}"
