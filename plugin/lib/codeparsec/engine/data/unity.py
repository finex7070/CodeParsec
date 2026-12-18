"""Profile Unity: scenes, prefabs and assets as a tree of GameObjects and components.

Works on the one file only, without any index: references inside the file become names, references
into other files stay shortened GUIDs. Scripts are named by `m_EditorClassIdentifier` where Unity
wrote it. Nested prefabs appear as instances with their overrides and are not opened.
"""
from __future__ import annotations

import re
from typing import Any

from .model import DataError, View
from .unity_yaml import Doc, parse_documents

OVERVIEW_DEPTHS = (3, 2, 1)         # tried in turn until the overview fits the budget
ASSET_DEPTHS = (None, 2, 1)         # the same for files without GameObjects; None = all fields
GROUP_MIN = 3                    # same-shaped siblings are folded from this many
DIFF_SAMPLE = 200                   # members of a group compared to say whether they differ
FIELD_DEPTH = 4
COMPONENT_LINES = 12                # field lines of a built-in component without a list of key fields
OVERRIDES_SHOWN = 40
FIND_LIMIT = 100
PAD = "  "

_GUID_QUERY = re.compile(r"[0-9a-f]{6,32}")
_HEX_BLOB = re.compile(r"[0-9a-fA-F]+")
_INDEX_AT = re.compile(r"\[(\d+)\](?=/|$)")

BUILTIN_GUIDS = {
    "0000000000000000e000000000000000": "unity_builtin_extra",
    "0000000000000000f000000000000000": "unity default resources",
}
BUILTIN_IDS = {     # a few well-known built-in resources
    "10202": "Cube", "10206": "Cylinder", "10207": "Sphere", "10208": "Capsule", "10209": "Plane", "10210": "Quad",
    "10303": "Default-Material", "10754": "Sprites-Default", "10102": "Arial",
}
# What a GUID reference points at, judged by the field that holds it.
REF_KINDS = {
    "m_Script": "Script", "m_SourcePrefab": "Prefab", "m_Mesh": "Mesh", "m_Materials": "Material",
    "m_Material": "Material", "m_SharedMaterial": "Material", "m_Sprite": "Sprite", "m_Texture": "Texture",
    "m_Controller": "AnimatorController", "m_Avatar": "Avatar", "m_audioClip": "AudioClip", "m_Shader": "Shader",
    "m_Font": "Font", "m_TerrainData": "TerrainData", "m_VideoClip": "VideoClip", "m_Animation": "AnimationClip",
}
NOISE_PREFIXES = ("m_LocalPosition.", "m_LocalRotation.", "m_LocalEulerAnglesHint.", "m_LocalScale.",
                  "m_AnchorMin.", "m_AnchorMax.", "m_AnchoredPosition.", "m_SizeDelta.", "m_Pivot.")
NOISE_EXACT = ("m_Name", "m_RootOrder")
SKIP_FIELDS = frozenset({"m_ObjectHideFlags", "m_CorrespondingSourceObject", "m_PrefabInstance", "m_PrefabAsset",
                         "m_GameObject", "m_EditorHideFlags", "m_Script", "m_EditorClassIdentifier", "serializedVersion"})
LIGHT_TYPES = {"0": "Spot", "1": "Directional", "2": "Point", "3": "Area(Rect)", "4": "Area(Disc)"}
KEY_FIELDS = {
    "MeshFilter": ["m_Mesh"],
    "MeshRenderer": ["m_Materials", "m_Enabled"],
    "SkinnedMeshRenderer": ["m_Mesh", "m_Materials", "m_Enabled"],
    "SpriteRenderer": ["m_Sprite", "m_Color", "m_SortingOrder"],
    "BoxCollider": ["m_IsTrigger", "m_Size", "m_Center"],
    "SphereCollider": ["m_IsTrigger", "m_Radius", "m_Center"],
    "CapsuleCollider": ["m_IsTrigger", "m_Radius", "m_Height", "m_Center"],
    "MeshCollider": ["m_IsTrigger", "m_Convex", "m_Mesh"],
    "BoxCollider2D": ["m_IsTrigger", "m_Size", "m_Offset"],
    "CircleCollider2D": ["m_IsTrigger", "m_Radius"],
    "Light": ["m_Type", "m_Color", "m_Intensity", "m_Range", "m_SpotAngle", "m_Shadows"],
    "Camera": ["orthographic", "field of view", "near clip plane", "far clip plane", "m_Depth", "m_CullingMask"],
    "Rigidbody": ["m_Mass", "m_UseGravity", "m_IsKinematic", "m_Constraints"],
    "Rigidbody2D": ["m_BodyType", "m_Mass", "m_GravityScale"],
    "Animator": ["m_Controller", "m_Avatar", "m_ApplyRootMotion"],
    "Animation": ["m_Animation"],
    "AudioSource": ["m_audioClip", "m_PlayOnAwake", "Loop", "m_Volume"],
    "Canvas": ["m_RenderMode", "m_SortingOrder"],
    "CanvasGroup": ["m_Alpha", "m_Interactable", "m_BlocksRaycasts"],
    "ParticleSystemRenderer": ["m_Materials"],
    "LODGroup": ["m_Size"],
    "NavMeshAgent": ["m_Speed", "m_Radius", "m_Height"],
    "VideoPlayer": ["m_VideoClip"],
    "TrailRenderer": ["m_Materials"],
    "LineRenderer": ["m_Materials"],
    "Terrain": ["m_TerrainData"],
    "TerrainCollider": ["m_TerrainData"],
    "ReflectionProbe": ["m_Mode", "m_BoxSize"],
    "CharacterController": ["m_Height", "m_Radius"],
}
TRANSFORM_TYPES = ("Transform", "RectTransform")
NESTED_NOTE = ("Searched this file only. Nested prefabs ({count}) "
               "appear as an instance with GUID and were not searched.")


def file_id(ref: Any) -> int:
    if isinstance(ref, dict):
        try:
            return int(ref.get("fileID", 0))
        except (TypeError, ValueError):
            return 0
    return 0


def _num(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = ("%.3f" % number).rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _dedupe(names: list[str]) -> list[str]:
    """Unique names in order; repeated ones get a ×N suffix."""
    seen: dict[str, int] = {}
    for name in names:
        seen[name] = seen.get(name, 0) + 1
    return [name if count == 1 else f"{name}×{count}" for name, count in seen.items()]


def _unset(value: Any) -> bool:
    """Empty text, empty list or a reference to nothing."""
    if value == "" or value == [] or value == {}:
        return True
    return isinstance(value, dict) and "fileID" in value and not value.get("guid") and file_id(value) == 0


def _default(value: Any) -> bool:
    """Unset, zero, or made of nothing but zeros. Cheap guess for fields of built-in components."""
    if _unset(value) or value == "0":
        return True
    if isinstance(value, dict):
        return all(_default(item) for item in value.values())
    return False


class Node:
    """A GameObject or a prefab instance in the hierarchy."""
    __slots__ = ("kind", "doc", "name", "children", "parent", "comps", "transform", "source_guid", "mods", "sig", "note")

    def __init__(self, kind: str, doc: Doc):
        self.kind, self.doc = kind, doc         # kind: "go" or "prefab"
        self.name = ""
        self.children: list[Node] = []
        self.parent: Node | None = None
        self.comps: list[Doc] = []              # for prefab instances: components added to the instance
        self.transform: Doc | None = None
        self.source_guid: str | None = None
        self.mods: list[dict] = []
        self.sig: int | None = None
        self.note = ""


class UnityFile:
    def __init__(self, text: str):
        self.doclist, self.skipped_lines = parse_documents(text)
        self.docs: dict[int, Doc] = {}
        for doc in self.doclist:
            self.docs.setdefault(doc.file_id, doc)
        self.nodes: dict[int, Node] = {}        # file ID of a GameObject or PrefabInstance -> node
        self.by_transform: dict[int, Node] = {}
        self.roots: list[Node] = []
        self._build()

    # ------------------------------------------------------------------------------------------ hierarchy
    def _build(self) -> None:
        docs = self.docs
        for doc in self.doclist:
            if doc.type == "GameObject" and not doc.stripped:
                node = Node("go", doc)
                node.name = str(doc.data.get("m_Name", ""))
                self.nodes[doc.file_id] = node
            elif doc.type == "PrefabInstance":
                node = Node("prefab", doc)
                mod = doc.data.get("m_Modification")
                mod = mod if isinstance(mod, dict) else {}
                source = doc.data.get("m_SourcePrefab")
                node.source_guid = source.get("guid") if isinstance(source, dict) else None
                node.mods = [m for m in (mod.get("m_Modifications") or []) if isinstance(m, dict)]
                name = next((m.get("value") for m in node.mods if m.get("propertyPath") == "m_Name"), None)
                node.name = str(name) if name is not None else f"<Prefab {(node.source_guid or '?')[:8]}>"
                self.nodes[doc.file_id] = node
        for node in list(self.nodes.values()):
            if node.kind != "go":
                continue
            for entry in node.doc.data.get("m_Component") or []:
                # current format: {component: {fileID}}; before Unity 5.5: {<classId>: {fileID}}
                ref = (entry.get("component") or next(iter(entry.values()), None)) if isinstance(entry, dict) else None
                comp = docs.get(file_id(ref))
                if comp is None:
                    continue
                if comp.type in TRANSFORM_TYPES:
                    node.transform = comp
                    self.by_transform[comp.file_id] = node
                node.comps.append(comp)
        # stripped transforms stand for a prefab instance; components can be added to stripped GameObjects
        for doc in self.doclist:
            if doc.stripped:
                instance = self.nodes.get(file_id(doc.data.get("m_PrefabInstance")))
                if instance is not None and doc.type in TRANSFORM_TYPES:
                    self.by_transform.setdefault(doc.file_id, instance)
            elif doc.type not in ("GameObject", "PrefabInstance") and "m_GameObject" in doc.data:
                owner = docs.get(file_id(doc.data.get("m_GameObject")))
                if owner is not None and owner.stripped:
                    instance = self.nodes.get(file_id(owner.data.get("m_PrefabInstance")))
                    if instance is not None:
                        instance.comps.append(doc)
        for node in self.nodes.values():
            if node.kind == "go":
                father = file_id(node.transform.data.get("m_Father")) if node.transform else 0
            else:
                mod = node.doc.data.get("m_Modification")
                father = file_id(mod.get("m_TransformParent")) if isinstance(mod, dict) else 0
            parent = self.by_transform.get(father) if father else None
            if parent is not None and parent is not node:
                node.parent = parent
                parent_doc = docs.get(father)
                if parent_doc is not None and parent_doc.stripped:
                    node.note = "added under instance"
        placed: set[int] = set()
        for node in self.nodes.values():        # children in the order of m_Children
            if node.kind == "go" and node.transform:
                for ref in node.transform.data.get("m_Children") or []:
                    child = self.by_transform.get(file_id(ref))
                    if child is not None and child.parent is node and id(child) not in placed:
                        node.children.append(child)
                        placed.add(id(child))
        for node in self.nodes.values():
            if node.parent is not None and id(node) not in placed:
                node.parent.children.append(node)
                placed.add(id(node))
        ordered: list[Node] = []
        seen: set[int] = set()
        for doc in self.doclist:                # scene roots in the order of SceneRoots where present
            if doc.type == "SceneRoots":
                for ref in doc.data.get("m_Roots") or []:
                    fid = file_id(ref)
                    node = self.by_transform.get(fid) or self.nodes.get(fid)
                    if node is not None and node.parent is None and id(node) not in seen:
                        ordered.append(node)
                        seen.add(id(node))
        ordered += [node for node in self.nodes.values() if node.parent is None and id(node) not in seen]
        self.roots = ordered
        self._decycle()

    def _decycle(self) -> None:
        """Broken files can contain parent cycles; every node must be reachable from a root exactly once."""
        seen: set[int] = set()
        stack: list[tuple[Node, Node | None]] = [(root, None) for root in self.roots]
        while stack:
            node, parent = stack.pop()
            if id(node) in seen:
                if parent is not None:
                    parent.children = [child for child in parent.children if child is not node]
                continue
            seen.add(id(node))
            stack.extend((child, node) for child in node.children)
        for node in self.nodes.values():
            if id(node) in seen:
                continue
            node.parent = None
            self.roots.append(node)
            todo = [node]
            while todo:
                current = todo.pop()
                if id(current) in seen:
                    continue
                seen.add(id(current))
                current.children = [child for child in current.children if id(child) not in seen]
                todo.extend(current.children)

    def game_objects(self) -> list[Node]:
        return [node for node in self.nodes.values() if node.kind == "go"]

    def prefab_instances(self) -> list[Node]:
        return [node for node in self.nodes.values() if node.kind == "prefab"]

    # ------------------------------------------------------------------------------------------ names
    def comp_name(self, doc: Doc) -> str:
        if doc.type != "MonoBehaviour":
            return doc.type
        identifier = doc.data.get("m_EditorClassIdentifier")
        if isinstance(identifier, str) and identifier:
            return identifier.split("::")[-1].split(".")[-1]
        script = doc.data.get("m_Script")
        guid = script.get("guid") if isinstance(script, dict) else None
        return f"Script {guid[:8]}" if guid else "Script ?"

    def script_guid(self, doc: Doc) -> str | None:
        script = doc.data.get("m_Script")
        return script.get("guid") if isinstance(script, dict) else None

    def comp_names(self, node: Node) -> list[str]:
        return [self.comp_name(comp) for comp in node.comps if comp.type not in TRANSFORM_TYPES]

    def path(self, node: Node | None) -> str:
        parts = []
        while node is not None:
            parts.append(node.name)
            node = node.parent
        return "/".join(reversed(parts))

    # ------------------------------------------------------------------------------------------ values
    def ref(self, ref: dict, kind: str | None = None) -> str:
        fid = str(ref.get("fileID", "0"))
        guid = ref.get("guid")
        if guid:
            if guid in BUILTIN_GUIDS:
                return "builtin:" + BUILTIN_IDS.get(fid, "#" + fid)
            return f"{kind or 'Asset'} {str(guid)[:8]}"
        if fid == "0":
            return "(empty)"
        try:
            target = self.docs.get(int(fid))
        except ValueError:
            target = None
        if target is None:
            return f"<missing #{fid}>"
        if target.stripped:
            instance = self.nodes.get(file_id(target.data.get("m_PrefabInstance")))
            return f'<{target.type} in prefab instance "{instance.name if instance else "?"}">'
        if target.type == "GameObject":
            return f'GO "{target.data.get("m_Name", "")}"'
        owner = self.docs.get(file_id(target.data.get("m_GameObject"))) if "m_GameObject" in target.data else None
        if owner is not None and owner.type == "GameObject" and not owner.stripped:
            return f'"{owner.data.get("m_Name", "")}".{self.comp_name(target)}'
        name = target.data.get("m_Name")
        return f'{self.comp_name(target)} "{name}"' if name else f"{self.comp_name(target)} #{fid}"

    def short(self, value: Any, maxlen: int = 80, kind: str | None = None) -> str | None:
        """The value on one line, or None when it needs a block."""
        if isinstance(value, dict):
            if "fileID" in value:
                return self.ref(value, kind)
            if not value:
                return "{}"
            if all(not isinstance(item, (dict, list)) for item in value.values()):
                keys = tuple(value)
                if keys in (("x", "y"), ("x", "y", "z"), ("x", "y", "z", "w")):
                    return "(" + ", ".join(str(item) for item in value.values()) + ")"
                if keys == ("r", "g", "b", "a"):
                    return "rgba(" + ", ".join(_num(item) for item in value.values()) + ")"
                text = "{" + ", ".join(f"{key}: {item}" for key, item in value.items()) + "}"
                return text if len(text) <= maxlen else text[:maxlen - 1] + "…"
            return None
        if isinstance(value, list):
            if not value:
                return "[]"
            if any(isinstance(item, list) or self.short(item, 40, kind) is None for item in value[:50]):
                return None
            head = [str(self.short(item, 40, kind)) for item in value[:3]]
            return f"[{len(value)}] {', '.join(head)}{', …' if len(value) > 3 else ''}"
        text = str(value)
        if len(text) > 64 and " " not in text[:2000] and _HEX_BLOB.fullmatch(text[:200]):
            return f"<hex block, {len(text) // 2} bytes>"
        text = text.replace("\n", "\\n")
        return text if len(text) <= maxlen else f"{text[:maxlen - 1]}… ({len(text)} chars)"

    def fields(self, data: dict, indent: int, out: list[str], depth: int = 0, skip: frozenset = SKIP_FIELDS,
               only: set[str] | None = None, unset: list[str] | None = None, defaults: bool = True) -> None:
        """Field lines of a component. `unset` collects the names of empty fields instead of printing them;
        `defaults=False` leaves out fields that are zero or empty."""
        pad = PAD * indent
        for key, value in data.items():
            if (only is not None and key not in only) or key in skip:
                continue
            if (key == "m_Name" and value == "") or (key == "m_Enabled" and str(value) == "1"):
                continue
            if unset is not None and _unset(value):
                unset.append(key)
                continue
            if not defaults and _default(value):
                continue
            self._field(key, value, pad, indent, out, depth)

    def _field(self, key: str, value: Any, pad: str, indent: int, out: list[str], depth: int) -> None:
        if isinstance(value, dict) and list(value) == ["m_PersistentCalls"]:      # UnityEvent
            calls = value["m_PersistentCalls"].get("m_Calls") if isinstance(value["m_PersistentCalls"], dict) else None
            if not calls:
                out.append(f"{pad}{key}: (event without listeners)")
            else:
                shown = [f"{self.short(call.get('m_Target')) if isinstance(call.get('m_Target'), dict) else '?'}.{call.get('m_MethodName')}"
                         for call in calls if isinstance(call, dict)]
                out.append(f"{pad}{key}: Event -> {'; '.join(shown)}")
            return
        kind = REF_KINDS.get(key)
        text = self.short(value, kind=kind)
        if text is not None:
            out.append(f"{pad}{key}: {text}")
        elif depth >= FIELD_DEPTH:
            out.append(f"{pad}{key}: <nested: {'list[%d]' % len(value) if isinstance(value, list) else 'object'}>")
        elif isinstance(value, dict):
            out.append(f"{pad}{key}:")
            self.fields(value, indent + 1, out, depth + 1, skip=frozenset())
        else:
            out.append(f"{pad}{key}: [{len(value)}]")
            for item in value[:2]:
                if isinstance(item, dict):
                    sub: list[str] = []
                    self.fields(item, indent + 2, sub, depth + 1, skip=frozenset())
                    if sub:
                        sub[0] = PAD * (indent + 1) + "- " + sub[0].lstrip()
                    out.extend(sub)
                else:
                    out.append(f"{pad}{PAD}- {self.short(item, kind=kind) or '<nested>'}")
            if len(value) > 2:
                out.append(f"{pad}{PAD}… +{len(value) - 2} more")

    # ------------------------------------------------------------------------------------------ prefab overrides
    def overrides(self, node: Node) -> tuple[str, list[tuple[int, str, Any]]]:
        """Transform and name changes folded into one short text, and the remaining overrides
        as (target file ID in the source prefab, property path, value)."""
        position: dict[str, Any] = {}
        euler: dict[str, Any] = {}
        scale: dict[str, Any] = {}
        other: list[tuple[int, str, Any]] = []
        noise = 0
        for mod in node.mods:
            path = str(mod.get("propertyPath", ""))
            value = mod.get("value", "")
            if path.startswith("m_LocalPosition."):
                position[path[-1]] = value
            elif path.startswith("m_LocalScale."):
                scale[path[-1]] = value
            elif path.startswith("m_LocalEulerAnglesHint."):
                euler[path[-1]] = value
                noise += 1
            elif path in NOISE_EXACT or path.startswith(NOISE_PREFIXES):
                noise += 1
            else:
                target = mod.get("objectReference")
                if isinstance(target, dict) and (file_id(target) or target.get("guid")):
                    value = self.ref(target)
                other.append((file_id(mod.get("target")), path, value))
        bits = []
        if position:
            bits.append("pos=(%s)" % ", ".join(_num(position.get(axis, "0")) for axis in "xyz"))
        if euler and any(_num(value) != "0" for value in euler.values()):
            bits.append("euler=(%s)" % ", ".join(_num(euler.get(axis, "0")) for axis in "xyz"))
        if scale and any(_num(value) != "1" for value in scale.values()):
            bits.append("scale=(%s)" % ", ".join(_num(scale.get(axis, "1")) for axis in "xyz"))
        if noise and not bits:
            bits.append("Transform/name only")
        return " ".join(bits), other

    # ------------------------------------------------------------------------------------------ folding
    def signature(self, node: Node) -> int:
        """Hash of what a subtree is made of: components and children, not names or values."""
        if node.sig is None:
            stack = [(node, False)]
            while stack:
                current, done = stack.pop()
                if current.sig is not None:
                    continue
                if not done:
                    stack.append((current, True))
                    stack.extend((child, False) for child in current.children if child.sig is None)
                    continue
                kids = tuple(child.sig for child in current.children)
                if current.kind == "go":
                    base: tuple = ("g", tuple(self.comp_names(current)), str(current.doc.data.get("m_IsActive", "1")))
                else:
                    base = ("p", current.source_guid, tuple(self.comp_names(current)))
                current.sig = hash((base, kids))
        return node.sig     # type: ignore[return-value]

    def groups(self, children: list[Node], fold: bool) -> list[list[Node]]:
        if not fold or len(children) < GROUP_MIN:
            return [[child] for child in children]
        by_sig: dict[int, list[Node]] = {}
        for child in children:
            by_sig.setdefault(self.signature(child), []).append(child)
        out: list[list[Node]] = []
        for group in by_sig.values():
            if len(group) >= GROUP_MIN:
                out.append(group)
            else:
                out.extend([child] for child in group)
        return out

    def _values_key(self, node: Node) -> int:
        """Hash of the values of a node itself (not its children), to tell whether folded siblings differ."""
        if node.kind == "prefab":
            return hash(tuple((path, str(value)) for _, path, value in self.overrides(node)[1]))
        lines: list[str] = [str(node.doc.data.get("m_TagString")), str(node.doc.data.get("m_Layer"))]
        for comp in node.comps:
            if comp.type not in TRANSFORM_TYPES:
                self.fields(comp.data, 0, lines)
        return hash(tuple(lines))

    def differ(self, group: list[Node]) -> bool:
        first = self._values_key(group[0])
        return any(self._values_key(node) != first for node in group[1:DIFF_SAMPLE])

    # ------------------------------------------------------------------------------------------ tree
    def label(self, node: Node, with_name: bool = True, brief_overrides: bool = True) -> str:
        if node.kind == "go":
            data = node.doc.data
            flags = []
            if str(data.get("m_IsActive", "1")) == "0":
                flags.append("inactive")
            tag = data.get("m_TagString", "Untagged")
            if tag and tag != "Untagged":
                flags.append(f"tag={tag}")
            layer = str(data.get("m_Layer", "0"))
            if layer != "0":
                flags.append(f"layer={layer}")
            if node.note:
                flags.append(node.note)
            text = node.name if with_name else ""
            if flags:
                text += f" ({', '.join(flags)})"
            comps = self.comp_names(node)
            if comps:
                text += f" [{', '.join(_dedupe(comps))}]"
            elif not with_name:
                text += " (empty GameObject)"
            return text.strip()
        source = f"Prefab {(node.source_guid or '?')[:8]}"
        named = with_name and not node.name.startswith("<Prefab ")
        text = (f"{node.name} " if named else "") + "<- " + source
        if brief_overrides:
            _, other = self.overrides(node)
            if with_name and other:
                shown = [f"{path}={self.short(value, 30)}" for _, path, value in other[:3]]
                text += f" {{{len(other)} Overrides: {', '.join(shown)}{', …' if len(other) > 3 else ''}}}"
        comps = self.comp_names(node)
        if comps:
            text += f" +[{', '.join(_dedupe(comps))}]"
        if node.note:
            text += f" ({node.note})"
        return text

    def descendants(self, node: Node) -> int:
        count = 0
        stack = list(node.children)
        while stack:
            current = stack.pop()
            count += 1
            stack.extend(current.children)
        return count

    def _group_line(self, group: list[Node], brief_overrides: bool = True) -> str:
        names = list(dict.fromkeys(node.name for node in group))
        if len(names) == 1:
            example = f'all "{names[0]}"'
        else:
            example = "e.g. " + ", ".join(names[:3]) + (", …" if len(names) > 3 else "")
        what = "overrides" if group[0].kind == "prefab" else "values"
        differ = f"; {what} differ" if self.differ(group) else ""
        return f"{len(group)}× {self.label(group[0], with_name=False, brief_overrides=brief_overrides)}  ({example}{differ})"

    def tree(self, depth: int | None = None, fold: bool = True) -> list[str]:
        if not self.nodes:
            return self.assets(depth, fold)
        out: list[str] = []
        stack = [(group, 0) for group in reversed(self.groups(self.roots, fold))]
        while stack:
            group, level = stack.pop()
            node = group[0]
            line = PAD * level + (self.label(node) if len(group) == 1 else self._group_line(group))
            if node.children:
                if depth is not None and level + 1 >= depth:
                    each = " each" if len(group) > 1 else ""
                    line += f"  (+{len(node.children)} children, {self.descendants(node)} descendants{each})"
                else:
                    stack.extend((child_group, level + 1) for child_group in reversed(self.groups(node.children, fold)))
            out.append(line)
        used = set()
        for node in self.nodes.values():
            used.add(node.doc.file_id)
            used.update(comp.file_id for comp in node.comps)
        extra: dict[str, int] = {}
        for doc in self.doclist:                # settings documents of a scene and the like
            if doc.file_id not in used and not doc.stripped and doc.type != "GameObject":
                extra[doc.type] = extra.get(doc.type, 0) + 1
        if extra:
            out.append("(other documents: %s)" % ", ".join(f"{name}×{count}" if count > 1 else name for name, count in extra.items()))
        return out

    def assets(self, depth: int | None = None, fold: bool = True) -> list[str]:
        """ScriptableObjects and other files without a hierarchy: the documents with their fields."""
        out: list[str] = []
        groups: dict[str, list[Doc]] = {}
        for doc in self.doclist:
            if not doc.stripped:
                groups.setdefault(self.comp_name(doc), []).append(doc)
        field_depth = 0 if depth is None else max(0, FIELD_DEPTH - depth)      # nesting levels left for the fields
        for name, group in groups.items():
            if fold and len(group) >= GROUP_MIN:
                names = [str(doc.data.get("m_Name") or f"#{doc.file_id}") for doc in group]
                out.append(f"{len(group)}× {name}  (e.g. {', '.join(names[:3])}{', …' if len(names) > 3 else ''})")
                if depth is None:
                    out.append(f"{PAD}first:")
                    self.fields(group[0].data, 2, out)
            else:
                for doc in group:
                    out.append(f'{name} "{doc.data.get("m_Name", "")}"')
                    self.fields(doc.data, 1, out, depth=field_depth)
        return out

    # ------------------------------------------------------------------------------------------ queries
    def resolve(self, path: str) -> list[Node]:
        """Nodes at `Root/Child/Grandchild`. `Name[1]` picks among siblings of the same name. Names may
        themselves contain slashes, so every sibling name is tried as a prefix of what is left."""
        found: list[Node] = []
        stack: list[tuple[list[Node], str]] = [(self.roots, path.lstrip("/"))]
        while stack:
            candidates, rest = stack.pop()
            by_name: dict[str, list[Node]] = {}
            for node in candidates:
                by_name.setdefault(node.name, []).append(node)
            for name, nodes in by_name.items():
                if not rest.startswith(name):
                    continue
                tail = rest[len(name):]
                index = _INDEX_AT.match(tail)
                if index:
                    nodes = nodes[int(index.group(1)):int(index.group(1)) + 1]
                    tail = tail[index.end():]
                if tail in ("", "/"):
                    found += nodes
                elif tail.startswith("/"):
                    stack.append(([child for node in nodes for child in node.children], tail[1:]))
        return found

    def detail(self, path: str) -> list[str]:
        if not self.nodes:
            out: list[str] = []
            for doc in self.doclist:
                if not path or str(doc.data.get("m_Name", "")) == path or str(doc.file_id) == path:
                    out.append(f'{self.comp_name(doc)} "{doc.data.get("m_Name", "")}"  (fileID {doc.file_id})')
                    self.fields(doc.data, 1, out)
            if not out:
                raise DataError(f"No document with the name or fileID {path!r}. This file has no GameObjects; "
                                "the overview without --path shows what exists.")
            return out
        found = self.resolve(path)
        if not found:
            roots = ", ".join(dict.fromkeys(node.name for node in self.roots[:12]))
            raise DataError(f"No object at path {path!r}. Paths have the form Root/Child/Grandchild, "
                            f"Name[1] for equal names. Roots: {roots}{', …' if len(self.roots) > 12 else ''}")
        out = []
        if len(found) > 1:
            out.append(f"({len(found)} objects have this path; showing the first, the others via Name[1], Name[2] …)")
        out.extend(self.detail_node(found[0]))
        return out

    def detail_node(self, node: Node) -> list[str]:
        out = [f"{'GameObject' if node.kind == 'go' else 'Prefab instance'}  path: {self.path(node)}"]
        if node.kind == "go":
            data = node.doc.data
            out.append(PAD + (self.label(node) or node.name))
            if str(data.get("m_StaticEditorFlags", "0")) != "0":
                out.append(f"{PAD}Static-Flags: {data.get('m_StaticEditorFlags')}")
            for comp in node.comps:
                self._component(comp, out)
        else:
            out.append(f"{PAD}Source: prefab with GUID {node.source_guid or '?'} (other file, not opened here)")
            transform, other = self.overrides(node)
            out.append(f"{PAD}Transform/Name: {transform or 'unchanged'}")
            if other:
                out.append(f"{PAD}Overrides ({len(other)}), per target object in the prefab (its fileID there):")
                by_target: dict[int, list[tuple[str, Any]]] = {}
                for target, path, value in other:
                    by_target.setdefault(target, []).append((path, value))
                for target, entries in by_target.items():
                    out.append(f"{PAD * 2}#{target}:")
                    out += [f"{PAD * 3}{path} = {self.short(value)}" for path, value in entries[:OVERRIDES_SHOWN]]
                    if len(entries) > OVERRIDES_SHOWN:
                        out.append(f"{PAD * 3}… +{len(entries) - OVERRIDES_SHOWN} more")
            mod = node.doc.data.get("m_Modification")
            for key, text in (("m_RemovedComponents", "removed components"), ("m_RemovedGameObjects", "removed GameObjects"),
                              ("m_AddedGameObjects", "added GameObjects"), ("m_AddedComponents", "added components")):
                value = mod.get(key) if isinstance(mod, dict) else None
                if value:
                    out.append(f"{PAD}{text}: {len(value)}")
            for comp in node.comps:
                out.append(f"{PAD}added component {self.comp_name(comp)}")
                if comp.type == "MonoBehaviour":
                    self._script_fields(comp, out)
        if node.children:
            out.append(f"{PAD}Children ({len(node.children)}):")
            for group in self.groups(node.children, True):
                if len(group) == 1:
                    out.append(PAD * 2 + self.label(group[0], brief_overrides=False))
                else:
                    out.append(PAD * 2 + self._group_line(group, brief_overrides=False))
        return out

    def _script_fields(self, comp: Doc, out: list[str]) -> None:
        unset: list[str] = []
        self.fields(comp.data, 2, out, skip=SKIP_FIELDS | {"m_Enabled"}, unset=unset)      # the header line says OFF
        if unset:
            out.append(f"{PAD * 2}not set: {', '.join(unset)}")

    def _component(self, comp: Doc, out: list[str]) -> None:
        name = self.comp_name(comp)
        off = "" if str(comp.data.get("m_Enabled", "1")) == "1" else " OFF"
        if comp.type in TRANSFORM_TYPES:
            data = comp.data
            bits = [f"pos={self.short(data.get('m_LocalPosition', {}))}"]
            euler = data.get("m_LocalEulerAnglesHint")
            if isinstance(euler, dict) and any(_num(value) != "0" for value in euler.values()):
                bits.append(f"euler={self.short(euler)}")
            scale = data.get("m_LocalScale")
            if isinstance(scale, dict) and any(_num(value) != "1" for value in scale.values()):
                bits.append(f"scale={self.short(scale)}")
            if comp.type == "RectTransform":
                bits += [f"{key[2:]}={self.short(data.get(key, {}))}"
                         for key in ("m_AnchorMin", "m_AnchorMax", "m_AnchoredPosition", "m_SizeDelta", "m_Pivot")]
            out.append(f"{PAD}{comp.type}: {' '.join(bits)}")
        elif comp.type == "MonoBehaviour":
            guid = self.script_guid(comp)
            out.append(f"{PAD}{name} (script{', GUID ' + guid if guid else ''}){off}")
            self._script_fields(comp, out)
        else:
            out.append(f"{PAD}{name}{off}")
            sub: list[str] = []
            keys = KEY_FIELDS.get(comp.type)
            if keys:
                self.fields(comp.data, 2, sub, only=set(keys))
                if comp.type == "Light":
                    sub = [re.sub(r"^(\s*m_Type: )(\d+)$", lambda m: m.group(1) + LIGHT_TYPES.get(m.group(2), m.group(2)), line) for line in sub]
            else:
                self.fields(comp.data, 2, sub, defaults=False)
                if len(sub) > COMPONENT_LINES:
                    rest = len(sub) - COMPONENT_LINES
                    sub = sub[:COMPONENT_LINES] + [f'{PAD * 2}… +{rest} lines; all with --raw-profile --path "{comp.type} &{comp.file_id}"']
            out.extend(sub)

    def _references(self, comp: Doc, guid: str) -> bool:
        stack: list[Any] = [comp.data]
        while stack:
            current = stack.pop()
            if isinstance(current, dict):
                found = current.get("guid")
                if isinstance(found, str) and found.startswith(guid):
                    return True
                stack.extend(item for item in current.values() if isinstance(item, (dict, list)))
            elif isinstance(current, list):
                stack.extend(item for item in current if isinstance(item, (dict, list)))
        return False

    def find(self, query: str) -> list[str]:
        """Objects of this file that have a component or script (by name or GUID), reference a GUID, or carry the name."""
        low = query.lower()
        guid = low if _GUID_QUERY.fullmatch(low) else None
        hits: list[str] = []
        names: list[str] = []
        exact = any(self.comp_name(doc).lower() == low for doc in self.doclist)

        def matches(comp: Doc) -> bool:
            name = self.comp_name(comp).lower()
            if (name == low) if exact else (low in name):
                return True
            return guid is not None and self._references(comp, guid)

        if not self.nodes:
            hits = [f'{self.comp_name(doc)} "{doc.data.get("m_Name", "")}"' for doc in self.doclist
                    if matches(doc) or low in str(doc.data.get("m_Name", "")).lower()]
        else:
            for node in self.nodes.values():
                count = sum(1 for comp in node.comps if matches(comp))
                source = node.kind == "prefab" and guid is not None and (node.source_guid or "").startswith(guid)
                if count or source:
                    note = (f" (×{count})" if count > 1 else "") + (" [instance of this prefab]" if source else
                                                                   " [added to prefab instance]" if node.kind == "prefab" else "")
                    hits.append(self.path(node) + note)
                elif low in node.name.lower():
                    names.append(self.path(node))
        what = f"GUID {query}" if guid and not exact else query
        out = [f"{len(hits)} {'object' if len(hits) == 1 else 'objects'} in this file with {what}"
               + ("" if exact or guid or not hits else " (part of the name)")]
        out += self._grouped(hits)
        if names:
            out.append(f"{len(names)} {'object is' if len(names) == 1 else 'objects are'} named like this:")
            out += self._grouped(names, 20)
        instances = len(self.prefab_instances())
        if instances:
            out.append(NESTED_NOTE.format(count=_count(instances, "instance", "instances")))
        return out

    def _grouped(self, hits: list[str], limit: int = FIND_LIMIT) -> list[str]:
        """Paths grouped by parent, so a shared prefix is printed once."""
        by_parent: dict[str, list[str]] = {}
        for hit in hits:
            parent, _, leaf = hit.rpartition("/")
            by_parent.setdefault(parent, []).append(leaf)
        out: list[str] = []
        shown = 0
        for parent, leaves in by_parent.items():
            if shown >= limit:
                out.append(f"{PAD}… +{len(hits) - shown} more")
                break
            take = leaves[:limit - shown]
            shown += len(take)
            if len(leaves) == 1:
                out.append(PAD + (parent + "/" if parent else "") + leaves[0])
            else:
                more = f", … +{len(leaves) - len(take)}" if len(take) < len(leaves) else ""
                out.append(f"{PAD}{parent}/ ({len(leaves)}): {', '.join(take)}{more}")
        return out

    def raw(self) -> dict:
        """The documents as plain data for the generic views: `<Type> &<fileID>` -> fields."""
        return {f"{doc.type} &{doc.file_id}{' stripped' if doc.stripped else ''}": doc.data for doc in self.doclist}


def view(text: str, paths: list[str], finds: list[str], depth: int | None, fold: bool) -> View:
    unity = UnityFile(text)
    if unity.nodes:
        kind = (f"Unity YAML, {_count(len(unity.doclist), 'document', 'documents')}, "
                f"{_count(len(unity.game_objects()), 'GameObject', 'GameObjects')}, "
                f"{_count(len(unity.prefab_instances()), 'prefab instance', 'prefab instances')}")
    else:
        kind = f"Unity YAML, {_count(len(unity.doclist), 'document', 'documents')}, no GameObjects"
    notes = []
    if unity.skipped_lines:
        notes.append(f"Note: the tolerant parser could not place {_count(unity.skipped_lines, 'line', 'lines')}; "
                     "their content is missing from the view.")
    if not paths and not finds:
        depths = (depth,) if depth is not None else OVERVIEW_DEPTHS if unity.nodes else ASSET_DEPTHS
        return View(kind, lambda d: unity.tree(d, fold), len(text), "unity", depths, notes)

    def queries(_depth: int | None) -> list[str]:
        lines: list[str] = []
        problems = 0
        for path in paths:
            lines.append(f"-- path {path}")
            try:
                lines += unity.detail(path)
            except DataError as exc:
                lines.append(str(exc))
                problems += 1
        if problems and problems == len(paths) and not finds:
            raise DataError("\n".join(lines))
        for query in finds:
            lines.append(f"-- find {query}")
            lines += unity.find(query)
        return lines

    return View(kind, queries, len(text), "unity", (None,), notes)
