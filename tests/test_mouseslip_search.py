"""Regression checks for Mouseslip-aware bot search."""
from pathlib import Path

html = Path("templates/index.html").read_text(encoding="utf-8")
review_engine = Path("static/js/mouseslip-review-engine.js").read_text(encoding="utf-8")

def section(start, end):
    left = html.index(start)
    right = html.index(end, left)
    return html[left:right]

outcomes = section("function botMoveOutcomes(move){", "function withBotPosition(callback){")
assert "eligibleSlipDestinations(move.from,move.to,destinations)" in outcomes
assert "alternatives.length?alternatives:[move.to]" in outcomes
assert 'promotions=promotes?["r","b","n"]:["q"]' in outcomes

search = section("function scoreBotIntendedMove(move,depth){", "function boardToStockfishFEN(){")
assert "return total/outcomes.length" in search
assert "searchBotPosition(depth-1)" in search
assert "scoreBotIntendedMove(move,depth)" in search
assert "depthByLevel={1:0,2:1,3:1,4:2,5:2,6:2}" in search

restore = section("function withBotPosition(callback){", "function scoreBotIntendedMove(move,depth){")
for state in ("board:copyBoard(board)", "turn:currentTurn", "ep:localEnPassant",
              "rights:{...localCastlingRights}", "moveCount:gameMoves.length",
              "suppress:suppressMoveListRender", "suppressMoveListRender=true",
              "suppressMoveListRender=saved.suppress", "board=saved.board", "currentTurn=saved.turn",
              "gameMoves.length=saved.moveCount"):
    assert state in restore, f"Bot search must preserve game state: {state}"

analysis_start = review_engine.index("function mouseslipVariantEvaluation(position,sideToMove){")
analysis_end = review_engine.index("async function analyseReplay(){", analysis_start)
analysis = review_engine[analysis_start:analysis_end]
assert "scoreBotIntendedMove(move,0)" in analysis
assert ".slice(0,6)" in analysis
assert "scoreBotIntendedMove(candidate.move,2)" in analysis
assert 'const maximizing=sideToMove==="white"' in analysis

print("Bot search evaluates slip and promotion outcomes, restores live state, and replay analysis uses a bounded two-ply variant search.")
