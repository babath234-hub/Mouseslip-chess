const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const reviewEngine = fs.readFileSync("static/js/mouseslip-review-engine.js", "utf8");
const start = reviewEngine.indexOf("function reviewCastlingRightsAt(");
const end = reviewEngine.indexOf("async function analyseReplay()", start);
assert.ok(start >= 0 && end > start, "Separate Game Review engine helper block must exist");

const standardBoard = Array.from({ length: 8 }, () => Array(8).fill("."));
standardBoard[0] = ["r", "n", "b", "q", "k", "b", "n", "r"];
standardBoard[1] = Array(8).fill("p");
standardBoard[6] = Array(8).fill("P");
standardBoard[7] = ["R", "N", "B", "Q", "K", "B", "N", "R"];

const context = {
  board: standardBoard.map(row => row.slice()),
  currentTurn: "white",
  localEnPassant: null,
  localCastlingRights: { whiteKing: true, whiteQueen: true, blackKing: true, blackQueen: true },
  lastMove: null,
  gameMoves: [],
  window: { lastIntendedSquare: null, lastSlipDetails: null },
  suppressMoveListRender: false,
  replayStates: [standardBoard.map(row => row.slice())],
  replayMoves: [],
  replayStartingSide: "white",
  replayBoardToAnalysisFen: (position, ply) => {
    const placement = position.map(row => {
      let out = "", empty = 0;
      for (const piece of row) {
        if (piece === ".") { empty++; continue; }
        if (empty) { out += empty; empty = 0; }
        out += piece;
      }
      if (empty) out += empty;
      return out;
    }).join("/");
    return placement + " " + (ply % 2 === 0 ? "w" : "b") + " - - 0 1";
  },
  standardBoard,
  kingDestinations: [],
  movesByColor: { white: [], black: [] },
  captureEvaluation: {},
  initialBoard: () => standardBoard.map(row => row.slice()),
  copyBoard: position => position.map(row => row.slice()),
  colorOf: piece => piece === "." ? null : (piece === piece.toUpperCase() ? "white" : "black"),
  getLegalMoves: (r, c) => {
    if (r === 0 && c === 4 && context.localCastlingRights.blackKing &&
        context.board[0][7] === "r" && context.board[0][5] === "." && context.board[0][6] === ".") return [[0, 6]];
    return context.kingDestinations;
  },
  allMovesFor: color => context.movesByColor[color] || [],
  mouseslipVariantEvaluation: (position, side) => context.captureEvaluation[position[4][3].toLowerCase()] ?? 0
};

vm.createContext(context);
vm.runInContext(reviewEngine.slice(start, end), context, { filename: "mouseslip-review-engine.js" });

function emptyPosition() {
  return Array.from({ length: 8 }, () => Array(8).fill("."));
}
function resetFacts() {
  context.movesByColor = { white: [], black: [] };
  context.kingDestinations = [];
  context.replayStates = [standardBoard.map(row => row.slice())];
  context.replayMoves = [];
}

{
  resetFacts();
  const position = emptyPosition();
  position[7][4] = "K";
  position[0][4] = "k";
  context.movesByColor.black = [{ to: [7, 4] }];
  context.movesByColor.white = [{ to: [0, 4] }];
  const facts = context.reviewPositionFacts(position, "white", 0);
  assert.equal(facts.ownKingInCheck, true, "enemy move onto our king square must be detected");
  assert.equal(facts.canCaptureKing, true, "a legal king capture must be detected");
}

{
  resetFacts();
  const position = emptyPosition();
  position[0][4] = "k";
  context.kingDestinations = [[0, 3], [0, 5]];
  context.movesByColor.white = [{ to: [0, 3] }, { to: [0, 5] }];
  const facts = context.reviewPositionFacts(position, "white", 0);
  assert.equal(facts.opponentKingTrapped, true, "a king with no safe escape squares is trapped");

  context.movesByColor.white = [{ to: [0, 3] }];
  const safeEscape = context.reviewPositionFacts(position, "white", 0);
  assert.equal(safeEscape.opponentKingTrapped, false, "one safe escape square means the king is not trapped");
}

{
  resetFacts();
  const position = standardBoard.map(row => row.slice());
  context.replayStates = [standardBoard.map(row => row.slice())];
  const initialRights = context.reviewCastlingRightsAt(0);
  assert.equal(initialRights.blackKing, true, "standard initial position should preserve black kingside castling");

  context.replayMoves = [{ piece: "k", color: "black", from: "e8", to: "f8" }];
  const afterKingMove = context.reviewCastlingRightsAt(1);
  assert.equal(afterKingMove.blackKing, false, "moving the king must revoke kingside castling");
  assert.equal(afterKingMove.blackQueen, false, "moving the king must revoke queenside castling");

  context.replayMoves = [{ piece: "R", color: "white", from: "a1", to: "a2" }];
  const afterRookMove = context.reviewCastlingRightsAt(1);
  assert.equal(afterRookMove.whiteQueen, false, "moving the a-file rook must revoke queenside castling");
  assert.equal(afterRookMove.whiteKing, true, "moving the a-file rook must preserve kingside castling");
}

{
  resetFacts();
  const position = emptyPosition();
  position[4][3] = "Q";
  position[5][2] = "p";
  position[6][4] = "b";
  context.movesByColor.black = [
    { from: [5, 2], to: [4, 3] },
    { from: [6, 4], to: [4, 3] }
  ];
  context.captureEvaluation = { p: 300, b: 100 };
  assert.equal(
    context.reviewWinningSacrifice(position, "white", "d4", 3, 0),
    false,
    "a sacrifice must not be Brilliant if the opponent has a strong capture that removes the advantage"
  );

  context.movesByColor.black = [{ from: [5, 2], to: [4, 3] }];
  context.captureEvaluation = { p: 300 };
  assert.equal(
    context.reviewWinningSacrifice(position, "white", "d4", 3, 0),
    true,
    "a sacrifice can qualify when its best available capture still leaves a clear advantage"
  );
}


{
  assert.equal(
    context.reviewClassifyEngineMove({ loss: 35, matchesEngineBest: true, isBook: false, isWinningSacrifice: true, isGreatCandidate: true }),
    "Blunder",
    "a large Stockfish evaluation loss must never be upgraded to Brilliant, Great or Best"
  );
  assert.equal(
    context.reviewClassifyEngineMove({ loss: 1, matchesEngineBest: false, isBook: false, isWinningSacrifice: false, isGreatCandidate: true }),
    "Excellent",
    "a move that is not Stockfish's top move must never be Great"
  );
  assert.equal(
    context.reviewClassifyEngineMove({ loss: 1, matchesEngineBest: true, isBook: false, isWinningSacrifice: false, isGreatCandidate: true }),
    "Great",
    "a qualified top-engine move may be Great"
  );
  assert.equal(
    context.reviewClassifyEngineMove({ loss: 1, matchesEngineBest: false, isBook: false, isWinningSacrifice: true, isGreatCandidate: false }),
    "Excellent",
    "a sacrifice that is not Stockfish's top move must not be Brilliant"
  );
  assert.equal(
    context.reviewClassifyEngineMove({ loss: 50, matchesEngineBest: false, isBook: true, isWinningSacrifice: false, isGreatCandidate: false }),
    "Book",
    "recognised opening-book positions take priority over engine grades"
  );
}


{
  const afterE4 = standardBoard.map(row => row.slice());
  afterE4[6][4] = ".";
  afterE4[4][4] = "P";
  const e4Key = context.reviewFenKey(afterE4, 1);
  const book = { positions: new Set([e4Key]) };
  assert.equal(
    context.reviewIsBookPosition(book, afterE4, 1),
    true,
    "the standard e4 opening position must be recognised as a Book position"
  );
  assert.equal(
    context.reviewIsBookPosition({ positions: new Set() }, afterE4, 1),
    false,
    "positions absent from the opening book must not be labelled Book"
  );
  assert.equal(
    context.reviewIsBookPosition({ positions: new Set(), placementPositions: new Set([e4Key.split(" ")[0]]) }, afterE4, 0),
    true,
    "the e4 book position must still be recognised if replay side-to-move metadata is wrong"
  );
}


{
  const afterE4 = standardBoard.map(row => row.slice());
  afterE4[6][4] = ".";
  afterE4[4][4] = "P";
  const placement = context.reviewFenKey(afterE4, 1).split(" ")[0];
  assert.equal(
    context.reviewIsBookPosition({ positions: new Set(), placementPositions: [placement] }, afterE4, 0),
    true,
    "opening-book placement fallback must also accept a plain JSON array"
  );
  assert.equal(
    context.reviewClassifyEngineMove({
      loss: 0, matchesEngineBest: true, isBook: context.reviewIsBookPosition(
        { positions: new Set(), placementPositions: new Set([placement]) }, afterE4, 0
      ), isWinningSacrifice: false, isGreatCandidate: true
    }),
    "Book",
    "the recognised e4 position must be Book, never Great, even when it also meets the Great heuristic"
  );
}
{
  const html = fs.readFileSync("templates/index.html", "utf8");
  assert.match(html, /mouseslip-review-engine\.js\?v=20261204-bookfix2/,
    "the review engine script URL must be versioned after the cache fix");
  assert.match(reviewEngine, /openings-review\.json\?v=20261204-bookfix2/,
    "the opening-book data URL must use the same updated asset version");
  assert.match(reviewEngine, /openings-review\.json\?v=20261204-bookfix2",\s*\{\s*cache:\s*"no-store"\s*\}/,
    "the opening-book fetch must bypass a stale browser cache");
}

console.log("Game Review rule tests passed.");
