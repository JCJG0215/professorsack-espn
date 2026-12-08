"""Bulk public season logs (SportsDataverse) plus recent ESPN public boxscores.

No login, league id, cookies, API key or personal data is sent to these endpoints.
Only played, completed regular-season games strictly before the snapshot day enter
the model. Sources are distinguishable; ESPN public logs are not independent NBA logs.
"""
import csv
import io
import math
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo

ROOT="https://github.com/sportsdataverse/sportsdataverse-data/releases/download/"
SITE="https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
TZ=ZoneInfo("America/Toronto")
NBA_FIELDS={"PTS":"pts","FGM":"fgm","FGA":"fga","FTM":"ftm","FTA":"fta","3PM":"fg3m",
            "REB":"reb","AST":"ast","STL":"stl","BLK":"blk","TO":"tov"}
ESPN_FIELDS={"PTS":"points","FGM":"field_goals_made","FGA":"field_goals_attempted",
             "FTM":"free_throws_made","FTA":"free_throws_attempted","3PM":"three_point_field_goals_made",
             "REB":"rebounds","AST":"assists","STL":"steals","BLK":"blocks","TO":"turnovers"}

def numeric(v):
    try:
        n=float(v)
        return n if math.isfinite(n) else None
    except (TypeError,ValueError): return None

def truth(v):
    if str(v).lower() in ("true","1","yes"): return True
    if str(v).lower() in ("false","0","no"): return False
    return None

def date_only(v):
    if not v:return None
    for fmt in ("%Y-%m-%d","%b %d, %Y","%m/%d/%Y"):
        try:return datetime.strptime(str(v)[:10] if fmt=="%Y-%m-%d" else str(v),fmt).date().isoformat()
        except ValueError:pass
    return None

def make_record(vals,minutes,scoring,day,gid,source,team,nba_id=None,espn_id=None,starter=None,fg3a=None):
    return {"date":day,"game_id":gid,"nba_player_id":nba_id,"espn_player_id":espn_id,"nba_team":team,
            "fp":round(sum(vals[k]*scoring.get(k,0) for k in vals),3),"minutes":minutes,"stats":vals,
            "stocks_fp":round(sum(vals[k]*scoring.get(k,0) for k in ("STL","BLK")),3),
            "fg3a":fg3a,"started":starter,"usage_estimate":None,"source":source}

def assign_usage(rows):
    teams=defaultdict(list)
    for name,row in rows:teams[(row["game_id"],row["nba_team"])].append(row)
    for (_,team),players in teams.items():
        if not team or len(players)<5:continue
        total_minutes=sum(p["minutes"] for p in players)
        denom=sum(p["stats"]["FGA"]+.44*p["stats"]["FTA"]+p["stats"]["TO"] for p in players)
        if denom<=0 or total_minutes<220:continue
        for p in players:
            x=p["stats"]
            p["usage_estimate"]=round(100*(x["FGA"]+.44*x["FTA"]+x["TO"])*total_minutes/(5*p["minutes"]*denom),3)
    return rows

def parse_csv(text,snapshot,norm,provider):
    cutoff=datetime.fromisoformat(snapshot["exported_at"]).date().isoformat()
    year=str(snapshot["season"]);scoring=snapshot["scoring"]
    nba=provider=="nba"
    fields=NBA_FIELDS if nba else ESPN_FIELDS
    rows=[]
    for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        if str(r.get("season"))!=year:continue
        gid=str(r.get("game_id") or "")
        if nba:
            if r.get("season_type")!="regular-season" and not gid.startswith("002"):continue
            if r.get("wl") not in ("W","L"):continue
        else:
            if str(r.get("season_type")) not in ("2","2.0"):continue
            if truth(r.get("did_not_play")):continue
        day=date_only(r.get("game_date"))
        if not day or day>=cutoff or not gid:continue
        name=norm(r.get("player_name" if nba else "athlete_display_name"))
        pid=str(r.get("player_id" if nba else "athlete_id") or "")
        m=numeric(r.get("min" if nba else "minutes"))
        if not name or not pid.isdigit() or not m or m<=0:continue
        vals={k:numeric(r.get(v)) for k,v in fields.items()}
        if any(v is None for v in vals.values()):continue
        row=make_record(vals,m,scoring,day,gid,"NBA Stats public archive" if nba else "ESPN public boxscore archive",
            r.get("team_abbreviation"),nba_id=pid if nba else None,espn_id=pid if not nba else None,
            starter=None if nba else truth(r.get("starter")),fg3a=numeric(r.get("fg3a" if nba else "three_point_field_goals_attempted")))
        rows.append((name,row))
    return assign_usage(rows)

def download_text(url):
    import requests
    # Bound responses; reject HTML/error payloads rather than silently parsing.
    for attempt in range(2):
        try:
            with requests.get(url,timeout=(4,12),stream=True,headers={"User-Agent":"Professorsack-readonly/2.1","Accept":"text/csv"}) as r:
                r.raise_for_status()
                chunks=[];size=0
                for chunk in r.iter_content(65536):
                    size+=len(chunk)
                    if size>60_000_000:raise ValueError("public CSV too large")
                    chunks.append(chunk)
                return b"".join(chunks).decode("utf-8-sig")
        except (requests.RequestException,ValueError):
            if attempt:raise

def parse_espn_game(data,snapshot,norm,day,gid):
    rows=[]
    competition=((data.get("header") or {}).get("competitions") or [{}])[0]
    if not ((competition.get("status") or {}).get("type") or {}).get("completed"):return []
    # The caller already filtered the scoreboard's regular-season games.
    for team in (data.get("boxscore") or {}).get("players",[]):
        abbr=(team.get("team") or {}).get("abbreviation")
        for group in team.get("statistics",[]):
            labels=group.get("labels") or group.get("names") or []
            labels=[str(x).upper() for x in labels]
            for p in group.get("athletes",[]):
                if p.get("didNotPlay") or not p.get("stats"):continue
                a=p.get("athlete") or {};pid=str(a.get("id") or "");name=norm(a.get("displayName") or a.get("fullName"))
                if not pid.isdigit() or not name:continue
                stat=dict(zip(labels,p["stats"]))
                from nba_enrichment import minutes
                m=minutes(stat.get("MIN"))
                if not m:continue
                def pair(k):
                    try:return [numeric(v) for v in str(stat[k]).split("-")]
                    except (KeyError,ValueError):return []
                try:
                    fgm,fga=pair("FG");fg3m,fg3a=pair("3PT");ftm,fta=pair("FT")
                except ValueError:continue
                vals={"PTS":numeric(stat.get("PTS")),"FGM":fgm,"FGA":fga,"3PM":fg3m,"FTM":ftm,"FTA":fta,
                      **{k:numeric(stat.get(k)) for k in ("REB","AST","STL","BLK","TO")}}
                if any(v is None for v in vals.values()):continue
                rows.append((name,make_record(vals,m,snapshot["scoring"],day,gid,"ESPN public final game summary",abbr,
                    espn_id=pid,starter=truth(p.get("starter")),fg3a=fg3a)))
    return assign_usage(rows)

def public_rows(snapshot,norm,db,get_json):
    season=snapshot["season"];cutoff=datetime.fromisoformat(snapshot["exported_at"]).date()
    errors=[];sources={}
    specs=(("nba","nba_stats_player_game_logs","player_game_logs"),("espn","espn_nba_player_boxscores","player_box"))
    cache=db.setdefault("public_archives",{})
    for key,tag,stem in specs:
        try:
            rows=parse_csv(download_text(ROOT+f"{tag}/{stem}_{season}.csv"),snapshot,norm,key)
            if not rows:raise ValueError("no valid rows")
            # Preserve previous dates in case publisher returns a partial refresh.
            prev={(r["game_id"],r.get("nba_player_id") or r.get("espn_player_id")):(n,r) for n,r in cache.get(key,[])}
            prev.update({(r["game_id"],r.get("nba_player_id") or r.get("espn_player_id")):(n,r) for n,r in rows})
            cache[key]=list(prev.values())
            sources[key]="downloaded"
        except Exception as exc:
            errors.append(key+":"+type(exc).__name__);sources[key]="cached" if cache.get(key) else "unavailable"
    # Fill the latest three days where publisher release coverage lags. Fetch by game,
    # not hundreds of per-player requests, and cache completed summaries.
    games=db.setdefault("espn_public_games",{})
    archive_games={r["game_id"] for _,r in cache.get("espn",[])}
    pending={}
    for delta in range(1,4):
        day=(cutoff-timedelta(days=delta)).isoformat()
        try:
            data=get_json(SITE+"scoreboard?dates="+day.replace("-","")+"&limit=100")
            for event in data.get("events",[]):
                gid=str(event.get("id",""))
                if not gid.isdigit() or gid in archive_games or gid in games:continue
                if str((event.get("season") or {}).get("type"))!="2":continue
                if not ((event.get("status") or {}).get("type") or {}).get("completed"):continue
                pending[gid]=day
        except Exception as exc:errors.append("scoreboard:"+type(exc).__name__)
    def fetch(item):
        gid,day=item
        try:return gid,parse_espn_game(get_json(SITE+"summary?event="+gid),snapshot,norm,day,gid)
        except Exception:return gid,[]
    with ThreadPoolExecutor(max_workers=6) as ex:
        for gid,rows in ex.map(fetch,list(pending.items())[:32]):
            if rows:games[gid]=rows
            else:errors.append("summary unavailable")
    nba=cache.get("nba",[])
    espn=cache.get("espn",[])+[pair for rows in games.values() for pair in rows]
    return nba,espn,{"archive_status":sources,"nba_archive_rows":len(nba),"espn_public_rows":len(espn),
       "summary_games_cached":len(games),"errors":errors}
