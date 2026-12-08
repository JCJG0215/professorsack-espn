"""Additional decision output and robust ESPN/NBA profile enrichment."""
import json
import math
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path

def avg(xs):
    return statistics.mean(xs) if xs else None

def valid(x):
    return isinstance(x,(int,float)) and math.isfinite(x)

def build_profiles(players,logs,snapshot,profile,norm):
    result={}
    year=snapshot["season"]
    for p in players:
        key=norm(p.get("name"))
        g=list(logs.get(key,[]))
        # Do not match ambiguous names or contradicted current team without a known trade.
        f=profile(p,{key:g},year)
        summary=p.get("stats_summary") or {}
        def aggregate(suffix):
            item=summary.get(f"{year}_{suffix}") or {}
            return {"fp":item.get("applied_avg"),**(item.get("avg") or {})}
        season=aggregate("total")
        recent=aggregate("last_15")
        f.update({"espn_season":season,"espn_last7":aggregate("last_7"),"espn_last15":recent,
                  "espn_last30":aggregate("last_30"),"espn_projected":aggregate("projected"),
                  "espn_status":p.get("injuryStatus"),"espn_recent_game_count":len(p.get("recent_games") or []),
                  "availability_status":p.get("availability_status"),"external_game_log_count":len(g),
                  "nba_log_count":sum(str(x.get("source","")).startswith("NBA") for x in g)})
        if g:
            if f["nba_log_count"]<len(g): f["source"]="NBA and/or ESPN public played-game logs + ESPN prior"
            f["identity_match"]={"method":"NBA unique normalized name; ESPN public ID plus exact name",
                "nba_player_id":g[0].get("nba_player_id"),"latest_nba_team":g[0].get("nba_team"),
                "espn_team":p.get("proTeam"),"team_mismatch":bool(g[0].get("nba_team") and p.get("proTeam") and g[0]["nba_team"]!=p["proTeam"])}
            f["logs"]=g
            f["log_sources"]=dict(Counter(x.get("source","unknown") for x in g))
            short=g[:5]; long=g[5:] or g
            def usage(rows): return avg([x["usage_estimate"] for x in rows if valid(x.get("usage_estimate"))])
            def starts(rows): return avg([float(x["started"]) for x in rows if isinstance(x.get("started"),bool)])
            def ts(rows):
                stats=[x.get("stats",{}) for x in rows]
                den=2*sum(x.get("FGA",0)+.44*x.get("FTA",0) for x in stats)
                return sum(x.get("PTS",0) for x in stats)/den if den else None
            mshort=avg([x["minutes"] for x in short]); mlong=avg([x["minutes"] for x in long])
            us=usage(short); ul=usage(long); ss=starts(short); sl=starts(long)
            recent_ts=ts(short); long_ts=ts(long)
            f["role_trends"]={"minutes_last5":mshort,"minutes_prior":mlong,
              "usage_last5_estimate":us,"usage_prior_estimate":ul,"start_rate_last5":ss,"start_rate_prior":sl,
              "true_shooting_last5":recent_ts,"true_shooting_prior":long_ts,
              "stocks_fp_last5":avg([x["stocks_fp"] for x in short]),
              "stocks_fp_prior":avg([x["stocks_fp"] for x in long]),"sample_games":len(g)}
            f["role_trends"]["minutes_delta"]=mshort-mlong
            f["role_trends"]["usage_delta"]=us-ul if us is not None and ul is not None else None
            f["role_trends"]["shooting_regression_flag"]=bool(recent_ts is not None and long_ts is not None and recent_ts-long_ts>.08)
            f["role_trends"]["stocks_regression_flag"]=f["role_trends"]["stocks_fp_last5"]-f["role_trends"]["stocks_fp_prior"]>=4
            if f["mean"] is not None:
                # A cautious shooting regression adjustment; minutes/rate already estimated by the base model.
                shooting_penalty=min(4,(recent_ts-long_ts)*20) if f["role_trends"]["shooting_regression_flag"] else 0
                # Usage trend is a small, sample-shrunk adjustment, not a full independent prediction.
                usage_change=max(-2,min(2,.2*(us-ul))) if us is not None and ul is not None and len(g)>=10 else 0
                f["mean"]=round(max(0,f["mean"]-shooting_penalty+usage_change),2)
                f["role_trends"]["forecast_adjustment_fp"]=round(usage_change-shooting_penalty,2)
        else:
            def ts_agg(x):
                if all(valid(x.get(k)) for k in ("PTS","FGA","FTA")):
                    denom=2*(x["FGA"]+.44*x["FTA"])
                    return x["PTS"]/denom if denom>0 else None
                return None
            def stocks(x):
                return 4*(x["STL"]+x["BLK"]) if valid(x.get("STL")) and valid(x.get("BLK")) else None
            r7=f["espn_last7"]
            st,rt=ts_agg(season),ts_agg(r7)
            ss,rs=stocks(season),stocks(r7)
            f["role_trends"]={"sample_games":0,"source":"ESPN aggregates only","recent_aggregate_games":r7.get("GP"),
               "minutes_delta":r7["MIN"]-season["MIN"] if valid(r7.get("MIN")) and valid(season.get("MIN")) else None,
               "true_shooting_last7":rt,"true_shooting_season":st,"stocks_fp_last7":rs,"stocks_fp_season":ss,
               "shooting_regression_flag":bool(rt is not None and st is not None and rt-st>.08),
               "stocks_regression_flag":bool(rs is not None and ss is not None and rs-ss>=4)}
            # Retain usable ESPN actual logs for error scoring but do not label them independent NBA logs.
            f["logs"]=[{"date":x["date"],"fp":x["fantasy_points"],"minutes":(x.get("stats") or {}).get("MIN"),
                        "source":"ESPN"} for x in (p.get("recent_games") or []) if x.get("date") and valid(x.get("fantasy_points"))]
        f["availability_assumption"]={"ACTIVE":1,"DTD":.65,"DAY_TO_DAY":.65,"QUESTIONABLE":.5,"PROBABLE":.9}.get(p.get("injuryStatus"),0)
        result[p["playerId"]]=f
    return result

def extend_result(s,a,teams,raw,profiles,week,nextweek,plans,assignment,best,simulate):
    stamp=datetime.fromisoformat(s["exported_at"])
    a["export_run_id"]=s.get("export_run_id",stamp.strftime("%Y%m%d_%H%M%S"))
    a["data_quality"]={**a["coverage"],"nba_data":a["nba_data"],"espn_scan":s.get("free_agent_scan_coverage"),
       "injury_status_counts":dict(Counter(p.get("injuryStatus") for p in list(raw.values())+[p for t in teams for p in t["roster"]])),
       "coverage_warning":"Dates covered by the last game do not establish a complete NBA calendar; verify flex games and missing schedules."}
    a["optimized_lineups"]={}
    for t in teams:
        rows={}
        for day in week+nextweek:
            r=best(assignment(t["roster"],day,profiles))
            scheduled=sum(p.get("lineupSlot")!="IR" and p.get("injuryStatus") in ("ACTIVE","DTD","DAY_TO_DAY","QUESTIONABLE","PROBABLE")
                           and any(g.get("local_day")==day for g in p.get("upcoming_games",[])) for p in t["roster"])
            rows[day]={**r,"eligible_scheduled":scheduled,"benched_or_unassigned":max(0,scheduled-r["starts"]),"empty_slots":10-r["starts"]}
        a["optimized_lineups"][t["team_name"]]=rows
    a["matchup_projections"]=a["matchup"]
    a["player_projections"]={str(k):{x:y for x,y in v.items() if x!="logs"} for k,v in profiles.items()}
    # Screen all obtainable players, even if the independent feed fails.
    # Aggregate signals never become fabricated game logs.
    fallback=[]
    for p in raw.values():
        f=profiles[p["playerId"]]; recent=f["espn_last7"]; season=f["espn_season"]
        if f["external_game_log_count"]>=5 or not valid(recent.get("GP")) or recent["GP"]<2: continue
        if not valid(recent.get("fp")) or not valid(season.get("fp")) or recent["fp"]<=season["fp"]: continue
        if p.get("injuryStatus") not in ("ACTIVE","DTD","DAY_TO_DAY","QUESTIONABLE","PROBABLE"): continue
        fallback.append({"id":p["playerId"],"name":p["name"],"status":p.get("availability_status"),
                         "injury":p.get("injuryStatus"),"source":"ESPN aggregate watch; no independent log confirmation",
                         "last7":recent,"season":season,"improvement":round(recent["fp"]-season["fp"],2),
                         "mean":f["mean"],"role_trends":f["role_trends"]})
    fallback.sort(key=lambda x:(x["improvement"],x["last7"]["fp"]),reverse=True)
    a["breakout_candidates"]=a["top_breakouts"]+fallback[:25]
    a["data_quality"]["independent_log_coverage"]={
       "rostered":sum(profiles[p["playerId"]]["nba_log_count"]>0 for t in teams for p in t["roster"]),
       "rostered_unique":len({p["playerId"] for t in teams for p in t["roster"]}),
       "unrostered":sum(profiles[pid]["nba_log_count"]>0 for pid in raw),
       "unrostered_played_this_season":sum((profiles[pid]["espn_season"].get("GP") or 0)>0 for pid in raw),
       "unrostered_played_with_logs":sum((profiles[pid]["espn_season"].get("GP") or 0)>0 and profiles[pid]["nba_log_count"]>0 for pid in raw),
       "independent_game_rows":sum(f["nba_log_count"] for f in profiles.values()),
       "all_external_game_rows":sum(f["external_game_log_count"] for f in profiles.values()),
       "all_external_matched_players":sum(f["external_game_log_count"]>0 for f in profiles.values())}
    a["data_quality"]["waiver_and_injury_watch_only"]=True
    a["waiver_candidates"]=[{"name":p["name"],"id":p["playerId"],"injury":p.get("injuryStatus"),
        "profile":a["player_projections"][str(p["playerId"])],"earliest_claim":"unknown_verify_ESPN"} for p in sorted(raw.values(),
        key=lambda p:profiles[p["playerId"]]["mean"] if profiles[p["playerId"]]["mean"] is not None else -1,reverse=True)
        if p.get("availability_status")=="WAIVERS"]
    a["multi_day_streaming_plans"]=plans
    a["playoff_qualification"]=a.get("season_qualification",{"status":"unavailable"})
    a["forecast_accuracy"]={"status":"awaiting_archive_evaluation"}
    a.setdefault("walk_forward_backtest",{"status":"unavailable"})
    a["model_assumptions"]={"availability":"Snapshot statuses; unknown, OUT and IR excluded. No future return assumed.",
       "simulation":"Independent normal per-game outcomes, fixed lineups and status-based availability. Conditional only.",
       "streaming":"One-slot bounded beam alternatives; actual future availability, locks and remaining adds need checking; no claims.",
       "usage":"Estimated from team/player FGA, FTA, turnovers and minutes, not official tracking usage.",
       "qualification":"Historical team strength, current simulation where available; tiebreak approximation explicitly labeled.",
       "safety":"No transactions or credentials; protected core omitted from streaming drops."}
    # Simulate each one-slot sequence and evaluate subsequent-week cost relative to holding.
    own=next(t for t in teams if t["team_name"]==s["team_name_target"])
    match=a["matchup"]
    # Every obtainable player gets a model comparison against each legal, unprotected
    # replacement slot. Injured players and unknown clearance remain watch-only.
    from fantasy_analytics import count_centers,available,norm,insertion_cache,add_to_dp
    protected={"tyresehaliburton","evanmobley","cameronboozer","cadecunningham","jamalmurray","jaylenbrown"}
    replaceable=[p for p in own["roster"] if available(p) and norm(p["name"]) not in protected
                 and profiles[p["playerId"]]["mean"] is not None and profiles[p["playerId"]]["mean"]<35]
    base_by_day={d:best(assignment(own["roster"],d,profiles)) for d in week+nextweek}
    watch=[]
    all_comparisons=0; missing_profiles=0
    for drop in replaceable:
        rest=[p for p in own["roster"] if p["playerId"]!=drop["playerId"]]
        caches={d:insertion_cache(assignment(rest,d,profiles)) for d in week+nextweek}
        for p in raw.values():
            if p.get("availability_status") not in ("FREEAGENT","WAIVERS") or count_centers(rest+[p])>4: continue
            f=profiles[p["playerId"]]
            if f["mean"] is None: missing_profiles+=1;continue
            all_comparisons+=1
            if p.get("availability_status")=="FREEAGENT" and available(p): continue
            waiver=p.get("availability_status")=="WAIVERS"
            # Waiver clearance unknown: hypothetical next day only, not a real available start.
            eligible_days=(week[1:]+nextweek) if waiver and week else week+nextweek
            values={d:add_to_dp(caches[d],p,d,profiles) if d in eligible_days else base_by_day[d] for d in week+nextweek}
            watch.append({"drop":drop["name"],"add":p["name"],"drop_id":drop["playerId"],"add_id":p["playerId"],
                          "status":p.get("availability_status"),"injury":p.get("injuryStatus"),
                          "add_projected_fp":f["mean"],"drop_projected_fp":profiles[drop["playerId"]]["mean"],
                          "if_current_status_persists_net_points":round(sum(values[d]["points"]-base_by_day[d]["points"] for d in week),2),
                          "next_week_covered_net_points":round(sum(values[d]["points"]-base_by_day[d]["points"] for d in nextweek),2),
                          "conditional_clearance":"next-day assumption, verify ESPN" if waiver else "not currently healthy/verified",
                          "watch_only":True})
    watch.sort(key=lambda x:(x["add_projected_fp"]-x["drop_projected_fp"],x["if_current_status_persists_net_points"]),reverse=True)
    a["conditional_waiver_injury_upgrades"]=watch[:40]
    a["data_quality"]["legal_model_comparisons"]=all_comparisons
    a["data_quality"]["comparisons_missing_projection"]=missing_profiles
    a["data_quality"]["protected_drop_policy"]="Core assets and current OUT/IR protected; sub-35-FP eligible slots compared."
    a["top_model_upgrades"]=[{**m,"watch_only":False,"status":"FREEAGENT"} for m in a["top_model_upgrades"]]+watch[:20]
    a["top_model_upgrades"].sort(key=lambda x:x["add_projected_fp"]-x["drop_projected_fp"],reverse=True)
    a["top_model_upgrades"]=a["top_model_upgrades"][:40]
    for plan in plans:
        roster=list(own["roster"]); daily=[]
        for day in week:
            for move in plan["moves"]:
                if move["day"]==day:
                    roster=[p for p in roster if p["name"]!=move["drop"]]
                    candidates=[p for p in raw.values() if p["name"]==move["add"]]
                    if len(candidates)==1: roster.append(candidates[0])
            daily.append(best(assignment(roster,day,profiles)))
        plan["next_week_covered_net_points"]=round(sum(best(assignment(roster,d,profiles))["points"]-best(assignment(own["roster"],d,profiles))["points"] for d in nextweek),2)
        plan["conditional_simulation"]=simulate(daily,match["opponent_days"],profiles,match["score"]) if match.get("score") and a["coverage"]["week_complete_by_last_date"] and week and week[0]==stamp.date().isoformat() else None
        plan["waiver_exposure"]="Every dropped player may be claimed by another manager."
    # Include next opponent, without guessing from standings.
    own_id=own.get("team_id"); lookup={t.get("team_id"):t["team_name"] for t in teams}
    next_period=(s.get("matchup_period_id") or 0)+1
    for m in s.get("season_matchups",[]):
        if m.get("period")!=next_period: continue
        h=(m.get("home") or {}).get("team_id"); v=(m.get("away") or {}).get("team_id")
        if own_id in (h,v):
            other=v if h==own_id else h
            a["next_matchup"]={"period":next_period,"opponent":lookup.get(other),"bye":other not in lookup}
            break

def write_compact(data,path):
    a=data["analytics"]
    omit={"player_profiles","player_projections"}
    compact={k:v for k,v in a.items() if k not in omit}
    compact["projection_count"]=len(a.get("player_projections",{}))
    compact["exported_at"]=data["exported_at"]
    compact["team_name_target"]=data["team_name_target"]
    compact["scoring"]=data.get("scoring")
    compact["league_settings"]=data.get("league_settings")
    compact["standings"]=[{k:v for k,v in t.items() if k!="roster"} for t in data.get("teams",[])]
    compact["recent_league_transactions"]=data.get("recent_league_transactions")
    path=Path(path); temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(compact,ensure_ascii=False,allow_nan=False,indent=2),encoding="utf-8")
    temp.replace(path)
