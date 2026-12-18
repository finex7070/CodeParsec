"""Profile .NET project files: MSBuild projects (`.csproj`, `.props`, `.targets`) and `.slnx` solutions."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from .loaders import local_name

PAD = "  "
VALUE_MAX = 120
LIST_SHOWN = 5              # item lists up to this length are printed, longer ones counted
NAMES_SHOWN = 8
FRAMEWORK_PROPS = ("TargetFramework", "TargetFrameworks", "TargetFrameworkVersion", "TargetFrameworkIdentifier",
                   "TargetFrameworkProfile")
KEY_PROPS = ("OutputType", "RootNamespace", "AssemblyName", "LangVersion", "Nullable", "ImplicitUsings",
             "AllowUnsafeBlocks", "TreatWarningsAsErrors", "DefineConstants", "NoWarn", "Version", "PackageId",
             "GeneratePackageOnBuild", "IsPackable", "Platforms", "PlatformTarget", "RuntimeIdentifier",
             "RuntimeIdentifiers", "PublishAot", "SelfContained", "UseWPF", "UseWindowsForms", "OutputPath",
             "ManagePackageVersionsCentrally", "ProjectTypeGuids")
_KNOWN_ITEMS = ("PackageReference", "PackageVersion", "ProjectReference", "Reference")
_CONDITION_VALUE = re.compile(r"==\s*'([^']*)'")


def is_project(root: ET.Element) -> bool:
    """An MSBuild file: root `Project` with an SDK or with the usual children."""
    if local_name(root.tag) != "Project":
        return False
    if root.get("Sdk") or root.get("ToolsVersion"):
        return True
    return any(local_name(child.tag) in ("PropertyGroup", "ItemGroup", "Import", "Target", "Sdk", "ItemDefinitionGroup")
               for child in root if isinstance(child.tag, str))


def is_solution(root: ET.Element) -> bool:
    return local_name(root.tag) == "Solution"


def _condition(*elements: ET.Element) -> str:
    """Short form of the nearest condition: the compared value where there is one."""
    for element in elements:
        text = element.get("Condition")
        if text:
            match = _CONDITION_VALUE.search(text)
            short = match.group(1) if match else text.strip()
            return short if len(short) <= 40 else short[:39] + "…"
    return ""


def _groups(root: ET.Element, name: str) -> list[tuple[ET.Element, ET.Element | None]]:
    """Groups of that name with the enclosing conditional element (Choose/When), not those inside targets."""
    out: list[tuple[ET.Element, ET.Element | None]] = []
    stack: list[tuple[ET.Element, ET.Element | None]] = [(root, None)]
    while stack:
        element, outer = stack.pop()
        for child in reversed(list(element)):
            if not isinstance(child.tag, str):
                continue
            tag = local_name(child.tag)
            if tag == name:
                out.append((child, outer))
            elif tag in ("Choose", "When", "Otherwise"):
                stack.append((child, child if child.get("Condition") else outer))
    out.reverse()
    return out


def _cut(text: str, limit: int = VALUE_MAX) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[:limit - 1]}… ({len(text)} chars)"


def _listed(names: list[str], shown: int = NAMES_SHOWN) -> str:
    return ", ".join(names[:shown]) + (f", … +{len(names) - shown}" if len(names) > shown else "")


def _version(item: ET.Element) -> str:
    version = item.get("Version") or item.get("VersionOverride")
    if version is None:
        for child in item:
            if isinstance(child.tag, str) and local_name(child.tag) == "Version":
                version = (child.text or "").strip()
    return version or ""


def _folders(specs: list[str]) -> str:
    """Where the files of a long list lie: the most frequent folders (two levels) with counts."""
    counts: dict[str, int] = {}
    for spec in specs:
        parts = spec.replace("\\", "/").split("/")[:-1]
        folder = "/".join(parts[:2]) or "."
        counts[folder] = counts.get(folder, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: -item[1])
    text = ", ".join(f"{folder} ×{count}" for folder, count in ranked[:4])
    return text + (f", … +{len(ranked) - 4} folders" if len(ranked) > 4 else "")


def project(root: ET.Element) -> tuple[str, list[str]]:
    """Header text and overview lines of an MSBuild project."""
    sdks = [root.get("Sdk")] if root.get("Sdk") else []
    sdks += [child.get("Name") or "?" for child in root if isinstance(child.tag, str) and local_name(child.tag) == "Sdk"]
    sdks += [child.get("Sdk") or "" for child in root
             if isinstance(child.tag, str) and local_name(child.tag) == "Import" and child.get("Sdk")]
    sdks = list(dict.fromkeys(sdk for sdk in sdks if sdk))
    properties: dict[str, list[tuple[str, str]]] = {}
    for group, outer in _groups(root, "PropertyGroup"):
        for prop in group:
            if isinstance(prop.tag, str):
                scope = (prop, group) + ((outer,) if outer is not None else ())
                properties.setdefault(local_name(prop.tag), []).append(((prop.text or "").strip(), _condition(*scope)))
    items: dict[str, list[tuple[str, ET.Element, str]]] = {}
    for group, outer in _groups(root, "ItemGroup"):
        for item in group:
            if not isinstance(item.tag, str):
                continue
            spec = item.get("Include")
            if spec is None:
                spec = next((f"{verb}: {item.get(verb)}" for verb in ("Update", "Remove") if item.get(verb)), "?")
            scope = (item, group) + ((outer,) if outer is not None else ())
            items.setdefault(local_name(item.tag), []).append((spec, item, _condition(*scope)))
    old_style = not sdks
    kind = "profile .NET project, " + (f"SDK style ({', '.join(sdks)})" if sdks else "old style without SDK")

    def values(name: str) -> str:
        parts = []
        for value, condition in properties[name]:
            if name == "DefineConstants" and len(value) > VALUE_MAX:
                symbols = [symbol for symbol in value.split(";") if symbol.strip()]
                value = f"{len(symbols)} symbols, e.g. {_listed(symbols, 5)}"
            parts.append((f"[{condition}] " if condition else "") + _cut(value))
        return " | ".join(parts)

    lines: list[str] = []
    frameworks = [f"{name}={values(name)}" for name in FRAMEWORK_PROPS if name in properties]
    lines.append("Target framework: " + ("; ".join(frameworks) if frameworks else "not set in this file"))
    known = [name for name in KEY_PROPS if name in properties]
    if known:
        lines.append("Properties:")
        lines += [f"{PAD}{name}: {values(name)}" for name in known]
    rest = [name for name in properties if name not in KEY_PROPS and name not in FRAMEWORK_PROPS]
    if rest:
        lines.append(f"Other properties ({len(rest)}): {_listed(rest, 20)}")
    for name, title in (("PackageReference", "Packages"), ("PackageVersion", "Package versions (central)")):
        if name in items:
            lines.append(f"{title} ({len(items[name])}):")
            for spec, item, condition in items[name]:
                extra = [text for text in (f"[{condition}]" if condition else "",
                                           f"PrivateAssets={item.get('PrivateAssets')}" if item.get("PrivateAssets") else "") if text]
                lines.append(f"{PAD}{spec} {_version(item) or '(no version in this file)'}{' ' + ' '.join(extra) if extra else ''}")
    if "ProjectReference" in items:
        lines.append(f"Project references ({len(items['ProjectReference'])}):")
        lines += [f"{PAD}{spec}{f' [{condition}]' if condition else ''}" for spec, _, condition in items["ProjectReference"]]
    if "Reference" in items:
        refs = items["Reference"]
        hinted = sum(1 for _, item, _ in refs if any(isinstance(c.tag, str) and local_name(c.tag) == "HintPath" for c in item))
        names = [spec.split(",")[0] for spec, _, _ in refs]
        hint = f"; {hinted} with HintPath (DLL path)" if hinted else ""
        lines.append(f"Assembly references ({len(refs)}{hint}): {_listed(names)}")
    lists = [(name, entries) for name, entries in items.items() if name not in _KNOWN_ITEMS]
    if lists:
        lines.append("Other items:" if not old_style else "File lists and other items:")
        for name, entries in lists:
            specs = [spec for spec, _, _ in entries]
            if len(specs) <= LIST_SHOWN:
                lines.append(f"{PAD}{name} ×{len(specs)}: {', '.join(_cut(spec, 80) for spec in specs)}")
            else:
                lines.append(f"{PAD}{name} ×{len(specs)} in {_folders(specs)}")
    others: dict[str, list[str]] = {}
    for child in root:
        if isinstance(child.tag, str) and local_name(child.tag) not in ("PropertyGroup", "ItemGroup", "Choose", "Sdk"):
            label = child.get("Name") or child.get("Project") or child.get("TaskName") or ""
            others.setdefault(local_name(child.tag), []).append(label)
    for name, labels in others.items():
        named = [label for label in labels if label]
        lines.append(f"{name} ×{len(labels)}{': ' + _listed(named) if named else ''}")
    lines.append("Details via the general view: --path Project.ItemGroup, --find <text>, --raw-profile")
    return kind, lines


def solution(root: ET.Element) -> tuple[str, list[str]]:
    """Header text and overview lines of a `.slnx` solution: projects by folder."""
    folders: dict[str, list[ET.Element]] = {}
    files: list[str] = []
    stack: list[tuple[ET.Element, str]] = [(root, "")]
    while stack:
        element, folder = stack.pop()
        for child in reversed(list(element)):
            if not isinstance(child.tag, str):
                continue
            tag = local_name(child.tag)
            if tag == "Folder":
                name = child.get("Name") or "?"
                folders.setdefault(name, [])
                stack.append((child, name))
            elif tag == "Project":
                folders.setdefault(folder, []).insert(0, child)
            elif tag == "File":
                files.append(child.get("Path") or "?")
    files.reverse()
    count = sum(len(projects) for projects in folders.values())
    named = sum(1 for name in folders if name)
    kind = (f"profile .NET solution (slnx), {count} {'project' if count == 1 else 'projects'}"
            + (f" in {named} {'folder' if named == 1 else 'folders'}" if named else ""))
    lines: list[str] = []
    for name in sorted(folders, key=lambda text: (text == "", text)):
        projects = folders[name]
        lines.append(name or "(no folder)")
        if not projects:
            lines.append(f"{PAD}(no projects)")
        for item in projects:
            extra = [f"Type={item.get('Type')}"] if item.get("Type") else []
            depends = [dep.get("Project") or "?" for dep in item if isinstance(dep.tag, str) and local_name(dep.tag) == "BuildDependency"]
            if depends:
                extra.append("builds after " + ", ".join(depends))
            lines.append(f"{PAD}{item.get('Path') or '?'}{' (' + '; '.join(extra) + ')' if extra else ''}")
    if files:
        lines.append(f"Solution files ({len(files)}): {_listed(files)}")
    for element in root:
        if isinstance(element.tag, str) and local_name(element.tag) == "Configurations":
            for tag in ("BuildType", "Platform"):
                names = [child.get("Name") or "?" for child in element if isinstance(child.tag, str) and local_name(child.tag) == tag]
                if names:
                    lines.append(f"{tag}: {', '.join(names)}")
    return kind, lines
