#!/usr/bin/env python3
"""Fetch leasing agent performance data from AppFolio and write data/leasing_agents.json."""
import json, os, sys, requests
from collections import defaultdict
from datetime import datetime, timezone, timedelta, date

VHOST    = os.environ["APPFOLIO_VHOST"]
USERNAME = os.environ["APPFOLIO_USERNAME"]
PASSWORD = os.environ["APPFOLIO_PASSWORD"]
BASE     = f"https://{VHOST}.appfolio.com/api/v2/reports"

PT  = timezone(timedelta(hours=-7))   # PDT (UTC-7); script can be updated for PST in winter
EXCLUDE = {"Tim Jennings", "Karla R"}

def appfolio_post(endpoint, payload):
    r = requests.post(f"{BASE}/{endpoint}", json=payload,
                      auth=(USERNAME, PASSWORD), timeout=120)
    r.raise_for_status()
    return r.json().get("results", [])

def days_ago(n):
    return (date.today() - timedelta(days=n)).isoformat()

def today():
    return date.today().isoformat()

def build_period(days):
    return {"from": days_ago(days), "to": today()}

def fetch_guest_cards(date_from, date_to):
    return appfolio_post("guest_card_inquiries.json", {
        "received_on_from": date_from,
        "received_on_to":   date_to,
        "filter_date_range_by": "inquiry",
        "guest_card_statuses": ["all"],
    })

def fetch_funnel(date_from, date_to):
    return appfolio_post("leasing_funnel_performance.json", {
        "date_from": date_from,
        "date_to":   date_to,
        "assigned_user": "All",
    })

def is_active_agent(name):
    """Filter out hidden/inactive agents and known non-leasing staff."""
    if not name or name in EXCLUDE:
        return False
    if "(Hidden)" in name:
        return False
    return True

def compute_shift(records):
    """
    Returns per-agent stats dict.
    Day  = 7:00am–5:00pm PT (inclusive)
    Night = 5:01pm–6:59am PT
    """
    stats = defaultdict(lambda: {
        "day_sum": 0.0, "day_n": 0,
        "night_sum": 0.0, "night_n": 0,
        "contacted": 0,
    })
    for r in records:
        agent = r.get("assigned_user") or "Unassigned"
        if not is_active_agent(agent) and agent != "Unassigned":
            continue
        t        = r.get("time_to_first_contact")
        received = r.get("received")
        if t is None or received is None:
            continue
        try:
            val  = float(t)
            dt_pt = datetime.fromisoformat(received.replace("Z", "+00:00")).astimezone(PT)
            h     = dt_pt.hour + dt_pt.minute / 60.0
            if 7.0 <= h <= 17.0:
                stats[agent]["day_sum"] += val
                stats[agent]["day_n"]   += 1
            else:
                stats[agent]["night_sum"] += val
                stats[agent]["night_n"]   += 1
            stats[agent]["contacted"] += 1
        except Exception:
            pass
    return stats

def compute_leases(funnel_rows):
    leases = defaultdict(int)
    for r in funnel_rows:
        agent = r.get("assigned_inquiry_owner") or "Unassigned"
        if agent in EXCLUDE:
            continue
        leases[agent] += r.get("signed_leases", 0)
    return leases

def compute_ce(records):
    """Contacted-to-Engaged %: touch_points >= 2 out of all contacted."""
    bucket = defaultdict(lambda: {"contacted": 0, "engaged": 0})
    for r in records:
        agent = r.get("assigned_user") or "Unassigned"
        if not is_active_agent(agent) and agent != "Unassigned":
            continue
        if r.get("time_to_first_contact") is None:
            continue
        bucket[agent]["contacted"] += 1
        if (r.get("touch_points") or 0) >= 2:
            bucket[agent]["engaged"] += 1
    return {
        ag: round(v["engaged"] / v["contacted"] * 100, 1) if v["contacted"] else None
        for ag, v in bucket.items()
    }

def run(days=60):
    p = build_period(days)
    print(f"Fetching guest cards {p['from']} → {p['to']} …")
    gc = fetch_guest_cards(p["from"], p["to"])
    print(f"  {len(gc)} records")

    # Wide funnel for leases (inquiries may predate the window)
    wide_from = days_ago(180)
    print(f"Fetching funnel {wide_from} → {p['to']} …")
    funnel = fetch_funnel(wide_from, p["to"])
    print(f"  {len(funnel)} funnel rows")

    shift  = compute_shift(gc)
    leases = compute_leases(funnel)
    ce     = compute_ce(gc)

    # Merge all known agents
    all_agents = set(shift.keys()) | set(leases.keys()) | set(ce.keys())
    rows = []
    for agent in sorted(all_agents):
        if not is_active_agent(agent) and agent != "Unassigned":
            continue
        s = shift.get(agent, {"day_sum": 0, "day_n": 0, "night_sum": 0, "night_n": 0})
        day_avg   = round(s["day_sum"]   / s["day_n"],   1) if s["day_n"]   else None
        night_avg = round(s["night_sum"] / s["night_n"], 1) if s["night_n"] else None
        rows.append({
            "agent":      agent,
            "day_avg":    day_avg,
            "day_n":      s["day_n"],
            "night_avg":  night_avg,
            "night_n":    s["night_n"],
            "ce_pct":     ce.get(agent),
            "leases":     leases.get(agent, 0),
            "unassigned": agent == "Unassigned",
        })

    # Sort: active agents by day_avg (None last), Unassigned always last
    def sort_key(r):
        if r["unassigned"]:
            return (1, float("inf"))
        return (0, r["day_avg"] if r["day_avg"] is not None else float("inf"))
    rows.sort(key=sort_key)

    out = {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "period_from": p["from"],
        "period_to":   p["to"],
        "days":        days,
        "rows":        rows,
    }
    os.makedirs("data", exist_ok=True)
    with open("data/leasing_agents.json", "w") as f:
        json.dump(out, f, indent=2)
    print(f"Wrote data/leasing_agents.json ({len(rows)} agents)")

if __name__ == "__main__":
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    run(days)
