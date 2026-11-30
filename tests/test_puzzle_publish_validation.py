"""Test server-side validation of standard-chess puzzle lines."""
import sys
from pathlib import Path

import chess

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mega_features import validate_normal_chess_solution


def board_grid(fen):
    board = chess.Board(fen)
    return [
        [
            board.piece_at(chess.square(col, 7 - row)).symbol()
            if board.piece_at(chess.square(col, 7 - row)) else "."
            for col in range(8)
        ]
        for row in range(8)
    ]


def test_accepts_legal_nearby_rook_slip():
    position = board_grid("4k3/8/8/8/8/8/8/4K2R w - - 0 1")
    solution = [{
        "intended": {"from": "h1", "to": "h2"},
        "actual": {"from": "h1", "to": "h3"},
    }]
    assert validate_normal_chess_solution(position, "white", {}, solution) is None


def test_rejects_legal_but_non_adjacent_rook_slip():
    position = board_grid("4k3/8/8/8/8/8/8/4K2R w - - 0 1")
    solution = [{
        "intended": {"from": "h1", "to": "h2"},
        "actual": {"from": "h1", "to": "h4"},
    }]
    error = validate_normal_chess_solution(position, "white", {}, solution)
    assert error and "eligible Mouseslip" in error


def test_rejects_illegal_intended_move():
    position = board_grid("4k3/8/8/8/8/8/8/4K2R w - - 0 1")
    solution = [{
        "intended": {"from": "h1", "to": "a8"},
        "actual": {"from": "h1", "to": "h3"},
    }]
    error = validate_normal_chess_solution(position, "white", {}, solution)
    assert error and "both be legal" in error


def test_rejects_illegal_opponent_reply():
    position = board_grid("4k3/8/8/8/8/8/8/4K2R w - - 0 1")
    solution = [{
        "intended": {"from": "h1", "to": "h2"},
        "actual": {"from": "h1", "to": "h3"},
        "opponent_reply": {"from": "e8", "to": "e1"},
    }]
    error = validate_normal_chess_solution(position, "white", {}, solution)
    assert error and "opponent reply is not legal" in error


if __name__ == "__main__":
    test_accepts_legal_nearby_rook_slip()
    test_rejects_legal_but_non_adjacent_rook_slip()
    test_rejects_illegal_intended_move()
    test_rejects_illegal_opponent_reply()
    print("Validated standard-chess puzzle publishing rules.")
