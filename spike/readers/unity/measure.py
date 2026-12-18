#!/usr/bin/env python3
"""Spike measurements for unity_reader.py.

  measure.py coverage <project>   -> coverage.json  (parses every .unity/.prefab/.asset under Assets/)
  measure.py sizes    <project>   -> sizes.json + samples/  (needs coverage.json for file selection)
"""
import json
import os
import statistics
import sys
import time
import traceback
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import unity_reader as ur  # noqa: E402

_PROJECT = None


def _init(root):
    global _PROJECT
    with open(ur.DEFAULT_INDEX, encoding='utf-8') as fh:
        _PROJECT = ur.Project(root, json.load(fh))


def _cover(path):
    r = {'path': path, 'size': os.path.getsize(path)}
    try:
        with open(path, 'rb') as fh:
            head = fh.read(16)
        if not ur.is_unity_yaml(head):
            r['status'] = 'non-yaml'
            return r
        t0 = time.perf_counter()
        uf = ur.UFile(path, _PROJECT)
        r['time'] = time.perf_counter() - t0
        r['status'] = 'ok'
        r['docs'] = len(uf.doclist)
        r['chars'] = uf.chars
        r['lines'] = uf.lines
        r['skipped_lines'] = uf.stats.skipped_lines
        r['gos'] = len(uf.go_nodes())
        r['prefabs'] = len(uf.prefab_nodes())
        r['root_type'] = uf.doclist[0].type if uf.doclist else None
        r['types'] = sorted({d.type for d in uf.doclist})[:12]
        r['unknown_docs'] = sum(1 for d in uf.doclist if d.type == '?')
        # rendering must not crash either
        uf.render_tree(depth=3)
        scripts = {}
        for d in uf.doclist:
            if d.type == 'MonoBehaviour' and not d.stripped:
                s = d.data.get('m_Script')
                if isinstance(s, dict):
                    eci = d.data.get('m_EditorClassIdentifier')
                    sp = _PROJECT.index.get(s.get('guid'))
                    if eci and isinstance(eci, str) and not (sp or '').endswith('.cs'):
                        r.setdefault('dllnames', {})['%s|%s' % (s.get('guid'), s.get('fileID'))] = eci.split('::')[-1].split('.')[-1]
                    key = '%s|%s|%s' % (s.get('guid'), s.get('fileID'), 1 if d.data.get('m_EditorClassIdentifier') else 0)
                    scripts[key] = scripts.get(key, 0) + 1
                else:
                    scripts['none|0|0'] = scripts.get('none|0|0', 0) + 1
        r['scripts'] = scripts
        nfields = 0
        if uf.doclist and uf.doclist[0].type == 'MonoBehaviour':
            nfields = len([k for k in uf.doclist[0].data if k not in ur.SKIP_FIELDS])
        r['so_fields'] = nfields
    except Exception as e:
        r['status'] = 'error'
        r['error'] = '%s: %s' % (type(e).__name__, str(e)[:200])
        r['tb'] = traceback.format_exc()[-600:]
    return r


def all_files(root):
    out = []
    for dp, dn, fn in os.walk(os.path.join(root, 'Assets')):
        for f in fn:
            if f.endswith(('.unity', '.prefab', '.asset')):
                out.append(os.path.join(dp, f))
    return out


def coverage(root):
    files = all_files(root)
    files.sort(key=os.path.getsize, reverse=True)
    t0 = time.perf_counter()
    with Pool(8, initializer=_init, initargs=(root,)) as pool:
        res = pool.map(_cover, files, chunksize=4)
    wall = time.perf_counter() - t0
    with open(os.path.join(HERE, 'coverage.json'), 'w', encoding='utf-8') as fh:
        json.dump({'wall': wall, 'results': res}, fh)
    dll = {}
    for r in res:
        dll.update(r.get('dllnames') or {})
    with open(os.path.join(HERE, 'dll_scripts.json'), 'w', encoding='utf-8') as fh:
        json.dump(dll, fh, indent=1)
    print('learned DLL script names:', len(dll))
    summarize_coverage(root)


def summarize_coverage(root):
    with open(os.path.join(HERE, 'coverage.json'), encoding='utf-8') as fh:
        cov = json.load(fh)
    with open(ur.DEFAULT_INDEX, encoding='utf-8') as fh:
        index = json.load(fh)
    res = cov['results']
    print('coverage wall time (8 procs): %.1fs' % cov['wall'])
    for ext in ('.unity', '.prefab', '.asset'):
        rs = [r for r in res if r['path'].endswith(ext)]
        ok = [r for r in rs if r['status'] == 'ok']
        print('%-8s total %5d  ok %5d  non-yaml %4d  error %3d  | files with skipped lines %d (lines %d) | unknown docs %d | cpu %.1fs | MB %.1f' % (
            ext, len(rs), len(ok), sum(r['status'] == 'non-yaml' for r in rs), sum(r['status'] == 'error' for r in rs),
            sum(1 for r in ok if r['skipped_lines']), sum(r['skipped_lines'] for r in ok),
            sum(r['unknown_docs'] for r in ok), sum(r['time'] for r in ok), sum(r['size'] for r in ok) / 1e6))
    errs = {}
    for r in res:
        if r['status'] == 'error':
            errs.setdefault(r['error'][:80], []).append(r['path'])
    for e, ps in errs.items():
        print('ERROR kind: %s  (%d files) e.g. %s' % (e, len(ps), ps[0]))
    sk = sorted([r for r in res if r.get('skipped_lines')], key=lambda r: -r['skipped_lines'])[:8]
    for r in sk:
        print('skipped lines: %d in %s' % (r['skipped_lines'], os.path.relpath(r['path'], root)))
    # script guid resolution
    cats = {}
    refs = {}
    for r in res:
        for k, c in (r.get('scripts') or {}).items():
            refs[k] = refs.get(k, 0) + c
    distinct = {}
    for k, c in refs.items():
        guid, fid, eci = k.split('|')
        p = index.get(guid)
        if guid == 'none' or guid == 'None':
            cat = 'no m_Script / null guid'
        elif p is None:
            cat = 'guid not in index (missing script)'
        elif p.endswith('.cs'):
            cat = 'resolved .cs'
        elif p.endswith('.dll'):
            cat = 'DLL (fileID+guid of dll)'
        else:
            cat = 'other target: ' + os.path.splitext(p)[1]
        d = cats.setdefault(cat, {'uses': 0, 'uses_with_classid': 0, 'keys': set(), 'keys_no_eci': set()})
        d['uses'] += c
        if eci == '1':
            d['uses_with_classid'] += c
        d['keys'].add((guid, fid))
        distinct.setdefault((guid, fid), set()).add(eci)
    print('script references (MonoBehaviour docs):')
    for cat, d in cats.items():
        never = sum(1 for k in d['keys'] if '1' not in distinct[k])
        print('  %-36s distinct scripts %5d  uses %7d  uses with m_EditorClassIdentifier %7d  distinct never having identifier %d' % (
            cat, len(d['keys']), d['uses'], d['uses_with_classid'], never))


def pick_files(root):
    with open(os.path.join(HERE, 'coverage.json'), encoding='utf-8') as fh:
        res = json.load(fh)['results']
    picks = []
    for ext, kind in (('.unity', 'scene'), ('.prefab', 'prefab'), ('.asset', 'SO')):
        rs = [r for r in res if r['path'].endswith(ext) and r['status'] == 'ok']
        if kind == 'SO':
            rs = [r for r in rs if r['root_type'] == 'MonoBehaviour']
            nontrivial = [r for r in rs if r['so_fields'] >= 5]
        else:
            nontrivial = [r for r in rs if r['gos'] + r['prefabs'] >= 3]
        rs.sort(key=lambda r: r['size'])
        nontrivial.sort(key=lambda r: r['size'])
        picks.append((kind, 'smallest', nontrivial[0]['path']))
        picks.append((kind, 'median', rs[len(rs) // 2]['path']))
        picks.append((kind, 'largest', rs[-1]['path']))
    return picks


def tok(n):
    return n // 4


def sizes(root):
    project = ur.Project.load(root)
    os.makedirs(os.path.join(HERE, 'samples'), exist_ok=True)
    rows = []
    for kind, which, path in pick_files(root):
        t0 = time.perf_counter()
        uf = ur.UFile(path, project)
        t_total = time.perf_counter() - t0
        row = {'kind': kind, 'which': which, 'path': os.path.relpath(path, root).replace('\\', '/'),
               'chars': uf.chars, 'lines': uf.lines, 'docs': len(uf.doclist),
               'gos': len(uf.go_nodes()), 'prefabs': len(uf.prefab_nodes()),
               't_read': uf.t_read, 't_parse': uf.t_parse, 't_build': uf.t_build, 't_total': t_total}
        t0 = time.perf_counter()
        ov = uf.overview()
        row['t_overview'] = time.perf_counter() - t0
        full = '\n'.join(uf.render_tree(depth=None, collapse=True))
        full_nc = '\n'.join(uf.render_tree(depth=None, collapse=False))
        row['overview'] = len(ov)
        row['full'] = len(full)
        row['full_nocollapse'] = len(full_nc)
        # (c) detail of a mid-sized object
        if uf.is_hierarchy():
            cands = []
            for n in uf.nodes.values():
                raw = n.doc.raw_len + sum(c.raw_len for c in n.comps)
                cands.append((raw, uf.path(n), n))
            cands.sort(key=lambda x: (x[0], x[1]))
            # prefer an object with at least one script; take the median by raw size
            scripted = [c for c in cands if any(d.type == 'MonoBehaviour' for d in c[2].comps)] or cands
            raw, pth, node = scripted[len(scripted) // 2]
            det = '\n'.join(uf.detail_node(node))
            row['detail_obj'] = pth
            row['detail_raw'] = raw
        else:
            det = uf.detail('')
            row['detail_obj'] = '(whole asset)'
            row['detail_raw'] = uf.chars
        row['detail'] = len(det)
        # (d) find
        counts = {}
        for d in uf.doclist:
            if d.type == 'MonoBehaviour' and not d.stripped:
                nm = uf.comp_name(d)
                counts[nm] = counts.get(nm, 0) + 1
        if counts:
            script = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        else:
            script = 'MeshRenderer'
        t0 = time.perf_counter()
        fnd = uf.find(script, deep=True)
        row['t_find_deep'] = time.perf_counter() - t0
        fnd_sh = uf.find(script, deep=False)
        row['find_script'] = script
        row['find'] = len(fnd)
        row['find_shallow'] = len(fnd_sh)
        rows.append(row)
        base = os.path.join(HERE, 'samples', '%s_%s' % (kind, which))
        for suffix, txt in (('overview', ov), ('full', full), ('detail', det), ('find', fnd)):
            with open(base + '_' + suffix + '.txt', 'w', encoding='utf-8') as fh:
                fh.write(txt)
    with open(os.path.join(HERE, 'sizes.json'), 'w', encoding='utf-8') as fh:
        json.dump(rows, fh, indent=1)
    print('tokens are ESTIMATES = chars/4')
    print('%-6s %-8s %9s %7s %6s | %8s %7s %7s %9s %7s %6s | %6s  %s' % (
        'kind', 'which', 'chars', 'lines', 'docs', 'rawTok', 'ovTok', 'fullTok', 'fullNoCol', 'detTok', 'findTok', 'parse', 'file'))
    for r in rows:
        print('%-6s %-8s %9d %7d %6d | %8d %7d %7d %9d %7d %6d | %5.2fs  %s' % (
            r['kind'], r['which'], r['chars'], r['lines'], r['docs'], tok(r['chars']), tok(r['overview']), tok(r['full']),
            tok(r['full_nocollapse']), tok(r['detail']), tok(r['find']), r['t_total'], r['path']))
    print()
    for r in rows:
        print('%-6s %-8s ratios raw/overview %7.0fx  raw/full %6.1fx  raw/full-nocollapse %6.1fx | detail: %d chars vs %d raw chars of that object (%.1fx) "%s" | find %s: %d chars (deep %.2fs)' % (
            r['kind'], r['which'], r['chars'] / max(1, r['overview']), r['chars'] / max(1, r['full']), r['chars'] / max(1, r['full_nocollapse']),
            r['detail'], r['detail_raw'], r['detail_raw'] / max(1, r['detail']), r['detail_obj'][-60:], r['find_script'], r['find'], r['t_find_deep']))


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    cmd, root = sys.argv[1], sys.argv[2]
    if cmd == 'coverage':
        coverage(root)
    elif cmd == 'covsum':
        summarize_coverage(root)
    elif cmd == 'sizes':
        sizes(root)
