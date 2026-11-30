#!/usr/bin/env python3
"""dsp_opt_prove.py - prove a dsp_opt_port.py report in ssim: run each ported group's HX Effects stock code and
the ported rewrite from the same generated state, and compare.

The state is the one the kernel dispatcher (0x8cb37 in HX Effects 3.80.0) calls a kernel in, with entry points
from the DDR2 kernel table; everything the dispatcher does not set is generated from a seed (even seeds
float-heavy, odd seeds small-integer-heavy, for modes and table indices). Both images are the stock firmware,
one with every ported group applied, as it would ship. A run passes when both return and every memory word
either wrote is the same, as are the registers the dispatcher relies on (I7, B7, L7, M5-M7, M13-M15, MODE1).
Scratch data registers that differ after a routine entered by CALL are listed, not failed: rewrites may use
other scratch registers. Runs where both versions stop (a loop count from the random state that never ends,
compiled C the simulator can't run) are left out, not passed. A call through a code pointer the state can't
make real returns at once, the same in both runs.

Coverage is counted only from passing runs. With --patch, the instructions whose address fields the port
rewrote (where the HX Effects unit differs from nocaseguy's HX Stomp unit) are counted separately: they are
where a porting mistake would be.

usage: python tools/dsp_opt_prove.py PORT.json EFFECTS.hxf [--patch PATCH.json] [--only a,b] [--seeds N]
                                     [--limit N] [--direct] [--report OUT.json]
"""
import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "sharc")]
import ssim                    # noqa: E402
import dsp_opt_port as dop     # noqa: E402


M32 = 0xFFFFFFFF


def h64(*xs):
    return int.from_bytes(hashlib.blake2b(repr(xs).encode(), digest_size=8).digest(), "little")


def fval(seed, a):
    """A word for an address nobody loaded. Even seeds: mostly floats in [-1.5, 1.5], some small integers, some
    zeros. Odd seeds: mostly small integers 0..7 (modes and table indices), the rest floats."""
    r = h64(seed, a)
    k = r % 10
    if k == 0:
        return 0
    if k <= (2 if seed % 2 == 0 else 6):
        return (r >> 8) % (24 if seed % 2 == 0 else 8)
    x = ((r >> 8) % 2_000_001) / 2_000_000 * 3.0 - 1.5
    return struct.unpack("<I", struct.pack("<f", x))[0]


class FSim(ssim.Sim):
    def __init__(self, seed):
        super().__init__()
        self.seed = seed
        self.written = set()
        self.trace = set()
        self.stubs = 0

    def rd(self, a):
        a &= M32
        if a not in self.dm:
            self.dm[a] = fval(self.seed, a)
        return self.dm[a]

    def wr(self, a, v):
        self.written.add(a & M32)
        super().wr(a, v)

    def step(self):
        if self.pc not in self.pm and self.pc not in self.hle and self.pcstk and self.pending_branch is None:
            self.stubs += 1               # a call through a pointer the test state can't make real: return at once
            self.pc = self.pcstk.pop()    # (the same in both runs)
            return True
        self.trace.add(self.pc)
        return super().step()


CODE = (0x8C100, 0x8EE96)


def kernel_entries(img):
    """The DDR2 kernel table (0x200000..0x2006ff): every word that holds an ISA code address is an entry."""
    out = {}
    for a, v in img.ext.items():
        if 0x200000 <= a < 0x200700 and CODE[0] <= v < CODE[1]:
            out.setdefault(v, []).append(a)
    return out


def successors(img, a):
    """Static successors of the ISA instruction at a (None for an indirect branch: unknown)."""
    w = img.code.get(a)
    if w is None:
        return []
    op8, top = w >> 40, w >> 45
    cond = w >> 33 & 31
    always = cond == 31
    out = []
    imm = []
    if not top and op8 == 0x0F and CODE[0] <= (w & M32) < CODE[1]:
        imm = [w & M32]                         # an address loaded for an indirect jump or call: a possible target
    elif not top and op8 == 0x0F and (w & M32) in img.data:   # a table's address: the code addresses in it
        x = w & M32
        imm = [img.data[x + k] for k in range(64) if CODE[0] <= img.data.get(x + k, 0) < CODE[1]]
    if top:
        return [a + 1]
    if op8 in (0x06, 0x07):
        t = (w & 0xFFFFFF) if op8 == 0x06 else (a + dop.sx(w & 0xFFFFFF, 24)) & 0xFFFFFF
        call, db = w >> 39 & 1, w >> 26 & 1
        out.append(t)
        if call or not always:
            out.append(a + (3 if db else 1))
        if db:
            out += [a + 1, a + 2]
        return out
    if op8 in (0x08, 0x09):
        db = w >> 26 & 1
        if op8 == 0x09:
            out.append((a + dop.sx(w >> 27 & 0x3F, 6)) & 0xFFFFFF)
        if w >> 39 & 1 or not always or op8 == 0x09:
            out.append(a + (3 if db else 1))
        if db:
            out += [a + 1, a + 2]
        return out
    if op8 in (0x0A, 0x0B):
        db = w >> 26 & 1
        if not always:
            out.append(a + 1)
        if db:
            out += [a + 1, a + 2]
        return out
    if op8 in (0x0C, 0x0D):
        return [a + 1, (a + dop.sx(w & 0xFFFFFF, 24) + 1) & 0xFFFFFF]
    if op8 == 0x18:
        t = w & 0xFFFFFF
        if w >> 38 & 1:
            t = (a + dop.sx(t, 24)) & 0xFFFFFF
        return [t, a + 1, a + 2, a + 3]
    return [a + 1] + imm


def reach(img, entry, cap=6000):
    seen, todo = set(), [entry]
    while todo and len(seen) < cap:
        a = todo.pop()
        if a in seen or a not in img.code:
            continue
        seen.add(a)
        todo += successors(img, a)
    return seen


def entries(img, kt, reach_of, lo, hi, units, most=6):
    """Kernel-table entries whose code can reach the group (by direct flow, calls included), nearest first;
    else direct calls into it from outside."""
    visa = lambda e: any(img.code.get(e + k, 0) >> 40 == 0x18 for k in range(4))   # into compiled C: can't run
    hits = [(min(abs(e - lo), abs(e - hi)), e) for e in kt if reach_of[e] & units and not visa(e)]
    out = [e for _, e in sorted(hits)[:most]]
    if not out:
        for a, w in img.code.items():
            if not lo <= a < hi and w >> 40 == 0x06 and w >> 39 & 1 and lo <= (w & 0xFFFFFF) < hi:
                out.append(w & 0xFFFFFF)
    return sorted(set(out))


BUF = 0x0B8000          # unloaded internal memory: the dispatcher's buffers for the test
REC = 0x0BB000


def pointer_slots(img, entry, reach_of):
    """Instance words a kernel loads into an M register as a code pointer: 'Mx = DM(k, I0)' (k)."""
    out = []
    for a in sorted(reach_of.get(entry, ())):
        w = img.code.get(a, 0)
        if w >> 45 == 5 and not w >> 40 & 1 and (w >> 41 & 7) == 0 and not w >> 44 & 1 and 0x20 <= (w >> 32 & 0x7F) < 0x30:
            out.append(dop.sx(w & M32, 32))
    return out


def make_sim(img, patch, seed, entry, hints=None):
    """The state the dispatcher (0x8cb37) calls a kernel in: I3 the member record, B15/I15 its entry, B0/I0 its DM
    block, B8/I8 its PM block, B1/I1 the input, B2/I2 the output; M15 = 0 (0x8cb24) and the compiled C's
    M5 = M13 = 0, M6 = M14 = 1, M7 = -1. Everything else: generated from the seed."""
    s = FSim(seed)
    s.pm = dict(img.code)
    s.pm.update(patch)
    s.dm = dict(img.data)
    s.dm.update(img.ext)
    for n in range(16):
        s.u[n] = fval(seed, ("R", n))
        s.u[0x50 + n] = fval(seed, ("S", n))
    for i in range(16):
        base = BUF + i * 0x200 + 0x80
        s.u[0x10 + i] = s.u[0x40 + i] = base
        s.u[0x30 + i] = 0
        s.u[0x20 + i] = [0, 1, 1, 2, -1 & M32, 3, 4, 16][h64(seed, "M", i) % 8]
    for i, v in ((5, 0), (6, 1), (7, M32), (13, 0), (14, 1), (15, 0)):
        s.u[0x20 + i] = v
    s.u[0x10 + 15] = s.u[0x40 + 15] = entry
    s.u[0x10 + 3] = s.u[0x40 + 3] = REC
    for k, r in ((3, 15), (4, 0), (5, 8), (6, 1), (7, 2)):
        s.dm[REC + k] = s.u[0x10 + r]
    for k, v in (hints or {}).items():
        s.dm[s.u[0x10] + k] = v
    s.u[ssim.U_MODE1] = ssim.CBUFEN        # circular buffers on, as in the audio call; RND32 off (ssim is 32-bit)
    s.strict_cbufen = True                 # the chip: wrap on post-modify only, corrected once
    return s


def run(s, entry, limit):
    try:
        n = s.call(entry, limit=limit)
        return ("ok", n)
    except ssim.SimError as e:
        return ("err", str(e))


KEEP = [0x17, 0x47, 0x37, 0x25, 0x26, 0x27, 0x2D, 0x2E, 0x2F, ssim.U_MODE1]
REGNAME = {0x17: "I7", 0x47: "B7", 0x37: "L7", 0x25: "M5", 0x26: "M6", 0x27: "M7", 0x2D: "M13", 0x2E: "M14",
           0x2F: "M15", ssim.U_MODE1: "MODE1", **{n: f"R{n}" for n in range(16)}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("effects")
    ap.add_argument("--only")
    ap.add_argument("--seeds", type=int, default=12)
    ap.add_argument("--limit", type=int, default=200_000)
    ap.add_argument("--report")
    ap.add_argument("--direct", action="store_true", help="also enter each group at its first instruction, and "
                    "through each nearby kernel's code-pointer words set to it")
    ap.add_argument("--patch", help="nocaseguy's patch.json: count the rewritten-address instructions apart")
    a = ap.parse_args()
    port = json.load(open(a.port))
    img = dop.Image(a.effects)
    groups = {k: v for k, v in port.items() if v["status"] == "ported"}
    if a.only:
        groups = {k: groups[k] for k in a.only.split(",")}
    patch = {}
    for v in (x for x in port.values() if x["status"] == "ported"):     # the image as it would ship: all of them
        for t, addr, val in v["set"]:
            assert t == 5
            patch[addr] = val
    rewritten = {}
    if a.patch:
        stomp = {g["name"]: {addr: x for _, addr, x in g["set"]} for g in json.load(open(a.patch))["groups"]}
        for k, v in groups.items():
            rewritten[k] = {addr for _, addr, x in v["set"] if stomp[k].get(addr - v["shift"]) != x}
    report = {}
    kt = kernel_entries(img)
    reach_of = {e: reach(img, e) for e in kt}
    for name, v in groups.items():
        lo, hi = v["lo"] + v["shift"], v["hi"] + v["shift"]
        units = {addr for _, addr, _ in v["set"]}
        ents = entries(img, kt, reach_of, lo, hi, units)
        runs_for = [(e, None) for e in ents]
        if a.direct:
            # the group's own start; and each kernel that reaches it through a pointer in its instance, with
            # that pointer set to the group's start
            runs_for.append((lo, None))
            for e in kt:
                for k in pointer_slots(img, e, reach_of):
                    if abs(e - lo) < 0x200:
                        runs_for.append((e, {k: lo}))
        res = {"entries": [hex(e) + ("" if h is None else f" with {h}") for e, h in runs_for],
               "runs": 0, "same": 0, "diff": [], "errors": [], "covered": set()}
        for e, hint in runs_for:
            for seed in range(a.seeds):
                s0, s1 = make_sim(img, {}, seed, e, hint), make_sim(img, patch, seed, e, hint)
                r0, r1 = run(s0, e, a.limit), run(s1, e, a.limit)
                res["runs"] += 1
                if r0[0] == "err" or r1[0] == "err":
                    res["errors"].append((hex(e), seed, r0[1] if r0[0] == "err" else None, r1[1] if r1[0] == "err" else None))
                    if r0[0] == "err" and r1[0] == "err":
                        continue
                wa = s0.written | s1.written
                bad = [x for x in sorted(wa) if s0.rd(x) != s1.rd(x)]
                rbad = [REGNAME[c] for c in KEEP if s0.u[c] != s1.u[c]]
                scratch = [REGNAME[c] for c in range(16) if s0.u[c] != s1.u[c]] if e not in kt else []
                if bad or rbad or (r0[0] != r1[0]):
                    res["diff"].append((hex(e), seed, r0[0], r1[0], [hex(x) for x in bad[:6]], len(bad), rbad))
                else:
                    res["same"] += 1
                    if scratch:
                        res.setdefault("scratch_regs", set()).update(scratch)
                    res["covered"] |= s1.trace & units
        cov = len(res["covered"])
        rw = rewritten.get(name)
        print(f"{name:16} entries {len(runs_for):2}  runs {res['runs']:4}  same {res['same']:4}  diff {len(res['diff']):3}  "
              f"errors {len(res['errors']):3}  coverage {cov}/{len(units)}"
              + (f"  rewritten {len(rw & res['covered'])}/{len(rw)}" if rw is not None else ""), flush=True)
        if res["diff"]:
            print("   first diff:", res["diff"][0])
        if res["errors"]:
            print("   first error:", res["errors"][0])
        res["covered_units"] = sorted(res["covered"])
        res["scratch_regs"] = sorted(res.get("scratch_regs", ()))
        res["covered"] = cov
        res["units"] = len(units)
        report[name] = res
    if a.report:
        json.dump(report, open(a.report, "w"), indent=1)


if __name__ == "__main__":
    main()
