"""Archive a small read-only forecast and evaluate prior-day player predictions."""
from __future__ import annotations
import argparse
import json
from datetime import datetime,timedelta
from pathlib import Path
import statistics
import math

def write_json(path,value):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False,indent=2),encoding="utf-8")
    tmp.replace(path)

def digest(data):
    a=data["analytics"]
    stamp=datetime.fromisoformat(data["exported_at"])
    day=stamp.date().isoformat()
    profiles=a.get("player_profiles",{})
    players=[]
    seen=set()
    for team in list(data.get("teams",[]))+[{"roster":data.get("free_agents",[])}]:
        for p in team.get("roster",[]):
            pid=str(p.get("playerId"))
            prof=profiles.get(pid,{})
            if pid in seen or prof.get("mean") is None: continue
            if not any(g.get("local_day")==day for g in p.get("upcoming_games",[])): continue
            from fantasy_analytics import normalize_status, ACTIVE
            if normalize_status(p.get("injuryStatus")) not in ACTIVE: continue
            if p.get("lineupSlot")=="IR": continue
            seen.add(pid)
            players.append({"id":pid,"name":p["name"],"predicted_fp":prof["mean"],
                            "source":prof.get("source"),"status":normalize_status(p.get("injuryStatus")),
                            "season_average":p.get("avg_points"),"espn_projection":p.get("projected_avg_points"),
                            "recent_average":(prof.get("espn_last15") or {}).get("fp")})
    actuals=[{"id":pid,"date":g["date"],"fp":g["fp"],"source":g.get("source","NBA")}
             for pid,prof in profiles.items() for g in prof.get("logs",[]) if g.get("date") and g["date"]<day]
    # Archive only the most recent observed day(s) to keep daily files bounded.
    cutoff=(stamp.date()-timedelta(days=3)).isoformat()
    actuals=[g for g in actuals if g["date"]>=cutoff]
    return {"exported_at":data["exported_at"],"date":day,"model":a.get("version"),"actuals":actuals,
            "pregame_assumption":stamp.hour<12,"predictions":players,
            "matchup_period_id":data.get("matchup_period_id"),
            "team_name_target":data.get("team_name_target"),
            "recommendation_candidates":a.get("top_immediate_moves",[])[:10],
            "streaming_plan":a.get("one_slot_streaming_plan"),
            "injury_statuses":[{"id":p.get("playerId"),"status":p.get("injuryStatus")} for t in data.get("teams",[]) for p in t.get("roster",[])],
            "matchup":{k:a.get("matchup",{}).get(k) for k in ("opponent","score","our_remaining_fp","opponent_remaining_fp","conditional_simulation")},
            "nba_data":a.get("nba_data"),"evaluation":a.get("prior_day_forecast_evaluation")}

def evaluate(data,previous):
    expected=(datetime.fromisoformat(data["exported_at"]).date()-timedelta(days=1)).isoformat()
    if previous.get("date")!=expected or not previous.get("pregame_assumption"):
        return {"status":"unavailable","reason":"Missing or non-pregame prior-day forecast"}
    a=data["analytics"]
    profiles=a.get("player_profiles",{})
    errors=[]; signed=[]; missing=0
    for p in previous.get("predictions",[]):
        prof=profiles.get(str(p["id"]),{})
        games=[x for x in prof.get("logs",[]) if x.get("date")==expected]
        if len(games)!=1:
            missing+=1; continue
        error=p["predicted_fp"]-games[0]["fp"]
        errors.append(abs(error)); signed.append(error)
    if not errors:
        return {"status":"unavailable","forecast_date":expected,"unmatched_or_dnp":missing,"reason":"No matching independent NBA game logs"}
    return {"status":"evaluated","forecast_date":expected,"samples":len(errors),"unmatched_or_dnp":missing,
            "mae_fp":round(statistics.mean(errors),2),"bias_fp":round(statistics.mean(signed),2),
            "rmse_fp":round(math.sqrt(statistics.mean(e*e for e in signed)),2),
            "limits":"Pregame assumption before noon; played games only; DNPs and unmatched logs excluded; not an evaluation of transaction decisions."}

def history_metrics(data,archives):
    """Evaluate genuine archived predictions against matched played games.
    One first pregame forecast per player/day; no DNPs treated as zeros.
    """
    from collections import defaultdict
    a=data["analytics"]; profiles=a.get("player_profiles",{})
    errors=defaultdict(list); seen=set(); misses=0; brier=[]; periods=set()
    stamp=datetime.fromisoformat(data["exported_at"])
    # Persist outcomes observed on past runs even if a provider later loses coverage.
    actuals={}
    for archived in archives:
        for g in archived.get("actuals",[]):
            if g.get("date","")<stamp.date().isoformat() and isinstance(g.get("fp"),(int,float)):
                actuals[(str(g.get("id")),g["date"])]=g
    for pid,prof in profiles.items():
        for g in prof.get("logs",[]):
            if g.get("date") and g["date"]<stamp.date().isoformat(): actuals[(str(pid),g["date"])]=g
    own=next((t.get("team_id") for t in data.get("teams",[]) if t.get("team_name")==data.get("team_name_target")),None)
    for prior in sorted(archives,key=lambda x:x.get("exported_at","")):
        if not prior.get("pregame_assumption"): continue
        try:
            pred_stamp=datetime.fromisoformat(prior["exported_at"])
            day=prior["date"]
            if pred_stamp>=stamp or pred_stamp.date().isoformat()!=day: continue
        except (ValueError,KeyError,TypeError): continue
        for p in prior.get("predictions",[]):
            key=(str(p.get("id")),day)
            if key in seen: continue
            seen.add(key)
            actual=actuals.get(key)
            if actual is None: misses+=1; continue
            for field in ("predicted_fp","season_average","recent_average","espn_projection"):
                x=p.get(field)
                if isinstance(x,(int,float)) and math.isfinite(x): errors[field].append(x-actual["fp"])
        period=prior.get("matchup_period_id")
        prob=((prior.get("matchup") or {}).get("conditional_simulation") or {}).get("conditional_win_fraction")
        if period not in periods and isinstance(period,int) and period<(data.get("matchup_period_id") or 0) and isinstance(prob,(int,float)) and 0<=prob<=1:
            for m in data.get("season_matchups",[]):
                h=m.get("home",{}).get("team_id"); v=m.get("away",{}).get("team_id")
                if m.get("period")!=period or own is None or own not in (h,v) or h is None or v is None or m.get("winner") not in ("HOME","AWAY"): continue
                won=(h==own and m["winner"]=="HOME") or (v==own and m["winner"]=="AWAY")
                brier.append((prob-float(won))**2); periods.add(period);break
    metrics={k:{"samples":len(v),"mae":round(statistics.mean(map(abs,v)),3),
               "rmse":round(math.sqrt(statistics.mean(e*e for e in v)),3),"bias":round(statistics.mean(v),3)} for k,v in errors.items()}
    return {"status":"evaluated" if metrics else "insufficient_archived_forecasts",
            "metrics":metrics,"unmatched_or_dnp":misses,
            "matchup_brier":{"samples":len(brier),"score":round(statistics.mean(brier),4) if brier else None,
                             "status":"descriptive_only" if len(brier)<30 else "requires_calibration_review"},
            "limits":"Played games with archived pregame prediction only; different model versions and coverage may differ. Brier uses first eligible archived forecast per finished matchup, not calibrated odds."}


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--snapshot",required=True,type=Path)
    ap.add_argument("--previous",required=True,type=Path)
    ap.add_argument("--output",required=True,type=Path)
    ap.add_argument("--archive-dir",type=Path)
    ap.add_argument("--compact",type=Path)
    args=ap.parse_args()
    data=json.loads(args.snapshot.read_text(encoding="utf-8"))
    if not isinstance(data.get("analytics"),dict) or not data["analytics"].get("player_profiles"):
        print("No analytics available; skip forecast history.")
        return
    try:
        prior=json.loads(args.previous.read_text(encoding="utf-8"))
        evaluation=evaluate(data,prior)
    except (OSError,ValueError,KeyError,TypeError):
        evaluation={"status":"unavailable","reason":"Previous daily forecast absent or invalid"}
    data["analytics"]["prior_day_forecast_evaluation"]=evaluation
    archives=[]
    if args.archive_dir and args.archive_dir.exists():
        for file in args.archive_dir.glob("*.json"):
            try: archives.append(json.loads(file.read_text(encoding="utf-8")))
            except (OSError,ValueError): pass
    if not archives and "prior" in locals(): archives=[prior]
    data["analytics"]["forecast_accuracy"]=history_metrics(data,archives)
    write_json(args.output,digest(data))
    write_json(args.snapshot,data)
    if args.compact:
        from analytics_extensions import write_compact
        write_compact(data,args.compact)
    print("Forecast history evaluation:",evaluation["status"])

if __name__=="__main__":
    main()
