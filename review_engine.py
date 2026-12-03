import math
import os
import chess
import chess.engine

STOCKFISH_PATH = os.environ.get("STOCKFISH_PATH", "stockfish")


def cp_to_win_percent(cp: int) -> float:
    cp = max(-10000, min(10000, cp))
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * cp)) - 1.0)


def move_accuracy(win_before: float, win_after: float) -> float:
    win_diff = max(0.0, win_before - win_after)
    raw = 103.1668 * math.exp(-0.04354 * win_diff) - 3.1669
    return round(max(0.0, min(100.0, raw)), 1)


def classify_move(win_before: float, win_after: float, is_best: bool) -> str:
    win_loss = win_before - win_after
    if is_best or win_loss <= 1.0:
        return "Best"
    if win_loss <= 3.0:
        return "Excellent"
    if win_loss <= 6.0:
        return "Good"
    if win_loss <= 12.0:
        return "Inaccuracy"
    if win_loss <= 22.0:
        if win_before >= 75.0 and win_after < 55.0:
            return "Missed Win"
        return "Mistake"
    return "Blunder"


def _safe_eval(engine: chess.engine.SimpleEngine, board: chess.Board, depth: int):
    # Mouseslip guard: if a king was captured, Stockfish cannot run UCI search
    if board.king(chess.WHITE) is None:
        return -10000, None
    if board.king(chess.BLACK) is None:
        return 10000, None

    if board.is_game_over():
        outcome = board.outcome()
        if outcome and outcome.winner == chess.WHITE:
            return 10000, None
        if outcome and outcome.winner == chess.BLACK:
            return -10000, None
        return 0, None

    info = engine.analyse(board, chess.engine.Limit(depth=depth))
    score = info["score"].white().score(mate_score=10000)
    pv = info.get("pv", [])
    best_move = pv[0].uci() if pv else None
    return score, best_move


def analyze_replay_fens(fen_list: list[str], depth: int = 14) -> dict:
    """Analyzes a sequence of FEN board states from a Mouseslip replay."""
    if len(fen_list) < 2:
        raise ValueError("Replay needs at least 2 board positions to review.")

    moves_report = []
    acc_scores = {"white": [], "black": []}
    counts = {
        "white": {"Best": 0, "Excellent": 0, "Good": 0, "Inaccuracy": 0, "Mistake": 0, "Missed Win": 0, "Blunder": 0},
        "black": {"Best": 0, "Excellent": 0, "Good": 0, "Inaccuracy": 0, "Mistake": 0, "Missed Win": 0, "Blunder": 0},
    }

    with chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH) as engine:
        board_before = chess.Board(fen_list[0])
        prev_cp, best_uci = _safe_eval(engine, board_before, depth)

        for ply in range(1, len(fen_list)):
            is_white = (ply % 2 == 1)
            side = "white" if is_white else "black"

            board_after = chess.Board(fen_list[ply])
            curr_cp, next_best_uci = _safe_eval(engine, board_after, depth)

            w_win_before = cp_to_win_percent(prev_cp)
            p_win_before = w_win_before if is_white else (100.0 - w_win_before)

            w_win_after = cp_to_win_percent(curr_cp)
            p_win_after = w_win_after if is_white else (100.0 - w_win_after)

            # Check if the resulting position matches Stockfish's top move
            is_best = False
            if best_uci:
                try:
                    test_board = board_before.copy()
                    test_board.push_uci(best_uci)
                    is_best = (test_board.board_fen() == board_after.board_fen())
                except ValueError:
                    is_best = False

            acc = move_accuracy(p_win_before, p_win_after)
            label = classify_move(p_win_before, p_win_after, is_best)

            acc_scores[side].append(acc)
            counts[side][label] += 1

            moves_report.append({
                "ply": ply,
                "side": side,
                "best_uci": best_uci,
                "eval_cp": curr_cp,
                "accuracy": acc,
                "classification": label,
            })

            board_before = board_after
            prev_cp = curr_cp
            best_uci = next_best_uci

    return {
        "white_accuracy": round(sum(acc_scores["white"]) / len(acc_scores["white"]), 1) if acc_scores["white"] else 0.0,
        "black_accuracy": round(sum(acc_scores["black"]) / len(acc_scores["black"]), 1) if acc_scores["black"] else 0.0,
        "counts": counts,
        "moves": moves_report,
    }
