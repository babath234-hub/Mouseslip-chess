# Mouseslip Chess Mega Update — Setup Notes

The mega-update is staged on the `mega-update` branch and is not live until its pull request is merged.

## Database migration

Before deploying the branch:

1. Open the project's Supabase dashboard.
2. Open **SQL Editor** and create a new query.
3. Copy the complete contents of `migrations/mega_update.sql` into the editor.
4. Run the query once.
5. Confirm it completes successfully before merging/deploying the branch.

The migration is additive. It creates the new puzzle, bot-result, collection, analysis and progress tables; adds puzzle-run, custom-background and match-history starting-position columns; and grants the server-side `service_role` the required table permissions. It does not disable row-level security. Custom-position friend games retain their initial board and side to move for replay.

The Render service must continue to use the server-side Supabase secret/service-role key in its environment. Never put that key in browser JavaScript or share it in chat.

## Daily and normal puzzle publishing

The migration seeds one verified two-move daily Mouseslip puzzle for the day after the migration is run and a reusable two-move normal-chess tactics puzzle. If a daily puzzle is not scheduled for a date, the server generates one automatically from a deterministic 48-position rotation. The Mega Update Hub also includes an administrator-only puzzle publisher for scheduling hand-authored daily puzzles and adding normal-chess puzzles. The logged-in account must have `is_admin = true`.

- Daily Mouseslip puzzles use `daily_mouseslip` and a publication date. You can schedule future dates.
- Normal chess puzzles use `normal_chess`.
- Puzzle solutions contain 2–4 player moves. Each non-final player move needs an `opponent_reply`.
- Each step needs an `intended` move and the expected slipped `actual` move. Optional `acceptable_actual` can list more than one accepted slipped destination.
- The solution is kept on the server and is not returned by the puzzle-list API.
- Normal-chess puzzles are checked with `python-chess` standard legal-move rules; Mouseslip puzzles use the variant's own move rules.

Example solution structure (illustrative only; it is not a verified puzzle position):

```json
[
  {
    "intended": {"from": "e2", "to": "e4"},
    "actual": {"from": "e2", "to": "e3"},
    "opponent_reply": {"from": "e7", "to": "e5"}
  },
  {
    "intended": {"from": "g1", "to": "f3"},
    "actual": {"from": "g1", "to": "h3"}
  }
]
```

The server validates legal moves and eligible mouseslip destinations. Incorrect intended moves or incorrect eligible slips cost one life and reset the current puzzle to its original position. Remaining lives carry between puzzles in the daily run.

## Current scope and verification

The branch includes the new hub, puzzle progression and publishing API, Survival Mode, Training Mode, opening lessons/progress, playable custom-game presets, custom-position private friend lobbies, public collections, expanded profile statistics, bot difficulty levels, daily/weekly/all-time leaderboards, mobile layout improvements, and replay-analysis enhancements.

Stockfish analysis remains a standard-chess baseline with intended-position comparisons; it is not a fully variant-aware Mouseslip engine. Survival results are client-reported personal records, not cheat-proof competitive ratings.

GitHub Actions checks compile the Python modules and check HTML/inline JavaScript syntax. Those checks do not replace browser testing, Supabase migration execution, or an end-to-end online game test.
