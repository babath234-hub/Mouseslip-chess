"""Static regression checks for the browser-side two-brain bot."""
from pathlib import Path

html = Path("templates/index.html").read_text(encoding="utf-8")
review_engine = Path("static/js/mouseslip-review-engine.js").read_text(encoding="utf-8")

required = [
    "async function requestStockfishEvaluation(fen,depth,elo=null)",
    "function simulateSlipPosition(move,destination)",
    "async function chooseBotSlipDestination(move,alternatives)",
    "lowerValueAttackers",
    "if(level<=1)",
    "if(level===2)",
    "const depth=level===3?6:(level===4?10:(level===5?12:14));",
    "setoption name UCI_LimitStrength value false",
    "setoption name Skill Level value 20",
    "if(elo)worker.postMessage(\"setoption name UCI_Elo value \"+elo)",
    "level===3?2000:null",
    "const alternatives=eligibleSlipDestinations(move.from,move.to,destinations);",
    "await chooseBotSlipDestination(move,alternatives)",
    "async function viewBotReplay(resultId)",
    "currentGameStartingPosition=copyBoard(board)",
    "starting_position:currentGameStartingPosition",
    "fen_board:copyBoard(board)",
    "bot_recent_games",
    "function mouseslipRankTitle(rating)",
    'id="botDifficulty" type="range" min="1" max="4"',
    'if(!forSurvival)botDifficulty=Number(document.getElementById("botDifficulty").value)',
]
missing = [item for item in required if item not in html]
if missing:
    raise SystemExit("Missing bot second-brain behaviour: " + ", ".join(missing))

review_requirements = [
    "function mouseslipVariantEvaluation(position,sideToMove)",
    "mouseslipVariantEvaluation(position,side)/100",
    "Mouseslip one-ply estimate",
]
missing_review = [item for item in review_requirements if item not in review_engine]
if missing_review:
    raise SystemExit("Missing separated review-engine behaviour: " + ", ".join(missing_review))

if "botSlipChance" in html:
    raise SystemExit("Bot still has a chance to skip an eligible Mouseslip.")
if 'id="lastGameResult"' in html or "Previous game:" in html:
    raise SystemExit("The Previous Game result panel was not fully removed.")
if "restoreLastGameResult" in html or "showLastGameResult" in html:
    raise SystemExit("A removed Previous Game UI function is still referenced.")

start = html.index("function startBotGame(")
start_block = html[start:html.index("// CHESS RULE HELPERS", start)]
if 'lastGameResultText=""' not in start_block or 'getElementById("gameStatus")' not in start_block:
    raise SystemExit("Starting a bot game does not clear the previous result/status.")

print("Bot second-brain tiers, guaranteed eligible slips and result-panel removal verified.")


# Detailed move-history eligibility must be recorded by both local and online games.
app = Path("app.py").read_text(encoding="utf-8")
history_requirements = [
    '"destination_eligibility": destination_eligibility',
    '"status": status',
    '"reason": reason',
    'excluded_destinations.append',
]
for item in history_requirements:
    if item not in app:
        raise SystemExit("Server move history is missing eligibility detail: " + item)

ui_requirements = [
    "destination_eligibility:destinationEligibility",
    'Every legal destination considered:',
    'Eligible alternative',
    'Excluded',
    'Intended',
]
for item in ui_requirements:
    if item not in html:
        raise SystemExit("Move history UI is missing eligibility detail: " + item)

print("Detailed intended, eligible and excluded destination explanations verified.")

# The four follow-up feature areas must remain present in the branch:
# piece/board themes, Academy interactive rules, local explanations and
# detailed eligible/excluded destination history.
feature_requirements = [
    'function neoPieceSvg(piece)',
    'function applyBoardTheme()',
    'value="marble"',
    'value="modern"',
    'value="mono"',
    'id="academyScreen"',
    'function checkAcademyExample(kind,answer)',
    'function checkAcademyAdvancedExample(kind,answer)',
    'academyPawnAnswer',
    'academyCaptureAnswer',
    'academyCastlingAnswer',
    'academyPromotionAnswer',
    'academyWinningAnswer',
    'academyProbabilityAnswer',
    'Every legal destination considered:',
    'destination_eligibility:destinationEligibility',
]
for item in feature_requirements:
    if item not in html:
        raise SystemExit("Follow-up feature is missing: " + item)

move_history_start = html.index("function renderMoveList()")
move_history_end = html.index("function addChatMessage(", move_history_start)
move_history = html[move_history_start:move_history_end]
for item in ['Eligible alternatives:', 'Every legal destination considered:', 'Excluded', 'Intended']:
    if item not in move_history:
        raise SystemExit("Move history does not display eligibility detail: " + item)

print("Board/piece themes, Academy lessons, local explanations and detailed move history verified.")


# Academy rule checks must cover the variant's special movement and win rules.
academy_requirements = [
    "function checkAcademyAdvancedExample(kind,answer)",
    "academyPawnAnswer",
    "academyCaptureAnswer",
    "academyCastlingAnswer",
    "academyPromotionAnswer",
    "academyWinningAnswer",
    "academyProbabilityAnswer",
    "A king that has moved cannot castle later.",
    "capture the king.",
]
for item in academy_requirements:
    if item not in html:
        raise SystemExit("Mouseslip Academy is missing an interactive rule check: " + item)

print("Mouseslip Academy interactive checks cover pawns, captures, castling, promotion, winning and probability.")


# Local moves must build their eligibility explanations from the pre-move
# position, including legal captures, and saved themes must load on login.
local_history_requirements = [
    "function buildLocalDestinationEligibility(",
    "const positionBeforeMove=copyBoard(board)",
    "buildLocalDestinationEligibility(",
    "destination_eligibility:destinationEligibility",
    "Eligible: the knight move continues in the permitted forward rank direction.",
    "This alternative is also a legal capture.",
    "async function loadCustomization()",
    "if(currentUser)await loadCustomization()",
    "document.querySelectorAll(\".square\").forEach(square=>",
]
for item in local_history_requirements:
    if item not in html:
        raise SystemExit("Local history/theme regression check missing: " + item)

print("Local pre-move eligibility, capture explanations and login-time theme loading verified.")


# Saved themes are restored after both automatic and manual sign-in, and replay
# boards use the selected board palette as well as the selected piece set.
theme_regression_requirements = [
    'await loadCustomization();socket.emit("register_presence")',
    'applyBoardTheme();\n}\nfunction replayFirst()',
    'function applyBoardTheme()',
    'function neoPieceSvg(piece)',
    'value="mono"',
    'value="modern"',
    'value="marble"',
]
for item in theme_regression_requirements:
    if item not in html:
        raise SystemExit("Theme regression check missing: " + item)

print("Saved theme restoration and replay board theme application verified.")


# Online eligibility records must explain capture candidates, including
# en-passant destinations, and keep a machine-readable capture flag.
server_capture_requirements = [
    "is_en_passant_destination = (",
    "is_capture_destination = (",
    '"capture": is_capture_destination',
    "This destination is also a legal capture.",
]
for item in server_capture_requirements:
    if item not in app:
        raise SystemExit("Server capture explanation missing: " + item)

if "It is a legal capture, but it is outside the Mouseslip eligibility rule." not in html:
    raise SystemExit("Local excluded capture explanation is missing.")

print("Local and online move histories explain capture eligibility, including en passant.")
