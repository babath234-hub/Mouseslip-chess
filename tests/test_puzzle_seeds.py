"""Validate the seeded standard-chess puzzle against python-chess."""
from pathlib import Path
import json
import re

import chess


sql = Path("migrations/mega_update.sql").read_text(encoding="utf-8")
marker = "    'normal_chess',\n    'Win the Queen'"
start = sql.index(marker)
end = sql.index("where not exists", start)
block = sql[start:end]
json_values = re.findall(r"'(\[\s*.*?\])'::jsonb", block, flags=re.DOTALL)
if len(json_values) != 2:
    raise SystemExit("Could not find the seeded normal-chess board and solution.")

position = json.loads(json_values[0])
solution = json.loads(json_values[1])
board = chess.Board(None)
for row in range(8):
    for col in range(8):
        symbol = position[row][col]
        if symbol != ".":
            board.set_piece_at(chess.square(col, 7 - row), chess.Piece.from_symbol(symbol))
board.turn = chess.WHITE
board.castling_rights = 0
if not board.is_valid():
    raise SystemExit("The seeded normal-chess starting position is invalid.")

def is_eligible_slip(board, intended, actual):
    piece = board.piece_at(actual.from_square)
    start_row = 7 - chess.square_rank(actual.from_square)
    intended_row = 7 - chess.square_rank(intended.to_square)
    intended_col = chess.square_file(intended.to_square)
    destinations = [
        move.to_square for move in board.legal_moves
        if move.from_square == actual.from_square
    ]
    if piece.piece_type == chess.KNIGHT:
        direction = (intended_row > start_row) - (intended_row < start_row)
        alternatives = [
            square for square in destinations
            if square != intended.to_square
            and ((7 - chess.square_rank(square) > start_row)
                 - (7 - chess.square_rank(square) < start_row)) == direction
        ]
    else:
        alternatives = [
            square for square in destinations
            if square != intended.to_square
            and abs((7 - chess.square_rank(square)) - intended_row) <= 1
            and abs(chess.square_file(square) - intended_col) <= 1
        ]
    return actual.to_square in alternatives if alternatives else actual.to_square == intended.to_square

for index, step in enumerate(solution, start=1):
    intended = chess.Move.from_uci(step["intended"]["from"] + step["intended"]["to"])
    actual = chess.Move.from_uci(step["actual"]["from"] + step["actual"]["to"])
    if intended not in board.legal_moves or actual not in board.legal_moves:
        raise SystemExit(f"Puzzle player move {index} is illegal.")
    if not is_eligible_slip(board, intended, actual):
        raise SystemExit(f"Puzzle player move {index} is not an eligible Mouseslip outcome.")
    board.push(actual)
    reply = step.get("opponent_reply")
    if reply:
        opponent = chess.Move.from_uci(reply["from"] + reply["to"])
        if opponent not in board.legal_moves:
            raise SystemExit(f"Puzzle opponent reply after move {index} is illegal.")
        board.push(opponent)

print("Seeded normal-chess puzzle position, intended moves, mouseslips and opponent reply are valid.")
