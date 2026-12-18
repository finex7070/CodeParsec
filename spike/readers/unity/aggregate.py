"""Aggregate raw vs reader output over ALL parseable files (chars; tokens ~ chars/4)."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unity_reader as ur
root = sys.argv[1]
proj = ur.Project.load(root)
cov = json.load(open(os.path.join(ur.HERE, 'coverage.json'), encoding='utf-8'))['results']
agg = {}
t0 = time.perf_counter()
for r in cov:
    if r['status'] != 'ok':
        continue
    ext = os.path.splitext(r['path'])[1]
    own = 'own' if any(('Assets' + os.sep + d + os.sep) in r['path'] for d in ('Scenes', 'Prefabs', 'Objects', 'GameDesign')) else 'other'
    uf = ur.UFile(r['path'], proj)
    a = agg.setdefault((ext, own), [0, 0, 0, 0, 0])
    a[0] += 1
    a[1] += uf.chars
    a[2] += len(uf.overview())
    a[3] += len('\n'.join(uf.render_tree(depth=None, collapse=True)))
    a[4] += len('\n'.join(uf.render_tree(depth=None, collapse=False)))
print('single-process total %.1fs' % (time.perf_counter() - t0))
for k, a in sorted(agg.items()):
    print('%-8s %-5s files %5d raw %11d chars | overview %9d (%.0fx) | full %9d (%.0fx) | full no-collapse %9d (%.0fx)' % (
        k[0], k[1], a[0], a[1], a[2], a[1] / a[2], a[3], a[1] / a[3], a[4], a[1] / a[4]))
