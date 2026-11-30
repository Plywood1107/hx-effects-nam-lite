#!/usr/bin/env python3
"""dsp_opt_apply.py - put nocaseguy's bit-exact DSP rewrites, as ported by dsp_opt_port.py, into a built HX Effects
image (Entry 2 only), and check the result.

The port is made fresh from his patch list and the two stock firmwares (dsp_opt_port.port_all, the report
tools/dsp_opt_prove.py proved). Only the groups it ports are applied (--only / --without pick among them).

Checks, all before anything is written:
  - every unit of every applied group's HX Effects routine is the stock one in the base image (our builds add their
    own code elsewhere; a routine that differs stops the run);
  - units are edited in the base's own loader blocks, in place (the block that last loads each), so Entry 2 keeps
    its length;
  - read back: the new image parses to the base's memory with exactly the intended units changed, the boot kernel
    unchanged, and every other entry byte for byte the same;
  - every archive checksum holds (l6ia_verify).

usage: .venv/bin/python tools/dsp_opt_apply.py BASE.hxf --patch PATCH.json [--stomp STOMP.hxf] [--only a,b]
                                               [--without a,b]
       writes build/<base>_DspOpt.hxf
"""
import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import l6ia                    # noqa: E402
import patch_amp as pa         # noqa: E402
import dsp_opt_port as dop     # noqa: E402

STOCK = os.path.join(ROOT, 'firmware', 'HX_Effects_v3.80.0_0xd97239907.hxf')
STOMP = os.path.join(ROOT, 'firmware', 'HX_Stomp_v3.80.0_0x103966115.hxf')
E2_MAX = 0x80000


def owners(e2):
    """{PM address: (header word index, block address)} for the last tag-5 block that loads each instruction."""
    w, blocks = dop.stream_blocks(e2)
    own = {}
    for blk in blocks:
        i, tag, cnt, addr = blk
        if tag == 0:
            break
        if tag in (5, 2):
            for k in range(cnt):
                own[addr + k] = (i, tag, addr)
    return w, own


def set_pm(w, own, a, value):
    i, tag, base = own[a]
    if tag != 5:
        raise SystemExit(f'{a:#x}: loaded by a zero-fill block (tag 2), not editable in place')
    j = a - base
    k, o = i + 3 + (6 * j) // 4, (6 * j) % 4
    raw = bytearray(struct.pack('<2I', w[k], w[k + 1]))
    raw[o:o + 6] = int(value).to_bytes(6, 'little')
    w[k], w[k + 1] = struct.unpack('<2I', bytes(raw))


def apply(base_e2, stock, report, names):
    """(new Entry 2 bytes, {address: value} set) with every check before the write."""
    img = image_of(base_e2)
    want = {}
    for n in names:
        r = report[n]
        lo, hi = r['lo'] + r['shift'], r['hi'] + r['shift']
        diff = [a for a in range(lo, hi) if img.get(a) != stock.code.get(a)]
        if diff:
            raise SystemExit(f'{n}: the base differs from the stock HX Effects at {len(diff)} unit(s) of its routine '
                             f'({lo:#x}..{hi:#x}, first {diff[0]:#x}); nothing written')
        for tag, a, v in r['set']:
            assert tag == 5 and lo <= a < hi and a not in want, (n, hex(a))
            want[a] = v
    w, own = owners(base_e2)
    for a, v in want.items():
        set_pm(w, own, a, v)
    new = struct.pack('<%dI' % len(w), *w)
    assert len(new) == len(base_e2) <= E2_MAX
    return new, want


def image_of(e2):
    w, blocks = dop.stream_blocks(e2)
    code = {}
    for blk in blocks:
        if blk[1] == 0:
            break
        if blk[1] in (5, 2):
            for a, v in dop.block_units(w, blk):
                code[a] = v
    return code


def read_back(old_e2, new_e2, want):
    """Problems (empty when right): the new Entry 2 is the old one's memory with exactly `want` changed."""
    bad = []
    if old_e2[:1536] != new_e2[:1536]:
        bad.append('the boot kernel changed')
    a, b = image_of(old_e2), image_of(new_e2)
    for x in set(a) | set(b):
        if x in want:
            if b.get(x) != want[x]:
                bad.append(f'{x:#x}: not the ported unit')
        elif a.get(x) != b.get(x):
            bad.append(f'{x:#x}: changed and was not asked for')
    wo, bo = dop.stream_blocks(old_e2), dop.stream_blocks(new_e2)
    if [x[1:] for x in wo[1]] != [x[1:] for x in bo[1]]:
        bad.append('the loader blocks changed shape')
    _, own = owners(old_e2)                     # every changed stream word must hold one of the asked-for units
    allowed = set()
    for x in want:
        i, _, base = own[x]
        j = x - base
        k = i + 3 + (6 * j) // 4
        allowed.update((k, k + 1))
    changed = [k for k in range(len(old_e2) // 4) if old_e2[4 * k:4 * k + 4] != new_e2[4 * k:4 * k + 4]]
    stray = [k for k in changed if k not in allowed]
    if stray:
        bad.append(f'{len(stray)} stream words changed outside the asked-for units (first word {stray[0]})')
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('base')
    ap.add_argument('--patch', required=True, help="nocaseguy's tools/dsp_opt/patch.json (read as data)")
    ap.add_argument('--stomp', default=STOMP)
    ap.add_argument('--only')
    ap.add_argument('--without')
    a = ap.parse_args()
    base = os.path.abspath(a.base)
    arc, _ = pa.load_l6ia_from_any(base)
    assert pa.select_device(arc) is pa.EFFECTS_DSP, 'not an HX Effects image'
    p = json.load(open(a.patch))
    stock = dop.Image(STOCK)
    report, _, _ = dop.port_all(p, dop.Image(a.stomp), stock)
    ported = [n for n, r in report.items() if r['status'] == 'ported']
    names = a.only.split(',') if a.only else list(ported)
    names = [n for n in names if n not in (a.without.split(',') if a.without else ())]
    if set(names) - set(ported):
        sys.exit(f'not ported (or unknown): {sorted(set(names) - set(ported))}')
    for x, y in p.get('together', []):
        if (x in names) != (y in names):
            sys.exit(f'{x} and {y} go together')
    e2 = l6ia.swap32(pa.get_entry_swapped(arc, 2))
    new_e2, want = apply(e2, stock, report, names)
    problems = read_back(e2, new_e2, want)
    out_arc, _, _ = l6ia.rebuild_archive(arc, {2: l6ia.swap32(new_e2)})
    po, pn = l6ia.parse(arc), l6ia.parse(out_arc)
    raw = lambda img, pp, k: img[pp[k]['payload_off']: pp[k]['payload_off'] + pp[k]['payload_len']]
    others = [k for k in range(len(po)) if k != 2 and raw(arc, po, k) != raw(out_arc, pn, k)]
    stem = os.path.splitext(os.path.basename(base))[0]
    image = os.path.join(ROOT, 'build', f'{stem}_DspOpt.l6ia')
    out = os.path.join(ROOT, 'build', f'{stem}_DspOpt.hxf')
    open(image, 'wb').write(out_arc)
    subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'hxf.py'), 'pack', image, out, '--donor', STOCK],
                   check=True, capture_output=True)
    back, _ = pa.load_l6ia_from_any(out)
    packed_same = back == out_arc
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'l6ia_verify.py'), image], capture_output=True, text=True)
    checks = [
        (True, f'{len(names)} groups, {len(want)} instructions; every routine was the stock one in the base'),
        (not problems, 'read back: exactly the ported instructions changed, boot kernel and loader blocks the same'
         + (f' ({problems[0]}; {len(problems)} problems)' if problems else '')),
        (not others, 'every entry but Entry 2 byte for byte the same' + (f' (differs: {others})' if others else '')),
        (packed_same, 'the packed .hxf unpacks to this archive'),
        ('ALL OK' in r.stdout, 'every archive checksum holds (l6ia_verify)'),
    ]
    ok = all(c for c, _ in checks)
    for c, m in checks:
        print(('  ok   ' if c else '  FAIL ') + m)
    print(f'\n{os.path.relpath(out, ROOT)}\nMD5 {hashlib.md5(open(out, "rb").read()).hexdigest()}\n' + ('ALL OK' if ok else 'PROBLEMS'))
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
