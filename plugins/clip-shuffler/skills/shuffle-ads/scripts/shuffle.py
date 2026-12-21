"""clip-shuffler: turn many takes of one ad script into ad variants on new DaVinci Resolve timelines.

Commands: doctor, read, transcribe (resolve_kit.py), plan and build. Every source is one take. The order of the beats
never changes; variants differ in which take fills a beat and in which optional beats they have.
"""
from __future__ import annotations

import hashlib
import math
import random
import re
import sys
from bisect import bisect_right
from collections import Counter
from itertools import accumulate
from pathlib import Path

import resolve_kit as kit
from resolve_kit import KitError

MIN_TAKE = 0.3   # seconds that must remain of a take after trimming
MANY = 20        # more timelines than this in one build needs --yes-many
MAX_COUNT = 999
TRIES = 30       # other combinations to compare per variant when there is a time limit


# ---------------------------------------------------------------- beats.json

def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _seconds(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1e6


def _names(v) -> bool:
    return isinstance(v, list) and all(map(_text, v)) and len(set(v)) == len(v)


BEATS_FIELDS = {  # field: (test, what it must be)
    "name": (_text, "a name for the timelines"),
    "order": (lambda v: _names(v) and bool(v), "a list with at least one beat name, each name once"),
    "optional": (_names, "a list of beat names, each name once"),
    "takes": (lambda v: isinstance(v, dict), 'an object: "source id": {...}'),
}
TAKE_FIELDS = {"beat": (lambda v: v is None or _text(v), "a beat name, or null for a rejected take"),
               "line": (_text, "what is said, the same text for takes that say the same thing"),
               "why": (_text, "a text"),
               "trim_start": (_seconds, "seconds, 0 or more"),
               "trim_end": (_seconds, "seconds, 0 or more")}


def _check(errors: list, where: str, item, fields: dict, required=()) -> bool:
    if not isinstance(item, dict):
        errors.append(f"{where} must be an object ({{...}}).")
        return False
    before = len(errors)
    errors += [f'{where}: "{k}" is missing.' for k in required if k not in item]
    for k, v in item.items():
        if k not in fields:
            errors.append(f'{where}: "{k}" is not a known field. Known fields: {", ".join(fields)}.')
        elif not fields[k][0](v):
            errors.append(f'{where}: "{k}" must be {fields[k][1]}.')
    return len(errors) == before


def cut_of(src: dict, trim_start: float = 0, trim_end: float = 0) -> tuple[int, int]:
    """Source in/out frames of a take: its window minus the trims, never outside the window or the media."""
    (start, end), fps = src["window"], src["fps"]
    a, b = kit.to_src_frames(start + trim_start, end - trim_end, fps)
    return (max(a, math.ceil(start * fps - 1e-6), 0),
            min(b, math.floor(end * fps + 1e-6), src["frames"]))


def load_beats(job) -> dict:
    """beats.json checked against the sources. Every problem is reported at once.

    Returns {"name", "order", "optional", "takes": {id: take}, "fps"}. Takes are the usable ones, in the order of
    sources.json, with everything build_timeline needs plus their length in timeline frames.
    """
    sources, _transcript = kit.load_job(job)
    beats = kit.read_json(Path(job) / "beats.json", "Write it first; the skill describes its format.")
    errors: list[str] = []
    takes: dict[str, dict] = {}
    if _check(errors, "beats.json", beats, BEATS_FIELDS, ("name", "order", "takes")):
        order, optional, given = beats["order"], beats.get("optional", []), beats["takes"]
        ids = [s["id"] for s in sources["sources"]]
        missing = [i for i in ids if i not in given]
        if missing:
            errors.append(f'These sources are missing from "takes": {", ".join(missing)}. Give each one a beat, or '
                          '"beat": null to reject it.')
        errors += [f"There is no source {i} in sources.json." for i in given if i not in ids]
        errors += [f'"optional" has {b}, which is not in "order".' for b in optional if b not in order]
        if all(b in optional for b in order):
            errors.append("Every beat is optional. At least one beat must be in every variant.")
        filled = [t.get("beat") for t in given.values() if isinstance(t, dict)]
        errors += [f"The beat {b} has no takes. Give it one, make it optional, or take it out of \"order\"."
                   for b in order if b not in filled and b not in optional]
        footage: dict[tuple, str] = {}
        for src in sources["sources"]:
            take, sid = given.get(src["id"]), src["id"]
            if sid not in given or not _check(errors, sid, take, TAKE_FIELDS, ("beat",)) or take["beat"] is None:
                continue
            if take["beat"] not in order:
                errors.append(f'{sid}: the beat {take["beat"]} is not in "order".')
            if "line" not in take:
                errors.append(f'{sid}: "line" is missing.')
            a, b = cut_of(src, take.get("trim_start", 0), take.get("trim_end", 0))
            if (b - a) / src["fps"] < MIN_TAKE:
                errors.append(f"{sid}: {max(b - a, 0) / src['fps']:.2f} s is left after trimming, at least {MIN_TAKE} "
                              f"is needed. The clip is {src['window'][1] - src['window'][0]:.2f} s long.")
                continue
            twin = footage.setdefault((take["beat"], src["path"], a, b), sid)
            if twin != sid:
                errors.append(f"{sid} is exactly the same footage as {twin}, so it adds no variation. Set its beat to "
                              "null.")
            takes[sid] = {"id": sid, "name": src["name"], "beat": take["beat"], "line": take.get("line"),
                          "pool_id": src["pool_id"], "fps": src["fps"], "in": a, "out": b,
                          "frames": kit.src_to_tl(b - a, src["fps"], sources["project_fps"])}
    if errors:
        raise KitError("beats.json needs fixing:\n  " + "\n  ".join(errors))
    return {"name": beats["name"].strip(), "order": order, "optional": optional, "takes": takes,
            "fps": sources["project_fps"]}


# ---------------------------------------------------------------- choosing variants

def count_ways(options: list[list[dict]], limit: int) -> list[tuple[list[int], list[int]]]:
    """Per beat k: how many ways there are to fill the beats from k on, as (total frames, running count).

    Adds up lengths instead of listing variants, so the count is exact and quick also for billions of variants.
    """
    ways = {0: 1}  # total frames: number of ways
    tables = [([0], [1])]
    for beat in reversed(options):
        longer: Counter = Counter()
        for frames, n in ways.items():
            for o in beat:
                if frames + o["frames"] <= limit:
                    longer[frames + o["frames"]] += n
        ways = longer
        lengths = sorted(ways)
        tables.append((lengths, list(accumulate(ways[f] for f in lengths))))
    return tables[::-1]


def choose(options: list[list[dict]], count: int, limit: int, seed: int) -> tuple[list[tuple], int]:
    """(up to count different variants, how many exist). A variant has one option id per beat.

    options: per beat [{"id", "line", "frames"}]; the id None leaves the beat out. Takes the least used option for
    each beat, the opening beat by line first. The seed decides ties.
    """
    tables = count_ways(options, limit)

    def ways(k: int, frames: int) -> int:
        lengths, totals = tables[k]
        fitting = bisect_right(lengths, frames)
        return totals[fitting - 1] if fitting else 0

    rng = random.Random(seed)
    lines, used, behind_hook, made = Counter(), Counter(), Counter(), Counter()  # made: variants per beginning

    def draw(balanced: bool) -> list[dict]:
        """One unused variant: the least used option for every beat, or any one after the opening beat."""
        picks, ids, left = [], (), limit
        for k, beat in enumerate(options):
            # free: unused ways to finish the variant after this option. At least one is above 0: no dead ends
            free = [ways(k + 1, left - o["frames"]) - made[ids + (o["id"],)] for o in beat]
            if balanced or k == 0:
                best = min((o for o, n in zip(beat, free) if n > 0), key=lambda o: (
                    lines[o["line"]] if k == 0 else 0, used[k, o["id"]], behind_hook[ids[:1], k, o["id"]],
                    rng.random()))
            else:
                best = rng.choices(beat, free)[0]
            picks.append(best)
            ids, left = ids + (best["id"],), left - best["frames"]
        return picks

    def wear(picks: list[dict]) -> int:
        return sum(used[k, o["id"]] for k, o in enumerate(picks))

    variants, possible = [], ways(0, limit)
    for _ in range(min(count, possible)):
        picks = draw(balanced=True)
        if limit:  # the first beats may have used up the time, leaving the last ones the same short take every time
            picks = min([picks] + [draw(balanced=False) for _ in range(TRIES)], key=wear)
        ids = tuple(o["id"] for o in picks)
        lines[picks[0]["line"]] += 1
        for k, i in enumerate(ids):
            used[k, i] += 1
            behind_hook[ids[:k][:1], k, i] += 1
            made[ids[:k + 1]] += 1
        variants.append(ids)
    return variants, possible


def make_variants(beats: dict, count: int, max_seconds: float | None, seed: int) -> tuple[list[list[dict]], int]:
    """(variants as lists of takes, how many different ones exist)."""
    takes, fps = beats["takes"], beats["fps"]
    limit = 0 if max_seconds is None else math.floor(max_seconds * fps + 1e-6)
    options = []
    for b in beats["order"]:
        options.append([{"id": t["id"], "line": " ".join(t["line"].casefold().split()),
                         "frames": 0 if max_seconds is None else t["frames"]}  # without a limit length is no matter
                        for t in takes.values() if t["beat"] == b])
        if b in beats["optional"]:
            options[-1].append({"id": None, "line": None, "frames": 0})
    picked, possible = choose(options, count, limit, seed)
    if not possible:
        shortest = sum(min(o["frames"] for o in beat) for beat in options)
        raise KitError(f"No variant fits in {max_seconds:g} s. The shortest possible one is {shortest / fps:.2f} s. "
                       "Raise --max-seconds, make a beat optional or trim the takes.")
    return [[takes[i] for i in v if i] for v in picked], possible


# ---------------------------------------------------------------- plan and build

def fingerprint(job) -> dict:
    """What variants.json was made from, to notice later changes."""
    files = [Path(job) / name for name in ("beats.json", "sources.json")]
    return {p.name: hashlib.sha1(p.read_bytes()).hexdigest() if p.is_file() else None for p in files}


def cmd_plan(args) -> None:
    problems = []
    if not 1 <= args.count <= MAX_COUNT:
        problems.append(f"--count must be 1 to {MAX_COUNT}.")
    if args.max_seconds is not None and not 0 < args.max_seconds <= 1e5:
        problems.append("--max-seconds must be more than 0 and at most 100000.")
    if problems:
        raise KitError(" ".join(problems))
    made_from = fingerprint(args.job)
    beats = load_beats(args.job)
    variants, possible = make_variants(beats, args.count, args.max_seconds, args.seed)
    fps, takes = beats["fps"], beats["takes"].values()
    used = Counter(t["id"] for v in variants for t in v)

    print("TAKES (beat, clip, length, variants that use it, line)")
    for b in beats["order"]:
        for t in (t for t in takes if t["beat"] == b):
            print(f"{b}  {t['id']}  {t['frames'] / fps:5.2f} s  x{used[t['id']]}  {t['line']}")
        if not any(t["beat"] == b for t in takes):
            print(f"NOTE     The optional beat {b} has no takes, so no variant has it.")
    print("\nVARIANTS (length, opening line, beats)")
    rows = []
    for i, v in enumerate(variants, 1):
        rows.append({"id": f"A{i:02d}", "seconds": round(sum(t["frames"] for t in v) / fps, 2), "hook": v[0]["line"],
                     "takes": [t["id"] for t in v]})
        print(f"{rows[-1]['id']}  {rows[-1]['seconds']:6.2f} s  \"{v[0]['line']}\"  "
              + " > ".join(f"{t['beat']} {t['id']}" for t in v))
    within = f" within {args.max_seconds:g} s" if args.max_seconds is not None else ""
    if possible < args.count:
        print(f"\nNOTE     You asked for {args.count}, but only {possible} different variants are possible{within}.")
    kit.write_json(Path(args.job) / "variants.json", {
        "made_from": made_from, "seed": args.seed, "max_seconds": args.max_seconds, "possible": possible,
        "variants": rows})
    print(f"\n{len(rows)} of {possible:,} possible variants{within}. Wrote {Path(args.job) / 'variants.json'}")


def load_variants(job) -> tuple[dict, dict[str, list[dict]]]:
    """(beats, {"A01": takes}) of the last plan. Refuses a plan made from other files."""
    plan = kit.read_json(Path(job) / "variants.json", "Run `plan` first.")
    now, then = fingerprint(job), plan.get("made_from")
    if now != then:
        changed = [f for f in now if not isinstance(then, dict) or now[f] != then.get(f)]
        raise KitError(f"{' and '.join(changed) or 'The job'} changed after the variants were planned. Run `plan` "
                       "again and show the user the new table. Nothing was built.")
    beats = load_beats(job)
    try:
        variants = {v["id"]: [beats["takes"][i] for i in v["takes"]] for v in plan["variants"]}
    except (KeyError, TypeError):
        raise KitError("variants.json was edited and no longer fits beats.json. Run `plan` again. Nothing was "
                       "built.") from None
    return beats, variants


def pick(args, variants: dict) -> tuple[dict, list[int] | None]:
    """(the variants to build, size) from --only, --size and --yes-many. Every problem is reported at once."""
    problems, size = [], None
    if args.size is not None:
        m = re.fullmatch(r"(\d{1,5})x(\d{1,5})", args.size.strip().lower())
        size = [int(n) for n in m.groups()] if m else None
        if not size or not all(16 <= n <= 16384 for n in size):
            problems.append(f"--size must be WIDTHxHEIGHT in pixels, like 1080x1920, not {args.size}.")
    if args.only is not None:
        wanted = [n.strip() for n in args.only.split(",")]
        if all(re.fullmatch(r"[0-9]{1,4}", n) for n in wanted):
            wanted = [f"A{int(n):02d}" for n in wanted]
            unknown = [w for w in wanted if w not in variants]
            if unknown:
                problems.append(f"There is no variant {', '.join(unknown)} in variants.json. It has "
                                f"{', '.join(variants) or 'none'}.")
            variants = {i: v for i, v in variants.items() if i in wanted}
        else:
            problems.append(f"--only must be variant numbers like 1,3, not {args.only}.")
    if len(variants) > MANY and not args.yes_many:
        problems.append(f"This would add {len(variants)} timelines to the project. Ask the user, then add --yes-many, "
                        "or choose some with --only.")
    if problems:
        raise KitError("\n  ".join(["Nothing was built.", *problems]))
    return variants, size


def check_media_pool(project, takes: list[dict]) -> None:
    """All takes of the whole batch, before the first timeline is made."""
    clips = {clip.GetUniqueId(): clip for clip in kit.pool_clips(project)}
    problems = []
    for t in takes:
        clip = clips.get(t["pool_id"])
        if not clip:
            problems.append(f"{t['id']} {t['name']} is not in the media pool of the open project.")
        elif int(float(clip.GetClipProperty("Frames") or 0)) < t["out"]:
            problems.append(f"{t['id']} {t['name']} is shorter than when it was read.")
    if problems:
        raise KitError("\n  ".join(["These takes cannot be used. Open the right project, or run `read` again. Nothing "
                                    "was built.", *problems]))


def responds(project) -> bool:
    try:
        return bool(project.GetSetting("timelineFrameRate"))  # a dead Resolve handle answers None or raises
    except Exception:  # noqa: BLE001
        return False


def cmd_build(args) -> int:
    beats, variants = load_variants(args.job)
    variants, size = pick(args, variants)
    project = kit.current_project(kit.connect())
    check_media_pool(project, list({t["id"]: t for v in variants.values() for t in v}.values()))
    left, failed, stopped = list(variants), [], ""
    while left and not stopped:
        vid = left.pop(0)
        try:
            done = kit.build_timeline(project, f"{beats['name']}_{vid}", variants[vid], size)
            print(f"BUILT    {done['name']}  {done['spans'][-1][1] / done['fps']:.2f} s, {len(variants[vid])} clips")
        except Exception as exc:  # noqa: BLE001 - one bad variant must not stop the others
            failed.append(vid)
            print(f"FAILED   {vid}: {exc if isinstance(exc, KitError) else repr(exc)}")
            if isinstance(exc.__cause__, KeyboardInterrupt):  # build_timeline turns Ctrl+C into a KitError
                stopped = "The build was interrupted"
            elif not responds(project):
                stopped = "DaVinci Resolve stopped responding. Check that it is still open"
    print(f"Built {len(variants) - len(failed) - len(left)} of {len(variants)} variants. They are in the media pool "
          f"bin {kit.BIN}.")
    if not failed:
        return 0
    if stopped:
        print(f"ERROR: {stopped}. Not tried: {', '.join(left) or 'none'}.", file=sys.stderr)
    print(f"To try the missing ones again: build --only {','.join(str(int(v[1:])) for v in failed + left)}"
          + (f" --size {args.size}" if size else ""), file=sys.stderr)
    return 1


def add_commands(sub) -> None:
    p = kit.add_command(sub, "plan", cmd_plan, "choose variants of beats.json, write variants.json (no Resolve)")
    p.add_argument("--count", type=int, default=6, metavar="N", help="how many variants (default 6)")
    p.add_argument("--max-seconds", type=float, metavar="S", help="leave out variants longer than this")
    p.add_argument("--seed", type=int, default=1, metavar="K", help="another number gives another mix (default 1)")
    p = kit.add_command(sub, "build", cmd_build, "build variants.json, one new timeline per variant")
    p.add_argument("--only", metavar="1,3", help="build only these variants")
    p.add_argument("--size", metavar="WxH", help="timeline size, e.g. 1080x1920 (default: the project size)")
    p.add_argument("--yes-many", action="store_true", help=f"allow more than {MANY} timelines in one build")


if __name__ == "__main__":
    sys.exit(kit.run("Turn many takes of one ad into ad variants in DaVinci Resolve.", add_commands))
