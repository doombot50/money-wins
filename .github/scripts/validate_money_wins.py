#!/usr/bin/env python3
"""Gate on a la_money_wins.json before it is deployed.

The site is one static page reading one JSON file it does not produce: the file
is fetched at deploy time from la-campaign-finance, which rebuilds it nightly.
`json.load` succeeding is not enough of a contract — a valid JSON document can
still be missing the keys index.html reads, be an older rebuild than the copy we
already have, or be so stale that upstream has clearly stopped publishing. Any
of those ship a broken or misleading page while the workflow stays green.

Usage:
    validate_money_wins.py CANDIDATE [--baseline FILE] [--stale-days N]

Exit 0 = safe to deploy (warnings may have been printed), 1 = reject.
Stdlib only, no network.
"""

import argparse
import json
import os
import sys
from datetime import date

# Keys index.html actually reads. `metric` and `compare` are deliberately NOT
# required: the page treats a payload without `metric` as a pre-switch,
# raised-based one, which is exactly what the committed seed is.
REQUIRED_KEYS = ('generated', 'span', 'overall', 'by_tier', 'by_advantage',
                 'scatter', 'upsets', 'n_upsets', 'methodology')

errors = []
warnings = []


def err(msg):
    errors.append(msg)


def warn(msg):
    warnings.append(msg)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _rate(v):
    return _num(v) and 0.0 <= float(v) <= 1.0


def _parse_generated(value, label):
    if not isinstance(value, str):
        err(f'{label}: "generated" is not a string')
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        err(f'{label}: "generated" is not an ISO date: {value!r}')
        return None


def check_payload(d, label):
    if not isinstance(d, dict):
        err(f'{label}: payload is not a JSON object')
        return

    for key in REQUIRED_KEYS:
        if key not in d:
            err(f'{label}: missing required key "{key}"')

    o = d.get('overall')
    if not isinstance(o, dict):
        err(f'{label}: "overall" is not an object')
    else:
        if not (_num(o.get('n_races')) and o['n_races'] > 0):
            err(f'{label}: overall.n_races is not a positive number: {o.get("n_races")!r}')
        if not _rate(o.get('rate')):
            err(f'{label}: overall.rate is not a rate in 0..1: {o.get("rate")!r}')

    tiers = d.get('by_tier')
    if not isinstance(tiers, list) or not tiers:
        err(f'{label}: "by_tier" is not a non-empty list')
    elif not any(isinstance(t, dict) and isinstance(t.get('tier'), str) and _rate(t.get('rate'))
                 for t in tiers):
        err(f'{label}: "by_tier" has no row with a tier name and a valid rate')

    buckets = d.get('by_advantage')
    if not isinstance(buckets, list) or not buckets:
        err(f'{label}: "by_advantage" is not a non-empty list')
    else:
        names = {b.get('bucket') for b in buckets if isinstance(b, dict)}
        if not any(isinstance(b, dict) and _rate(b.get('rate')) for b in buckets):
            err(f'{label}: "by_advantage" has no row with a valid rate')
        for want in ('<2x', '>10x'):
            if want not in names:
                warn(f'{label}: by_advantage has no "{want}" bucket — the page falls '
                     f'back to generic wording for that sentence')

    scatter = d.get('scatter')
    if not isinstance(scatter, list) or not scatter:
        err(f'{label}: "scatter" is not a non-empty list')
    else:
        usable = [p for p in scatter
                  if isinstance(p, dict) and _rate(p.get('ms')) and _rate(p.get('vs'))]
        if not usable:
            err(f'{label}: "scatter" has no point with numeric ms/vs shares in 0..1')
        elif len(usable) < len(scatter) * 0.9:
            warn(f'{label}: only {len(usable)} of {len(scatter)} scatter points are usable')

    upsets = d.get('upsets')
    if not isinstance(upsets, list):
        err(f'{label}: "upsets" is not a list')
    elif upsets:
        # The page shows the six most lopsided; each needs both names and at
        # least one money figure under either the spent or the raised key. A
        # rename upstream lands here rather than as "$NaN" on the page.
        def usable_row(u):
            return (isinstance(u, dict) and isinstance(u.get('name'), str)
                    and isinstance(u.get('winner'), str)
                    and (_num(u.get('lead_spent')) or _num(u.get('lead_raised'))))

        good = sum(1 for u in upsets if usable_row(u))
        if good == 0:
            err(f'{label}: no upset row has name + winner + a lead_spent/lead_raised figure')
        elif good < min(6, len(upsets)):
            warn(f'{label}: only {good} of {len(upsets)} upset rows are fully usable')

    if not isinstance(d.get('methodology'), str) or not d.get('methodology'):
        err(f'{label}: "methodology" is missing or empty')

    if 'metric' in d and d['metric'] not in ('spent', 'raised'):
        err(f'{label}: unknown metric {d["metric"]!r} — the page only knows '
            f'"spent" and "raised"')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('candidate', help='JSON file to validate')
    ap.add_argument('--baseline', help='reject the candidate if it is older than this file')
    ap.add_argument('--stale-days', type=int, default=0,
                    help='warn if "generated" is more than N days old (0 = never)')
    args = ap.parse_args()

    label = os.path.basename(args.candidate)
    try:
        with open(args.candidate, encoding='utf-8') as f:
            d = json.load(f)
    except FileNotFoundError:
        err(f'{label}: file does not exist')
        d = None
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        # Also how a truncated download surfaces.
        err(f'{label}: not valid JSON ({e})')
        d = None

    if d is not None:
        check_payload(d, label)

    gen = _parse_generated(d.get('generated'), label) if isinstance(d, dict) else None

    if gen and args.baseline and os.path.exists(args.baseline):
        try:
            with open(args.baseline, encoding='utf-8') as f:
                base_gen = _parse_generated(json.load(f).get('generated'), 'baseline')
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            base_gen = None          # unusable baseline: nothing to compare against
        if base_gen and gen < base_gen:
            err(f'{label}: built {gen} but the copy we already have is newer '
                f'({base_gen}) — refusing to go backwards')

    if gen and args.stale_days:
        age = (date.today() - gen).days
        if age > args.stale_days:
            warn(f'{label}: built {gen}, {age} days ago — upstream may have stopped '
                 f'rebuilding it')

    ann = 'warning' if os.environ.get('GITHUB_ACTIONS') == 'true' else 'WARNING'
    for m in warnings:
        print(f'::{ann}::{m}' if ann == 'warning' else f'{ann}: {m}')
    for m in errors:
        print(f'ERROR: {m}', file=sys.stderr)

    if errors:
        print(f'{label}: REJECTED ({len(errors)} problem(s))', file=sys.stderr)
        return 1

    if isinstance(d, dict):
        o = d.get('overall') or {}
        print(f'{label}: OK — {o.get("n_races")} races, metric '
              f'{d.get("metric", "raised (legacy payload)")}, '
              f'{len(d.get("scatter") or [])} scatter points, built {d.get("generated")}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
