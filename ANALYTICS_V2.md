# Analytics v2 operational notes

The ESPN snapshot remains the source of truth for league availability, scoring, transactions and lineups. Optional NBA enrichment retrieves bulk game logs and official final CDN box scores, merging by NBA identity/game ID. The cache persists privately in the existing Google Drive folder, with incremental backfill (48 CDN games/run); missing starter and estimated usage fields remain null. Full-season coverage depends on provider responses. No paid APIs.

The compact report is professorsack_analytics_latest.json. It is generated alongside the full snapshot, and carries the identical run ID and exported_at. Forecast archives live privately under forecast_history and the NBA cache under nba_cache. Raw league exports, archives and credentials must never enter the public repository or public CI artifacts.

Daily primary and backup schedules are unchanged. Pushes on the analytics-reliability-v2 branch run offline tests and a read-only live integration, with no production Drive writes. Main scheduled/manual runs publish matched raw and compact reports and archive forecast history. An enrichment failure falls back to ESPN aggregates; an analytics failure is explicitly marked, rather than silently omitting analytics.

Model limitations: statuses may change, waiver clearance and acquisitions need ESPN UI confirmation, projected game output is conditional, usage is estimated, schedule gaps are unknown, beam search is bounded and one-slot (several alternative drop slots), playoff dates are inferred from final daily scoring period, and simulations are not calibrated probabilities. Independent injury/rotation/expert research remains a separate ChatGPT review responsibility. A new archive has no historical forecast accuracy until outcomes accumulate. 
