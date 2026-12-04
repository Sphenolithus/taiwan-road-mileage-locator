"""Compare saved official XML snapshots with the website baseline without changing it."""
import base64
import collections
import csv
import gzip
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'scripts'))
from prepare_cctv import build_collection

baseline_path = OUT / 'live-baseline.b64'
baseline = json.loads(gzip.decompress(base64.b64decode(baseline_path.read_text())))
sources = [
    ('freeway', 'https://tisvcloud.freeway.gov.tw/history/motc20/CCTV.xml'),
    ('highway', 'https://cctv-maintain.thb.gov.tw/opendataCCTVs.xml'),
]
payloads, evidence = [], []
for name, url in sources:
    path = OUT / (name + '.xml')
    root = ET.fromstring(path.read_bytes())
    for element in root.iter():
        element.tag = element.tag.split('}')[-1]
    payload = {e.tag: e.text or '' for e in root if e.tag != 'CCTVs'}
    payload['CCTVs'] = [{e.tag: e.text or '' for e in cam if not list(e)}
                        for cam in root.findall('./CCTVs/CCTV')]
    assert payload['AuthorityCode'] in {'NFB', 'THB'}
    assert payload['CCTVs'], 'Empty source must not be interpreted as removals'
    payloads.append(payload)
    evidence.append({'url': url, 'file': path.name,
                     'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                     'updateTime': payload['UpdateTime'],
                     'authority': payload['AuthorityCode'],
                     'rawCount': len(payload['CCTVs'])})

current = build_collection(payloads)
def keyed(collection):
    groups = collections.defaultdict(list)
    for feature in collection['features']:
        p = feature['properties']
        assert p['id'], 'Missing equipment ID'
        groups[(p['source'], p['id'])].append(feature)
    assert all(len(v) == 1 for v in groups.values()), 'Ambiguous duplicate equipment IDs'
    return {k: v[0] for k, v in groups.items()}

old, new = keyed(baseline), keyed(current)
added, removed = sorted(new.keys() - old.keys()), sorted(old.keys() - new.keys())
changed = {}
for key in sorted(old.keys() & new.keys()):
    a, b = old[key], new[key]
    fields = [field for field in sorted(set(a['properties']) | set(b['properties']))
              if a['properties'].get(field) != b['properties'].get(field)]
    if a['geometry'] != b['geometry']:
        fields.append('coordinates')
    if fields:
        changed[key] = fields

def row(feature):
    p = feature['properties']
    return {**p, 'longitude': feature['geometry']['coordinates'][0],
            'latitude': feature['geometry']['coordinates'][1]}

columns = list(row(next(iter(old.values()))))
def write_csv(name, rows, fields):
    with (OUT / name).open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

write_csv('added.csv', (row(new[k]) for k in added), columns)
write_csv('absent-from-current.csv', (row(old[k]) for k in removed), columns)
write_csv('changed.csv', ({'changedFields': ','.join(fields),
                         **{'old_' + f: v for f, v in row(old[k]).items()},
                         **{'new_' + f: v for f, v in row(new[k]).items()}}
                        for k, fields in changed.items()),
          ['changedFields'] + ['old_' + f for f in columns] + ['new_' + f for f in columns])
possible_renumberings = []
for old_key in removed:
    a = old[old_key]
    for new_key in added:
        if old_key[0] != new_key[0]:
            continue
        b = new[new_key]
        reasons = [field for field in ['streamUrl', 'imageUrl']
                   if a['properties'][field] and a['properties'][field] == b['properties'][field]]
        if a['geometry']['coordinates'] == b['geometry']['coordinates']:
            reasons.append('coordinates')
        if reasons:
            possible_renumberings.append({'source': old_key[0], 'oldId': old_key[1],
                                         'newId': new_key[1], 'matchingFields': ','.join(reasons)})
write_csv('possible-renumberings.csv', possible_renumberings,
          ['source', 'oldId', 'newId', 'matchingFields'])
summary = {
    'checkedDate': '2026-12-04',
    'baselineMetadata': baseline['metadata'],
    'baselineSha256': hashlib.sha256(baseline_path.read_bytes()).hexdigest(),
    'sources': evidence,
    'counts': {},
    'changedFieldCounts': dict(collections.Counter(f for fields in changed.values() for f in fields)),
    'absentIdsWithPossibleRenumbering': len({(r['source'], r['oldId']) for r in possible_renumberings}),
    'notes': ['Compared by authority and CCTVID, not URL or coordinates.',
              'Different transport endpoints: baseline TDX JSON; current official agency XML.',
              'Absent IDs do not prove physical removal; replacement IDs or publication changes are possible.',
              'Coverage is national freeways and provincial highways, not all municipal or private cameras.',
              'No image or stream availability check was performed.'],
}
for authority in ['NFB', 'THB']:
    counts = {
        'baseline': sum(k[0] == authority for k in old),
        'current': sum(k[0] == authority for k in new),
        'added': sum(k[0] == authority for k in added),
        'absent': sum(k[0] == authority for k in removed),
        'changed': sum(k[0] == authority for k in changed),
        'filteredRawRecords': next(s['rawCount'] for s in evidence if s['authority'] == authority)
                              - sum(k[0] == authority for k in new),
    }
    assert counts['baseline'] + counts['added'] - counts['absent'] == counts['current']
    summary['counts'][authority] = counts
(OUT / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
(OUT / 'current.geojson').write_text(json.dumps(current, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
print(json.dumps(summary, ensure_ascii=False, indent=2))
