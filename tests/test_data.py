"""Tests for the data reader. All samples are invented."""
import base64
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin" / "lib"))

from codeparsec.engine.data import commands, detect, loaders, structure, table, textio, unity_yaml  # noqa: E402

HAS_YAML = loaders.yaml_available()
needs_yaml = unittest.skipUnless(HAS_YAML, "PyYAML is not installed")

SHOP = {
    "name": "shop",
    "version": 3,
    "users": [{"id": i, "name": f"user{i}", "tags": ["a", "b"], **({"note": None} if i % 7 == 0 else {})} for i in range(240)],
    "limits": {"cpu": 2, "memory": "512M"},
    "matrix": [[1, 2], [3, 4]],
    "primes": [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37],
    "logo": base64.b64encode(bytes(range(256)) * 8).decode(),
    "about": "Lorem ipsum dolor sit amet " * 20,
    "nested": {"a": {"b": {"c": {"d": {"e": {"f": "bottom", "g": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]}}}}}},
    "key.with.dots": {"x": 1},
}

JSONC = """{
  // build settings, "quoted" in a comment
  "compilerOptions": {
    "target": "es2022", /* block
    comment */
    "paths": {"@app/*": ["src/*"],},
    "url": "http://example.test/a//b",
  },
  "include": ["src", "tests",],
}
"""

COMPOSE = """services:
  web:
    image: nginx:1.25
    ports:
      - "8080:80"
      - target: 443
        published: 8443
        protocol: tcp
    volumes:
      - ./html:/usr/share/nginx/html:ro
      - type: volume
        source: cache
        target: /var/cache
    networks: [front]
    depends_on:
      api:
        condition: service_healthy
  api:
    build:
      context: ./api
      dockerfile: Dockerfile.dev
    environment:
      - DB_PASSWORD=hunter2hunter2
      - LOG_LEVEL=debug
    env_file: .env
    networks:
      - front
      - back
    depends_on: [db]
    restart: unless-stopped
  db:
    image: postgres:16
    environment:
      POSTGRES_PASSWORD: supersecretvalue
      POSTGRES_DB: shop
    volumes:
      - pgdata:/var/lib/postgresql/data
    networks: [back]
volumes:
  pgdata: {}
  cache: {}
networks:
  front: {}
  back: {}
"""

MULTI_YAML = """apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  ports:
    - port: 80
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 3
  ref: !Ref SomeThing
"""

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<!-- a comment -->
<catalog xmlns="http://example.test/catalog" xmlns:x="http://example.test/extra" updated="2024-05-01">
  <shop x:region="eu">Nord</shop>
  <item id="1" x:state="new"><title>Lampe</title><price currency="EUR">19.90</price></item>
  <item id="2"><title>Tisch</title><price currency="EUR">120.00</price><x:note>schwer</x:note></item>
  <item id="3"><title>Stuhl</title><price currency="EUR">45.50</price></item>
  <item id="4"><title>Regal</title><price currency="EUR">80.00</price></item>
  <item id="5"><title>Bank</title><price currency="EUR">60.00</price></item>
</catalog>
"""

BOMB = """<?xml version="1.0"?>
<!DOCTYPE lolz [
  <!ENTITY lol "lol">
  <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
]>
<lolz>&lol2;</lolz>
"""

SDK_CSPROJ = """<Project Sdk="Microsoft.NET.Sdk.Web">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
    <Nullable>enable</Nullable>
    <OutputType>Exe</OutputType>
    <UserSecretsId>shop-1234</UserSecretsId>
  </PropertyGroup>
  <PropertyGroup Condition="'$(Configuration)' == 'Debug'">
    <DefineConstants>DEBUG;TRACE</DefineConstants>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Serilog" Version="3.1.1" />
    <PackageReference Include="Newtonsoft.Json">
      <Version>13.0.3</Version>
    </PackageReference>
    <PackageReference Include="Central.Package" />
  </ItemGroup>
  <ItemGroup>
    <ProjectReference Include="..\\Core\\Core.csproj" />
    <None Update="appsettings.json" />
  </ItemGroup>
</Project>
"""

OLD_CSPROJ = """<?xml version="1.0" encoding="utf-8"?>
<Project ToolsVersion="4.0" DefaultTargets="Build" xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <PropertyGroup>
    <OutputType>Library</OutputType>
    <RootNamespace>Game</RootNamespace>
    <AssemblyName>Assembly-CSharp</AssemblyName>
    <TargetFrameworkVersion>v4.7.1</TargetFrameworkVersion>
    <LangVersion>9.0</LangVersion>
  </PropertyGroup>
  <ItemGroup>
%s
  </ItemGroup>
  <ItemGroup>
    <Reference Include="UnityEngine">
      <HintPath>C:/Unity/Managed/UnityEngine.dll</HintPath>
    </Reference>
    <Reference Include="System" />
    <Reference Include="System.Core" />
  </ItemGroup>
  <Import Project="$(MSBuildToolsPath)\\Microsoft.CSharp.targets" />
  <Target Name="AfterBuild" />
</Project>
""" % "\n".join([f'    <Compile Include="Assets\\Scripts\\Ui\\View{i}.cs" />' for i in range(300)]
                + [f'    <Compile Include="Assets\\Plugins\\Net\\Socket{i}.cs" />' for i in range(112)])

SLNX = """<Solution>
  <Configurations>
    <BuildType Name="Debug" />
    <BuildType Name="Release" />
    <Platform Name="x64" />
  </Configurations>
  <Folder Name="/src/">
    <Project Path="src/App/App.csproj" />
    <Project Path="src/Core/Core.csproj" Type="Classic C#" />
  </Folder>
  <Folder Name="/docs/">
    <File Path="README.md" />
  </Folder>
  <Project Path="tests/App.Tests/App.Tests.csproj">
    <BuildDependency Project="src/App/App.csproj" />
  </Project>
</Solution>
"""

ORDERS = "id;kunde;betrag;datum;bezahlt;plz\n" + "".join(
    f"{i};{'Müller' if i % 3 else 'Schmidt'};{i * 2},50;2024-05-{i % 28 + 1:02d};{'ja' if i % 2 else 'nein'};{'' if i % 10 == 0 else f'0{1000 + i}'}\n"
    for i in range(1, 201))

SCRIPT_GUID = "3f2a9c1b5d6e7f80112233445566aaaa"
ANON_GUID = "9e8d7c6b5a4f3e2d1c0b9a8877665544"
PREFAB_GUID = "deadbeef00112233445566778899aabb"
MATERIAL_GUID = "aabbccdd00112233445566778899ffee"
UNITY_HEAD = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"


def _go(fid: int, name: str, comps: list[int], tag: str = "Untagged", layer: int = 0, active: int = 1) -> str:
    listed = "\n".join(f"  - component: {{fileID: {c}}}" for c in comps)
    return (f"--- !u!1 &{fid}\nGameObject:\n  m_ObjectHideFlags: 0\n  serializedVersion: 6\n  m_Component:\n{listed}\n"
            f"  m_Layer: {layer}\n  m_Name: {name}\n  m_TagString: {tag}\n  m_IsActive: {active}\n")


def _transform(fid: int, go: int, father: int, children: tuple = (), pos: tuple = (0, 0, 0)) -> str:
    kids = "  m_Children: []\n" if not children else "  m_Children:\n" + "".join(f"  - {{fileID: {c}}}\n" for c in children)
    return (f"--- !u!4 &{fid}\nTransform:\n  m_ObjectHideFlags: 0\n  m_GameObject: {{fileID: {go}}}\n"
            "  m_LocalRotation: {x: 0, y: 0, z: 0, w: 1}\n"
            f"  m_LocalPosition: {{x: {pos[0]}, y: {pos[1]}, z: {pos[2]}}}\n  m_LocalScale: {{x: 1, y: 1, z: 1}}\n"
            f"{kids}  m_Father: {{fileID: {father}}}\n")


def _scene() -> str:
    parts = [UNITY_HEAD,
             "--- !u!29 &1\nOcclusionCullingSettings:\n  m_ObjectHideFlags: 0\n  serializedVersion: 2\n",
             "--- !u!104 &2\nRenderSettings:\n  m_Fog: 0\n",
             _go(100, "Player", [101, 102, 103], tag="Player", layer=5),
             _transform(101, 100, 0, (201,), pos=(1, 2, 3)),
             "--- !u!114 &102\nMonoBehaviour:\n  m_ObjectHideFlags: 0\n  m_GameObject: {fileID: 100}\n  m_Enabled: 1\n"
             f"  m_EditorHideFlags: 0\n  m_Script: {{fileID: 11500000, guid: {SCRIPT_GUID}, type: 3}}\n  m_Name: \n"
             "  m_EditorClassIdentifier: Assembly-CSharp::Game.PlayerController\n  speed: 4.5\n"
             "  view: {fileID: 202}\n  spawnPoint: {fileID: 300}\n  weapon: {fileID: 0}\n  nickname: \n"
             f"  skin: {{fileID: 2100000, guid: {MATERIAL_GUID}, type: 2}}\n  apiToken: abcdef1234567890abcdef\n"
             "  waypoints:\n  - {x: 0, y: 0, z: 1}\n  - {x: 0, y: 0, z: 2}\n"
             "  onDeath:\n    m_PersistentCalls:\n      m_Calls:\n      - m_Target: {fileID: 103}\n        m_MethodName: Reset\n",
             "--- !u!114 &103\nMonoBehaviour:\n  m_ObjectHideFlags: 0\n  m_GameObject: {fileID: 100}\n  m_Enabled: 0\n"
             f"  m_Script: {{fileID: 11500000, guid: {ANON_GUID}, type: 3}}\n  m_Name: \n  m_EditorClassIdentifier: \n  health: 100\n",
             _go(200, "Main Camera", [201, 202], tag="MainCamera"),
             _transform(201, 200, 101),
             "--- !u!20 &202\nCamera:\n  m_GameObject: {fileID: 200}\n  m_Enabled: 1\n  orthographic: 0\n  field of view: 60\n"
             "  near clip plane: 0.3\n  far clip plane: 1000\n  m_Depth: -1\n",
             _go(300, "Coins", [301]),
             _transform(301, 300, 0, tuple(311 + 10 * i for i in range(4))),
             "--- !u!1660057539 &9000\nSceneRoots:\n  m_ObjectHideFlags: 0\n  m_Roots:\n  - {fileID: 101}\n  - {fileID: 301}\n  - {fileID: 500}\n",
             ]
    for i in range(4):
        base = 310 + 10 * i
        parts += [_go(base, f"Coin {i}", [base + 1, base + 2]),
                  _transform(base + 1, base, 301, pos=(i, 0, 0)),
                  f"--- !u!135 &{base + 2}\nSphereCollider:\n  m_GameObject: {{fileID: {base}}}\n  m_Enabled: 1\n"
                  f"  m_IsTrigger: 1\n  m_Radius: {0.5 + i}\n  m_Center: {{x: 0, y: 0, z: 0}}\n"]
    parts += ["--- !u!1001 &500\nPrefabInstance:\n  m_ObjectHideFlags: 0\n  serializedVersion: 2\n  m_Modification:\n"
              "    serializedVersion: 3\n    m_TransformParent: {fileID: 0}\n    m_Modifications:\n"
              + "".join(f"    - target: {{fileID: {target}, guid: {PREFAB_GUID}, type: 3}}\n      propertyPath: {path}\n"
                        f"      value: {value}\n      objectReference: {{fileID: 0}}\n"
                        for target, path, value in ((77, "m_Name", "Enemy Boss"), (78, "m_LocalPosition.x", 12), (78, "m_LocalPosition.y", 0),
                                                    (78, "m_LocalPosition.z", -4), (78, "m_LocalRotation.w", 1), (79, "maxSpeed", 12)))
              + f"    m_RemovedComponents: []\n  m_SourcePrefab: {{fileID: 100100000, guid: {PREFAB_GUID}, type: 3}}\n",
              f"--- !u!4 &501 stripped\nTransform:\n  m_CorrespondingSourceObject: {{fileID: 78, guid: {PREFAB_GUID}, type: 3}}\n"
              "  m_PrefabInstance: {fileID: 500}\n  m_PrefabAsset: {fileID: 0}\n"]
    return "".join(parts)


SCENE = _scene()

SETTINGS_ASSET = (UNITY_HEAD + "--- !u!114 &11400000\nMonoBehaviour:\n  m_ObjectHideFlags: 0\n  m_GameObject: {fileID: 0}\n  m_Enabled: 1\n"
                  f"  m_Script: {{fileID: 11500000, guid: {SCRIPT_GUID}, type: 3}}\n  m_Name: GameSettings\n"
                  "  m_EditorClassIdentifier: Assembly-CSharp::Game.Settings\n  difficulty: 2\n  title: 'It''s a game'\n"
                  "  levels:\n  - name: Intro\n    seconds: 30\n  - name: Cave\n    seconds: 90\n  - name: Boss\n    seconds: 300\n")


class Files(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name).resolve()
        self._old_home = os.environ.get("CODEPARSEC_HOME")
        os.environ["CODEPARSEC_HOME"] = str(self.dir / "home")
        (self.dir / "home").mkdir()

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("CODEPARSEC_HOME", None)
        else:
            os.environ["CODEPARSEC_HOME"] = self._old_home
        self._tmp.cleanup()

    def write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=encoding, newline="\n")
        return path

    def data(self, *args: str, code: int = 0) -> str:
        got, out = commands.run(list(args), str(self.dir))
        self.assertEqual(got, code, out)
        return out


class JsonStructure(Files):
    def setUp(self):
        super().setUp()
        self.write("shop.json", json.dumps(SHOP))

    def test_structure_instead_of_content(self):
        out = self.data("shop.json")
        self.assertRegex(out.splitlines()[0], r"^== shop\.json \(\d+ chars, JSON\)$")
        self.assertIn('name: "shop"', out)
        self.assertIn("version: 3", out)
        self.assertIn('limits: {cpu: 2, memory: "512M"}', out)
        self.assertLess(len(out), len(json.dumps(SHOP)) / 10)

    def test_long_list_folds_into_pattern_with_count_and_examples(self):
        out = self.data("shop.json")
        self.assertIn("users: [×240] {id: int, name: str, tags: [str], note?: null}", out)
        self.assertIn('[0]: {id: 0, name: "user0", tags: ["a", "b"], note: null}', out)
        self.assertIn('[1]: {id: 1, name: "user1", tags: ["a", "b"]}', out)
        self.assertIn("… +238 more", out)
        self.assertNotIn("user2", out)
        self.assertIn("primes: [×12] int, e.g. 2, 3, 5, …", out)
        self.assertIn("matrix: [[1, 2], [3, 4]]", out)

    def test_no_fold_lists_every_entry(self):
        out = self.data("shop.json", "--no-fold", "--budget", "50000")
        self.assertIn('[239]: {id: 239, name: "user239", tags: ["a", "b"]}', out)

    def test_long_values_are_cut_to_kind_length_and_start(self):
        out = self.data("shop.json")
        self.assertIn(f'logo: base64({len(SHOP["logo"])}) "AAECAwQF', out)
        self.assertIn(f'about: str({len(SHOP["about"])}) "Lorem ipsum', out)
        self.assertNotIn(SHOP["logo"][:120], out)

    def test_depth_limit_marks_where_content_was_left_out(self):
        out = self.data("shop.json")
        self.assertIn("c: {1 key: d} ⤵", out)
        self.assertIn("depth 4", out)
        self.assertNotIn("bottom", out)
        shallow = self.data("shop.json", "--depth", "1")
        self.assertIn("nested: {1 key: a} ⤵", shallow)
        self.assertIn("users: [×240] {id: int", shallow)
        self.assertNotIn("[0]:", shallow)
        self.assertIn("bottom", self.data("shop.json", "--depth", "9"))

    def test_path_shows_the_subtree_in_full(self):
        out = self.data("shop.json", "--path", "nested.a.b")
        self.assertIn("-- path nested.a.b", out)
        self.assertIn('f: "bottom"', out)
        self.assertIn("g: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]", out)
        self.assertIn('{id: 17, name: "user17", tags: ["a", "b"]}', self.data("shop.json", "--path", "users[17]"))
        self.assertIn('"user239"', self.data("shop.json", "--path", "users[-1].name"))
        self.assertIn("x: 1", self.data("shop.json", "--path", 'key.with.dots'.join(['["', '"]'])))
        logo = self.data("shop.json", "--path", "logo", "--budget", "2000")
        self.assertIn(SHOP["logo"][:500], logo)

    def test_path_with_wildcard_and_several_paths(self):
        out = self.data("shop.json", "--path", "users[*].name", "--path", "limits.cpu", "--budget", "20000")
        self.assertIn('users[0].name: "user0"', out)
        self.assertIn('users[239].name: "user239"', out)
        self.assertIn("-- path limits.cpu\n2", out)

    def test_path_that_does_not_exist_names_what_is_there(self):
        out = self.data("shop.json", "--path", "limits.disk", code=1)
        self.assertIn("No key 'disk' under limits. Available: cpu, memory", out)
        out = self.data("shop.json", "--path", "users[999]", code=1)
        self.assertIn("No index 999", out)
        self.assertIn("240 entries", out)
        self.assertIn("Path unreadable", self.data("shop.json", "--path", "a..b", code=1))

    def test_find_searches_keys_and_values(self):
        out = self.data("shop.json", "--find", "USER17")
        self.assertIn("-- find USER17: 11 hits", out)          # user17, user170 … user179
        self.assertIn('users[17].name = "user17"', out)
        self.assertIn("more hits under users[*].name", out)
        keys = self.data("shop.json", "--find", "mem", "--keys-only")
        self.assertIn('limits.memory = "512M"', keys)
        self.assertIn("1 hit in keys", keys)
        self.assertIn("0 hits in values", self.data("shop.json", "--find", "memory", "--values-only"))
        self.assertIn('limits.memory = "512M"', self.data("shop.json", "--find", "512m", "--values-only"))
        self.assertIn("nested.a.b: {c: {d: {…}}}", self.data("shop.json", "--find", "b", "--keys-only"))

    def test_comments_and_trailing_commas_are_tolerated(self):
        self.write("tsconfig.json", JSONC)
        out = self.data("tsconfig.json")
        self.assertIn('target: "es2022"', out)
        self.assertIn('url: "http://example.test/a//b"', out)
        self.assertIn('include: ["src", "tests"]', out)
        self.assertIn("Comments or trailing commas were skipped", out)

    def test_malformed_json_reports_the_position(self):
        self.write("bad.json", '{\n  "a": 1,\n  "b": [1, 2\n  "c": 3\n}\n')
        out = self.data("bad.json", code=1)
        self.assertIn("Invalid JSON", out)
        self.assertIn("line 4, column 3", out)
        self.assertNotIn("Traceback", out)

    def test_root_list_and_empty_file(self):
        self.write("list.json", json.dumps([{"a": i} for i in range(10)]))
        self.assertIn("(root): [×10] {a: int}", self.data("list.json"))
        self.assertIn("{a: 3}", self.data("list.json", "--path", "[3]"))
        self.write("empty.json", "")
        self.assertIn("The file is empty.", self.data("empty.json", code=1))

    def test_map_of_same_shaped_objects_folds(self):
        self.write("map.json", json.dumps({"byId": {f"k{i}": {"n": i, "label": "x" * 30, "more": {"a": [1, 2, 3]}} for i in range(50)}}))
        out = self.data("map.json")
        self.assertIn("byId: {×50 keys} each {n: int, label: str, more: {a: [int]}}", out)
        self.assertIn("… +48 more: k2, k3", out)


class Yaml(Files):
    @needs_yaml
    def test_documents_are_shown_and_addressable(self):
        self.write("k8s.yaml", MULTI_YAML)
        out = self.data("k8s.yaml")
        self.assertIn("YAML, 2 documents", out)
        self.assertIn("--- document 1 of 2", out)
        self.assertIn('kind: "Deployment"', out)
        self.assertIn('ref: "SomeThing"', out)                      # unknown tag dropped, value kept
        only = self.data("k8s.yaml", "--doc", "2")
        self.assertNotIn("Service", only)
        self.assertIn("replicas: 3", only)
        both = self.data("k8s.yaml", "--path", "metadata.name")
        self.assertIn('Document 1:\n"web"\nDocument 2:\n"web"', both)
        self.assertIn("-- path spec.replicas\nDocument 2:\n3", self.data("k8s.yaml", "--path", "spec.replicas"))
        self.assertIn("There is no document 3", self.data("k8s.yaml", "--doc", "3", code=1))

    @needs_yaml
    def test_malformed_yaml_reports_the_position(self):
        self.write("bad.yml", "a: 1\nb: [1, 2\nc: 3\n")
        out = self.data("bad.yml", code=1)
        self.assertIn("Invalid YAML", out)
        self.assertRegex(out, r"line \d+, column \d+")

    def test_without_pyyaml_the_message_is_clear(self):
        self.write("a.yaml", "a: 1\n")
        with mock.patch.dict(sys.modules, {"yaml": None}):
            out = self.data("a.yaml", code=1)
            self.assertIsNone(detect.summarize_text("a:\n  b:\n" + "    - x: 1\n" * 500, 400))
        self.assertIn("PyYAML", out)
        self.assertIn("is missing", out)


class Xml(Files):
    def test_elements_attributes_and_namespaces(self):
        self.write("feed.xml", FEED)
        out = self.data("feed.xml")
        self.assertIn("XML)", out.splitlines()[0])
        self.assertIn('@updated: "2024-05-01"', out)
        self.assertIn('shop: {@x:region: "eu", #text: "Nord"}', out)
        self.assertIn("item: [×5] {@id: str, @x:state?: str, title: str, price: {@currency: str, #text: str}, x:note?: str}", out)
        self.assertIn("Namespaces: (default) = http://example.test/catalog, x = http://example.test/extra", out)
        self.assertNotIn("Stuhl", out)

    def test_path_and_find(self):
        self.write("feed.xml", FEED)
        self.assertIn('-- path catalog.item[1].x:note\n"schwer"', self.data("feed.xml", "--path", "catalog.item[1].x:note"))
        self.assertIn('"45.50"', self.data("feed.xml", "--path", "catalog.item[2].price.#text"))
        self.assertIn('catalog.item[3].@id: "4"', self.data("feed.xml", "--path", "catalog.item.@id"))
        self.assertIn('"Nord"', self.data("feed.xml", "--path", "catalog.shop[0].#text"))    # single element, [0] is itself
        self.assertIn('catalog.item[2].title = "Stuhl"', self.data("feed.xml", "--find", "stuhl"))

    def test_entity_declarations_are_refused(self):
        self.write("bomb.xml", BOMB)
        out = self.data("bomb.xml", code=1)
        self.assertIn("declares its own entities", out)
        self.assertNotIn("lollol", out)

    def test_external_entities_are_not_resolved(self):
        secret = self.write("secret.txt", "TOPSECRETCONTENT")
        self.write("xxe.xml", f'<?xml version="1.0"?>\n<!DOCTYPE a SYSTEM "{secret.as_uri()}">\n<a>&ext;</a>\n')
        self.assertNotIn("TOPSECRETCONTENT", self.data("xxe.xml", code=1))

    def test_malformed_xml_reports_the_position(self):
        self.write("bad.xml", "<a>\n  <b>\n</a>\n")
        out = self.data("bad.xml", code=1)
        self.assertIn("Invalid XML", out)
        self.assertIn("line 3", out)

    def test_declared_encoding(self):
        path = self.dir / "latin.xml"
        path.write_bytes('<?xml version="1.0" encoding="ISO-8859-1"?>\n<ort name="Köln">Straße</ort>\n'.encode("latin-1"))
        out = self.data("latin.xml")
        self.assertIn('ort: {@name: "Köln", #text: "Straße"}', out)


class Csv(Files):
    def setUp(self):
        super().setUp()
        self.write("orders.csv", ORDERS)

    def test_overview_with_types_and_statistics(self):
        out = self.data("orders.csv")
        self.assertIn("CSV, delimiter semicolon, UTF-8, 200 rows, 6 columns", out)
        self.assertIn("id: int; empty 0, distinct 200, min 1, max 200", out)
        self.assertIn("kunde: str; empty 0, distinct 2, from 'Müller' to 'Schmidt'", out)
        self.assertIn("betrag: float; empty 0, distinct 200, min 2.5, max 400.5", out)
        self.assertIn("datum: date; empty 0, distinct 28, from '2024-05-01' to '2024-05-28'", out)
        self.assertIn("bezahlt: bool; empty 0, distinct 2\n", out)
        self.assertIn("plz: str; empty 20, distinct 180", out)    # leading zeros: not a number
        self.assertIn("2: 1 | Müller | 2,50 | 2024-05-02 | ja | 01001", out)
        self.assertEqual(sum(1 for line in out.splitlines() if re.match(r"  \d+: ", line)), 3)

    def test_where_filters_rows(self):
        out = self.data("orders.csv", "--where", "kunde=schmidt", "--where", "id<10")
        self.assertIn("3 of 200 rows match", out)
        self.assertIn("4: 3 | Schmidt", out)
        self.assertIn("10: 9 | Schmidt", out)
        self.assertNotIn("Müller", out)
        self.assertIn("134 of 200", self.data("orders.csv", "--where", "kunde!=Schmidt"))
        self.assertIn("1 of 200", self.data("orders.csv", "--where", "betrag>399"))
        self.assertIn("7 of 200", self.data("orders.csv", "--where", "datum~-05-28"))
        self.assertIn("20 of 200", self.data("orders.csv", "--where", "plz="))
        self.assertIn("5 of 200", self.data("orders.csv", "--where", "id>=196"))

    def test_columns_and_rows(self):
        out = self.data("orders.csv", "--where", "id>100", "--columns", "id,KUNDE", "--rows", "2")
        self.assertIn("line: id | kunde", out)
        self.assertIn("102: 101 | Müller", out)
        self.assertNotIn("2024-", out)
        self.assertIn("… +98 more hits", out)
        stats = self.data("orders.csv", "--columns", "2,betrag", "--rows", "0")
        self.assertIn("Columns (2 of 6):", stats)
        self.assertNotIn("datum:", stats)
        self.assertNotIn("First", stats)

    def test_unknown_column_and_bad_filter(self):
        self.assertIn("There is no column 'preis'. Available: id, kunde", self.data("orders.csv", "--where", "preis>1", code=1))
        self.assertIn("--where needs", self.data("orders.csv", "--where", "no operator", code=2))

    def test_tab_comma_and_missing_header(self):
        self.write("t.tsv", "name\tcount\nalpha\t1\nbeta\t2\n")
        self.assertIn("TSV, delimiter tab, UTF-8, 2 rows, 2 columns", self.data("t.tsv"))
        self.write("plain.csv", 'a,"x, y",3\nb,"line\nbreak",4\nc,z\n')
        out = self.data("plain.csv")
        self.assertIn("No header row detected", out)
        self.assertIn("column3: int; empty 1, distinct 2, min 3, max 4", out)
        self.assertIn("1 row has a different cell count", out)
        self.assertIn("b | line⏎break | 4", out)
        self.assertIn("Read without header row", self.data("t.tsv", "--no-header"))
        self.assertIn("1 column", self.data("t.tsv", "--delimiter", ","))

    def test_encodings(self):
        text = "name;ort\nJürgen;Köln\nZoë;Æble\n"
        for encoding, label in (("utf-8-sig", "UTF-8 with BOM"), ("utf-16", "UTF-16"), ("latin-1", "Latin-1"), ("utf-8", "UTF-8, ")):
            (self.dir / "enc.csv").write_bytes(text.encode(encoding))
            out = self.data("enc.csv")
            self.assertIn(label, out, encoding)
            self.assertIn("name: str; empty 0, distinct 2, from 'Jürgen' to 'Zoë'", out, encoding)
            self.assertIn("2: Jürgen | Köln", out, encoding)

    def test_large_file_is_streamed(self):
        with open(self.dir / "big.csv", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("n,square,label\n")
            for i in range(60_000):
                fh.write(f"{i},{i * i},row{i % 50}\n")
        out = self.data("big.csv")
        self.assertIn("60000 rows, 3 columns", out)
        self.assertIn("n: int; empty 0, distinct > 10000, min 0, max 59999", out)
        self.assertIn("label: str; empty 0, distinct 50", out)
        self.assertLess(len(out), 1000)


class Unity(Files):
    def setUp(self):
        super().setUp()
        self.write("Level.unity", SCENE)

    def test_tree_of_game_objects_and_components(self):
        out = self.data("Level.unity")
        self.assertRegex(out.splitlines()[0], r"Unity YAML, 26 documents, 7 GameObjects, 1 prefab instance\)$")
        lines = out.splitlines()
        self.assertIn("Player (tag=Player, layer=5) [PlayerController, Script 9e8d7c6b]", lines)
        self.assertIn("  Main Camera (tag=MainCamera) [Camera]", lines)
        self.assertIn("Coins", lines)
        self.assertIn("(other documents: OcclusionCullingSettings, RenderSettings, SceneRoots)", lines)
        self.assertLess(lines.index("Player (tag=Player, layer=5) [PlayerController, Script 9e8d7c6b]"), lines.index("Coins"))
        self.assertNotIn("fileID", out)

    def test_same_shaped_siblings_fold_and_say_that_they_differ(self):
        out = self.data("Level.unity")
        self.assertIn("  4× [SphereCollider]  (e.g. Coin 0, Coin 1, Coin 2, …; values differ)", out)
        self.assertIn("Coin 3 [SphereCollider]", self.data("Level.unity", "--no-fold"))
        same = SCENE
        for i in range(4):
            same = same.replace(f"m_Radius: {0.5 + i}\n", "m_Radius: 0.5\n")
        self.write("Same.unity", same)
        self.assertIn("  4× [SphereCollider]  (e.g. Coin 0, Coin 1, Coin 2, …)", self.data("Same.unity"))

    def test_prefab_instance_shows_only_overrides(self):
        out = self.data("Level.unity")
        self.assertIn("Enemy Boss <- Prefab deadbeef {1 Overrides: maxSpeed=12}", out)
        detail = self.data("Level.unity", "--path", "Enemy Boss")
        self.assertIn("Prefab instance  path: Enemy Boss", detail)
        self.assertIn(f"Source: prefab with GUID {PREFAB_GUID}", detail)
        self.assertIn("Transform/Name: pos=(12, 0, -4)", detail)
        self.assertIn("Overrides (1)", detail)
        self.assertIn("maxSpeed = 12", detail)
        self.assertNotIn("m_LocalRotation", detail)

    def test_detail_resolves_references_and_skips_unset_fields(self):
        out = self.data("Level.unity", "--path", "Player")
        self.assertIn("GameObject  path: Player", out)
        self.assertIn("Transform: pos=(1, 2, 3)", out)
        self.assertIn(f"PlayerController (script, GUID {SCRIPT_GUID})", out)
        self.assertIn("speed: 4.5", out)
        self.assertIn('view: "Main Camera".Camera', out)
        self.assertIn('spawnPoint: GO "Coins"', out)
        self.assertIn("skin: Asset aabbccdd", out)
        self.assertIn("waypoints: [2] (0, 0, 1), (0, 0, 2)", out)
        self.assertIn('onDeath: Event -> "Player".Script 9e8d7c6b.Reset', out)
        self.assertIn("not set: weapon, nickname", out)
        self.assertIn(f"Script 9e8d7c6b (script, GUID {ANON_GUID}) OFF\n    health: 100", out)
        self.assertIn("apiToken: <redacted>", out)
        self.assertIn("Children (1):\n    Main Camera (tag=MainCamera) [Camera]", out)
        child = self.data("Level.unity", "--path", "Player/Main Camera")
        self.assertIn("field of view: 60", child)
        self.assertIn("No object at path 'Nobody'", self.data("Level.unity", "--path", "Nobody", code=1))
        mixed = self.data("Level.unity", "--path", "Nobody", "--path", "Coins")
        self.assertIn("No object at path 'Nobody'", mixed)
        self.assertIn("GameObject  path: Coins", mixed)

    def test_find_component_script_and_guid(self):
        out = self.data("Level.unity", "--find", "spherecollider")
        self.assertIn("4 objects in this file with spherecollider", out)
        self.assertIn("Coins/ (4): Coin 0, Coin 1, Coin 2, Coin 3", out)
        self.assertIn("Nested prefabs (1 instance) appear as an instance with GUID and were not searched.", out)
        self.assertIn("  Player", self.data("Level.unity", "--find", "PlayerController"))
        by_guid = self.data("Level.unity", "--find", "9e8d7c6b")
        self.assertIn("1 object in this file with GUID 9e8d7c6b\n  Player", by_guid)
        self.assertIn("Enemy Boss [instance of this prefab]", self.data("Level.unity", "--find", PREFAB_GUID))
        self.assertIn("  Player", self.data("Level.unity", "--find", "aabbccdd"))       # referenced material
        named = self.data("Level.unity", "--find", "coin")
        self.assertIn("0 objects in this file with coin", named)
        self.assertIn("5 objects are named like this:", named)

    def test_scriptable_object_and_prefab(self):
        self.write("Settings.asset", SETTINGS_ASSET)
        out = self.data("Settings.asset")
        self.assertIn("Unity YAML, 1 document, no GameObjects", out)
        self.assertIn('Settings "GameSettings"', out)
        self.assertIn("difficulty: 2", out)
        self.assertIn("title: It's a game", out)
        self.assertIn("levels: [3] {name: Intro, seconds: 30}, {name: Cave, seconds: 90}, {name: Boss, seconds: 300}", out)
        self.assertIn('seconds: "300"', self.data("Settings.asset", "--raw-profile", "--path", '["MonoBehaviour &11400000"].levels[2]'))
        self.write("Coin.prefab", UNITY_HEAD + _go(1, "Coin", [2]) + _transform(2, 1, 0))
        self.assertIn("2 documents, 1 GameObject, 0 prefab instances)", self.data("Coin.prefab"))

    def test_paths_with_same_names_and_slashes_in_names(self):
        text = (UNITY_HEAD + _go(1, "Room", [2]) + _transform(2, 1, 0, (12, 22, 32))
                + _go(11, "Door", [12], tag="First") + _transform(12, 11, 2)
                + _go(21, "Door", [22], tag="Second") + _transform(22, 21, 2)
                + _go(31, "In / Out", [32]) + _transform(32, 31, 2, (42,))
                + _go(41, "Sign", [42]) + _transform(42, 41, 32))
        self.write("Room.prefab", text)
        first = self.data("Room.prefab", "--path", "Room/Door")
        self.assertIn("2 objects have this path", first)
        self.assertIn("tag=First", first)
        self.assertIn("tag=Second", self.data("Room.prefab", "--path", "Room/Door[1]"))
        self.assertIn("GameObject  path: Room/In / Out/Sign", self.data("Room.prefab", "--path", "Room/In / Out/Sign"))
        self.assertIn("No object at path", self.data("Room.prefab", "--path", "Room/Door[2]", code=1))

    def test_raw_profile_gives_the_generic_view(self):
        out = self.data("Level.unity", "--raw-profile", "--find", "m_Radius")
        self.assertIn("Unity YAML without profile", out)
        self.assertIn('["SphereCollider &312"].m_Radius = "0.5"', out)

    def test_binary_asset_is_reported_not_parsed(self):
        (self.dir / "Light.asset").write_bytes(b"\x00\x00\x00\x16\x00\x00\x12\x34" + bytes(range(256)) * 4)
        out = self.data("Light.asset", code=1)
        self.assertIn("Binary Unity asset", out)
        self.assertFalse(detect.supported(self.dir / "Light.asset"))

    def test_tolerant_parser(self):
        text = (UNITY_HEAD + "--- !u!114 &1\nMonoBehaviour:\n  m_Name: Odd\n  text: \"first line\n    second \\\"quoted\\\" line\"\n"
                "  plain: one\n    two\n  flow: {a: 1, b: {c: [1, 2]},\n    d: 'x, y'}\n  items:\n  - 1\n  - - a\n    - b\n"
                "  garbage without colon\n  after: ok\n")
        docs, skipped = unity_yaml.parse_documents(text)
        data = docs[0].data
        self.assertEqual(data["text"], 'first line second "quoted" line')
        self.assertEqual(data["plain"], "one two")
        self.assertEqual(data["flow"], {"a": "1", "b": {"c": ["1", "2"]}, "d": "x, y"})
        self.assertEqual(data["items"], ["1", ["a", "b"]])
        self.assertEqual(data["after"], "ok")
        self.assertEqual(skipped, 1)
        self.write("Odd.asset", text)
        self.assertIn("could not place 1 line", self.data("Odd.asset"))


class Compose(Files):
    @needs_yaml
    def test_overview_of_services(self):
        self.write("docker-compose.yml", COMPOSE)
        out = self.data("docker-compose.yml")
        self.assertIn("YAML, profile Docker Compose, 3 services", out)
        self.assertIn("web\n  image: nginx:1.25\n  ports: 8080:80, 8443:443/tcp\n"
                      "  volumes: ./html:/usr/share/nginx/html:ro, cache:/var/cache (volume)\n  networks: front\n"
                      "  depends_on: api (service_healthy)", out)
        self.assertIn("api\n  build: ./api (dockerfile: Dockerfile.dev)", out)
        self.assertIn("environment (2, names only): DB_PASSWORD, LOG_LEVEL", out)
        self.assertIn("env_file: .env", out)
        self.assertIn("also: restart", out)
        self.assertIn("Volumes: pgdata, cache", out)
        self.assertIn("Networks: front, back", out)
        for value in ("hunter2", "supersecretvalue", "debug"):
            self.assertNotIn(value, out)

    @needs_yaml
    def test_one_service_in_detail_with_redaction(self):
        self.write("compose.prod.yaml", COMPOSE)
        out = self.data("compose.prod.yaml", "--path", "services.db")
        self.assertIn('image: "postgres:16"', out)
        self.assertIn("POSTGRES_PASSWORD: <redacted>", out)
        self.assertIn('POSTGRES_DB: "shop"', out)
        self.assertNotIn("supersecretvalue", out)
        api = self.data("compose.prod.yaml", "--path", "services.api.environment")
        self.assertNotIn("hunter2", api)
        self.assertIn("LOG_LEVEL=debug", api)

    @needs_yaml
    def test_detected_by_structure_and_switched_off(self):
        self.write("stack.yml", COMPOSE)
        self.assertIn("profile Docker Compose", self.data("stack.yml"))
        raw = self.data("stack.yml", "--raw-profile")
        self.assertNotIn("profile", raw)
        self.assertIn("services:", raw)
        self.assertNotIn("supersecretvalue", raw)
        self.write("other.yml", "services:\n  a:\n    url: http://x\n")
        self.assertNotIn("profile", self.data("other.yml"))


class DotNet(Files):
    def test_sdk_style_project(self):
        self.write("App.csproj", SDK_CSPROJ)
        out = self.data("App.csproj")
        self.assertIn("XML, profile .NET project, SDK style (Microsoft.NET.Sdk.Web)", out)
        self.assertIn("Target framework: TargetFramework=net8.0", out)
        self.assertIn("  OutputType: Exe", out)
        self.assertIn("  DefineConstants: [Debug] DEBUG;TRACE", out)
        self.assertIn("Other properties (1): UserSecretsId", out)
        self.assertIn("Packages (3):\n  Serilog 3.1.1\n  Newtonsoft.Json 13.0.3\n  Central.Package (no version in this file)", out)
        self.assertIn("Project references (1):\n  ..\\Core\\Core.csproj", out)
        self.assertIn("None ×1: Update: appsettings.json", out)

    def test_old_style_project_collapses_file_lists(self):
        self.write("Assembly-CSharp.csproj", OLD_CSPROJ)
        out = self.data("Assembly-CSharp.csproj")
        self.assertIn("old style without SDK", out)
        self.assertIn("Target framework: TargetFrameworkVersion=v4.7.1", out)
        self.assertIn("Assembly references (3; 1 with HintPath (DLL path)): UnityEngine, System, System.Core", out)
        self.assertIn("Compile ×412 in Assets/Scripts ×300, Assets/Plugins ×112", out)
        self.assertIn("Import ×1: $(MSBuildToolsPath)\\Microsoft.CSharp.targets", out)
        self.assertIn("Target ×1: AfterBuild", out)
        self.assertNotIn("View17.cs", out)
        self.assertLess(len(out), 1500)
        self.assertIn("View17.cs", self.data("Assembly-CSharp.csproj", "--find", "View17.cs"))
        self.assertIn('"Assets\\\\Scripts\\\\Ui\\\\View0.cs"', self.data("Assembly-CSharp.csproj", "--path", "Project.ItemGroup[0].Compile[0].@Include"))

    def test_slnx_lists_projects_by_folder(self):
        self.write("All.slnx", SLNX)
        out = self.data("All.slnx")
        self.assertIn("profile .NET solution (slnx), 3 projects in 2 folders", out)
        self.assertIn("/src/\n  src/App/App.csproj\n  src/Core/Core.csproj (Type=Classic C#)", out)
        self.assertIn("(no folder)\n  tests/App.Tests/App.Tests.csproj (builds after src/App/App.csproj)", out)
        self.assertIn("Solution files (1): README.md", out)
        self.assertIn("BuildType: Debug, Release", out)

    def test_classic_sln_is_not_supported(self):
        self.write("Old.sln", "Microsoft Visual Studio Solution File, Format Version 12.00\n")
        self.assertIn("classic .sln format is not XML and is not supported", self.data("Old.sln", code=1))
        self.assertFalse(detect.supported(self.dir / "Old.sln"))


class Batch(Files):
    def test_one_missing_file_does_not_abort_the_others(self):
        self.write("a.json", '{"a": 1}')
        self.write("feed.xml", FEED)
        out = self.data("a.json", "missing.json", "feed.xml")
        blocks = out.split("\n\n")
        self.assertEqual(len(blocks), 3)
        self.assertTrue(blocks[0].startswith("== a.json ("))
        self.assertEqual(blocks[1], "== missing.json\nFile not found.")
        self.assertTrue(blocks[2].startswith("== feed.xml ("))

    def test_exit_codes(self):
        self.assertIn("File not found", self.data("x.json", "y.json", code=1))
        self.assertEqual(self.data(code=2), commands.USAGE)
        self.assertIn("Unknown option --nope", self.data("a.json", "--nope", code=2))
        self.assertIn("Missing value after --path", self.data("a.json", "--path", code=2))
        self.assertIn("Unknown format", self.data("a.json", "--format", "toml", code=2))
        self.assertIn("--depth needs a number", self.data("a.json", "--depth", "x", code=2))
        self.write("dir/a.json", "{}")
        self.assertIn("This is a folder", self.data("dir", code=1))

    def test_patterns_and_format_override(self):
        self.write("cfg/a.json", '{"a": 1}')
        self.write("cfg/b.json", '{"b": 2}')
        out = self.data("cfg/*.json")
        self.assertIn("== cfg/a.json", out)
        self.assertIn("== cfg/b.json", out)
        self.assertIn("No file matches", self.data("cfg/*.xml", code=1))
        self.write("data.txt", '{"a": {"b": [1, 2, 3]}}')
        self.assertIn("JSON", self.data("data.txt"))                # unknown extension: judged by content
        self.write("notes.txt", "just some words\n")
        self.assertIn("--format", self.data("notes.txt", code=1))
        self.write("table.txt", "a|b\n1|2\n")
        self.assertIn("delimiter pipe", self.data("table.txt", "--format", "csv"))
        self.assertIn("apply only to CSV and TSV", self.data("cfg/a.json", "--rows", "3", "--where", "a=1"))

    def test_budget_is_split_and_a_cut_can_be_continued(self):
        self.write("wide.json", json.dumps({f"key{i}": {"text": f"value {i} " * 4, "n": i, "more": {"x": [i, i + 1, i + 2, {"deep": i}]}} for i in range(7)} | {
            f"s{i}": f"entry number {i}" for i in range(300)}))
        self.write("a.json", '{"a": 1}')
        full = self.data("wide.json", "--budget", "100000", "--depth", "2").splitlines()[1:]
        out = self.data("wide.json", "a.json", "--budget", "600", "--depth", "2")
        first, second = out.split("\n\n")
        self.assertIn("a: 1", second)
        self.assertLess(len(first), 1500)
        collected: list[str] = []
        block = first
        for _ in range(50):
            lines = block.splitlines()[1:]
            hint = next((line for line in lines if line.startswith("… cut at line")), None)
            collected += [line for line in lines if line is not hint]
            if hint is None:
                break
            match = re.search(r"Continue: codeparsec data wide\.json --budget \d+ --depth 2 --from (\d+)  \(", hint)
            self.assertIsNotNone(match, hint)
            block = self.data("wide.json", "--depth", "2", "--from", match.group(1), "--budget", "300")
        else:
            self.fail("continuation does not end")
        self.assertEqual(collected, full)

    def test_depth_sinks_until_the_budget_fits(self):
        deep = {f"group{i}": {f"sub{j}": {f"leaf{k}": {"value": "x" * 40, "list": list(range(20))} for k in range(6)} for j in range(6)} for i in range(6)}
        self.write("deep.json", json.dumps(deep))
        out = self.data("deep.json", "--budget", "1000")
        self.assertIn("Depth 2 instead of 4 so the view fits the budget", out)
        self.assertNotIn("… cut", out)
        self.assertIn("leaf0", self.data("deep.json", "--budget", "1000", "--depth", "3"))

    def test_secret_values_are_redacted_in_every_view(self):
        self.write("conf.json", json.dumps({"db": {"password": "correct-horse-battery", "host": "db.internal"},
                                            "key": "AKIAABCDEFGHIJKLMNOP"}))
        for args in ((), ("--path", "db"), ("--find", "password"), ("--find", "AKIA")):
            out = self.data("conf.json", *args)
            self.assertNotIn("correct-horse", out, args)
            self.assertNotIn("AKIAABCDEFGHIJKLMNOP", out, args)
        self.assertIn("<redacted>", self.data("conf.json"))

    def test_metrics_record_counts_only(self):
        self.write("a.json", '{"secretword": "zzz"}')
        self.write("Level.unity", SCENE)
        self.data("a.json", "Level.unity", "missing.json")
        lines = (self.dir / "home" / "metrics.jsonl").read_text(encoding="utf-8").splitlines()
        event = json.loads(lines[-1])
        self.assertEqual(event["event"], "data")
        self.assertEqual((event["files"], event["failed"], event["profile"]), (3, 1, "json,unity"))
        self.assertEqual(event["raw_chars"], len('{"secretword": "zzz"}') + len(SCENE))
        self.assertGreater(event["out_chars"], 0)
        self.assertNotIn("secretword", lines[-1])


class Supported(Files):
    def test_positive_and_negative(self):
        yes = {"a.json": "{}", "b.jsonc": "{}", "c.yaml": "a: 1\n", "d.yml": "a: 1\n", "e.xml": "<a/>", "f.csv": "a,b\n", "g.tsv": "a\tb\n",
               "h.unity": SCENE, "i.prefab": SCENE, "j.asset": SETTINGS_ASSET, "k.csproj": SDK_CSPROJ, "l.slnx": SLNX,
               "m.props": "<Project/>", "n.targets": "<Project/>", "O.JSON": "{}"}
        no = {"a.cs": "class A {}", "b.py": "x = 1\n", "c.md": "# x\n", "d.log": "x\n", "e.asset.meta": "fileFormatVersion: 2\n",
              "f.unity.meta": "guid: 1\n", "g.sln": "x\n", "h.txt": "{}", "i.json": ""}
        for name, text in yes.items():
            self.assertTrue(detect.supported(self.write(name, text)), name)
            self.assertTrue(detect.supported(str(self.dir / name)), name)
        for name, text in no.items():
            self.assertFalse(detect.supported(self.write(name, text)), name)
        (self.dir / "bin.json").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(200))
        (self.dir / "bin.asset").write_bytes(bytes(300))
        (self.dir / "wide.csv").write_bytes("a;b\n1;2\n".encode("utf-16"))
        self.assertFalse(detect.supported(self.dir / "bin.json"))
        self.assertFalse(detect.supported(self.dir / "bin.asset"))
        self.assertTrue(detect.supported(self.dir / "wide.csv"))
        self.assertFalse(detect.supported(self.dir / "nowhere.json"))

    def test_binary_file_with_data_extension_is_reported(self):
        (self.dir / "bin.json").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(200))
        self.assertIn("Binary file", self.data("bin.json", code=1))

    def test_meta_file_is_readable_on_request(self):
        if not HAS_YAML:
            self.skipTest("PyYAML is not installed")
        self.write("x.cs.meta", "fileFormatVersion: 2\nguid: 0123456789abcdef0123456789abcdef\nMonoImporter:\n  executionOrder: 0\n")
        self.assertIn("fileFormatVersion: 2", self.data("x.cs.meta"))


class SummarizeText(unittest.TestCase):
    def test_large_json_api_response(self):
        response = {"total": 500, "next": "https://api.example.test/items?page=2",
                    "items": [{"id": i, "title": f"Item {i}", "owner": {"login": f"user{i}", "admin": False}, "labels": ["bug", "ui"]} for i in range(500)]}
        text = json.dumps(response, indent=2)
        out = detect.summarize_text(text, 2000)
        self.assertIsNotNone(out)
        self.assertLessEqual(len(out), 2000)
        self.assertTrue(out.startswith(f"[JSON, {len(text)} chars: structure instead of content]"))
        self.assertIn("total: 500", out)
        self.assertIn("items: [×500] {id: int, title: str, owner: {login: str, admin: bool}, labels: [str]}", out)
        self.assertIn('"Item 0"', out)

    def test_depth_shrinks_and_output_is_cut_to_the_limit(self):
        text = json.dumps({f"service{i}": {f"opt{j}": {"enabled": True, "hosts": [f"h{k}.example.test" for k in range(10)], "extra": {"a": {"b": j}}}
                                           for j in range(10)} for i in range(30)})
        out = detect.summarize_text(text, 1500)
        self.assertIsNotNone(out)
        self.assertLessEqual(len(out), 1500)
        tiny = detect.summarize_text(text, 300)
        self.assertLessEqual(len(tiny), 300)
        self.assertTrue(tiny.endswith("… cut"))

    def test_json_lines_and_xml(self):
        lines = "\n".join(json.dumps({"ts": i, "level": "info", "msg": f"request {i} done", "ctx": {"ms": i * 3}}) for i in range(400))
        out = detect.summarize_text(lines, 1500)
        self.assertIn("[JSON lines", out)
        self.assertIn("[×400] {ts: int, level: str, msg: str, ctx: {ms: int}}", out)
        xml = "<rows>" + "".join(f'<row id="{i}"><name>n{i}</name></row>' for i in range(300)) + "</rows>"
        out = detect.summarize_text(xml, 1000)
        self.assertIn("row: [×300] {@id: str, name: str}", out)

    @needs_yaml
    def test_yaml_output(self):
        text = "apiVersion: v1\nitems:\n" + "".join(f"  - name: pod-{i}\n    status:\n      phase: Running\n      restarts: {i}\n" for i in range(200))
        out = detect.summarize_text(text, 1500)
        self.assertIn("[YAML", out)
        self.assertIn("items: [×200] {name: str, status: {phase: str, restarts: int}}", out)

    def test_none_when_not_structured_or_nothing_gained(self):
        self.assertIsNone(detect.summarize_text('{"a": 1}', 2000))                              # fits already
        self.assertIsNone(detect.summarize_text("Building project...\n" * 500, 2000))           # plain text
        self.assertIsNone(detect.summarize_text("{ this is not json }\n" * 500, 2000))
        self.assertIsNone(detect.summarize_text("error: failed\nwarning: careful\n" * 300, 2000))   # looks like keys, is prose
        self.assertIsNone(detect.summarize_text("<html><body><p>unclosed<br></body></html>" * 100, 2000))
        dense = json.dumps({f"k{i}": {"x": i} for i in range(40)}, separators=(",", ":"))       # the view would be no shorter
        self.assertIsNone(detect.summarize_text(dense, len(dense) - 1))
        self.assertIsNone(detect.summarize_text(json.dumps(list(range(3000))), 100))             # limit too small to say anything

    def test_secrets_in_command_output_are_redacted(self):
        text = json.dumps({"config": {"api_key": "sk-ant-abcdefghijklmnopqrstuvwxyz0123456789"}, "rows": [{"n": i, "pad": "x" * 50} for i in range(200)]})
        out = detect.summarize_text(text, 1500)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", out)


class Units(unittest.TestCase):
    def test_path_syntax(self):
        self.assertEqual(structure.parse_path('a.b[3].c["x.y"][-1]'), ["a", "b", 3, "c", "x.y", -1])
        self.assertEqual(structure.parse_path("list[*].name")[1], structure.WILDCARD)
        self.assertEqual(structure.parse_path(""), [])
        self.assertEqual(structure.join_path(structure.join_path("a", 2), "x y"), 'a[2]["x y"]')

    def test_shapes(self):
        self.assertEqual(structure.shape({"a": [1, 2.5, None], "b": {"c": []}}), "{a: [int|float|null], b: {c: []}}")
        self.assertEqual(structure.shape([{"a": 1}, {"a": "x", "b": True}, 3]), "[{a: int|str, b?: bool}|int]")

    def test_jsonc_stripping_keeps_positions(self):
        text = '{"a": "// no comment", /* c */ "b": [1, 2,], // end\n}'
        stripped = loaders.strip_jsonc(text)
        self.assertEqual(len(stripped), len(text))
        self.assertEqual(json.loads(stripped), {"a": "// no comment", "b": [1, 2]})

    def test_encoding_detection(self):
        self.assertEqual(textio.sniff("äöü".encode("utf-8"))[0], "utf-8")
        self.assertEqual(textio.sniff("äöü".encode("latin-1"))[0], "latin-1")
        self.assertEqual(textio.sniff("abcdefgh".encode("utf-16-le"))[0], "utf-16-le")
        self.assertTrue(textio.is_binary(b"abc\x00\x01\x02def"))
        self.assertFalse(textio.is_binary("abcdefgh".encode("utf-16")))

    def test_delimiter_detection(self):
        self.assertEqual(table.detect_delimiter("a;b;c\n1;2,5;3\n"), ";")
        self.assertEqual(table.detect_delimiter("a,b\n1,2\n"), ",")
        self.assertEqual(table.detect_delimiter("a\tb c\n1\t2, 3\n"), "\t")

    def test_unity_header_detection(self):
        self.assertTrue(unity_yaml.is_unity_yaml(UNITY_HEAD.encode()))
        self.assertTrue(unity_yaml.is_unity_yaml(b"\xef\xbb\xbf--- !u!1 &1\n"))
        self.assertFalse(unity_yaml.is_unity_yaml(b"%YAML 1.2\n---\na: 1\n"))


if __name__ == "__main__":
    unittest.main()
