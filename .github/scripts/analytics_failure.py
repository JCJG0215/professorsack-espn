"""Keep valid raw export, attach an explicit failure status and compact report."""
import json
from pathlib import Path
p=Path("prepared/professorsack_latest.json")
s=json.loads(p.read_text(encoding="utf-8"))
a={"version":"2.0","status":"unavailable","exported_at":s["exported_at"],
   "export_run_id":s["export_run_id"],"data_quality":{"status":"analytics_failed","reason":"Both live and offline analytics failed; raw ESPN snapshot remains valid."}}
s["analytics"]=a
p.write_text(json.dumps(s,ensure_ascii=False,indent=2),encoding="utf-8")
Path("prepared/professorsack_analytics_latest.json").write_text(json.dumps(a,indent=2),encoding="utf-8")
