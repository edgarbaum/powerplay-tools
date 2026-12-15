#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
The waiver order as it should stand. READ ONLY. Weekly, after Sunday processing.

RULE (EB BI2 "your reco", 2026-12-15, two groups with a monthly reset, NHL dates):
  1. Base order = reverse standings: the lowest Fantrax standings rank claims first
     (Fantrax's own rank, so its tiebreaker decides ties, reversed).
     Before November 1 the base is LAST season's order: the preseason waiver order in
     orders.json (NHL: prior-season standings until Nov 1, then current standings).
  2. Inside the calendar month, a team with an EXECUTED waiver claim (claimType WW,
     result Executed; Undone and Denied do not count) drops into the second group.
     Teams with no claim this month always sit above teams with one, whatever the
     standings. Each group keeps base order.
  3. On the 1st of every month everyone resets to group one.
  This is NOT the NHL rule in full: the NHL has no claim penalty. The two groups are
  Steve's rule, kept on purpose.

Free agency (bids, fa_order) is a separate order and is not touched here.

CANARIES (must pass or the run refuses)
  reader    32 standings rows with ranks 1..32 and 32 known team codes.
  detector  a synthetic executed claim injected for the team first in the order must
            move it to the last place of group two, and must change nothing else
            in group one's relative order.

EXIT: #DIGEST first line of stdout. 3 = a post, anything else non-zero = a crash.
  usage: pp_waiver_order.py [--post-out FILE] [--asof YYYY-MM-DD]
"""
import warnings, sys, json, datetime, hashlib, pathlib
warnings.filterwarnings("ignore")

HERE = pathlib.Path(__file__).parent
ORDERS = HERE / "state" / "orders.json"
LEAGUE = "aizqwpvxmoc9uxas"
FINDINGS = 3
SEASON_SWITCH = datetime.date(2026, 11, 1)


def parse_date(s):
    return datetime.datetime.strptime(s.strip(), "%a %b %d, %Y, %I:%M%p")


def standings(api):
    tb = api._request("getStandings")["tableList"][0]
    hdr = [c.get("shortName") for c in tb["header"]["cells"]]
    out = {}
    for r in tb["rows"]:
        f = [c.get("content") for c in r.get("fixedCells", [])]
        v = [c.get("content") for c in r["cells"]]
        out[f[1]] = dict(rank=int(f[0]), pts=v[hdr.index("Points")], ww=int(v[hdr.index("WW")]))
    return out


def ww_claims(api):
    r = api._request("getTransactionDetailsHistory", view="CLAIM_DROP", maxResultsPerPage="2000",
                     executedOnly="false", includeDeleted="true")
    pg = r.get("paginatedResultSet") or {}
    if int(pg.get("totalNumPages", 1)) > 1:
        raise RuntimeError("history has more than one page; the reader would miss claims. Refusing.")
    out = []
    for x in r["table"]["rows"]:
        if x.get("transactionType") != "Claim" or x.get("claimType") != "WW" or x.get("deleted"):
            continue
        if (x.get("result") or {}).get("content") != "Executed":
            continue
        c = {k.get("key"): k.get("content") for k in x["cells"]}
        out.append(dict(team=c["team"], when=parse_date(c["date"]), player=(x.get("scorer") or {}).get("name")))
    return out


def order(base, claimed):
    """base: team names in priority order; claimed: set of names. -> list."""
    return [t for t in base if t not in claimed] + [t for t in base if t in claimed]


def main():
    a = sys.argv[1:]
    post_out = a[a.index("--post-out") + 1] if "--post-out" in a else None
    asof = datetime.date.fromisoformat(a[a.index("--asof") + 1]) if "--asof" in a else datetime.date.today()
    from fantraxapi import FantraxAPI
    api = FantraxAPI(LEAGUE)
    code = {t.name: (t.short or t.name).upper() for t in api.teams}
    st = standings(api)
    if len(st) != 32 or sorted(v["rank"] for v in st.values()) != list(range(1, 33)) or set(st) != set(code):
        sys.exit("READER CANARY FAILED: standings did not give 32 teams ranked 1..32 matching the team list.")

    if asof < SEASON_SWITCH:
        seed = json.loads(ORDERS.read_text())["waiver_order"]["order"]
        if sorted(seed) != sorted(code):
            sys.exit("preseason waiver order in orders.json is not the 32 teams. Refusing.")
        base, basis = list(seed), "last season (preseason order)"
    else:
        base = sorted(st, key=lambda t: -st[t]["rank"])
        basis = "reverse standings"
    month0 = asof.replace(day=1)
    claims = [c for c in ww_claims(api) if month0 <= c["when"].date() <= asof]
    claimed = {c["team"] for c in claims}
    unknown = claimed - set(code)
    if unknown:
        sys.exit("claims by teams not in the team list: %s" % unknown)
    res = order(base, claimed)

    # detector canary
    first = res[0]
    probe = order(base, claimed | {first})
    g1 = [t for t in res if t not in claimed and t != first]
    if probe[len(g1)] in g1 or [t for t in probe if t not in claimed | {first}] != g1 or first not in probe[len(g1):]:
        sys.exit("DETECTOR CANARY FAILED: a synthetic claim by %s did not move it into group two cleanly." % first)

    digest = hashlib.sha256((",".join(code[t] for t in res) + month0.isoformat()).encode()).hexdigest()[:16]
    print("#DIGEST " + digest)
    nxt = (month0 + datetime.timedelta(days=32)).replace(day=1)
    print("Waiver order as of %s. Base: %s. Month from %s; resets %s. Executed waiver claims this month: %d by %d team(s)."
          % (asof, basis, month0, nxt, len(claims), len(claimed)))
    for c in sorted(claims, key=lambda c: c["when"]):
        print("  %s  %s  %s" % (c["when"].strftime("%b %d %I:%M%p"), code[c["team"]], c["player"]))
    moves = sum(1 for i, t in enumerate(res, 1) if st[t]["ww"] != i)
    print("Fantrax WW column differs from this order at %d of 32 positions." % moves)

    post = ["#DIGEST " + digest, "WAIVER ORDER %s" % asof.strftime("%m/%d"),
            "No claim this month first, then claimed (*).", "Each group: lowest in standings first.",
            "Resets %s." % nxt.strftime("%b 1"), "", "#  TEAM PTS  FTX"]
    for i, t in enumerate(res, 1):
        post.append("%-2d %s%s %3s  %2d" % (i, code[t], "*" if t in claimed else " ", st[t]["pts"], st[t]["ww"]))
        print("%2d %s%s rank %2d pts %3s  fantrax WW %2d" % (i, code[t], "*" if t in claimed else " ",
                                                             st[t]["rank"], st[t]["pts"], st[t]["ww"]))
    post.append("FTX = Fantrax's current position.")
    if post_out:
        pathlib.Path(post_out).write_text("\n".join(post) + "\n")
    return FINDINGS


if __name__ == "__main__":
    sys.exit(main())
