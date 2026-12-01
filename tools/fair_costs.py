#!/usr/bin/env python3
"""fair_costs.py - lower the DSP charge of the blocks the bit-exact rewrites made lighter (build.py --fair-costs; a
test build, used with --dsp-opt only).

The unit decides whether a block fits a preset from its charge, the last word of its row in Entry 0's Table 1
({name index, preset id, 0, charge}; 75 units a percent of the DSP). That word is the only thing this changes, for
the models listed in COSTS, in the table the application actually uses: the stock one, or the copy the amps build
moves into Entry 0's fifth segment (tools/amps_group.py).

Where the numbers come from (2026-12-01, HANDOVER "Phase 4 sweep"): the full sweep with the rewrites
(build/dsp_load/sweep-dspopt.jsonl) against the stock sweep (sweep-noise.jsonl), each model once with noise in. A
model's worst reading over the base without the rewrites (sweep-noise plus sweep-corners, as Phase 2 used) less what
its noise reading dropped by is its estimated worst now; Phase 2's rule then gives the charge: worst / 0.70, rounded
up to 25 units, used only where the current charge is more than 5 points (375 units) above it, and never raised.
Not checked at the corners (the user chose a play test instead): a knob setting heavier than the noise point could
use more than its charge allows here. Our own blocks are left out (Garrrry Tank's slot, Xenomorph Fuzz mono, among
them), and so is every model the sweep did not read.

Checks, all before anything is written: every listed model has exactly one row in the table in use, holding its
stock charge; the new charge is lower; read back, only Entry 0 differs, and in it only those charge words and the
header; every archive checksum holds (l6ia_verify); the packed .hxf unpacks to the same archive.

usage: .venv/bin/python tools/fair_costs.py BASE.hxf      writes build/<base>_FairCosts.hxf and checks it
       .venv/bin/python tools/fair_costs.py --js           writes tools/preset-builder/fair-costs.js (the same table,
                                                           for the preset builder's Lower charges box)
"""
import hashlib
import os
import struct
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools'))

STOCK = os.path.join(ROOT, 'firmware', 'HX_Effects_v3.80.0_0xd97239907.hxf')
UNITS_A_POINT = 75

# model -> (stock charge, new charge), in Table 1 units
COSTS = {
    'HD2_AmpBrit2203': (2800, 2325), 'HD2_AmpBritPlexiJump': (3092, 2700),
    'HD2_AmpBritTremBrt': (2650, 2250), 'HD2_AmpBritTremJump': (2940, 2550),
    'HD2_AmpBusyOneJump': (1400, 1000), 'HD2_AmpCaliIVR1': (2600, 2225),
    'HD2_AmpCaliIVR2': (2600, 2225), 'HD2_AmpCaliTexasCh2': (2800, 2400),
    'HD2_AmpDasBenzinLead': (3000, 2350), 'HD2_AmpEVPanamaBlue': (3000, 2600),
    'HD2_AmpFullertonBrt': (2800, 1925), 'HD2_AmpFullertonNrm': (2800, 1925),
    'HD2_AmpGSG100': (3100, 2650), 'HD2_AmpGermanXtraBlue': (2700, 2275),
    'HD2_AmpGermanXtraRed': (2900, 2475), 'HD2_AmpGrammaticoBrt': (2925, 2050),
    'HD2_AmpGrammaticoJump': (2925, 2450), 'HD2_AmpGrammaticoNrm': (2925, 2025),
    'HD2_AmpLine6Elmsley': (3100, 2650), 'HD2_AmpLine6Oblivion': (2700, 2325),
    'HD2_AmpLine6Voltage': (2550, 2150), 'HD2_AmpMandarinRocker': (2875, 2400),
    'HD2_AmpMoonBrt': (2650, 2150), 'HD2_AmpMoonJump': (2850, 2425),
    'HD2_AmpMoonNrm': (2650, 2225), 'HD2_AmpPVVitriolClean': (3100, 2725),
    'HD2_AmpPVVitriolCrunch': (3700, 3125), 'HD2_AmpPVVitriolLead': (3700, 3175),
    'HD2_AmpPlacaterDirty': (2800, 2125), 'HD2_AmpRevvGenPurple': (2900, 2400),
    'HD2_AmpRevvGenRed': (2900, 2400), 'HD2_AmpSVT4Pro': (1650, 1275),
    'HD2_AmpUSSuperVib': (2500, 2075), 'HD2_AmpVoltageQueen': (2610, 2225),
    'HD2_DistAlpacaRougeStereo': (1450, 975), 'HD2_DistClawthornDriveStereo': (2575, 1850),
    'HD2_DistDeezOneModStereo': (1639, 1100), 'HD2_DistHeirApparentStereo': (1500, 950),
    'HD2_DistKWBStereo': (1505, 1025), 'HD2_DistLegendaryDriveStereo': (3100, 2400),
    'HD2_DistPrizeDriveStereo': (2850, 2375), 'HD2_DistToneSovereignMono': (1500, 950),
    'HD2_DistToneSovereignStereo': (2850, 1775), 'HD2_DistTriangleFuzzStereo': (1409, 925),
    'HD2_DistVitalDistStereo': (3000, 2600), 'HD2_DistWringerFuzzMono': (1182, 800),
    'HD2_DistXenomorphFuzzStereo': (1850, 1375), 'HD2_M1380AFlanger': (1700, 1050),
    'HD2_PreampAgua51': (1889, 1475), 'HD2_PreampEVPanamaBlue': (2200, 1825),
    'HD2_PreampEVPanamaRed': (2900, 2400), 'HD2_PreampGSG100': (2200, 1825),
    'HD2_PreampLine6Kinetic': (2250, 1850), 'HD2_PreampLine6Oblivion': (2700, 2300),
    'HD2_PreampLine6Voltage': (2550, 2150), 'HD2_PreampPlacaterDirty': (1850, 1375),
    'HD2_PreampRevvGenPurple': (2000, 1625), 'HD2_PreampRevvGenRed': (2000, 1625),
    'HD2_PreampSVT4Pro': (1635, 1075), 'HD2_ReverbHxSpringMono': (1600, 1200),
    'HD2_ReverbHxSpringStereo': (1600, 1225),
}
LEFT_OUT = {'HD2_DistXenomorphFuzzMono'}    # Garrrry Tank's slot: the sweep read our kernel there


def live_table(e0):
    """(Table 1's address, row count, va -> file offset) as the application uses them."""
    import amps_group as ag
    import patch_amp as pa
    segs = pa._parse_e0_segments_any(bytearray(e0))
    fo = lambda va, n=4: pa._e0_vaddr_to_foff(segs, va, n)
    addrs = {struct.unpack_from('<I', e0, fo(va))[0] for va in ag.T1_BASE_LITS}
    assert len(addrs) == 1, f'the Table 1 references disagree: {sorted(map(hex, addrs))}'
    _, count = pa._decode_thumb_movw(e0[fo(ag.T1_COUNT_SITE[0]):][:4])
    addr = addrs.pop()
    assert struct.unpack_from('<I', e0, fo(ag.T1_END_LIT))[0] == addr + 12 * count, 'Table 1 end does not match'
    return addr, count, fo


def plan(e0, e3):
    """[(model, name index, file offset of the charge word, old, new)] and the models not in this build."""
    import patch_amp as pa
    assert not set(COSTS) & LEFT_OUT
    info = pa.parse_entry3_full(e3)
    addr, count, fo = live_table(e0)
    rows = [struct.unpack_from('<IHHI', e0, fo(addr + 12 * i, 12)) + (fo(addr + 12 * i + 8),) for i in range(count)]
    out, missing = [], []
    for model, (old, new) in sorted(COSTS.items()):
        assert new < old and new % 25 == 0, model
        try:
            idx = pa.find_model(info, model)['words'][2]
        except Exception:
            missing.append(model)
            continue
        hit = [r for r in rows if r[0] == idx]
        if not hit:
            missing.append(model)
            continue
        assert len(hit) == 1, f'{model}: {len(hit)} rows'
        if hit[0][3] != old:
            raise SystemExit(f'{model}: charge {hit[0][3]} in this image, not the stock {old}; nothing written')
        out.append((model, idx, hit[0][4], old, new))
    return out, missing


def patch_e0(e0, changes):
    import l6ia
    e0 = bytearray(e0)
    for _, _, off, _, new in changes:
        struct.pack_into('<I', e0, off, new)
    return bytes(l6ia.fix_internal_crcs(bytes(e0)))


def check_image(old_arc, new_arc, changes):
    import l6ia
    import patch_amp as pa
    po, pn = l6ia.parse(old_arc), l6ia.parse(new_arc)
    raw = lambda img, q, k: img[q[k]['payload_off']: q[k]['payload_off'] + q[k]['payload_len']]
    diff = [k for k in range(len(po)) if raw(old_arc, po, k) != raw(new_arc, pn, k)]
    o0, n0 = bytes(pa.get_entry_swapped(old_arc, 0)), bytes(pa.get_entry_swapped(new_arc, 0))
    allowed = set(range(0, 0x34))
    for _, _, off, _, _ in changes:
        allowed |= set(range(off, off + 4))
    d0 = [i for i in range(len(o0)) if o0[i] != n0[i]] if len(o0) == len(n0) else None
    now, _ = plan_read(n0, bytes(pa.get_entry_swapped(new_arc, 3)))
    return [(diff == [0], 'only Entry 0 differs'),
            (d0 is not None and set(d0) <= allowed, 'Entry 0: only the listed charge words and the header changed'),
            (all(now.get(m) == new for m, _, _, _, new in changes), f'{len(changes)} blocks read back their new charge')]


def plan_read(e0, e3):
    """{model: charge} for the listed models, as the image has them."""
    import patch_amp as pa
    info = pa.parse_entry3_full(e3)
    addr, count, fo = live_table(e0)
    by_idx = {}
    for i in range(count):
        n, _, _, c = struct.unpack_from('<IHHI', e0, fo(addr + 12 * i, 12))
        by_idx.setdefault(n, []).append(c)
    out = {}
    for model in COSTS:
        try:
            idx = pa.find_model(info, model)['words'][2]
        except Exception:
            continue
        if len(by_idx.get(idx, ())) == 1:
            out[model] = by_idx[idx][0]
    return out, None


def write_js():
    import json
    out = os.path.join(ROOT, 'tools', 'preset-builder', 'fair-costs.js')
    open(out, 'w').write('// fair-costs.js - written by tools/fair_costs.py --js. Do not edit by hand.\n'
                         '// FAIR_COSTS: firmware model name -> [stock charge, charge in a build.py --dsp-opt --fair-costs image], in\n'
                         '// Table 1 units (75 a percent). The page uses the second only where its catalogue has the first.\n'
                         f'window.FAIR_COSTS = {json.dumps({k: list(v) for k, v in COSTS.items()}, sort_keys=True)};\n')
    print(f'{os.path.relpath(out, ROOT)}: {len(COSTS)} charges')


def main():
    if sys.argv[1:] == ['--js']:
        return write_js()
    if len(sys.argv) != 2 or sys.argv[1] in ('-h', '--help'):
        sys.exit(__doc__)
    import l6ia
    import patch_amp as pa
    base = os.path.abspath(sys.argv[1])
    arc, _ = pa.load_l6ia_from_any(base)
    assert pa.select_device(arc) is pa.EFFECTS_DSP, 'not an HX Effects image'
    e0 = bytes(pa.get_entry_swapped(arc, 0))
    changes, missing = plan(e0, bytes(pa.get_entry_swapped(arc, 3)))
    out_arc, _, _ = l6ia.rebuild_archive(arc, {0: patch_e0(e0, changes)})
    stem = os.path.splitext(os.path.basename(base))[0]
    image = os.path.join(ROOT, 'build', f'{stem}_FairCosts.l6ia')
    out = os.path.join(ROOT, 'build', f'{stem}_FairCosts.hxf')
    open(image, 'wb').write(out_arc)
    subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'hxf.py'), 'pack', image, out, '--donor', STOCK],
                   check=True, capture_output=True)
    back, _ = pa.load_l6ia_from_any(out)
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'l6ia_verify.py'), image], capture_output=True, text=True)
    checks = check_image(arc, back, changes) + [
        (back == out_arc, 'the packed .hxf unpacks to this archive'),
        ('ALL OK' in r.stdout, 'every archive checksum holds (l6ia_verify)')]
    ok = all(c for c, _ in checks) and bool(changes)
    for c, m in checks:
        print(('  ok   ' if c else '  FAIL ') + m)
    for model, _, _, old, new in changes:
        print(f'    {model:32} {old:5} -> {new:5}  ({old / UNITS_A_POINT:4.1f}% -> {new / UNITS_A_POINT:4.1f}%)')
    if missing:
        print(f'  (not in this build: {", ".join(missing)})')
    print(f'\n{os.path.relpath(out, ROOT)}\nMD5 {hashlib.md5(open(out, "rb").read()).hexdigest()}\n' + ('ALL OK' if ok else 'PROBLEMS'))
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
