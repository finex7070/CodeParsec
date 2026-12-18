"""Parser integrity check: compare key counts found by regex in the raw text with keys in the parsed tree."""
import collections
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unity_reader as ur  # noqa: E402

root = sys.argv[1]
files = sys.argv[2:]


def count_keys(v, c):
    if isinstance(v, dict):
        for k, x in v.items():
            c[k] += 1
            count_keys(x, c)
    elif isinstance(v, list):
        for x in v:
            count_keys(x, c)


for f in files:
    text = open(os.path.join(root, f), encoding='utf-8', errors='replace').read()
    docs, st = ur.parse_documents(text)
    c = collections.Counter()
    for d in docs:
        count_keys(d.data, c)
    rawkeys = collections.Counter(m.group(1) for m in re.finditer(r'^ *(?:- )*([A-Za-z_][\w .\[\]-]*?):(?: |$)', text, re.M))
    under = [(k, v, c[k]) for k, v in rawkeys.items() if c[k] < v]
    flow = {}
    for k in ('fileID', 'guid'):
        flow[k] = (len(re.findall(r'[{ ]' + k + r': ', text)), c[k])
    print('%s: docs %d, block-key kinds %d, block keys raw %d, kinds under-counted by parser %d %s | flow keys raw/parsed %s' % (
        f, len(docs), len(rawkeys), sum(rawkeys.values()), len(under), under[:5], flow))
