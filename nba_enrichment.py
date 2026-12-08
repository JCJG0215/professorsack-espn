"""Free official NBA bulk + CDN enrichment. Cache completed public box scores only."""
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

FIELDS={"PTS":"points","FGM":"fieldGoalsMade","FGA":"fieldGoalsAttempted","FTM":"freeThrowsMade",
        "FTA":"freeThrowsAttempted","3PM":"threePointersMade","REB":"reboundsTotal","AST":"assists",
        "STL":"steals","BLK":"blocks","TO":"turnovers"}
TORONTO=ZoneInfo("America/Toronto")

def minutes(value):
    if isinstance(value,(int,float)): return float(value)
    if not isinstance(value,str): return 0.
    m=re.fullmatch(r"PT(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?",value)
    if m: return float(m[1] or 0)+float(m[2] or 0)/60
    if ":" in value:
        try:
            a,b=value.split(":"); return float(a)+float(b)/60
        except ValueError: return 0.
    try: return float(value)
    except ValueError: return 0.

def get_json(url):
    import requests
    for attempt in range(2):
        try:
            r=requests.get(url,timeout=(3,5),headers={"User-Agent":"Mozilla/5.0","Accept":"application/json"})
            r.raise_for_status(); return r.json()
        except (requests.RequestException,ValueError):
            if attempt: raise
    return None

def parse_box(game,scoring,norm,day):
    if str(game.get("gameStatus"))!="3": return []
    gid=str(game.get("gameId"))
    result=[]
    for side in ("homeTeam","awayTeam"):
        t=game.get(side) or {}; players=t.get("players") or []
        stats=[p.get("statistics") or {} for p in players]
        total_minutes=sum(minutes(x.get("minutes")) for x in stats)
        denom=sum((x.get("fieldGoalsAttempted") or 0)+.44*(x.get("freeThrowsAttempted") or 0)+(x.get("turnovers") or 0) for x in stats)
        for p,x in zip(players,stats):
            m=minutes(x.get("minutes"))
            if not m or not p.get("personId") or any(x.get(v) is None for v in FIELDS.values()): continue
            name=norm(p.get("name") or (str(p.get("firstName",""))+" "+str(p.get("familyName",""))))
            if not name: continue
            vals={k:x[v] for k,v in FIELDS.items()}
            result.append((name,{"date":day,"game_id":gid,"nba_player_id":str(p["personId"]),"nba_team":t.get("teamTricode"),
               "fp":sum(vals[k]*scoring.get(k,0) for k in vals),"minutes":m,"stats":vals,
               "stocks_fp":sum(vals[k]*scoring.get(k,0) for k in ("STL","BLK")),"fg3a":x.get("threePointersAttempted"),
               "started":str(p.get("starter"))=="1" if p.get("starter") is not None else None,
               "usage_estimate":100*(vals["FGA"]+.44*vals["FTA"]+vals["TO"])*total_minutes/(5*m*denom) if denom else None,
               "source":"NBA CDN final box score"}))
    return result

def collect(snapshot,cache,bulk_fetch,norm,limit=48):
    cutoff=datetime.fromisoformat(snapshot["exported_at"]).astimezone(TORONTO).date().isoformat()
    season=snapshot["season"]; errors=[]
    db={"season":season,"scoring":snapshot["scoring"],"games":{},"bulk":{}}
    if cache:
        try:
            saved=json.loads(Path(cache).read_text(encoding="utf-8"))
            if saved.get("season")==season and saved.get("scoring")==snapshot["scoring"]: db=saved
        except (OSError,ValueError,TypeError): pass
    try:
        bulk,status=bulk_fetch(snapshot)
        if bulk:
            db["bulk"]=bulk
        errors.extend(status.get("attempt_errors",[]))
    except Exception as exc: errors.append(type(exc).__name__)
    expected=[]
    try:
        try:
            schedule=get_json("https://cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json")
        except Exception:
            schedule=get_json("https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json")
        for d in schedule["leagueSchedule"]["gameDates"]:
            for game in d.get("games",[]):
                gid=str(game.get("gameId",""))
                if not gid.startswith("002") or str(game.get("gameStatus"))!="3": continue
                dt=game.get("gameDateTimeUTC") or game.get("gameDateTimeEst") or game.get("gameDateEst")
                if not dt: continue
                date=datetime.fromisoformat(dt.replace("Z","+00:00"))
                day=(date.astimezone(TORONTO) if date.tzinfo else date).date().isoformat()
                if day<cutoff and gid[3:5]==str(season-1)[-2:]: expected.append((gid,day))
    except Exception as exc: errors.append("CDN schedule:"+type(exc).__name__)
    pending=sorted(set(expected),key=lambda x:x[1],reverse=True)
    pending=[p for p in pending if p[0] not in db["games"]][:limit]
    def download(item):
        gid,day=item
        try:
            data=get_json("https://cdn.nba.com/static/json/liveData/boxscore/boxscore_"+gid+".json")
            rows=parse_box(data["game"],snapshot["scoring"],norm,day)
            return gid,rows if len(rows)>=10 else None
        except Exception: return gid,None
    if pending:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for gid,rows in ex.map(download,pending):
                if rows: db["games"][gid]=rows
                else: errors.append("CDN box score unavailable")
    from public_stats import public_rows
    archived_nba,public_espn,public_status=public_rows(snapshot,norm,db,get_json)
    groups=defaultdict(lambda:defaultdict(dict))
    def merge(name,x):
        if x.get("date","")>=cutoff or not x.get("game_id") or not x.get("nba_player_id"): return
        groups[name][str(x["nba_player_id"])][str(x["game_id"])]=x
    for name,x in archived_nba: merge(name,x)
    for name,rows in db.get("bulk",{}).items():
        for x in rows: merge(name,x)
    for rows in db["games"].values():
        for name,x in rows: merge(name,x)
    logs={name:sorted(next(iter(ids.values())).values(),key=lambda x:x["date"],reverse=True) for name,ids in groups.items() if len(ids)==1}
    # ESPN public IDs are in the same namespace as the fantasy export. Verify
    # both ID and unique normalized name before joining. Do not invent NBA IDs.
    players=[p for t in snapshot.get("teams",[]) for p in t.get("roster",[])]+snapshot.get("free_agents",[])
    ids=defaultdict(set)
    for p in players:
        if p.get("playerId") is not None: ids[norm(p.get("name"))].add(str(p["playerId"]))
    dates={n:{x["date"]:x for x in rows} for n,rows in logs.items()}
    joined=0;disagreements=0
    for name,x in public_espn:
        if x.get("date","")>=cutoff or ids[name]!={str(x.get("espn_player_id"))}: continue
        by_day=dates.setdefault(name,{})
        current=by_day.get(x["date"])
        if current:
            if abs(current["fp"]-x["fp"])>.01:disagreements+=1
            if current.get("started") is None and x.get("started") is not None:
                current["started"]=x["started"];current["starter_source"]=x["source"]
            if current.get("usage_estimate") is None:current["usage_estimate"]=x.get("usage_estimate")
            current["espn_player_id"]=x.get("espn_player_id")
        else:
            by_day[x["date"]]=x;joined+=1
    logs={n:sorted(rows.values(),key=lambda x:x["date"],reverse=True) for n,rows in dates.items()}
    latest=max((x["date"] for rows in logs.values() for x in rows),default=None)
    if cache:
        cache=Path(cache); cache.parent.mkdir(parents=True,exist_ok=True)
        tmp=cache.with_suffix(".tmp");tmp.write_text(json.dumps(db,allow_nan=False),encoding="utf-8");tmp.replace(cache)
    return logs,{"status":"available_partial_verify_coverage" if logs else "unavailable","source":"NBA direct/bulk/CDN, SportsDataverse NBA archive and ESPN public box scores",
        "latest_game":latest,"matched_name_pool":len(logs),"ambiguous_names":sum(len(ids)>1 for ids in groups.values()),
        "cdn_expected_final_games":len(set(expected)) or None,"cdn_cached_games":len(db["games"]),
        "cdn_pending_games_attempted":len(pending),"errors":dict(__import__("collections").Counter(errors)),
        "public_fallback":public_status,"espn_public_additional_game_rows":joined,"cross_provider_fp_disagreements":disagreements,
        "nba_game_rows":sum(str(x.get("source","")).startswith("NBA") for rows in logs.values() for x in rows),
        "public_game_rows":sum(len(rows) for rows in logs.values()),
        "note":"Only completed games before snapshot date; cache backfills up to 48 completed games per run. Unknown starter/usage remains null."}
