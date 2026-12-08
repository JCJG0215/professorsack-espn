"""Real snapshot integration validation; print counts, never raw roster/history."""
import json
from pathlib import Path
root=Path("prepared")
s=json.loads((root/"professorsack_latest.json").read_text(encoding="utf-8"))
a=s["analytics"]
c=json.loads((root/"professorsack_analytics_latest.json").read_text(encoding="utf-8"))
assert a["exported_at"]==s["exported_at"]==c["exported_at"]
assert a["export_run_id"]==s["export_run_id"]==c["export_run_id"]
r=(root/"professorsack_breakout_latest.txt").read_text(encoding="utf-8")
assert "EXPORT_RUN_ID: "+s["export_run_id"] in r
required={"data_quality","player_projections","breakout_candidates","waiver_candidates","optimized_lineups","matchup_projections","top_immediate_moves","top_model_upgrades","one_slot_streaming_plan","multi_day_streaming_plans","playoff_qualification","forecast_accuracy","walk_forward_backtest","model_assumptions"}
assert required<=a.keys(), sorted(required-a.keys())
assert len(a["optimized_lineups"])==len(s["teams"])
for team,days in a["optimized_lineups"].items():
    for d in days.values():
        assert d["starts"]<=10
        assert len({p["id"] for p in d["lineup"]})==d["starts"]
        assert abs(sum(p["fp"] for p in d["lineup"])-d["points"])<.11
print("Real ESPN integration validated:",len(s["teams"]),"teams;",len(a["player_projections"]),"unique profiles; NBA status:",a["nba_data"]["status"],"; NBA matched:",a["coverage"]["nba_log_matched"],"; forecast status:",a["forecast_accuracy"]["status"])
