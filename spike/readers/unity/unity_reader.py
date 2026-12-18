#!/usr/bin/env python3
"""Prototype Unity data reader (feasibility spike). Stdlib only.

Usage:
  unity_reader.py index    <project> [--out guid_index.json]
  unity_reader.py overview <file> [--depth N] [--budget TOKENS] [--no-collapse]
  unity_reader.py tree     <file> [--no-collapse]
  unity_reader.py detail   <file> <hierarchy/path>
  unity_reader.py find     <file> <ComponentOrScript> [--shallow]
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_INDEX = os.path.join(HERE, "guid_index.json")

# --------------------------------------------------------------------------
# 1. tolerant Unity-YAML parser
# --------------------------------------------------------------------------

HDR_RE = re.compile(r'^--- !u!(\d+) &(-?\d+)( stripped)?[^\n]*\n', re.M)
KV_ITEM_RE = re.compile(r'^[^\s{\[\'"&*!|>#][^:]*:( |$)')
DQ_ESC_RE = re.compile(r'\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)')
_DQ_MAP = {'n': '\n', 't': '\t', 'r': '\r', '0': '\0', '"': '"', '\\': '\\', '/': '/', ' ': ' ', '_': ' '}


def is_unity_yaml(head):
    """head: first bytes of the file."""
    if head.startswith(b'\xef\xbb\xbf'):
        head = head[3:]
    # some hand-merged files lack the %YAML/%TAG lines and start directly with a document header
    return head.startswith(b'%YAML') or head.startswith(b'--- !u!')


class ParseStats:
    __slots__ = ('skipped_lines',)

    def __init__(self):
        self.skipped_lines = 0


def _dq_unescape(m):
    e = m.group(1)
    if e[0] in 'ux' and len(e) > 1:
        try:
            return chr(int(e[1:], 16))
        except ValueError:
            return e
    return _DQ_MAP.get(e, e)


def _split_top(s):
    """split a flow body at top-level commas"""
    out, depth, q, start, i, n = [], 0, None, 0, 0, len(s)
    while i < n:
        c = s[i]
        if q:
            if c == '\\' and q == '"':
                i += 1
            elif c == q:
                q = None
        elif c in '"\'':
            q = c
        elif c in '{[':
            depth += 1
        elif c in '}]':
            depth -= 1
        elif c == ',' and depth == 0:
            out.append(s[start:i])
            start = i + 1
        i += 1
    tail = s[start:]
    if tail.strip():
        out.append(tail)
    return out


def parse_scalar(v):
    if not v:
        return ''
    c = v[0]
    if c == '{' and v[-1] == '}':
        inner = v[1:-1]
        d = {}
        if not inner.strip():
            return d
        if '{' not in inner and '[' not in inner and '"' not in inner and "'" not in inner:
            for part in inner.split(','):
                k, sep, val = part.partition(': ')
                if not sep:
                    k = k.rstrip().rstrip(':')
                d[k.strip()] = val.strip()
            return d
        for part in _split_top(inner):
            k, sep, val = part.partition(': ')
            if not sep:
                k = k.rstrip().rstrip(':')
            d[k.strip()] = parse_scalar(val.strip())
        return d
    if c == '[' and v[-1] == ']':
        inner = v[1:-1]
        if not inner.strip():
            return []
        return [parse_scalar(p.strip()) for p in _split_top(inner)]
    if c == "'" and len(v) >= 2 and v[-1] == "'":
        return v[1:-1].replace("''", "'")
    if c == '"' and len(v) >= 2 and v[-1] == '"':
        return DQ_ESC_RE.sub(_dq_unescape, v[1:-1])
    return v


def _closed(v):
    c = v[0]
    if c == "'":
        return len(v) >= 2 and v[1:].replace("''", "").endswith("'")
    if c == '"':
        if len(v) < 2 or v[-1] != '"':
            return False
        # count trailing backslashes before the last quote
        j, n = len(v) - 2, 0
        while j >= 1 and v[j] == '\\':
            n += 1
            j -= 1
        return n % 2 == 0
    if c == '{':
        return v.count('{') <= v.count('}')
    if c == '[':
        return v.count('[') <= v.count(']')
    return True


class _Parser:
    def __init__(self, lines, stats):
        self.L = lines
        self.n = len(lines)
        self.i = 0
        self.stats = stats

    def parse(self):
        out = {}
        while self.i < self.n:
            line = self.L[self.i]
            if not line.strip():
                self.i += 1
                continue
            ind = len(line) - len(line.lstrip(' '))
            before = self.i
            node = self.block(ind)
            if isinstance(node, dict):
                out.update(node)
            if self.i == before:      # no progress: skip line, stay tolerant
                self.i += 1
                self.stats.skipped_lines += 1
        return out

    def block(self, indent):
        c = self.L[self.i][indent:]
        if c.startswith('- ') or c == '-':
            return self.seq(indent)
        return self.map(indent)

    def map(self, indent):
        d = {}
        L, n = self.L, self.n
        while self.i < n:
            line = L[self.i]
            c = line.lstrip(' ')
            if not c:
                self.i += 1
                continue
            ci = len(line) - len(c)
            if ci < indent:
                break
            if ci > indent:           # stray deeper line: tolerate
                self.i += 1
                self.stats.skipped_lines += 1
                continue
            if c[0] == '-' and (c == '-' or c[1] == ' '):
                break
            idx = c.find(': ')
            if idx >= 0:
                key, val = c[:idx], c[idx + 2:].strip()
            elif c.endswith(':'):
                key, val = c[:-1], ''
            else:
                c2 = c.rstrip()
                if c2.endswith(':'):
                    key, val = c2[:-1], ''
                else:
                    self.i += 1
                    self.stats.skipped_lines += 1
                    continue
            self.i += 1
            d[key] = self.value(val, indent)
        return d

    def value(self, val, indent):
        L, n = self.L, self.n
        if val == '':
            j = self.i
            while j < n and not L[j].strip():
                j += 1
            if j < n:
                line = L[j]
                c = line.lstrip(' ')
                ni = len(line) - len(c)
                if ni > indent:
                    self.i = j
                    return self.block(ni)
                if ni == indent and (c.startswith('- ') or c == '-'):
                    self.i = j
                    return self.seq(indent)
            return ''
        return self.scalar(val, indent)

    def scalar(self, val, indent):
        """val: first-line text; consume continuation lines (deeper indent / open quote)."""
        L, n = self.L, self.n
        c0 = val[0]
        if c0 in '"\'{[':
            if not _closed(val):
                parts = [val]
                guard = 0
                while self.i < n and guard < 200000:
                    nxt = L[self.i].strip()
                    self.i += 1
                    guard += 1
                    if not nxt:
                        parts.append('\n')
                    else:
                        if parts[-1] != '\n' and not (c0 == '"' and parts[-1].endswith('\\')):
                            parts.append(' ')
                        if c0 == '"' and parts[-1].endswith('\\'):
                            parts[-1] = parts[-1][:-1]
                        parts.append(nxt)
                    cur = ''.join(parts)
                    if _closed(cur):
                        break
                val = ''.join(parts)
            return parse_scalar(val)
        # plain scalar: continuation lines are indented deeper than the key
        if self.i < n:
            line = L[self.i]
            if line.startswith(' ' * (indent + 1)) and line.strip() or (not line.strip() and self._blank_then_deeper(indent)):
                parts = [val]
                while self.i < n:
                    line = L[self.i]
                    s = line.strip()
                    if not s:
                        if self._blank_then_deeper(indent):
                            parts.append('\n')
                            self.i += 1
                            continue
                        break
                    if len(line) - len(line.lstrip(' ')) <= indent:
                        break
                    parts.append(s)
                    self.i += 1
                return ' '.join(parts)
        return val

    def _blank_then_deeper(self, indent):
        j = self.i
        L, n = self.L, self.n
        while j < n and not L[j].strip():
            j += 1
        if j >= n or j == self.i:
            return False
        line = L[j]
        return len(line) - len(line.lstrip(' ')) > indent

    def seq(self, indent):
        out = []
        L, n = self.L, self.n
        while self.i < n:
            line = L[self.i]
            c = line.lstrip(' ')
            if not c:
                self.i += 1
                continue
            ci = len(line) - len(c)
            if ci != indent or not (c.startswith('- ') or c == '-'):
                if ci > indent:
                    self.i += 1
                    self.stats.skipped_lines += 1
                    continue
                break
            rest = c[2:].strip() if len(c) > 1 else ''
            if rest == '':
                self.i += 1
                out.append(self.value('', indent))
            elif rest[0] == '-' and (rest == '-' or rest[1:2] == ' '):
                L[self.i] = ' ' * (indent + 2) + rest
                out.append(self.seq(indent + 2))
            elif KV_ITEM_RE.match(rest):
                L[self.i] = ' ' * (indent + 2) + rest
                out.append(self.map(indent + 2))
            else:
                self.i += 1
                out.append(self.scalar(rest, indent))
        return out


class Doc:
    __slots__ = ('cid', 'fid', 'stripped', 'type', 'data', 'raw_len')

    def __init__(self, cid, fid, stripped, type_, data, raw_len):
        self.cid, self.fid, self.stripped, self.type, self.data, self.raw_len = cid, fid, stripped, type_, data, raw_len


def parse_documents(text):
    """-> (docs list, stats). Raises ValueError if not Unity YAML."""
    if not text.lstrip('﻿').startswith(('%YAML', '--- !u!')):
        raise ValueError('not Unity YAML (missing %YAML header)')
    stats = ParseStats()
    heads = list(HDR_RE.finditer(text))
    docs = []
    for k, m in enumerate(heads):
        end = heads[k + 1].start() if k + 1 < len(heads) else len(text)
        body = text[m.end():end]
        lines = body.split('\n')
        if lines and lines[0].endswith('\r'):
            lines = [l.rstrip('\r') for l in lines]
        root = _Parser(lines, stats).parse()
        if root:
            tname = next(iter(root))
            data = root[tname]
            if not isinstance(data, dict):
                data = {}
        else:
            tname, data = '?', {}
        docs.append(Doc(int(m.group(1)), int(m.group(2)), bool(m.group(3)), tname, data, end - m.start()))
    return docs, stats


# --------------------------------------------------------------------------
# 2. guid index
# --------------------------------------------------------------------------

GUID_RE = re.compile(rb'^guid: ([0-9a-f]{32})', re.M)
BUILTIN_GUIDS = {
    '0000000000000000e000000000000000': 'unity_builtin_extra',
    '0000000000000000f000000000000000': 'unity default resources',
}
BUILTIN_IDS = {  # a few well-known ones
    '10202': 'Cube', '10206': 'Cylinder', '10207': 'Sphere', '10208': 'Capsule', '10209': 'Plane', '10210': 'Quad',
    '10303': 'Default-Material', '10754': 'Sprites-Default', '10913': 'UISprite', '10905': 'UISprite',
    '10907': 'Background', '10102': 'Arial', '10301': 'Default-Particle', '10308': 'Default-Line',
    '10304': 'Default-Skybox', '10760': 'Sprites-Mask',
}
# m_Script references that never have a .meta in the project: pre-package uGUI DLLs and editor built-ins.
LEGACY_SCRIPT_GUIDS = {
    'f5f67c52d1564df4a8936ccd202a3bd8': 'UnityEngine.UI(legacy dll)',
    'f70555f144d8491a825f0804e09c671c': 'UnityEngine.UI(legacy dll)',
    '0000000000000000e000000000000000': 'builtin',
}
LEGACY_SCRIPT_IDS = {  # small hand-made table (from memory, incomplete)
    '708705254': 'Text', '-765806418': 'Image', '1392445389': 'Button', '1980459831': 'CanvasScaler',
    '1301386320': 'GraphicRaycaster', '-619905303': 'EventSystem', '1077351063': 'StandaloneInputModule',
    '1367256648': 'ScrollRect', '-2061169968': 'Scrollbar', '-1200242548': 'Mask', '2109663825': 'Toggle',
    '-113659843': 'Slider', '575553740': 'InputField', '-98529514': 'RawImage', '1679637790': 'LayoutElement',
    '1297475563': 'VerticalLayoutGroup', '-405508275': 'HorizontalLayoutGroup', '1741964061': 'ContentSizeFitter',
    '-900027084': 'Outline', '1573420865': 'Shadow', '853051423': 'Dropdown', '-2095666955': 'GridLayoutGroup',
    '13312': 'Tile',
}


def build_guid_index(project, roots=('Assets', 'Packages', os.path.join('Library', 'PackageCache'))):
    idx = {}
    stats = {}
    for r in roots:
        t0 = time.perf_counter()
        cnt = 0
        base = os.path.join(project, r)
        for dp, dn, fn in os.walk(base):
            for f in fn:
                if f.endswith('.meta'):
                    p = os.path.join(dp, f)
                    try:
                        with open(p, 'rb') as fh:
                            m = GUID_RE.search(fh.read(256))
                    except OSError:
                        continue
                    if m:
                        idx[m.group(1).decode()] = os.path.relpath(p[:-5], project).replace('\\', '/')
                        cnt += 1
        stats[r] = (cnt, time.perf_counter() - t0)
    return idx, stats


def find_project(path):
    d = os.path.dirname(os.path.abspath(path))
    while True:
        if os.path.isdir(os.path.join(d, 'Assets')) and os.path.isdir(os.path.join(d, 'ProjectSettings')):
            return d
        nd = os.path.dirname(d)
        if nd == d:
            return None
        d = nd


class Project:
    def __init__(self, root, index):
        self.root = root
        self.index = index
        self._files = {}
        self._inv = {}
        self._layers = None
        # (dll guid|fileID) -> class name, learned from m_EditorClassIdentifier seen anywhere in the project
        self.dll_names = {}
        dp = os.path.join(HERE, 'dll_scripts.json')
        if os.path.exists(dp):
            with open(dp, encoding='utf-8') as fh:
                self.dll_names = json.load(fh)

    @classmethod
    def load(cls, root, index_path=DEFAULT_INDEX):
        if os.path.exists(index_path):
            with open(index_path, encoding='utf-8') as fh:
                index = json.load(fh)
        else:
            index, _ = build_guid_index(root)
            with open(index_path, 'w', encoding='utf-8') as fh:
                json.dump(index, fh)
        return cls(root, index)

    def layers(self):
        if self._layers is None:
            self._layers = []
            try:
                with open(os.path.join(self.root, 'ProjectSettings', 'TagManager.asset'), encoding='utf-8', errors='replace') as fh:
                    docs, _ = parse_documents(fh.read())
                self._layers = docs[0].data.get('layers') or []
            except Exception:
                pass
        return self._layers

    def path_of(self, guid):
        return self.index.get(guid)

    def file_by_guid(self, guid):
        if guid in self._files:
            return self._files[guid]
        uf = None
        p = self.index.get(guid)
        if p and p.endswith(('.prefab', '.unity', '.asset')):
            try:
                uf = UFile(os.path.join(self.root, p), self)
            except Exception:
                uf = None
        self._files[guid] = uf
        return uf

    def inventory(self, guid, _stack=()):
        """component/script names (with counts) inside a prefab incl. nested prefabs."""
        if guid in self._inv:
            return self._inv[guid]
        inv = {}
        if guid not in _stack:
            uf = self.file_by_guid(guid)
            if uf:
                for go in uf.go_nodes():
                    for c in go.comps:
                        nm = uf.comp_name(c)
                        inv[nm] = inv.get(nm, 0) + 1
                for pn in uf.prefab_nodes():
                    for c in pn.comps:
                        nm = uf.comp_name(c)
                        inv[nm] = inv.get(nm, 0) + 1
                    for nm, k in self.inventory(pn.source_guid, _stack + (guid,)).items():
                        inv[nm] = inv.get(nm, 0) + k
        self._inv[guid] = inv
        return inv


# --------------------------------------------------------------------------
# 3. model: hierarchy
# --------------------------------------------------------------------------

def fid_of(ref):
    if isinstance(ref, dict):
        try:
            return int(ref.get('fileID', 0))
        except (TypeError, ValueError):
            return 0
    return 0


NOISE_PREFIXES = ('m_LocalPosition.', 'm_LocalRotation.', 'm_LocalEulerAnglesHint.', 'm_LocalScale.',
                  'm_AnchorMin.', 'm_AnchorMax.', 'm_AnchoredPosition.', 'm_SizeDelta.', 'm_Pivot.')
NOISE_EXACT = ('m_Name', 'm_RootOrder')
SKIP_FIELDS = {'m_ObjectHideFlags', 'm_CorrespondingSourceObject', 'm_PrefabInstance', 'm_PrefabAsset',
               'm_GameObject', 'm_EditorHideFlags', 'm_Script', 'm_EditorClassIdentifier', 'serializedVersion'}
LIGHT_TYPES = {'0': 'Spot', '1': 'Directional', '2': 'Point', '3': 'Area(Rect)', '4': 'Area(Disc)'}
KEY_FIELDS = {
    'MeshFilter': ['m_Mesh'],
    'MeshRenderer': ['m_Materials', 'm_Enabled'],
    'SkinnedMeshRenderer': ['m_Mesh', 'm_Materials', 'm_Enabled'],
    'SpriteRenderer': ['m_Sprite', 'm_Color', 'm_SortingOrder'],
    'BoxCollider': ['m_IsTrigger', 'm_Size', 'm_Center'],
    'SphereCollider': ['m_IsTrigger', 'm_Radius', 'm_Center'],
    'CapsuleCollider': ['m_IsTrigger', 'm_Radius', 'm_Height', 'm_Center'],
    'MeshCollider': ['m_IsTrigger', 'm_Convex', 'm_Mesh'],
    'BoxCollider2D': ['m_IsTrigger', 'm_Size', 'm_Offset'],
    'CircleCollider2D': ['m_IsTrigger', 'm_Radius'],
    'Light': ['m_Type', 'm_Color', 'm_Intensity', 'm_Range', 'm_SpotAngle', 'm_Shadows'],
    'Camera': ['orthographic', 'field of view', 'near clip plane', 'far clip plane', 'm_Depth', 'm_CullingMask'],
    'Rigidbody': ['m_Mass', 'm_UseGravity', 'm_IsKinematic', 'm_Constraints'],
    'Rigidbody2D': ['m_BodyType', 'm_Mass', 'm_GravityScale'],
    'Animator': ['m_Controller', 'm_Avatar', 'm_ApplyRootMotion'],
    'Animation': ['m_Animation'],
    'AudioSource': ['m_audioClip', 'm_PlayOnAwake', 'Loop', 'm_Volume'],
    'Canvas': ['m_RenderMode', 'm_SortingOrder'],
    'CanvasGroup': ['m_Alpha', 'm_Interactable', 'm_BlocksRaycasts'],
    'ParticleSystemRenderer': ['m_Materials'],
    'LODGroup': ['m_Size'],
    'NavMeshAgent': ['m_Speed', 'm_Radius', 'm_Height'],
    'VideoPlayer': ['m_VideoClip'],
    'TrailRenderer': ['m_Materials'],
    'LineRenderer': ['m_Materials'],
    'Terrain': ['m_TerrainData'],
    'TerrainCollider': ['m_TerrainData'],
    'ReflectionProbe': ['m_Mode', 'm_BoxSize'],
    'CharacterController': ['m_Height', 'm_Radius'],
}
TRANSFORM_TYPES = ('Transform', 'RectTransform')


class Node:
    __slots__ = ('kind', 'doc', 'name', 'children', 'parent', 'comps', 'tr', 'source_guid', 'mods', '_sig', 'note')

    def __init__(self, kind, doc):
        self.kind, self.doc = kind, doc
        self.name = ''
        self.children = []
        self.parent = None
        self.comps = []       # component docs (for prefab nodes: components added to the instance)
        self.tr = None
        self.source_guid = None
        self.mods = []
        self._sig = None
        self.note = ''


class UFile:
    def __init__(self, path, project=None, text=None):
        self.file = path
        self.project = project
        t0 = time.perf_counter()
        if text is None:
            with open(path, 'rb') as fh:
                raw = fh.read()
            if not is_unity_yaml(raw[:16]):
                raise ValueError('not Unity YAML (binary or other format)')
            text = raw.decode('utf-8', errors='replace')
        self.chars = len(text)
        self.lines = text.count('\n')
        self.t_read = time.perf_counter() - t0
        t0 = time.perf_counter()
        self.doclist, self.stats = parse_documents(text)
        self.t_parse = time.perf_counter() - t0
        t0 = time.perf_counter()
        self.docs = {}
        for d in self.doclist:
            self.docs.setdefault(d.fid, d)
        self._build()
        self.t_build = time.perf_counter() - t0

    # ---- build tree ----
    def _build(self):
        docs = self.docs
        self.nodes = {}        # fid of GameObject / PrefabInstance -> Node
        self.tr2node = {}      # transform fid -> Node
        self.roots = []
        self.orphan_comps = []
        for d in self.doclist:
            if d.type == 'GameObject' and not d.stripped:
                n = Node('go', d)
                n.name = str(d.data.get('m_Name', ''))
                self.nodes[d.fid] = n
            elif d.type == 'PrefabInstance':
                n = Node('prefab', d)
                mod = d.data.get('m_Modification') or {}
                if not isinstance(mod, dict):
                    mod = {}
                src = d.data.get('m_SourcePrefab') or {}
                n.source_guid = src.get('guid') if isinstance(src, dict) else None
                n.mods = [m for m in (mod.get('m_Modifications') or []) if isinstance(m, dict)]
                nm = None
                for m in n.mods:
                    if m.get('propertyPath') == 'm_Name':
                        nm = m.get('value')
                        break
                if nm is None:
                    p = self.project.path_of(n.source_guid) if self.project and n.source_guid else None
                    nm = os.path.splitext(os.path.basename(p))[0] if p else '<prefab %s>' % (n.source_guid or '?')[:8]
                n.name = str(nm)
                self.nodes[d.fid] = n
        # components
        for go in list(self.nodes.values()):
            if go.kind != 'go':
                continue
            for c in go.doc.data.get('m_Component') or []:
                # new format: {component: {fileID}} ; pre-5.5 format: {<classId>: {fileID}}
                cref = (c.get('component') or next(iter(c.values()), None)) if isinstance(c, dict) else None
                cd = docs.get(fid_of(cref))
                if cd is None:
                    continue
                if cd.type in TRANSFORM_TYPES:
                    go.tr = cd
                    self.tr2node[cd.fid] = go
                go.comps.append(cd)
        # stripped transforms -> prefab node ; components added to stripped GameObjects
        for d in self.doclist:
            if d.stripped:
                pn = self.nodes.get(fid_of(d.data.get('m_PrefabInstance')))
                if pn is not None and d.type in TRANSFORM_TYPES:
                    self.tr2node.setdefault(d.fid, pn)
            elif d.type not in ('GameObject', 'PrefabInstance') and 'm_GameObject' in d.data:
                g = docs.get(fid_of(d.data.get('m_GameObject')))
                if g is not None and g.stripped:
                    pn = self.nodes.get(fid_of(g.data.get('m_PrefabInstance')))
                    if pn is not None:
                        pn.comps.append(d)
        # parents
        for n in self.nodes.values():
            if n.kind == 'go':
                pf = fid_of(n.tr.data.get('m_Father')) if n.tr else 0
            else:
                mod = n.doc.data.get('m_Modification') or {}
                pf = fid_of(mod.get('m_TransformParent')) if isinstance(mod, dict) else 0
            par = self.tr2node.get(pf) if pf else None
            if par is not None and par is not n:
                n.parent = par
                pd = docs.get(pf)
                if pd is not None and pd.stripped:
                    n.note = 'added under instance'
        # children in m_Children order
        placed = set()
        for n in self.nodes.values():
            if n.kind == 'go' and n.tr:
                for c in n.tr.data.get('m_Children') or []:
                    ch = self.tr2node.get(fid_of(c))
                    if ch is not None and ch.parent is n and id(ch) not in placed:
                        n.children.append(ch)
                        placed.add(id(ch))
        for n in self.nodes.values():
            if n.parent is not None and id(n) not in placed:
                n.parent.children.append(n)
                placed.add(id(n))
        # roots (SceneRoots order when present)
        rootset = [n for n in self.nodes.values() if n.parent is None]
        ordered = []
        seen = set()
        for d in self.doclist:
            if d.type == 'SceneRoots':
                for r in d.data.get('m_Roots') or []:
                    f = fid_of(r)
                    n = self.tr2node.get(f) or self.nodes.get(f)
                    if n is not None and n.parent is None and id(n) not in seen:
                        ordered.append(n)
                        seen.add(id(n))
        for n in rootset:
            if id(n) not in seen:
                ordered.append(n)
        self.roots = ordered
        # break cycles defensively
        self._decycle()

    def _decycle(self):
        seen = set()
        stack = [(r, None) for r in self.roots]
        while stack:
            n, par = stack.pop()
            if id(n) in seen:
                if par is not None:
                    par.children = [c for c in par.children if c is not n]
                continue
            seen.add(id(n))
            for c in n.children:
                stack.append((c, n))
        # nodes only reachable through a parent cycle become roots
        for n in self.nodes.values():
            if id(n) not in seen:
                n.parent = None
                self.roots.append(n)
                stack = [n]
                while stack:
                    m = stack.pop()
                    if id(m) in seen:
                        continue
                    seen.add(id(m))
                    m.children = [c for c in m.children if id(c) not in seen]
                    stack.extend(m.children)

    def go_nodes(self):
        return [n for n in self.nodes.values() if n.kind == 'go']

    def prefab_nodes(self):
        return [n for n in self.nodes.values() if n.kind == 'prefab']

    def is_hierarchy(self):
        return bool(self.nodes)

    # ---- names ----
    def script_name(self, doc):
        s = doc.data.get('m_Script')
        guid = s.get('guid') if isinstance(s, dict) else None
        p = self.project.path_of(guid) if (self.project and guid) else None
        if p and p.endswith('.cs'):
            return os.path.splitext(os.path.basename(p))[0]
        eci = doc.data.get('m_EditorClassIdentifier')
        if isinstance(eci, str) and eci:
            return eci.split('::')[-1].split('.')[-1]
        if guid and self.project:
            learned = self.project.dll_names.get('%s|%s' % (guid, s.get('fileID')))
            if learned:
                return learned
        if p:
            return '%s#%s' % (os.path.basename(p), s.get('fileID'))
        if guid in LEGACY_SCRIPT_GUIDS:
            fid = str(s.get('fileID'))
            return LEGACY_SCRIPT_IDS.get(fid) or '%s#%s' % (LEGACY_SCRIPT_GUIDS[guid], fid)
        if guid:
            return 'Script?%s' % guid[:8]
        return 'MonoBehaviour?'

    def comp_name(self, doc):
        if doc.type == 'MonoBehaviour':
            return self.script_name(doc)
        return doc.type

    def node_comp_names(self, n):
        return [self.comp_name(c) for c in n.comps if c.type not in TRANSFORM_TYPES]

    def path(self, n):
        parts = []
        while n is not None:
            parts.append(n.name)
            n = n.parent
        return '/'.join(reversed(parts))

    # ---- references / values ----
    def ref(self, d):
        fid = str(d.get('fileID', '0'))
        guid = d.get('guid')
        if guid:
            if guid in BUILTIN_GUIDS:
                return 'builtin:' + BUILTIN_IDS.get(fid, '#' + fid)
            p = self.project.path_of(guid) if self.project else None
            if p:
                return os.path.basename(p)
            return '<unresolved guid %s>' % guid[:8]
        if fid == '0':
            return 'None'
        try:
            t = self.docs.get(int(fid))
        except ValueError:
            t = None
        if t is None:
            return '<missing #%s>' % fid
        if t.stripped:
            pn = self.nodes.get(fid_of(t.data.get('m_PrefabInstance')))
            return '<%s in prefab instance "%s">' % (t.type, pn.name if pn else '?')
        if t.type == 'GameObject':
            return 'GO "%s"' % t.data.get('m_Name', '')
        g = self.docs.get(fid_of(t.data.get('m_GameObject'))) if 'm_GameObject' in t.data else None
        if g is not None and g.type == 'GameObject' and not g.stripped:
            return '"%s".%s' % (g.data.get('m_Name', ''), self.comp_name(t))
        nm = t.data.get('m_Name')
        return '%s "%s"' % (self.comp_name(t), nm) if nm else '%s #%s' % (self.comp_name(t), fid)

    def short(self, v, maxlen=80):
        if isinstance(v, dict):
            if 'fileID' in v:
                return self.ref(v)
            if not v:
                return '{}'
            if all(not isinstance(x, (dict, list)) for x in v.values()):
                ks = tuple(v.keys())
                if ks in (('x', 'y'), ('x', 'y', 'z'), ('x', 'y', 'z', 'w')):
                    return '(' + ', '.join(str(x) for x in v.values()) + ')'
                if ks == ('r', 'g', 'b', 'a'):
                    return 'rgba(' + ', '.join(_num(x) for x in v.values()) + ')'
                s = '{' + ', '.join('%s: %s' % (k, x) for k, x in v.items()) + '}'
                return s if len(s) <= maxlen else s[:maxlen - 1] + '…'
            return None  # needs block rendering
        if isinstance(v, list):
            if not v:
                return '[]'
            if all(not isinstance(x, list) and self.short(x) is not None for x in v):
                items = [self.short(x, 40) for x in v[:3]]
                s = '[%d] %s' % (len(v), ', '.join(items))
                if len(v) > 3:
                    s += ', …'
                return s
            return None
        s = str(v)
        if len(s) > 64 and re.fullmatch(r'[0-9a-fA-F]+', s[:200]) and ' ' not in s[:2000]:
            return '<hex blob %d bytes>' % (len(s) // 2)
        s = s.replace('\n', '\\n')
        return s if len(s) <= maxlen else s[:maxlen - 1] + '… (%d chars)' % len(s)

    def render_fields(self, data, indent, out, depth=0, skip=SKIP_FIELDS, only=None):
        pad = '  ' * indent
        for k, v in data.items():
            if only is not None and k not in only:
                continue
            if k in skip:
                continue
            if k == 'm_Name' and v == '':
                continue
            if k == 'm_Enabled' and str(v) == '1':
                continue
            self._render_kv(k, v, pad, indent, out, depth)

    def _render_kv(self, k, v, pad, indent, out, depth):
        # UnityEvent shortcut
        if isinstance(v, dict) and list(v.keys()) == ['m_PersistentCalls']:
            calls = (v['m_PersistentCalls'] or {}).get('m_Calls') if isinstance(v['m_PersistentCalls'], dict) else None
            if not calls:
                out.append('%s%s: (event, no listeners)' % (pad, k))
            else:
                cs = ['%s.%s' % (self.short(c.get('m_Target', {})) if isinstance(c.get('m_Target'), dict) else '?', c.get('m_MethodName'))
                      for c in calls if isinstance(c, dict)]
                out.append('%s%s: event -> %s' % (pad, k, '; '.join(cs)))
            return
        s = self.short(v)
        if s is not None:
            out.append('%s%s: %s' % (pad, k, s))
            return
        if depth >= 4:
            out.append('%s%s: <nested %s>' % (pad, k, 'list[%d]' % len(v) if isinstance(v, list) else 'object'))
            return
        if isinstance(v, dict):
            out.append('%s%s:' % (pad, k))
            self.render_fields(v, indent + 1, out, depth + 1, skip=())
        else:
            out.append('%s%s: [%d]' % (pad, k, len(v)))
            for item in v[:2]:
                if isinstance(item, dict):
                    sub = []
                    self.render_fields(item, indent + 2, sub, depth + 1, skip=())
                    if sub:
                        sub[0] = '  ' * (indent + 1) + '- ' + sub[0].lstrip()
                    out.extend(sub)
                else:
                    out.append('%s  - %s' % (pad, self.short(item) or '<nested>'))
            if len(v) > 2:
                out.append('%s  … +%d more' % (pad, len(v) - 2))

    # ---- prefab modifications ----
    def mods_summary(self, n):
        """-> (xform_line, [(target_fid, path, value)])"""
        pos, rot, scale, other, noise = {}, {}, {}, [], 0
        for m in n.mods:
            pp = str(m.get('propertyPath', ''))
            val = m.get('value', '')
            oref = m.get('objectReference')
            if pp.startswith('m_LocalPosition.'):
                pos[pp[-1]] = val
            elif pp.startswith('m_LocalScale.'):
                scale[pp[-1]] = val
            elif pp.startswith('m_LocalRotation.') or pp.startswith('m_LocalEulerAnglesHint.'):
                if pp.startswith('m_LocalEulerAnglesHint.'):
                    rot[pp[-1]] = val
                noise += 1
            elif pp in NOISE_EXACT or pp.startswith(NOISE_PREFIXES):
                noise += 1
            else:
                if isinstance(oref, dict) and (fid_of(oref) or oref.get('guid')):
                    val = self.ref(oref)
                other.append((fid_of(m.get('target')), pp, val))
        bits = []
        if pos:
            bits.append('pos=(%s)' % ', '.join(_num(pos.get(a, '0')) for a in 'xyz'))
        if rot and any(_num(v) != '0' for v in rot.values()):
            bits.append('euler=(%s)' % ', '.join(_num(rot.get(a, '0')) for a in 'xyz'))
        if scale and any(_num(v) != '1' for v in scale.values()):
            bits.append('scale=(%s)' % ', '.join(_num(scale.get(a, '1')) for a in 'xyz'))
        if noise and not bits:
            bits.append('transform/name only')
        return ' '.join(bits), other

    # ---- signatures & collapsing ----
    def sig(self, n):
        if n._sig is None:
            stack = [(n, False)]
            while stack:
                m, done = stack.pop()
                if m._sig is not None:
                    continue
                if not done:
                    stack.append((m, True))
                    for c in m.children:
                        if c._sig is None:
                            stack.append((c, False))
                else:
                    kids = tuple(c._sig for c in m.children)
                    if m.kind == 'go':
                        base = ('g', tuple(self.node_comp_names(m)), str(m.doc.data.get('m_IsActive', '1')))
                    else:
                        base = ('p', m.source_guid, tuple(self.node_comp_names(m)))
                    m._sig = hash((base, kids))
        return n._sig

    def groups(self, children, collapse, min_group=3):
        if not collapse or len(children) < min_group:
            return [[c] for c in children]
        by = {}
        order = []
        for c in children:
            s = self.sig(c)
            if s not in by:
                by[s] = []
                order.append(s)
            by[s].append(c)
        out = []
        for s in order:
            g = by[s]
            if len(g) >= min_group:
                out.append(g)
            else:
                out.extend([c] for c in g)
        return out

    def node_label(self, n, with_name=True, brief_mods=True):
        if n.kind == 'go':
            d = n.doc.data
            flags = []
            if str(d.get('m_IsActive', '1')) == '0':
                flags.append('inactive')
            tag = d.get('m_TagString', 'Untagged')
            if tag and tag != 'Untagged':
                flags.append('tag=%s' % tag)
            layer = str(d.get('m_Layer', '0'))
            if layer != '0':
                names = self.project.layers() if self.project else []
                li = int(layer) if layer.isdigit() else -1
                flags.append('layer=%s' % (names[li] if 0 <= li < len(names) and names[li] else layer))
            if n.note:
                flags.append(n.note)
            s = (n.name if with_name else '')
            if flags:
                s += ' (%s)' % ', '.join(flags)
            comps = self.node_comp_names(n)
            if comps:
                s += ' [%s]' % ', '.join(_dedupe(comps))
            elif not with_name:
                s += ' (empty GameObject)'
            return s.strip()
        p = self.project.path_of(n.source_guid) if (self.project and n.source_guid) else None
        src = os.path.basename(p) if p else '<missing prefab %s>' % (n.source_guid or '?')[:8]
        s = ('%s ' % n.name if with_name and n.name != os.path.splitext(src)[0] else '') + '<- ' + src
        if brief_mods:
            xf, other = self.mods_summary(n)
            if with_name and other:
                shown = ['%s=%s' % (pp, self.short(v, 30)) for _, pp, v in other[:3]]
                s += ' {%d overrides: %s%s}' % (len(other), ', '.join(shown), ', …' if len(other) > 3 else '')
            elif other and not with_name:
                s += ' {overrides vary}'
        comps = self.node_comp_names(n)
        if comps:
            s += ' +[%s]' % ', '.join(_dedupe(comps))
        if n.note:
            s += ' (%s)' % n.note
        return s

    def count_desc(self, n):
        c = 0
        stack = list(n.children)
        while stack:
            m = stack.pop()
            c += 1
            stack.extend(m.children)
        return c

    def render_tree(self, depth=None, collapse=True):
        out = []
        if not self.is_hierarchy():
            return self.render_assets(depth=depth, collapse=collapse)
        stack = [('grp', g, 0) for g in reversed(self.groups(self.roots, collapse))]
        while stack:
            _, g, lvl = stack.pop()
            n = g[0]
            pad = '  ' * lvl
            if len(g) == 1:
                line = pad + self.node_label(n)
            else:
                names = [x.name for x in g]
                uniq = list(dict.fromkeys(names))
                if len(uniq) == 1:
                    ex = 'all named "%s"' % uniq[0]
                else:
                    ex = 'e.g. ' + ', '.join(uniq[:3]) + (', …' if len(uniq) > 3 else '')
                line = '%s%d× %s  (%s)' % (pad, len(g), self.node_label(n, with_name=False), ex)
            if n.children:
                if depth is not None and lvl + 1 >= depth:
                    line += '  (+%d children, %d descendants%s)' % (len(n.children), self.count_desc(n), ' each' if len(g) > 1 else '')
                else:
                    for cg in reversed(self.groups(n.children, collapse)):
                        stack.append(('grp', cg, lvl + 1))
            out.append(line)
        # non-hierarchy documents worth mentioning (settings docs in scenes)
        extra = {}
        used = set()
        for n in self.nodes.values():
            used.add(n.doc.fid)
            for c in n.comps:
                used.add(c.fid)
        for d in self.doclist:
            if d.fid not in used and not d.stripped and d.type != 'GameObject':
                extra[d.type] = extra.get(d.type, 0) + 1
        if extra:
            out.append('(other documents: %s)' % ', '.join('%s×%d' % (k, v) if v > 1 else k for k, v in extra.items()))
        return out

    def render_assets(self, depth=None, collapse=True):
        """ScriptableObject / other non-hierarchy .asset files."""
        out = []
        docs = [d for d in self.doclist if not d.stripped]
        fdepth = 4 - (depth if depth is not None else 0)   # overview: shallower field depth
        groups = {}
        order = []
        for d in docs:
            k = self.comp_name(d)
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(d)
        for k in order:
            g = groups[k]
            if collapse and len(g) >= 3:
                names = [str(d.data.get('m_Name') or '#%d' % d.fid) for d in g]
                out.append('%d× %s  (e.g. %s%s)' % (len(g), k, ', '.join(names[:3]), ', …' if len(names) > 3 else ''))
                if depth is None:
                    out.append('  first:')
                    self.render_fields(g[0].data, 2, out, depth=0)
            else:
                for d in g:
                    out.append('%s "%s"' % (k, d.data.get('m_Name', '')))
                    self.render_fields(d.data, 1, out, depth=max(0, min(4, 4 - fdepth)) if depth is not None else 0)
        return out

    def overview(self, depth=3, budget_tokens=3000, collapse=True):
        budget = budget_tokens * 4
        d = depth
        while True:
            lines = self.render_tree(depth=d, collapse=collapse)
            text = '\n'.join(lines)
            if len(text) <= budget or d <= 1:
                break
            d -= 1
        head = '# %s  (%d docs, %d GameObjects, %d prefab instances; depth %d)' % (
            os.path.basename(self.file), len(self.doclist), len(self.go_nodes()), len(self.prefab_nodes()), d)
        if len(text) > budget:
            kept, size = [], 0
            for l in lines:
                if size + len(l) + 1 > budget:
                    break
                kept.append(l)
                size += len(l) + 1
            kept.append('… truncated by token budget: %d more lines' % (len(lines) - len(kept)))
            text = '\n'.join(kept)
        return head + '\n' + text

    # ---- queries ----
    def resolve_path(self, path):
        parts = [p for p in path.split('/') if p != '']
        cands = self.roots
        found = []
        for i, p in enumerate(parts):
            m = re.fullmatch(r'(.*)\[(\d+)\]', p)
            idx = None
            if m and not any(c.name == p for c in cands):
                p, idx = m.group(1), int(m.group(2))
            found = [c for c in cands if c.name == p]
            if idx is not None:
                found = found[idx:idx + 1]
            if not found:
                return []
            if i < len(parts) - 1:
                cands = [ch for f in found for ch in f.children]
        return found

    def detail(self, path):
        if not self.is_hierarchy():
            out = []
            for d in self.doclist:
                if not path or str(d.data.get('m_Name', '')) == path or str(d.fid) == path:
                    out.append('%s "%s"  (fileID %d)' % (self.comp_name(d), d.data.get('m_Name', ''), d.fid))
                    self.render_fields(d.data, 1, out)
            return '\n'.join(out) if out else 'no document named %r' % path
        found = self.resolve_path(path)
        if not found:
            return 'not found: %s' % path
        out = []
        if len(found) > 1:
            out.append('(%d objects match this path; showing the first, use name[i] for others)' % len(found))
        out.extend(self.detail_node(found[0]))
        return '\n'.join(out)

    def detail_node(self, n):
        out = []
        out.append('%s  path: %s' % ('GameObject' if n.kind == 'go' else 'PrefabInstance', self.path(n)))
        if n.kind == 'go':
            d = n.doc.data
            out.append('  ' + (self.node_label(n) or n.name))
            if str(d.get('m_StaticEditorFlags', '0')) != '0':
                out.append('  static flags: %s' % d.get('m_StaticEditorFlags'))
            for c in n.comps:
                cn = self.comp_name(c)
                if c.type in TRANSFORM_TYPES:
                    td = c.data
                    bits = ['pos=%s' % self.short(td.get('m_LocalPosition', {}))]
                    eh = td.get('m_LocalEulerAnglesHint')
                    if isinstance(eh, dict) and any(_num(v) != '0' for v in eh.values()):
                        bits.append('euler=%s' % self.short(eh))
                    sc = td.get('m_LocalScale')
                    if isinstance(sc, dict) and any(_num(v) != '1' for v in sc.values()):
                        bits.append('scale=%s' % self.short(sc))
                    if c.type == 'RectTransform':
                        for k in ('m_AnchorMin', 'm_AnchorMax', 'm_AnchoredPosition', 'm_SizeDelta', 'm_Pivot'):
                            bits.append('%s=%s' % (k[2:], self.short(td.get(k, {}))))
                    out.append('  %s: %s' % (c.type, ' '.join(bits)))
                elif c.type == 'MonoBehaviour':
                    out.append('  %s (script)%s' % (cn, '' if str(c.data.get('m_Enabled', '1')) == '1' else ' DISABLED'))
                    self.render_fields(c.data, 2, out)
                else:
                    keys = KEY_FIELDS.get(c.type)
                    out.append('  %s%s' % (cn, '' if str(c.data.get('m_Enabled', '1')) == '1' else ' DISABLED'))
                    if keys:
                        sub = []
                        self.render_fields(c.data, 2, sub, only=set(keys))
                        if c.type == 'Light':
                            sub = [re.sub(r'^    m_Type: (\d+)', lambda m: '    m_Type: ' + LIGHT_TYPES.get(m.group(1), m.group(1)), s) for s in sub]
                        out.extend(sub)
        else:
            p = self.project.path_of(n.source_guid) if (self.project and n.source_guid) else None
            out.append('  source: %s' % (p or '<missing prefab guid %s>' % n.source_guid))
            xf, other = self.mods_summary(n)
            out.append('  transform/name overrides: %s' % (xf or 'none'))
            src = self.project.file_by_guid(n.source_guid) if (self.project and n.source_guid) else None
            if other:
                out.append('  overrides (%d):' % len(other))
                by = {}
                for t, pp, v in other:
                    by.setdefault(t, []).append((pp, v))
                for t, lst in by.items():
                    tn = '#%d' % t
                    if src is not None:
                        td = src.docs.get(t)
                        if td is not None:
                            tn = src.ref({'fileID': str(t)})
                        else:
                            tn = '<in nested prefab #%d>' % t
                    out.append('    on %s:' % tn)
                    for pp, v in lst[:40]:
                        out.append('      %s = %s' % (pp, self.short(v)))
                    if len(lst) > 40:
                        out.append('      … +%d more' % (len(lst) - 40))
            mod = n.doc.data.get('m_Modification') or {}
            for k in ('m_RemovedComponents', 'm_RemovedGameObjects', 'm_AddedGameObjects', 'm_AddedComponents'):
                v = mod.get(k) if isinstance(mod, dict) else None
                if v:
                    out.append('  %s: %d' % (k[2:], len(v)))
            for c in n.comps:
                out.append('  added component %s' % self.comp_name(c))
                if c.type == 'MonoBehaviour':
                    self.render_fields(c.data, 2, out)
        if n.children:
            out.append('  children (%d):' % len(n.children))
            for g in self.groups(n.children, True):
                if len(g) == 1:
                    out.append('    ' + self.node_label(g[0], brief_mods=False))
                else:
                    out.append('    %d× %s (e.g. %s)' % (len(g), self.node_label(g[0], with_name=False, brief_mods=False),
                                                         ', '.join(list(dict.fromkeys(x.name for x in g))[:3])))
        return out

    def find(self, name, deep=True, limit=100):
        low = name.lower()
        out = []
        hits = []
        if not self.is_hierarchy():
            for d in self.doclist:
                if self.comp_name(d).lower() == low:
                    hits.append('%s "%s"' % (self.comp_name(d), d.data.get('m_Name', '')))
        else:
            for n in self.nodes.values():
                k = sum(1 for c in n.comps if self.comp_name(c).lower() == low)
                if k:
                    hits.append(self.path(n) + (' (×%d)' % k if k > 1 else '') + (' [added to prefab instance]' if n.kind == 'prefab' else ''))
        out.append('%d object(s) in this file with %s' % (len(hits), name))
        # group by parent path so the shared prefix is printed once
        byp = {}
        for h in hits:
            par, _, leaf = h.rpartition('/')
            byp.setdefault(par, []).append(leaf)
        shown = 0
        for par, leaves in byp.items():
            if shown >= limit:
                out.append('  … +%d more' % (len(hits) - shown))
                break
            take = leaves[:limit - shown]
            shown += len(take)
            if len(leaves) == 1:
                out.append('  ' + (par + '/' if par else '') + leaves[0])
            else:
                out.append('  %s/ (%d): %s' % (par, len(leaves), ', '.join(take)))
        if deep and self.project and self.is_hierarchy():
            by_src = {}
            for n in self.prefab_nodes():
                inv = self.project.inventory(n.source_guid)
                k = sum(v for nm, v in inv.items() if nm.lower() == low)
                if k:
                    by_src.setdefault((n.source_guid, k), []).append(n)
            if by_src:
                tot = sum(len(v) for v in by_src.values())
                out.append('%d prefab instance(s) whose source prefab contains %s:' % (tot, name))
                shown = 0
                for (g, k), ns in by_src.items():
                    p = self.project.path_of(g) or g
                    paths = [self.path(x) for x in ns]
                    out.append('  %d× %s (%d inside each): %s%s' % (len(ns), os.path.basename(p), k, '; '.join(paths[:3]), '; …' if len(paths) > 3 else ''))
                    shown += 1
                    if shown >= limit:
                        out.append('  … +%d more source prefabs' % (len(by_src) - shown))
                        break
        return '\n'.join(out)


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    s = ('%.3f' % f).rstrip('0').rstrip('.')
    return '0' if s in ('-0', '') else s


def _dedupe(names):
    """unique names in order; repeated ones get a ×N suffix"""
    seen, out = {}, []
    for n in names:
        if n not in seen:
            seen[n] = 1
            out.append(n)
        else:
            seen[n] += 1
    return [n if seen[n] == 1 else '%s×%d' % (n, seen[n]) for n in out]


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    if len(argv) < 3:
        print(__doc__)
        return 2
    cmd, target = argv[1], argv[2]
    rest = argv[3:]

    def opt(name, default=None):
        if name in rest:
            i = rest.index(name)
            v = rest[i + 1]
            del rest[i:i + 2]
            return v
        return default

    def flag(name):
        if name in rest:
            rest.remove(name)
            return True
        return False

    if cmd == 'index':
        out = opt('--out', DEFAULT_INDEX)
        t0 = time.perf_counter()
        idx, stats = build_guid_index(target)
        with open(out, 'w', encoding='utf-8') as fh:
            json.dump(idx, fh)
        print('guids: %d, %.2fs, %d bytes -> %s' % (len(idx), time.perf_counter() - t0, os.path.getsize(out), out))
        for r, (c, t) in stats.items():
            print('  %s: %d metas, %.2fs' % (r, c, t))
        return 0
    root = find_project(target)
    project = Project.load(root, opt('--index', DEFAULT_INDEX)) if root else None
    uf = UFile(target, project)
    if cmd == 'overview':
        print(uf.overview(depth=int(opt('--depth', 3)), budget_tokens=int(opt('--budget', 3000)), collapse=not flag('--no-collapse')))
    elif cmd == 'tree':
        print('\n'.join(uf.render_tree(depth=None, collapse=not flag('--no-collapse'))))
    elif cmd == 'detail':
        print(uf.detail(rest[0] if rest else ''))
    elif cmd == 'find':
        shallow = flag('--shallow')
        print(uf.find(rest[0], deep=not shallow))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
