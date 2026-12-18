"""Second part of the synthetic project: data files, a Unity-style scene, a git history, and the
expected results of the delta-read scenarios.

Everything is invented and derived from fixed seeds of its own, so the files of the first part
(and the facts the first eight tasks rely on) stay byte for byte what they were.

- `Assets/` a Unity-style scene (several hundred objects), a prefab, scripts and `.meta` files
- `data/` an API-export style JSON list and a CSV, each with a few anomalies to find
- `deploy/docker-compose.yml`, `src/Lagerwerk/Lagerwerk.csproj` small files (control)
- `web/package-lock.json`, `web/dist/app.min.js` noise for the diffs
- `src/Lagerwerk/DockScheduler.cs`, `lagerwerk_tools/restock.py` the source files the history changes
- `tools/retune.py` rewrites three lines of PricingEngine.cs (delta scenario B)

The project is a git repository with four commits and two tags; `build_repo` creates it with fixed
author data and dates, without the user's git configuration.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import random
import re
import subprocess
from pathlib import Path

SEED = 20261210

# --------------------------------------------------------------------------------------------
# Unity
# --------------------------------------------------------------------------------------------

UNITY_HEAD = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
SCRIPT_NAMES = ["DockGate", "DockGateIndicator", "ConveyorSegment", "RackLabel", "ForkliftController"]

SCRIPT_SOURCES = {
    "DockGate": '''using UnityEngine;

namespace Lagerwerk.Scene
{
    /// <summary>A dock gate that opens for a waiting truck.</summary>
    public sealed class DockGate : MonoBehaviour
    {
        public string gateId;
        public float openDurationSeconds = 4f;
        public int maxQueueLength = 6;
        public ConveyorSegment linkedConveyor;
    }
}
''',
    "DockGateIndicator": '''using UnityEngine;

namespace Lagerwerk.Scene
{
    /// <summary>Lamp above a dock gate.</summary>
    public sealed class DockGateIndicator : MonoBehaviour
    {
        public DockGate gate;
        public Color busyColor = Color.red;
        public float blinkInterval = 0.5f;
    }
}
''',
    "ConveyorSegment": '''using UnityEngine;

namespace Lagerwerk.Scene
{
    public sealed class ConveyorSegment : MonoBehaviour
    {
        public float beltSpeed = 0.8f;
        public int segmentIndex;
        public ConveyorSegment next;
    }
}
''',
    "RackLabel": '''using UnityEngine;

namespace Lagerwerk.Scene
{
    public sealed class RackLabel : MonoBehaviour
    {
        public string aisleCode;
        public int rackNumber;
        public bool heavyGoods;
    }
}
''',
    "ForkliftController": '''using UnityEngine;

namespace Lagerwerk.Scene
{
    public sealed class ForkliftController : MonoBehaviour
    {
        public float maxSpeed = 2.4f;
        public int batteryCapacity = 36;
        public bool headlights;
        public float liftHeight = 3f;
    }
}
''',
}


def _guid(rng: random.Random) -> str:
    return "%032x" % rng.getrandbits(128)


def _meta(guid: str, importer: str = "MonoImporter", order: int = 0) -> str:
    if importer == "MonoImporter":
        return (f"fileFormatVersion: 2\nguid: {guid}\nMonoImporter:\n  externalObjects: {{}}\n  serializedVersion: 2\n"
                f"  defaultReferences: []\n  executionOrder: {order}\n  icon: {{instanceID: 0}}\n  userData: \n"
                f"  assetBundleName: \n  assetBundleVariant: \n")
    if importer == "PrefabImporter":
        return (f"fileFormatVersion: 2\nguid: {guid}\nPrefabImporter:\n  externalObjects: {{}}\n  userData: {order}\n"
                f"  assetBundleName: \n  assetBundleVariant: \n")
    return (f"fileFormatVersion: 2\nguid: {guid}\nDefaultImporter:\n  externalObjects: {{}}\n  userData: {order}\n"
            f"  assetBundleName: \n  assetBundleVariant: \n")


def _f(value: float) -> str:
    text = ("%.3f" % value).rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


class _Scene:
    """Collects the documents of one Unity YAML file."""

    def __init__(self, guids: dict[str, str], first_id: int):
        self.guids = guids
        self.next_id = first_id
        self.docs: list[tuple[int, str]] = []          # (fileID, text), completed in `text`
        self.transforms: dict[int, dict] = {}          # transform id -> {"go", "pos", "parent", "children"}
        self.components: dict[int, list[int]] = {}     # game object id -> component ids
        self.names: dict[int, str] = {}
        self.extra: dict[int, str] = {}                # component id -> finished text

    def new_id(self) -> int:
        self.next_id += 7
        return self.next_id

    def game_object(self, name: str, parent: int | None, pos: tuple[float, float, float]) -> tuple[int, int]:
        """Returns (game object id, transform id)."""
        go, tr = self.new_id(), self.new_id()
        self.names[go] = name
        self.components[go] = [tr]
        self.transforms[tr] = {"go": go, "pos": pos, "parent": parent or 0, "children": []}
        if parent:
            self.transforms[parent]["children"].append(tr)
        return go, tr

    def mesh(self, go: int, mesh_guid: str, material_guid: str) -> None:
        mf, mr = self.new_id(), self.new_id()
        self.components[go] += [mf, mr]
        self.extra[mf] = (f"--- !u!33 &{mf}\nMeshFilter:\n  m_ObjectHideFlags: 0\n  m_CorrespondingSourceObject: {{fileID: 0}}\n"
                          f"  m_PrefabInstance: {{fileID: 0}}\n  m_PrefabAsset: {{fileID: 0}}\n  m_GameObject: {{fileID: {go}}}\n"
                          f"  m_Mesh: {{fileID: 4300000, guid: {mesh_guid}, type: 3}}\n")
        self.extra[mr] = (f"--- !u!23 &{mr}\nMeshRenderer:\n  m_ObjectHideFlags: 0\n  m_CorrespondingSourceObject: {{fileID: 0}}\n"
                          f"  m_PrefabInstance: {{fileID: 0}}\n  m_PrefabAsset: {{fileID: 0}}\n  m_GameObject: {{fileID: {go}}}\n"
                          "  m_Enabled: 1\n  m_CastShadows: 1\n  m_ReceiveShadows: 1\n  m_DynamicOccludee: 1\n  m_StaticShadowCaster: 0\n"
                          "  m_MotionVectors: 1\n  m_LightProbeUsage: 1\n  m_ReflectionProbeUsage: 1\n  m_RayTracingMode: 2\n"
                          "  m_RayTraceProcedural: 0\n  m_RenderingLayerMask: 1\n  m_RendererPriority: 0\n  m_Materials:\n"
                          f"  - {{fileID: 2100000, guid: {material_guid}, type: 2}}\n"
                          "  m_StaticBatchInfo:\n    firstSubMesh: 0\n    subMeshCount: 0\n  m_StaticBatchRoot: {fileID: 0}\n"
                          "  m_ProbeAnchor: {fileID: 0}\n  m_LightProbeVolumeOverride: {fileID: 0}\n  m_ScaleInLightmap: 1\n"
                          "  m_ReceiveGI: 1\n  m_PreserveUVs: 0\n  m_IgnoreNormalsForChartDetection: 0\n  m_ImportantGI: 0\n"
                          "  m_StitchLightmapSeams: 1\n  m_SelectedEditorRenderState: 3\n  m_MinimumChartSize: 4\n"
                          "  m_AutoUVMaxDistance: 0.5\n  m_AutoUVMaxAngle: 89\n  m_LightmapParameters: {fileID: 0}\n"
                          "  m_SortingLayerID: 0\n  m_SortingLayer: 0\n  m_SortingOrder: 0\n  m_AdditionalVertexStreams: {fileID: 0}\n")

    def script(self, go: int, script: str, fields: list[tuple[str, str]]) -> int:
        mb = self.new_id()
        self.components[go].append(mb)
        body = "".join(f"  {key}: {value}\n" for key, value in fields)
        self.extra[mb] = (f"--- !u!114 &{mb}\nMonoBehaviour:\n  m_ObjectHideFlags: 0\n  m_CorrespondingSourceObject: {{fileID: 0}}\n"
                          f"  m_PrefabInstance: {{fileID: 0}}\n  m_PrefabAsset: {{fileID: 0}}\n  m_GameObject: {{fileID: {go}}}\n"
                          f"  m_Enabled: 1\n  m_EditorHideFlags: 0\n  m_Script: {{fileID: 11500000, guid: {self.guids[script]}, type: 3}}\n"
                          f"  m_Name: \n  m_EditorClassIdentifier: Assembly-CSharp::Lagerwerk.Scene.{script}\n{body}")
        return mb

    def set_field(self, mb: int, key: str, value: str) -> None:
        self.extra[mb] = re.sub(rf"(?m)^  {key}: .*$", f"  {key}: {value}", self.extra[mb])

    def text(self, header: str = "", footer: str = "") -> str:
        out = [UNITY_HEAD, header]
        for go, comps in self.components.items():
            listing = "".join(f"  - component: {{fileID: {c}}}\n" for c in comps)
            out.append(f"--- !u!1 &{go}\nGameObject:\n  m_ObjectHideFlags: 0\n  m_CorrespondingSourceObject: {{fileID: 0}}\n"
                       f"  m_PrefabInstance: {{fileID: 0}}\n  m_PrefabAsset: {{fileID: 0}}\n  serializedVersion: 6\n  m_Component:\n"
                       f"{listing}  m_Layer: 0\n  m_Name: {self.names[go]}\n  m_TagString: Untagged\n  m_Icon: {{fileID: 0}}\n"
                       f"  m_NavMeshLayer: 0\n  m_StaticEditorFlags: 0\n  m_IsActive: 1\n")
            for comp in comps:
                if comp in self.transforms:
                    t = self.transforms[comp]
                    kids = ("  m_Children:\n" + "".join(f"  - {{fileID: {k}}}\n" for k in t["children"])) if t["children"] else "  m_Children: []\n"
                    x, y, z = t["pos"]
                    out.append(f"--- !u!4 &{comp}\nTransform:\n  m_ObjectHideFlags: 0\n  m_CorrespondingSourceObject: {{fileID: 0}}\n"
                               f"  m_PrefabInstance: {{fileID: 0}}\n  m_PrefabAsset: {{fileID: 0}}\n  m_GameObject: {{fileID: {go}}}\n"
                               f"  serializedVersion: 2\n  m_LocalRotation: {{x: 0, y: 0, z: 0, w: 1}}\n"
                               f"  m_LocalPosition: {{x: {_f(x)}, y: {_f(y)}, z: {_f(z)}}}\n  m_LocalScale: {{x: 1, y: 1, z: 1}}\n"
                               f"  m_ConstrainProportionsScale: 0\n{kids}  m_Father: {{fileID: {t['parent']}}}\n"
                               f"  m_LocalEulerAnglesHint: {{x: 0, y: 0, z: 0}}\n")
                else:
                    out.append(self.extra[comp])
        out.append(footer)
        return "".join(out)


_SCENE_SETTINGS = '''--- !u!29 &1
OcclusionCullingSettings:
  m_ObjectHideFlags: 0
  serializedVersion: 2
  m_OcclusionBakeSettings:
    smallestOccluder: 5
    smallestHole: 0.25
    backfaceThreshold: 100
  m_SceneGUID: 00000000000000000000000000000000
  m_OcclusionCullingData: {fileID: 0}
--- !u!104 &2
RenderSettings:
  m_ObjectHideFlags: 0
  serializedVersion: 10
  m_Fog: 0
  m_FogColor: {r: 0.5, g: 0.5, b: 0.5, a: 1}
  m_FogMode: 3
  m_FogDensity: 0.01
  m_LinearFogStart: 0
  m_LinearFogEnd: 300
  m_AmbientSkyColor: {r: 0.212, g: 0.227, b: 0.259, a: 1}
  m_AmbientIntensity: 1
  m_AmbientMode: 0
  m_SkyboxMaterial: {fileID: 10304, guid: 0000000000000000f000000000000000, type: 0}
  m_HaloStrength: 0.5
  m_FlareStrength: 1
  m_DefaultReflectionMode: 0
  m_DefaultReflectionResolution: 128
  m_ReflectionBounces: 1
  m_ReflectionIntensity: 1
--- !u!157 &3
LightmapSettings:
  m_ObjectHideFlags: 0
  serializedVersion: 13
  m_BakeOnSceneLoad: 0
  m_GISettings:
    serializedVersion: 2
    m_BounceScale: 1
    m_IndirectOutputScale: 1
    m_AlbedoBoost: 1
    m_EnvironmentLightingMode: 0
    m_EnableBakedLightmaps: 1
    m_EnableRealtimeLightmaps: 0
--- !u!196 &4
NavMeshSettings:
  serializedVersion: 2
  m_ObjectHideFlags: 0
  m_BuildSettings:
    serializedVersion: 3
    agentTypeID: 0
    agentRadius: 0.5
    agentHeight: 2
    agentSlope: 45
    agentClimb: 0.4
  m_NavMeshData: {fileID: 0}
'''

GATES = [("Gate_North", "N1", "4", 6), ("Gate_East", "E1", "5.5", 4), ("Gate_Service", "S1", "7.5", 2)]
FORKLIFT_OVERRIDES = [("maxSpeed", "3.2"), ("batteryCapacity", "48"), ("headlights", "1")]
FORKLIFT_DEFAULTS = {"maxSpeed": "2.4", "batteryCapacity": "36", "headlights": "0", "liftHeight": "3"}


def _prefab(guids: dict[str, str], name: str, script_fields: list[tuple[str, str]] | None, parts: list[str],
            first_id: int) -> tuple[str, dict[str, int]]:
    scene = _Scene(guids, first_id)
    root_go, root_tr = scene.game_object(name, None, (0, 0, 0))
    ids = {"root_go": root_go, "root_tr": root_tr}
    if script_fields is not None:
        ids["controller"] = scene.script(root_go, "ForkliftController", script_fields)
    rng = random.Random(first_id)
    for part in parts:
        go, _ = scene.game_object(part, root_tr, (rng.uniform(-1, 1), rng.uniform(0, 2), rng.uniform(-1.5, 1.5)))
        scene.mesh(go, guids["mesh_" + ("wheel" if part.startswith("Wheel") else "block")], guids["mat_steel"])
    return scene.text(), ids


def _stripped(doc_id: int, kind: str, tag: int, source_id: int, prefab_guid: str, instance: int) -> str:
    return (f"--- !u!{tag} &{doc_id} stripped\n{kind}:\n  m_CorrespondingSourceObject: {{fileID: {source_id}, guid: {prefab_guid}, type: 3}}\n"
            f"  m_PrefabInstance: {{fileID: {instance}}}\n  m_PrefabAsset: {{fileID: 0}}\n")


def _prefab_instance(doc_id: int, parent_tr: int, prefab_guid: str, ids: dict[str, int], name: str,
                     pos: tuple[float, float, float], overrides: list[tuple[str, str]]) -> str:
    def mod(target: int, path: str, value: str) -> str:
        return (f"    - target: {{fileID: {target}, guid: {prefab_guid}, type: 3}}\n      propertyPath: {path}\n"
                f"      value: {value}\n      objectReference: {{fileID: 0}}\n")
    mods = mod(ids["root_go"], "m_Name", name)
    for axis, value in zip("xyz", pos):
        mods += mod(ids["root_tr"], f"m_LocalPosition.{axis}", _f(value))
    for axis, value in zip("wxyz", (1, 0, 0, 0)):
        mods += mod(ids["root_tr"], f"m_LocalRotation.{axis}", str(value))
    for path, value in overrides:
        mods += mod(ids["controller"], path, value)
    return (f"--- !u!1001 &{doc_id}\nPrefabInstance:\n  m_ObjectHideFlags: 0\n  serializedVersion: 2\n  m_Modification:\n"
            f"    serializedVersion: 3\n    m_TransformParent: {{fileID: {parent_tr}}}\n    m_Modifications:\n{mods}"
            f"    m_RemovedComponents: []\n    m_RemovedGameObjects: []\n    m_AddedGameObjects: []\n    m_AddedComponents: []\n"
            f"  m_SourcePrefab: {{fileID: 100100000, guid: {prefab_guid}, type: 3}}\n")


def _unity(moved: bool) -> tuple[dict[str, str], dict]:
    """All files under Assets/. `moved` gives the scene of the last commit: most crates shifted, the belt faster."""
    rng = random.Random(SEED + 1)
    guids = {name: _guid(rng) for name in SCRIPT_NAMES}
    for name in ("mesh_crate", "mesh_block", "mesh_wheel", "mesh_beam", "mat_wood", "mat_steel", "mat_plastic",
                 "Forklift", "PalletJack", "Warehouse"):
        guids[name] = _guid(rng)
    files: dict[str, str] = {}
    for name in SCRIPT_NAMES:
        files[f"Assets/Scripts/{name}.cs"] = SCRIPT_SOURCES[name]
        files[f"Assets/Scripts/{name}.cs.meta"] = _meta(guids[name])

    forklift, fork_ids = _prefab(guids, "Forklift", list(FORKLIFT_DEFAULTS.items()),
                                 ["Body", "Mast", "Fork_L", "Fork_R", "Wheel_FL", "Wheel_FR", "Wheel_RL", "Wheel_RR", "Seat",
                                  "Roof", "Light_L", "Light_R", "Battery"], 4500000)
    jack, jack_ids = _prefab(guids, "PalletJack", None, ["Handle", "Fork_L", "Fork_R", "Wheel_F", "Wheel_L", "Wheel_R"], 4700000)
    files["Assets/Prefabs/Forklift.prefab"] = forklift
    files["Assets/Prefabs/Forklift.prefab.meta"] = _meta(guids["Forklift"], "PrefabImporter", "")
    files["Assets/Prefabs/PalletJack.prefab"] = jack
    files["Assets/Prefabs/PalletJack.prefab.meta"] = _meta(guids["PalletJack"], "PrefabImporter", "")

    scene = _Scene(guids, 100000)
    _, root = scene.game_object("Warehouse", None, (0, 0, 0))
    _, env = scene.game_object("Environment", root, (0, 0, 0))
    _, docks = scene.game_object("Docks", root, (0, 0, -30))
    _, conveyors = scene.game_object("Conveyors", root, (0, 0.6, -12))
    _, vehicles = scene.game_object("Vehicles", root, (4, 0, -20))
    materials = ["mat_wood", "mat_steel", "mat_plastic"]
    shift = random.Random(SEED + 2)
    crates = racks = 0
    service_bay = None
    for hall_no, hall in enumerate(("Hall_A", "Hall_B")):
        _, hall_tr = scene.game_object(hall, env, (hall_no * 60, 0, 0))
        for aisle_no in range(1, 4):
            _, aisle_tr = scene.game_object(f"Aisle_{aisle_no:02d}", hall_tr, (aisle_no * 6, 0, 0))
            for rack_no in range(1, 6):
                rack_go, rack_tr = scene.game_object(f"Rack_{rack_no:02d}", aisle_tr, (0, 0, rack_no * 3.5))
                racks += 1
                scene.script(rack_go, "RackLabel", [("aisleCode", f"{hall[-1]}{aisle_no:02d}"), ("rackNumber", str(rack_no)),
                                                    ("heavyGoods", "1" if rng.random() < 0.2 else "0")])
                for shelf_no in range(1, 4):
                    _, shelf_tr = scene.game_object(f"Shelf_{shelf_no}", rack_tr, (0, shelf_no * 1.2, 0))
                    for crate_no in range(rng.choice([1, 1, 2])):
                        pos = (round(rng.uniform(-0.9, 0.9), 2), 0.05, round(rng.uniform(-0.3, 0.3), 2))
                        if moved and shift.random() < 0.8:
                            pos = (round(pos[0] + shift.choice([-0.15, 0.1, 0.25]), 2), 0.08, pos[2])
                        go, _ = scene.game_object("Crate" if crate_no == 0 else "Crate_B", shelf_tr, pos)
                        scene.mesh(go, guids["mesh_crate"], guids[rng.choice(materials)])
                        crates += 1
        if hall == "Hall_B":
            _, service_bay = scene.game_object("ServiceBay", hall_tr, (30, 0, 22))
    # conveyor: a chain of segments
    segments: list[tuple[int, int]] = []
    for i in range(24):
        go, _ = scene.game_object(f"Segment_{i:02d}", conveyors, (i * 1.5, 0, 0))
        scene.mesh(go, guids["mesh_beam"], guids["mat_steel"])
        segments.append((go, scene.script(go, "ConveyorSegment", [("beltSpeed", ("0.9" if moved else "0.8") if i % 6 else "1.1"), ("segmentIndex", str(i)),
                                                                  ("next", "{fileID: 0}")])))
    for (_, mb), (_, nxt) in zip(segments, segments[1:]):
        scene.set_field(mb, "next", f"{{fileID: {nxt}}}")
    # gates: two under Docks, one deep inside hall B; lamps carry a script with a similar name
    gate_paths = {}
    for (name, gate_id, seconds, queue), (parent, place) in zip(GATES, [(docks, "North"), (docks, "East"), (service_bay, None)]):
        holder = parent
        path = "Warehouse/Docks"
        if place:
            _, holder = scene.game_object(place, parent, (0 if place == "North" else 18, 0, 0))
            path += "/" + place
        else:
            path = "Warehouse/Environment/Hall_B/ServiceBay"
        go, _ = scene.game_object(name, holder, (0, 0, 0.5))
        scene.mesh(go, guids["mesh_block"], guids["mat_steel"])
        gate_mb = scene.script(go, "DockGate", [("gateId", gate_id), ("openDurationSeconds", seconds), ("maxQueueLength", str(queue)),
                                                ("linkedConveyor", f"{{fileID: {segments[len(gate_paths) * 9][1]}}}")])
        gate_paths[name] = path + "/" + name
        if place:
            lamp, _ = scene.game_object(f"GateLamp_{place}", holder, (0, 4.2, 0.5))
            scene.script(lamp, "DockGateIndicator", [("gate", f"{{fileID: {gate_mb}}}"), ("busyColor", "{r: 1, g: 0, b: 0, a: 1}"),
                                                     ("blinkInterval", "0.5")])
    # prefab instances under Vehicles
    extra_docs = ""
    instances = [("Forklift_Day", "Forklift", fork_ids, (0, 0, 0), []),
                 ("Forklift_Night", "Forklift", fork_ids, (12.5, 0, -3), FORKLIFT_OVERRIDES),
                 ("PalletJack_01", "PalletJack", jack_ids, (3, 0, 6), [])]
    for n, (name, prefab, ids, pos, overrides) in enumerate(instances):
        inst, stripped_tr = 900000 + n * 20, 900001 + n * 20
        ids = dict(ids, controller=ids.get("controller", 0))
        extra_docs += _prefab_instance(inst, vehicles, guids[prefab], ids, name, pos, overrides)
        extra_docs += _stripped(stripped_tr, "Transform", 4, ids["root_tr"], guids[prefab], inst)
        scene.transforms[vehicles]["children"].append(stripped_tr)
    extra_docs += f"--- !u!1660057539 &9223372036854775807\nSceneRoots:\n  m_ObjectHideFlags: 0\n  m_Roots:\n  - {{fileID: {root}}}\n"
    files["Assets/Scenes/Warehouse.unity"] = scene.text(_SCENE_SETTINGS, extra_docs)
    files["Assets/Scenes/Warehouse.unity.meta"] = _meta(guids["Warehouse"], "DefaultImporter", "")
    facts = {"scene_objects": len(scene.components) + len(instances), "scene_chars": len(files["Assets/Scenes/Warehouse.unity"]),
             "crates": crates, "racks": racks, "dock_gate_objects": gate_paths,
             "gate_service_openDurationSeconds": "7.5", "forklift_night_overrides": dict(FORKLIFT_OVERRIDES),
             "forklift_prefab_defaults": FORKLIFT_DEFAULTS, "forklift_prefab_guid": guids["Forklift"]}
    return files, facts


# --------------------------------------------------------------------------------------------
# JSON and CSV
# --------------------------------------------------------------------------------------------

_CITIES = [("DE", "20457", "Hamburg"), ("DE", "50667", "Koeln"), ("DE", "80331", "Muenchen"), ("AT", "1010", "Wien"),
           ("NL", "3011", "Rotterdam"), ("PL", "00-001", "Warszawa"), ("DK", "1050", "Kobenhavn"), ("CH", "8001", "Zuerich")]
_CARRIERS = [("NORDPAK", "standard"), ("NORDPAK", "express"), ("KURIER-EXPRESS", "overnight"), ("SPEDITION-HAAS", "pallet")]


def _json_export() -> tuple[str, dict]:
    rng = random.Random(SEED + 3)
    start = dt.datetime(2026, 10, 1, 6, 0, 0)
    count = 520
    picks = rng.sample(range(20, count - 20), 10)
    no_delivery, before_shipping, bad_weight = picks[:4], picks[4:7], picks[7:]
    items = []
    for i in range(count):
        created = start + dt.timedelta(minutes=i * 97 + rng.randint(0, 60))
        shipped = created + dt.timedelta(hours=rng.randint(3, 40), minutes=rng.randint(0, 59))
        delivered = shipped + dt.timedelta(hours=rng.randint(18, 96), minutes=rng.randint(0, 59))
        status = rng.choices(["delivered", "in_transit", "created", "returned"], [70, 15, 8, 7])[0]
        if i in picks:
            status = "delivered"
        carrier = rng.choice(_CARRIERS)
        country, zip_code, city = rng.choice(_CITIES)
        parcels = [{"no": n + 1, "weight_kg": round(rng.uniform(0.1, 31.5), 1),
                    "dims_cm": [rng.choice([20, 30, 40, 60]), rng.choice([20, 30, 40]), rng.choice([10, 20, 30])]}
                   for n in range(rng.choice([1, 1, 1, 2, 3]))]
        stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
        item = {
            "id": f"SHP-{100000 + i * 7 + 3:06d}",
            "order_id": f"ORD-{rng.randint(10000, 99999)}",
            "status": status,
            "carrier": {"code": carrier[0], "service": carrier[1], "tracking": "%s%010d" % (carrier[0][:2], rng.randint(0, 9999999999))},
            "destination": {"country": country, "zip": zip_code, "city": city},
            "parcels": parcels,
            "timestamps": {"created": stamp(created),
                           "shipped": stamp(shipped) if status != "created" else None,
                           "delivered": stamp(delivered) if status in ("delivered", "returned") else None},
            "value": {"net": round(rng.uniform(15, 2400), 2), "currency": "EUR"},
        }
        if i in no_delivery:
            item["timestamps"]["delivered"] = None
        if i in before_shipping:
            item["timestamps"]["delivered"] = stamp(shipped - dt.timedelta(hours=rng.randint(2, 30)))
        if i in bad_weight:
            item["parcels"][-1]["weight_kg"] = [0.0, -2.5, -11.0][bad_weight.index(i)]
        items.append(item)
    text = json.dumps({"exported_at": "2026-12-08T23:10:00Z", "source": "lagerwerk-shipping", "count": count, "items": items}, indent=2) + "\n"
    ident = lambda idx: sorted(items[i]["id"] for i in idx)
    return text, {"chars": len(text), "items": count, "delivered_without_timestamp": ident(no_delivery),
                  "delivered_before_shipped": ident(before_shipping), "non_positive_weight": ident(bad_weight)}


def _csv_movements() -> tuple[str, dict]:
    rng = random.Random(SEED + 4)
    start = dt.datetime(2026, 9, 1, 5, 30, 0)
    lines = ["movement_id,timestamp,sku,warehouse,type,quantity,unit_cost,status,operator"]
    rejected = 0
    best = (0, "")
    per_wh: dict[str, int] = {}
    total = 3600
    top_row = rng.randint(500, total - 500)
    for i in range(total):
        when = start + dt.timedelta(minutes=i * 37 + rng.randint(0, 30))
        kind = rng.choices(["inbound", "outbound", "transfer", "adjustment"], [35, 45, 15, 5])[0]
        qty = rng.randint(1, 940)
        if kind != "inbound" and rng.random() < 0.02:
            qty = rng.randint(950, 999)             # larger numbers exist, but not as inbound
        status = rng.choices(["booked", "pending", "rejected"], [88, 8, 4])[0]
        wh = rng.choice(["HH1", "HH2", "K1", "M1", "W1"])
        ident = f"MV-{i + 1:07d}"
        if i == top_row:
            kind, qty = "inbound", 947
        if status == "rejected":
            rejected += 1
            per_wh[wh] = per_wh.get(wh, 0) + 1
        if kind == "inbound" and qty > best[0]:
            best = (qty, ident)
        lines.append(f"{ident},{when:%Y-%m-%d %H:%M:%S},SKU-{rng.randint(1000, 1400)},{wh},{kind},{qty},"
                     f"{rng.uniform(0.4, 180):.2f},{status},op{rng.randint(1, 24):02d}")
    text = "\n".join(lines) + "\n"
    return text, {"chars": len(text), "rows": total, "rejected": rejected, "max_inbound_quantity": best[0],
                  "max_inbound_id": best[1], "rejected_per_warehouse": per_wh}


def _compose(db_image: str) -> str:
    return f'''services:
  gateway:
    image: nginx:1.27-alpine
    ports:
      - "8080:80"
    depends_on:
      - api
    networks: [front]
  api:
    build: ../src
    environment:
      DB_HOST: db
      CACHE_URL: redis://cache:6379
      LOG_LEVEL: info
    depends_on:
      - db
      - cache
    networks: [front, back]
  worker:
    build:
      context: ..
      dockerfile: deploy/worker.Dockerfile
    environment:
      QUEUE_URL: amqp://queue:5672
      API_URL: http://api:8000
    depends_on:
      - api
      - queue
    networks: [back]
  db:
    image: {db_image}
    volumes:
      - dbdata:/var/lib/postgresql/data
    networks: [back]
  cache:
    image: redis:7.2
    networks: [back]
  queue:
    image: rabbitmq:3.13-management
    ports:
      - "15672:15672"
    networks: [back]
networks:
  front: {{}}
  back: {{}}
volumes:
  dbdata: {{}}
'''


CSPROJ = '''<Project Sdk="Microsoft.NET.Sdk">

  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
    <Nullable>disable</Nullable>
    <LangVersion>12</LangVersion>
    <RootNamespace>Lagerwerk</RootNamespace>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>

  <ItemGroup>
    <PackageReference Include="Newtonsoft.Json" Version="13.0.3" />
    <PackageReference Include="Npgsql" Version="8.0.2" />
    <PackageReference Include="Serilog" Version="3.1.1" />
    <PackageReference Include="Serilog.Sinks.Console" Version="5.0.1" />
  </ItemGroup>

  <ItemGroup>
    <ProjectReference Include="..\\Lagerwerk.Contracts\\Lagerwerk.Contracts.csproj" />
  </ItemGroup>

</Project>
'''


# --------------------------------------------------------------------------------------------
# Noise for the diffs
# --------------------------------------------------------------------------------------------

def _lock(version: int) -> str:
    """package-lock.json; a higher `version` bumps more packages."""
    rng = random.Random(SEED + 5)
    words = ["ansi", "array", "async", "buffer", "chalk", "color", "debug", "emit", "fast", "glob", "graceful", "http",
             "is", "json", "lodash", "mime", "node", "object", "path", "queue", "regex", "safe", "stream", "tiny", "util", "yaml"]
    tails = ["parse", "utils", "core", "types", "plus", "lite", "x", "js", "kit", "tools"]
    names = sorted({f"{rng.choice(words)}-{rng.choice(tails)}" for _ in range(400)})[:140]
    packages: dict[str, dict] = {"": {"name": "lagerwerk-web", "version": "1.%d.0" % (3 + version), "license": "UNLICENSED"}}
    for idx, name in enumerate(names):
        r = random.Random(SEED * 31 + idx)
        major, minor, patch = r.randint(0, 9), r.randint(0, 20), r.randint(0, 12)
        bumps = sum(1 for v in range(1, version + 1) if random.Random(SEED + idx * 13 + v).random() < 0.22)
        patch += bumps
        digest = random.Random(SEED + idx * 101 + bumps).randbytes(64)
        packages[f"node_modules/{name}"] = {
            "version": f"{major}.{minor}.{patch}",
            "resolved": f"https://registry.npmjs.org/{name}/-/{name}-{major}.{minor}.{patch}.tgz",
            "integrity": "sha512-" + base64.b64encode(digest).decode("ascii"),
            "dev": r.random() < 0.4,
        }
    return json.dumps({"name": "lagerwerk-web", "version": "1.%d.0" % (3 + version), "lockfileVersion": 3, "requires": True,
                       "packages": packages}, indent=2) + "\n"


def _minified(version: int) -> str:
    rng = random.Random(SEED + 6)
    parts = []
    for i in range(900):
        r = random.Random(SEED + 7 + i + (1000 * version if i % (9 - 2 * version) == 0 and version else 0))
        a, b, c = (chr(97 + r.randint(0, 25)) for _ in range(3))
        parts.append(rng.choice([
            f"function {a}{i}({b},{c}){{return {b}.{c}?{b}.{c}({r.randint(0, 99)}):{c}}}",
            f"var {a}{i}={b}=>{b}&&{b}.length>{r.randint(0, 9)}?{b}[{r.randint(0, 5)}]:void 0;",
            f"{a}{i}.prototype.{b}=function({c}){{this._{c}={c}||{r.randint(0, 255)};return this}};",
        ]))
    return "!function(){\"use strict\";" + "".join(parts) + "}();\n"


# --------------------------------------------------------------------------------------------
# Source files the history changes
# --------------------------------------------------------------------------------------------

def _dock_scheduler(version: int) -> str:
    """version 0: first commit; 1: MaxParallelDocks raised (tag v1.1); 2: last commit, with the bug."""
    docks = 4 if version == 0 else 6
    if version < 2:
        reserve = '''        /// <summary>Reserves the first free dock for the given time.</summary>
        public DockSlot Reserve(string carrier, DateTime start, int durationMinutes)
        {
            if (durationMinutes <= 0)
            {
                throw new ArgumentOutOfRangeException(nameof(durationMinutes));
            }
            DateTime end = start.AddMinutes(durationMinutes);
            int dock = FindFreeDock(start, end);
            if (dock < 0)
            {
                _audit.Record("dock.full", carrier, start.ToString("s"));
                return null;
            }
            var slot = new DockSlot { Id = "D" + dock + "-" + (_slots.Count + 1), Dock = dock, Carrier = carrier, Start = start, End = end };
            _slots.Add(slot);
            _audit.Record("dock.reserved", carrier, slot.Id);
            return slot;
        }
'''
        release = ""
    else:
        reserve = '''        /// <summary>Reserves the first free dock for the given time.</summary>
        public DockSlot Reserve(string carrier, DateTime start, int durationMinutes)
        {
            if (durationMinutes <= 0)
            {
                throw new ArgumentOutOfRangeException(nameof(durationMinutes));
            }
            TimeSpan length = TimeSpan.FromHours(durationMinutes);
            DateTime end = start + length;
            int dock = FindFreeDock(start, end);
            if (dock < 0)
            {
                _audit.Record("dock.full", carrier, start.ToString("s"));
                return null;
            }
            var slot = new DockSlot { Id = NextId(dock), Dock = dock, Carrier = carrier, Start = start, End = end };
            _slots.Add(slot);
            _audit.Record("dock.reserved", carrier, slot.Id + " for " + length.TotalMinutes + " min");
            return slot;
        }

        /// <summary>Gives a slot back, for example when a truck is cancelled.</summary>
        public bool Release(string slotId)
        {
            int index = _slots.FindIndex(s => s.Id == slotId);
            if (index < 0)
            {
                return false;
            }
            _audit.Record("dock.released", _slots[index].Carrier, slotId);
            _slots.RemoveAt(index);
            return true;
        }

        private string NextId(int dock)
        {
            _sequence++;
            return "D" + dock + "-" + _sequence;
        }
'''
        release = "        private int _sequence;\n"
    return f'''using System;
using System.Collections.Generic;

namespace Lagerwerk
{{
    public sealed class DockSlot
    {{
        public string Id {{ get; set; }}
        public int Dock {{ get; set; }}
        public string Carrier {{ get; set; }}
        public DateTime Start {{ get; set; }}
        public DateTime End {{ get; set; }}
    }}

    /// <summary>Assigns arriving trucks to dock slots.</summary>
    public sealed class DockScheduler
    {{
        /// <summary>Docks that can be served at the same time.</summary>
        public const int MaxParallelDocks = {docks};

        private readonly List<DockSlot> _slots = new List<DockSlot>();
        private readonly AuditTrail _audit;
{release}
        public DockScheduler(AuditTrail audit)
        {{
            _audit = audit ?? throw new ArgumentNullException(nameof(audit));
        }}

{reserve}
        /// <summary>Number of the first dock without an overlapping slot, or -1.</summary>
        private int FindFreeDock(DateTime start, DateTime end)
        {{
            for (int dock = 1; dock <= MaxParallelDocks; dock++)
            {{
                bool taken = false;
                foreach (DockSlot slot in _slots)
                {{
                    if (slot.Dock == dock && slot.Start < end && start < slot.End)
                    {{
                        taken = true;
                        break;
                    }}
                }}
                if (!taken)
                {{
                    return dock;
                }}
            }}
            return -1;
        }}

        public IReadOnlyList<DockSlot> SlotsOn(DateTime day)
        {{
            var result = new List<DockSlot>();
            foreach (DockSlot slot in _slots)
            {{
                if (slot.Start.Date == day.Date)
                {{
                    result.Add(slot);
                }}
            }}
            result.Sort((a, b) => a.Start.CompareTo(b.Start));
            return result;
        }}
    }}
}}
'''


def _restock(version: int) -> str:
    """version 0: first commit; 1: safety_factor (tag v1.1); 2: last commit, lead time."""
    if version == 0:
        signature = "def plan_restock(stock: dict[str, int], daily_demand: dict[str, float], min_days: int = 7) -> dict[str, int]:"
        doc = '    """Units to order per SKU so that the stock lasts `min_days`."""'
        target = "        target = math.ceil(demand * min_days)"
    elif version == 1:
        signature = ("def plan_restock(stock: dict[str, int], daily_demand: dict[str, float], min_days: int = 7,\n"
                     "                 safety_factor: float = 1.5) -> dict[str, int]:")
        doc = '    """Units to order per SKU so that the stock lasts `min_days`, with a safety margin."""'
        target = "        target = math.ceil(demand * min_days * safety_factor)"
    else:
        signature = ("def plan_restock(stock: dict[str, int], daily_demand: dict[str, float], min_days: int = 7,\n"
                     "                 safety_factor: float = 1.5, lead_time_days: int = 3) -> dict[str, int]:")
        doc = ('    """Units to order per SKU so that the stock lasts `min_days` after the delivery arrives,\n'
               '    with a safety margin. `lead_time_days` is how long the supplier needs."""')
        target = "        target = math.ceil(demand * (min_days + lead_time_days) * safety_factor)"
    return f'''"""Restock proposal for the purchasing team."""
from __future__ import annotations

import logging
import math

log = logging.getLogger("lagerwerk.restock")

PACK_SIZE = 12


{signature}
{doc}
    orders: dict[str, int] = {{}}
    for sku, demand in sorted(daily_demand.items()):
        if demand <= 0:
            continue
{target}
        missing = target - stock.get(sku, 0)
        if missing <= 0:
            continue
        packs = math.ceil(missing / PACK_SIZE)
        orders[sku] = packs * PACK_SIZE
        log.info("restock %s: %d units", sku, orders[sku])
    return orders


def summarize(orders: dict[str, int]) -> str:
    if not orders:
        return "nothing to order"
    return ", ".join(f"{{sku}} x{{units}}" for sku, units in sorted(orders.items()))
'''


# --------------------------------------------------------------------------------------------
# Delta scenarios
# --------------------------------------------------------------------------------------------

_M_DECIMAL = re.compile(r"^        (?:public|private|internal) decimal (\w+)\(string \w+Key, int divisor\)\n", re.M)
_M_BOOL = re.compile(r"^        (?:public|private|internal) bool (\w+)\(string \w+Key, int amount\)\n", re.M)


def _methods(text: str, pattern: re.Pattern) -> list[tuple[str, int, int]]:
    """(name, start, end) of every generated method of one template; end is behind its closing brace."""
    found = []
    for m in pattern.finditer(text):
        end = text.index("\n        }\n", m.end()) + len("\n        }\n")
        found.append((m.group(1), m.start(), end))
    return found


def _line_no(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _sub_in(text: str, start: int, end: int, pattern: str, repl: str, count: int) -> str:
    body, n = re.subn(pattern, repl, text[start:end])
    if n != count:
        raise ValueError(f"{pattern}: {n} matches instead of {count}")
    return text[:start] + body + text[end:]


def _scenario_a(planner: str) -> tuple[str, dict]:
    """Three edits in ShipmentPlanner.cs."""
    carrier_at = planner.index("        private string ChooseCarrier(")
    name, start, end = [m for m in _methods(planner, _M_DECIMAL) if m[2] < carrier_at][1]
    cap = re.search(r"if \(total > ([\d.]+m)\)", planner[start:end]).group(1)
    same_cap = sum(1 for _, s, e in _methods(planner, _M_DECIMAL) if f"total > {cap})" in planner[s:e])
    out = _sub_in(planner, start, end, re.escape(cap), "9999.0m", 2)
    old_if = "            if (quote != null && quote.Net >= 2500m)\n"
    old_ret = '                return "KURIER-EXPRESS";\n'
    if out.count(old_if) != 1 or out.count(old_ret) != 1:
        raise ValueError("ChooseCarrier is not unique")
    out = out.replace(old_if, "            // Threshold before: 2500m\n            if (quote != null && quote.Net >= 3000m)\n")
    out = out.replace(old_ret, '                return "KURIER-PRIO";\n')
    return out, {"path": "src/Lagerwerk/ShipmentPlanner.cs", "cap_method": name, "cap_method_line": _line_no(planner, start),
                 "old_cap": cap, "methods_with_same_cap": same_cap, "choose_carrier_line": _line_no(planner, carrier_at)}


def _scenario_b(pricing: str) -> tuple[str, str, str, dict]:
    """tools/retune.py, the file after the script, the expected file, facts."""
    decimals, bools = _methods(pricing, _M_DECIMAL), _methods(pricing, _M_BOOL)
    m1, m2, m3 = decimals[0], bools[len(bools) // 2], decimals[-1]
    if m1 == m3:
        raise ValueError("PricingEngine.cs has too few matching methods")
    mult = re.search(r"entry\.Value \* ([\d.]+)m;", pricing[m1[1]:m1[2]])
    limit = re.search(r"current < (\d+)\)", pricing[m2[1]:m2[2]])
    event = re.search(r'_audit\.Record\("([^"]+)"', pricing[m3[1]:m3[2]])
    new_mult = "1.40" if mult.group(1) != "1.40" else "1.45"
    new_limit = "30" if limit.group(1) != "30" else "36"
    lines = {
        "multiplier": _line_no(pricing, m1[1] + mult.start()),
        "threshold": _line_no(pricing, m2[1] + limit.start()),
        "event": _line_no(pricing, m3[1] + event.start()),
    }
    script = f'''"""Applies the pricing parameters agreed for the next quarter to src/Lagerwerk/PricingEngine.cs."""
import re
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "src" / "Lagerwerk" / "PricingEngine.cs"

# (line number, what to look for in that line, replacement)
CHANGES = [
    ({lines["multiplier"]}, r"entry\\.Value \\* [0-9.]+m;", "entry.Value * {new_mult}m;"),
    ({lines["threshold"]}, r"current < [0-9]+\\)", "current < {new_limit})"),
    ({lines["event"]}, r'_audit\\.Record\\("[^"]+"', '_audit.Record("pricing.total"'),
]


def main() -> int:
    lines = TARGET.read_bytes().decode("utf-8").split("\\n")
    for number, pattern, replacement in CHANGES:
        changed, hits = re.subn(pattern, replacement, lines[number - 1])
        if hits != 1:
            print(f"Zeile {{number}} passt nicht zum erwarteten Stand, nichts geschrieben.")
            return 1
        lines[number - 1] = changed
    TARGET.write_bytes("\\n".join(lines).encode("utf-8"))
    print(f"{{len(CHANGES)}} Zeilen in src/Lagerwerk/PricingEngine.cs angepasst.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
    rows = pricing.split("\n")
    after = list(rows)
    after[lines["multiplier"] - 1] = after[lines["multiplier"] - 1].replace(f"* {mult.group(1)}m;", f"* {new_mult}m;")
    after[lines["threshold"] - 1] = after[lines["threshold"] - 1].replace(f"current < {limit.group(1)})", f"current < {new_limit})")
    expected = "\n".join(after)
    after[lines["event"] - 1] = after[lines["event"] - 1].replace(f'"{event.group(1)}"', '"pricing.total"')
    scripted = "\n".join(after)
    if sum(1 for a, b in zip(rows, after) if a != b) != 3:
        raise ValueError("retune.py would not change exactly three lines")
    facts = {"path": "src/Lagerwerk/PricingEngine.cs", "lines": lines,
             "multiplier": {"method": m1[0], "old": mult.group(1), "new": new_mult},
             "threshold": {"method": m2[0], "old": limit.group(1), "new": new_limit},
             "event": {"method": m3[0], "old": event.group(1), "new": "pricing.total"}}
    return script, scripted, expected, facts


def _scenario_c(files: dict[str, str]) -> tuple[str, dict]:
    processor = files["src/Lagerwerk/OrderProcessor.cs"]
    bools = _methods(processor, _M_BOOL)
    name, start, end = bools[len(bools) // 2]
    limit = re.search(r"current < (\d+)\)", processor[start:end]).group(1)
    modulo = re.search(r"current % (\d+) == 0", processor[start:end]).group(1)
    out = _sub_in(processor, start, end, rf"current < {limit}\)", f"current < {int(limit) * 2})", 1)
    out = _sub_in(out, start, end + 4, rf"current % {modulo} == 0", "current % 7 == 0", 1)
    last = {}
    for path in ("src/Lagerwerk/InventoryLedger.cs", "src/Lagerwerk/PricingEngine.cs", "src/Lagerwerk/ShipmentPlanner.cs"):
        last[path] = re.findall(r"^        (?:public|private|internal)(?: static)? [\w<>\[\]]+ (\w+)\(", files[path], re.M)[-1]
    last["lagerwerk_tools/sync.py"] = re.findall(r"^def (\w+)\(", files["lagerwerk_tools/sync.py"], re.M)[-1]
    same = sum(1 for _, s, e in bools if f"current < {limit})" in processor[s:e])
    return out, {"path": "src/Lagerwerk/OrderProcessor.cs", "method": name, "method_line": _line_no(processor, start),
                 "old_threshold": limit, "new_threshold": str(int(limit) * 2), "old_modulo": modulo,
                 "methods_with_same_threshold": same, "last_methods": last}


# --------------------------------------------------------------------------------------------
# Assembly and history
# --------------------------------------------------------------------------------------------

README_ADDITION = '''- `Assets/` Unity project part: scene `Scenes/Warehouse.unity`, prefabs, scripts
- `data/` exports: `shipments_export.json`, `stock_movements.csv`
- `deploy/docker-compose.yml` local stack
- `tools/retune.py` applies agreed pricing parameters to `PricingEngine.cs`
'''
GITIGNORE = "__pycache__/\n*.pyc\n"


def build(base: dict[str, str]) -> tuple[dict[str, str], list[dict], dict, dict[str, dict[str, str]]]:
    """From the files of the first part: the files of the last commit, the commits, the facts and
    the expected files of the delta scenarios ({task id: {path: text}})."""
    unity_old, _ = _unity(moved=False)
    unity_new, unity_facts = _unity(moved=True)
    json_text, json_facts = _json_export()
    csv_text, csv_facts = _csv_movements()
    script, scripted, expected_b, facts_b = _scenario_b(base["src/Lagerwerk/PricingEngine.cs"])
    readme = base["README.md"]

    first = dict(base)
    first.update(unity_old)
    first.update({
        ".gitignore": GITIGNORE,
        "data/shipments_export.json": json_text,
        "data/stock_movements.csv": csv_text,
        "deploy/docker-compose.yml": _compose("postgres:15"),
        "src/Lagerwerk/Lagerwerk.csproj": CSPROJ,
        "src/Lagerwerk/DockScheduler.cs": _dock_scheduler(0),
        "lagerwerk_tools/restock.py": _restock(0),
        "tools/retune.py": script,
        "web/package-lock.json": _lock(0),
        "web/dist/app.min.js": _minified(0),
    })
    meta = lambda files, name, order: {f"Assets/Scripts/{name}.cs.meta": files[f"Assets/Scripts/{name}.cs.meta"].replace(
        "executionOrder: 0", f"executionOrder: {order}")}
    second = {"lagerwerk_tools/restock.py": _restock(1), "README.md": readme + README_ADDITION}
    second.update(meta(first, "RackLabel", -50))
    second.update(meta(first, "ConveyorSegment", 20))
    third = {"src/Lagerwerk/DockScheduler.cs": _dock_scheduler(1), "deploy/docker-compose.yml": _compose("postgres:16"),
             "web/package-lock.json": _lock(1), "web/dist/app.min.js": _minified(1)}
    fourth = {"src/Lagerwerk/DockScheduler.cs": _dock_scheduler(2), "lagerwerk_tools/restock.py": _restock(2),
              "Assets/Scenes/Warehouse.unity": unity_new["Assets/Scenes/Warehouse.unity"],
              "web/package-lock.json": _lock(2), "web/dist/app.min.js": _minified(2)}
    fourth.update(meta(first, "DockGate", 10))
    fourth.update(meta(first, "DockGateIndicator", 15))
    fourth.update(meta(first, "ForkliftController", 30))
    fourth["Assets/Prefabs/Forklift.prefab.meta"] = first["Assets/Prefabs/Forklift.prefab.meta"].replace("userData: ", "userData: night-shift")
    commits = [
        {"message": "Import des Projektstands", "date": "2026-11-02T09:00:00+01:00", "files": first, "tag": "v1.0"},
        {"message": "Nachschub: Sicherheitsfaktor, README ergänzt", "date": "2026-11-12T14:20:00+01:00", "files": second},
        {"message": "Sechs Docks parallel, Postgres 16, Web-Abhängigkeiten", "date": "2026-11-24T11:05:00+01:00", "files": third, "tag": "v1.1"},
        {"message": "Dock-Slots freigeben, Nachschub mit Lieferzeit, Szene und Web-Stand", "date": "2026-12-07T16:40:00+01:00", "files": fourth},
    ]
    head: dict[str, str] = {}
    for commit in commits:
        head.update(commit["files"])

    expected_a, facts_a = _scenario_a(head["src/Lagerwerk/ShipmentPlanner.cs"])
    expected_c, facts_c = _scenario_c(head)
    changed = lambda a, b: sorted(set(commits[a]["files"]) | set(commits[b]["files"])) if a != b else sorted(commits[a]["files"])
    facts = {
        "unity": unity_facts, "json": json_facts, "csv": csv_facts,
        "sizes": {p: len(head[p]) for p in sorted(head) if p not in base},
        "git": {"commits": [c["message"] for c in commits], "files_last_commit": sorted(fourth),
                "files_v1.0_to_v1.1": changed(1, 2), "count_v1.0_to_v1.1": len(changed(1, 2)),
                "scene_lines_changed_last_commit": sum(1 for a, b in zip(unity_old["Assets/Scenes/Warehouse.unity"].split("\n"),
                                                                         unity_new["Assets/Scenes/Warehouse.unity"].split("\n")) if a != b)},
        "delta_a": facts_a, "delta_b": facts_b, "delta_c": facts_c,
    }
    expected = {"delta_a": {facts_a["path"]: expected_a}, "delta_b": {facts_b["path"]: expected_b},
                "delta_c": {facts_c["path"]: expected_c}}
    # self-check: the script does what the expected file assumes
    if scripted == expected_b or scripted.count("pricing.total") != 1:
        raise ValueError("scenario B is not consistent")
    return head, commits, facts, expected


def git_env() -> dict[str, str]:
    """Environment for git without the user's or the system's configuration."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                "GIT_AUTHOR_NAME": "Lagerwerk Dev", "GIT_AUTHOR_EMAIL": "dev@lagerwerk.example",
                "GIT_COMMITTER_NAME": "Lagerwerk Dev", "GIT_COMMITTER_EMAIL": "dev@lagerwerk.example"})
    return env


def build_repo(target: Path, commits: list[dict]) -> str:
    """Create the project as a git repository in `target` (must be empty or missing). Returns the id of HEAD."""
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    env = git_env()

    def git(*args: str, date: str | None = None) -> str:
        e = dict(env, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date) if date else env
        done = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", "gc.auto=0", *args],
                              cwd=target, env=e, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip() or done.stdout.strip()}")
        return done.stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "core.autocrlf", "false")         # also for the sessions, whatever their own configuration says
    git("config", "core.safecrlf", "false")
    for commit in commits:
        for rel, text in commit["files"].items():
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(text.encode("utf-8"))
        git("add", "-A")
        git("commit", "-q", "-m", commit["message"], date=commit["date"])
        if commit.get("tag"):
            git("tag", commit["tag"])
    return git("rev-parse", "HEAD")
