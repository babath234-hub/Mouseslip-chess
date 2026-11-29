"""Validate every seeded standard-chess puzzle and its Mouseslip outcomes."""
from pathlib import Path
import json
import re

import chess


sql = Path("migrations/mega_update.sql").read_text(encoding="utf-8")


def square(square_name):
    return chess.parse_square(square_name)


def move_from_json(data):
    return chess.Move.from_uci(
        data["from"] + data["to"] + data.get("promotion", "")
    )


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
            target for target in destinations
            if target != intended.to_square
            and ((7 - chess.square_rank(target) > start_row)
                 - (7 - chess.square_rank(target) < start_row)) == direction
        ]
    else:
        alternatives = [
            target for target in destinations
            if target != intended.to_square
            and abs((7 - chess.square_rank(target)) - intended_row) <= 1
            and abs(chess.square_file(target) - intended_col) <= 1
        ]
    return actual.to_square in alternatives if alternatives else actual.to_square == intended.to_square


starts = [match.start() for match in re.finditer(
    r"insert into public\\.mouseslip_puzzles", sql, flags=re.IGNORECASE
)]
validated = 0
for block_index, start in enumerate(starts):
    end = starts[block_index + 1] if block_index + 1 < len(starts) else len(sql)
    block = sql[start:end]
    title_match = re.search(r"'normal_chess'\\s*,\\s*'([^']+)'", block)
    if not title_match:
        continue
    title = title_match.group(1)
    seed_block = block.split("where not exists", 1)[0]
    json_values = re.findall(r"'(\\[\\s*.*?\\])'::jsonb", seed_block, flags=re.DOTALL)
    if len(json_values) != 2:
        raise SystemExit(f"Could not parse the board and solution for {title!r}.")

    position, solution = (json.loads(value) for value in json_values)
    board = chess.Board(None)
    for row in range(8):
        for col in range(8):
            symbol = position[row][col]
            if symbol != ".":
                board.set_piece_at(
                    chess.square(col, 7 - row), chess.Piece.from_symbol(symbol)
                )
    board.turn = chess.WHITE
    board.castling_rights = 0
    if not board.is_valid():
        raise SystemExit(f"Starting position for {title!r} is invalid.")

    for index, step in enumerate(solution, start=1):
        intended = move_from_json(step["intended"])
        actual = move_from_json(step["actual"])
        if intended not in board.legal_moves or actual not in board.legal_moves:
            raise SystemExit(f"Player move {index} in {title!r} is illegal.")
        if not is_eligible_slip(board, intended, actual):
            raise SystemExit(f"Player move {index} in {title!r} is not an eligible Mouseslip.")
        board.push(actual)
        reply = step.get("opponent_reply")
        if reply:
            opponent = move_from_json(reply)
            if opponent not in board.legal_moves:
                raise SystemExit(f"Opponent reply after move {index} in {title!r} is illegal.")
            board.push(opponent)
    validated += 1

if validated < 4:
    raise SystemExit(f"Expected at least four seeded normal-chess puzzles; validated {validated}.")

print(f"Validated {validated} seeded normal-chess puzzles, their intended moves, eligible slips and replies.")
