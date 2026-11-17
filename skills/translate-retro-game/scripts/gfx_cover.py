"""Graphics coverage for the phase 8 exit check: which texture / movie targets have not been seen in English yet.

    python -X utf8 gfx_cover.py todo TARGETS SEEN.tsv [--build B] [--all]
    python -X utf8 gfx_cover.py add SEEN.tsv TARGET BUILD SHOT [NOTE..]

TARGETS: one target per line (a texture name, `movie 03`...), or a TSV whose first column is the target; lines
starting with `#` are comments, and a `## group` line starts a group for the report. SEEN.tsv:
`target<TAB>build<TAB>shot<TAB>note`, appended over time; **later rows override earlier ones** for the same target.
A target seen through a twin (same pixels written into another file) or never shown by the game still gets a row,
with shot `-` and the reason in the note ("shown by poke", "copy of X", "unused: no code path").

`todo` prints, per group, the targets with no row, and with --build B also those whose latest row is from another
build (a rebuild that touched graphics needs them looked at again; pass the build id your release uses, e.g. the
image sha1 prefix). Exit 1 while any are left, so a release script can call it. Rows naming no known target are
listed as probable typos. One PS2 RPG closed 330 targets in ~6 sessions this way, with a named-shot tool (scene +
keys + RAM pokes -> one zoomed shot) feeding SEEN."""
import csv
import os
import sys


def targets(path):
    out, group = [], ''
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.rstrip('\n')
            if line.startswith('##'):
                group = line.lstrip('#').strip()
            elif line.strip() and not line.startswith('#'):
                out.append((group, line.split('\t')[0].strip()))
    return out


def seen(path):
    rows = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8', newline='') as f:
            for r in csv.reader(f, delimiter='\t'):
                if r and r[0].strip() and not r[0].startswith('#'):
                    rows[r[0].strip()] = (r + ['', '', ''])[1:4]
    return rows


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['todo', 'add'])
    ap.add_argument('args', nargs='+')
    ap.add_argument('--build', help='todo: targets whose latest row is from another build count as not seen')
    ap.add_argument('--all', action='store_true', help='todo: print every group, done ones too')
    a = ap.parse_args(argv)
    if a.cmd == 'add':
        path, target, build, shot, *note = a.args
        with open(path, 'a', encoding='utf-8', newline='\n') as f:
            f.write('\t'.join([target, build, shot, ' '.join(note)]) + '\n')
        return 0
    tpath, spath = a.args
    ts, have = targets(tpath), seen(spath)
    groups = {}
    for g, t in ts:
        groups.setdefault(g, []).append(t)
    left = 0
    for g, names in groups.items():
        miss = [t for t in names if t not in have or (a.build and have[t][0] != a.build)]
        left += len(miss)
        if miss or a.all:
            print(f'{len(names) - len(miss):4}/{len(names):<4} {g or "(no group)"}')
            for t in miss:
                print(f'       {t}' + (f'   (seen on {have[t][0]})' if t in have else ''))
    known = {t for _, t in ts}
    for t in have:
        if t not in known:
            print('not a target (typo?):', t)
    print(f'{left} of {len(known)} targets not seen' + (f' on build {a.build}' if a.build else ''))
    return 1 if left else 0


if __name__ == '__main__':
    sys.exit(main())
