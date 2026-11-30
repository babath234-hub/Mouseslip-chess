"""Prevent unverified browser-submitted bot results from affecting public rankings."""
from pathlib import Path

source = Path("mega_features.py").read_text(encoding="utf-8")
survival_start = source.index('@bp.get("/api/mega/survival/leaderboard")')
survival_end = source.index('@bp.get("/api/mega/leaderboard")', survival_start)
survival_route = source[survival_start:survival_end]
assert '"verified": False' in survival_route
assert '"records": []' in survival_route
assert 'mouseslip_bot_game_results' not in survival_route

leaderboard_start = survival_end
leaderboard_end = source.index('@bp.get("/api/mega/openings/progress")', leaderboard_start)
leaderboard_route = source[leaderboard_start:leaderboard_end]
assert 'mouseslip_bot_game_results' not in leaderboard_route
assert 'completed online matches only' in leaderboard_route
assert 'match_history' in leaderboard_route

html = Path("templates/index.html").read_text(encoding="utf-8")
assert 'if(data.verified===false)' in html
assert 'Survival records are unavailable until scores can be verified.' in html

print("Public competitive leaderboards exclude unverified bot results; survival standings remain unpublished until validation.")

# Personal Survival history is browser-reported, not server-verified.
assert '"survival_best_verified": False' in source

# Browser-reported Survival history must never be presented as a verified record.
assert html.count("Best reported Survival run") >= 2
assert '"survival_best_verified": False' in source
assert "Best Survival run" not in html


# Browser-reported Survival sessions must not inflate ordinary bot-game stats.
profile_start = source.index('@bp.get("/api/mega/profile/stats")') if '@bp.get("/api/mega/profile/stats")' in source else source.index('def create_mega_blueprint')
profile_section = source[profile_start:]
assert 'verified_bot_rows = [' in profile_section
assert 'if row.get("game_mode") != "survival"' in profile_section
assert 'verified_mode_results = [' in Path("app.py").read_text(encoding="utf-8")
assert 'if item.get("game_mode") != "survival"' in Path("app.py").read_text(encoding="utf-8")
assert 'stats["survival_best_verified"] = False' in Path("app.py").read_text(encoding="utf-8")

# Browser-submitted Survival results must be rejected, not stored as records.
save_route_start = source.index('@bp.post("/api/mega/bot-results")')
save_route_end = source.index('@bp.get("/api/mega/bot-results/<result_id>")', save_route_start)
save_route = source[save_route_start:save_route_end]
assert 'if mode == "survival":' in save_route
assert 'server-side verification is available' in save_route
assert '}), 409' in save_route
assert 'if(["bot","dailyChallenge"].includes(gameMode))' in html

# Survival submissions must be rejected before persistence or achievement updates.
save_route_start = source.index('@bp.post("/api/mega/bot-results")')
save_route_end = source.index('@bp.get("/api/mega/bot-results/<result_id>")', save_route_start)
save_route = source[save_route_start:save_route_end]
survival_guard_start = save_route.index('if mode == "survival":')
survival_guard_end = save_route.index('player_moves =', survival_guard_start)
survival_guard = save_route[survival_guard_start:survival_guard_end]
assert "return jsonify(" in survival_guard
assert "}), 409" in survival_guard
assert ".insert(" not in survival_guard
assert "check_player_achievements_fn" not in survival_guard
assert survival_guard_start < save_route.index('.insert({')
assert survival_guard_start < save_route.index('check_player_achievements_fn(')

# Recent bot-game history must also omit unverified Survival rows.
assert '"bot_recent_games": [' in source
recent_start = source.index('"bot_recent_games": [')
recent_end = source.index('"win_rates_by_bot_difficulty": [', recent_start)
recent_section = source[recent_start:recent_end]
assert 'for row in verified_bot_rows[:10]' in recent_section
assert 'for row in bot_result_rows[:10]' not in recent_section
