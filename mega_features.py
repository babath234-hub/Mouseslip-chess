"""Additive API routes for the Mouseslip Chess mega-update.

These routes use the existing Flask server-side Supabase client. The companion
SQL migration creates the tables. No public/anonymous write endpoints are added.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from flask import Blueprint, jsonify, request
import chess


def validate_normal_chess_solution(starting_position, side_to_move, castling_rights, solution):
    """Return an error for an invalid standard-chess puzzle line, else None."""
    try:
        board = chess.Board(None)
        for row in range(8):
            for col in range(8):
                symbol = starting_position[row][col]
                if symbol != ".":
                    board.set_piece_at(
                        chess.square(col, 7 - row), chess.Piece.from_symbol(symbol)
                    )
        board.turn = side_to_move == "white"
        rights = castling_rights or {}
        board.castling_rights = 0
        if rights.get("white_kingside"):
            board.castling_rights |= chess.BB_H1
        if rights.get("white_queenside"):
            board.castling_rights |= chess.BB_A1
        if rights.get("black_kingside"):
            board.castling_rights |= chess.BB_H8
        if rights.get("black_queenside"):
            board.castling_rights |= chess.BB_A8
        if not board.is_valid():
            return "Starting position is not valid under standard chess rules."

        for index, step in enumerate(solution, start=1):
            intended_data = step.get("intended", {})
            actual_data = step.get("actual", {})
            intended_uci = (
                str(intended_data.get("from", "")).lower()
                + str(intended_data.get("to", "")).lower()
                + str(intended_data.get("promotion", "")).lower()
            )
            actual_uci = (
                str(actual_data.get("from", "")).lower()
                + str(actual_data.get("to", "")).lower()
                + str(actual_data.get("promotion", "")).lower()
            )
            intended = chess.Move.from_uci(intended_uci)
            actual = chess.Move.from_uci(actual_uci)
            if intended.from_square != actual.from_square:
                return f"Puzzle step {index}: intended and slipped moves must use the same piece."
            legal_moves = list(board.legal_moves)
            if intended not in legal_moves or actual not in legal_moves:
                return f"Puzzle step {index}: intended and actual moves must both be legal."
            piece = board.piece_at(actual.from_square)
            start_row = 7 - chess.square_rank(actual.from_square)
            intended_row = 7 - chess.square_rank(intended.to_square)
            intended_col = chess.square_file(intended.to_square)
            if piece.piece_type == chess.KNIGHT:
                direction = (intended_row > start_row) - (intended_row < start_row)
                alternatives = [
                    move.to_square for move in legal_moves
                    if move.from_square == actual.from_square
                    and move.to_square != intended.to_square
                    and ((7 - chess.square_rank(move.to_square) > start_row)
                         - (7 - chess.square_rank(move.to_square) < start_row)) == direction
                ]
            else:
                alternatives = [
                    move.to_square for move in legal_moves
                    if move.from_square == actual.from_square
                    and move.to_square != intended.to_square
                    and abs((7 - chess.square_rank(move.to_square)) - intended_row) <= 1
                    and abs(chess.square_file(move.to_square) - intended_col) <= 1
                ]
            if alternatives and actual.to_square not in alternatives:
                return f"Puzzle step {index}: actual move is not an eligible Mouseslip destination."
            if not alternatives and actual.to_square != intended.to_square:
                return f"Puzzle step {index}: no eligible Mouseslip exists for this move."

            board.push(actual)
            reply_data = step.get("opponent_reply") or step.get("reply")
            if reply_data:
                reply_uci = (
                    str(reply_data.get("from", "")).lower()
                    + str(reply_data.get("to", "")).lower()
                    + str(reply_data.get("promotion", "")).lower()
                )
                reply = chess.Move.from_uci(reply_uci)
                if reply not in board.legal_moves:
                    return f"Puzzle step {index}: opponent reply is not legal."
                board.push(reply)
        return None
    except (ValueError, KeyError, TypeError, AttributeError, chess.InvalidMoveError):
        return "Puzzle solution contains an invalid chess move."


def create_mega_blueprint(supabase, require_player, current_player, pseudo_moves_fn, apply_move_fn, update_castling_rights_fn, piece_color_fn, check_player_achievements_fn):
    bp = Blueprint("mega_features", __name__)
    riyadh = ZoneInfo("Asia/Riyadh")

    def player_or_error():
        player, error = require_player()
        return player, error

    def db_error(action):
        import logging
        logging.exception("Mega-update database error: %s", action)
        return jsonify({"error": "Database error. Check the Render logs."}), 500

    def normalise_move(move):
        if not isinstance(move, dict):
            return {}
        result = {
            "from": str(move.get("from", "")).lower(),
            "to": str(move.get("to", "")).lower()
        }
        if move.get("promotion"):
            result["promotion"] = str(move["promotion"]).lower()
        return result

    def move_matches(expected, actual):
        return normalise_move(expected) == normalise_move(actual)

    def generated_daily_puzzle(day_text):
        """Build a deterministic daily king-capture puzzle from 48 board variants.

        The rook's first intended move has exactly one eligible slip. The
        opponent king then steps into the rook's rank; the final intended
        move has one or two eligible slips, only one of which captures it.
        """
        transforms = (
            lambda r, c: (r, c),
            lambda r, c: (r, 7 - c),
            lambda r, c: (7 - r, c),
            lambda r, c: (7 - r, 7 - c),
            lambda r, c: (c, r),
            lambda r, c: (7 - c, 7 - r),
            lambda r, c: (c, 7 - r),
            lambda r, c: (7 - c, r),
        )
        day_number = datetime.fromisoformat(day_text).date().toordinal()
        black_file = 2 + (day_number % 6)  # c-file through h-file
        transform = transforms[(day_number // 6) % len(transforms)]
        board = [["." for _ in range(8)] for _ in range(8)]
        board[0][black_file] = "k"
        board[7][0] = "R"
        board[7][4] = "K"
        transformed = [["." for _ in range(8)] for _ in range(8)]
        for row in range(8):
            for col in range(8):
                nr, nc = transform(row, col)
                transformed[nr][nc] = board[row][col]

        def square_coords(square):
            return 8 - int(square[1]), ord(square[0]) - ord("a")

        def transformed_move(start, end):
            sr, sc = transform(*square_coords(start))
            er, ec = transform(*square_coords(end))
            return {
                "from": chr(ord("a") + sc) + str(8 - sr),
                "to": chr(ord("a") + ec) + str(8 - er)
            }

        king_file = chr(ord("a") + black_file)
        intended_file = chr(ord("a") + black_file - 1)
        solution = [
            {
                "intended": transformed_move("a1", "a8"),
                "actual": transformed_move("a1", "a7"),
                "opponent_reply": transformed_move(king_file + "8", king_file + "7")
            },
            {
                "intended": transformed_move("a7", intended_file + "7"),
                "actual": transformed_move("a7", king_file + "7")
            }
        ]
        return {
            "puzzle_type": "daily_mouseslip",
            "title": "Daily Mouseslip Puzzle",
            "description": "Find the two-move king-capture sequence. The first move has one eligible slip; on the final move, only the slip onto the king captures it.",
            "starting_position": transformed,
            "side_to_move": "white",
            "castling_rights": {},
            "solution": solution,
            "solution_plies": 3,
            "difficulty": 2,
            "published_date": day_text,
            "is_active": True
        }

    @bp.get("/api/mega/puzzles")
    def get_puzzles():
        try:
            player, error = player_or_error()
            if error:
                return error
            today = datetime.now(riyadh).date().isoformat()
            puzzle_table = supabase.table("mouseslip_puzzles")
            daily = (
                puzzle_table.select(
                    "id,puzzle_type,title,description,starting_position,side_to_move,castling_rights,solution_plies,difficulty,published_date"
                )
                .eq("is_active", True).eq("published_date", today)
                .eq("puzzle_type", "daily_mouseslip").limit(1).execute()
            )
            if not daily.data:
                # Guarantee a daily puzzle even before an administrator has
                # begun publishing a hand-authored daily puzzle schedule.
                puzzle_table.upsert(
                    generated_daily_puzzle(today),
                    on_conflict="puzzle_type,published_date"
                ).execute()
                daily = (
                    puzzle_table.select(
                        "id,puzzle_type,title,description,starting_position,side_to_move,castling_rights,solution_plies,difficulty,published_date"
                    )
                    .eq("is_active", True).eq("published_date", today)
                    .eq("puzzle_type", "daily_mouseslip").limit(1).execute()
                )
            run_result = (
                supabase.table("mouseslip_puzzle_runs").select("*")
                .eq("player_id", str(player["id"])).eq("run_date", today)
                .limit(1).execute()
            )
            run = run_result.data[0] if run_result.data else None
            if not run:
                created = supabase.table("mouseslip_puzzle_runs").insert({
                    "player_id": str(player["id"]), "run_date": today,
                    "lives_remaining": 10, "puzzles_completed": 0,
                    "completed_puzzle_ids": [], "status": "active"
                }).execute()
                run = created.data[0] if created.data else None
            return jsonify({
                "puzzles": daily.data or [],
                "run": run,
                "normal_puzzles": (
                    supabase.table("mouseslip_puzzles").select(
                        "id,puzzle_type,title,description,starting_position,side_to_move,castling_rights,difficulty,solution_plies"
                    ).eq("puzzle_type", "normal_chess")
                    .eq("is_active", True).order("created_at").limit(50).execute().data or []
                )
            })
        except Exception:
            return db_error("loading puzzle hub")

    @bp.post("/api/mega/puzzles")
    def publish_puzzle():
        try:
            player, error = player_or_error()
            if error:
                return error
            if not player.get("is_admin"):
                return jsonify({"error": "Only an administrator can publish puzzles."}), 403
            data = request.get_json(silent=True) or {}
            puzzle_type = str(data.get("puzzle_type", "daily_mouseslip"))
            title = str(data.get("title", "")).strip()[:120]
            description = str(data.get("description", "")).strip()[:1000]
            board = data.get("starting_position")
            side = str(data.get("side_to_move", "white"))
            solution = data.get("solution")
            difficulty = data.get("difficulty", 1)
            solution_plies = data.get("solution_plies", 2)
            if puzzle_type not in ("daily_mouseslip", "normal_chess"):
                return jsonify({"error": "Invalid puzzle type."}), 400
            if not title or side not in ("white", "black"):
                return jsonify({"error": "Puzzle title and side to move are required."}), 400
            allowed = {".", "p", "n", "b", "r", "q", "k", "P", "N", "B", "R", "Q", "K"}
            if not isinstance(board, list) or len(board) != 8 or any(
                not isinstance(row, list) or len(row) != 8 for row in board
            ) or any(piece not in allowed for row in board for piece in row):
                return jsonify({"error": "Starting position must be an 8 by 8 board with valid piece codes."}), 400
            if sum(piece == "K" for row in board for piece in row) != 1 or sum(
                piece == "k" for row in board for piece in row
            ) != 1:
                return jsonify({"error": "Puzzle positions must contain exactly one king of each colour."}), 400
            castling_rights = data.get("castling_rights") or {}
            if not isinstance(castling_rights, dict):
                return jsonify({"error": "Castling rights must be an object."}), 400
            if puzzle_type == "normal_chess":
                test_board = chess.Board(None)
                for row in range(8):
                    for col in range(8):
                        symbol = board[row][col]
                        if symbol != ".":
                            test_board.set_piece_at(chess.square(col, 7 - row), chess.Piece.from_symbol(symbol))
                test_board.turn = side == "white"
                test_board.castling_rights = 0
                if castling_rights.get("white_kingside"):
                    test_board.castling_rights |= chess.BB_H1
                if castling_rights.get("white_queenside"):
                    test_board.castling_rights |= chess.BB_A1
                if castling_rights.get("black_kingside"):
                    test_board.castling_rights |= chess.BB_H8
                if castling_rights.get("black_queenside"):
                    test_board.castling_rights |= chess.BB_A8
                if not test_board.is_valid():
                    return jsonify({"error": "Normal-chess puzzle position is not valid under standard chess rules."}), 400
            if not isinstance(solution, list) or len(solution) < 2:
                return jsonify({"error": "Provide a solution containing at least 2 player moves."}), 400
            if not isinstance(difficulty, int) or not 1 <= difficulty <= 5:
                return jsonify({"error": "Difficulty must be between 1 and 5."}), 400
            if not isinstance(solution_plies, int) or solution_plies < 2:
                return jsonify({"error": "Puzzle length must be at least 2 plies."}), 400
            for step in solution:
                if not isinstance(step, dict) or not isinstance(step.get("intended"), dict) or not isinstance(step.get("actual"), dict):
                    return jsonify({"error": "Each solution step needs intended and actual moves."}), 400
                if not step.get("opponent_reply") and step is not solution[-1]:
                    return jsonify({"error": "Every non-final player move needs an opponent_reply."}), 400
            if puzzle_type == "normal_chess":
                validation_error = validate_normal_chess_solution(
                    board, side, castling_rights, solution
                )
                if validation_error:
                    return jsonify({"error": validation_error}), 400
            published_date = data.get("published_date")
            if puzzle_type == "daily_mouseslip":
                published_date = str(published_date or datetime.now(riyadh).date().isoformat())
            else:
                published_date = None
            result = supabase.table("mouseslip_puzzles").upsert({
                "puzzle_type": puzzle_type, "title": title,
                "description": description, "starting_position": board,
                "side_to_move": side,
                "castling_rights": castling_rights,
                "solution": solution, "solution_plies": solution_plies,
                "difficulty": difficulty, "published_date": published_date,
                "is_active": True
            }, on_conflict="puzzle_type,published_date").execute()
            return jsonify({"success": True, "puzzle": {
                key: value for key, value in (result.data[0] if result.data else {}).items()
                if key != "solution"
            }})
        except Exception:
            return db_error("publishing puzzle")

    @bp.post("/api/mega/puzzles/attempt")
    def attempt_puzzle():
        try:
            player, error = player_or_error()
            if error:
                return error
            data = request.get_json(silent=True) or {}
            puzzle_id = str(data.get("puzzle_id", ""))
            intended = normalise_move(data.get("intended_move"))
            actual = normalise_move(data.get("actual_move"))
            promotion = str(data.get("promotion", "q")).lower()
            if not puzzle_id or not intended.get("from") or not intended.get("to") or not actual.get("from") or not actual.get("to"):
                return jsonify({"error": "Puzzle, intended move and actual move are required."}), 400

            puzzle_result = supabase.table("mouseslip_puzzles").select("*").eq(
                "id", puzzle_id
            ).eq("is_active", True).limit(1).execute()
            if not puzzle_result.data:
                return jsonify({"error": "Puzzle not found."}), 404
            puzzle = puzzle_result.data[0]
            today = datetime.now(riyadh).date().isoformat()
            run_result = supabase.table("mouseslip_puzzle_runs").select("*").eq(
                "player_id", str(player["id"])
            ).eq("run_date", today).limit(1).execute()
            if not run_result.data:
                return jsonify({"error": "Puzzle run not found. Reload the puzzle page."}), 409
            run = run_result.data[0]
            if run.get("status") != "active":
                return jsonify({"error": "This puzzle run is not active."}), 409

            completed_ids = run.get("completed_puzzle_ids") or []
            if puzzle_id in completed_ids:
                return jsonify({"error": "This puzzle is already completed."}), 409
            solution = puzzle.get("solution") or []
            if isinstance(solution, dict):
                solution = solution.get("moves", [])
            if not isinstance(solution, list) or not solution:
                return jsonify({"error": "This puzzle has no solution configured yet."}), 503

            def square_coords(square):
                square = str(square).lower()
                if len(square) != 2 or square[0] not in "abcdefgh" or square[1] not in "12345678":
                    raise ValueError("Invalid square.")
                return 8 - int(square[1]), ord(square[0]) - ord("a")

            def move_coords(move):
                return square_coords(move["from"]), square_coords(move["to"])

            fresh = str(run.get("current_puzzle_id") or "") != puzzle_id
            if fresh:
                board = puzzle.get("starting_position")
                step_index = 0
                side = puzzle.get("side_to_move", "white")
                rights = puzzle.get("castling_rights") or {}
                ep = None
            else:
                board = run.get("current_position") or puzzle.get("starting_position")
                step_index = int(run.get("current_step", 0) or 0)
                side = run.get("current_side") or puzzle.get("side_to_move", "white")
                rights = run.get("current_rights") or {}
                ep_value = run.get("current_en_passant")
                ep = tuple(ep_value) if isinstance(ep_value, list) and len(ep_value) == 2 else None
            if not isinstance(board, list) or len(board) != 8 or any(not isinstance(row, list) or len(row) != 8 for row in board):
                return jsonify({"error": "This puzzle has an invalid starting position."}), 500
            if step_index >= len(solution):
                return jsonify({"error": "This puzzle step is already complete."}), 409

            step = solution[step_index]
            expected_intended = normalise_move(step.get("intended", step))
            accepted_actual = step.get("acceptable_actual") or [step.get("actual", expected_intended)]
            if isinstance(accepted_actual, dict):
                accepted_actual = [accepted_actual]
            # In standard chess puzzles, the original solution move itself is
            # also a valid successful landing square. A Mouseslip may land on
            # that square even when the puzzle step's configured slipped move
            # is different, so accept either destination.
            if puzzle.get("puzzle_type") == "normal_chess":
                accepted_actual = list(accepted_actual) + [expected_intended]
            intended_ok = move_matches(expected_intended, intended)
            actual_ok = any(move_matches(candidate, actual) for candidate in accepted_actual)

            start_square, end_square = move_coords(actual)
            intended_start, intended_end = move_coords(intended)
            if start_square != intended_start:
                return jsonify({"error": "The actual move must use the same starting piece as the intended move."}), 400
            r, c = start_square
            nr, nc = end_square
            piece = board[r][c]
            if piece == "." or piece_color_fn(piece) != side:
                return jsonify({"error": "That is not a piece belonging to the side to move."}), 400

            normal_board = None
            actual_chess_move = None
            if puzzle.get("puzzle_type") == "normal_chess":
                normal_board = chess.Board(None)
                for row in range(8):
                    for col in range(8):
                        symbol = board[row][col]
                        if symbol != ".":
                            normal_board.set_piece_at(
                                chess.square(col, 7 - row),
                                chess.Piece.from_symbol(symbol)
                            )
                normal_board.turn = side == "white"
                normal_board.castling_rights = 0
                if rights.get("white_kingside"):
                    normal_board.castling_rights |= chess.BB_H1
                if rights.get("white_queenside"):
                    normal_board.castling_rights |= chess.BB_A1
                if rights.get("black_kingside"):
                    normal_board.castling_rights |= chess.BB_H8
                if rights.get("black_queenside"):
                    normal_board.castling_rights |= chess.BB_A8
                if ep:
                    normal_board.ep_square = chess.square(ep[1], 7 - ep[0])
                if not normal_board.is_valid():
                    return jsonify({"error": "This normal-chess puzzle position is not a valid chess position."}), 400
                intended_uci = intended["from"] + intended["to"] + intended.get("promotion", "")
                actual_uci = actual["from"] + actual["to"] + actual.get("promotion", "")
                intended_chess_move = chess.Move.from_uci(intended_uci)
                actual_chess_move = chess.Move.from_uci(actual_uci)
                legal_chess_moves = [
                    move for move in normal_board.legal_moves
                    if move.from_square == chess.parse_square(actual["from"])
                ]
                legal = [
                    (7 - chess.square_rank(move.to_square), chess.square_file(move.to_square))
                    for move in legal_chess_moves
                ]
                intended_is_legal = intended_chess_move in normal_board.legal_moves
                actual_is_legal = actual_chess_move in normal_board.legal_moves
                if not intended_is_legal or not actual_is_legal:
                    return jsonify({"error": "That intended or actual move is not legal in normal chess."}), 400
                actual_chess_move = actual_chess_move
            else:
                legal = pseudo_moves_fn(board, r, c, rights, ep)
                if end_square not in legal or intended_end not in legal:
                    return jsonify({"error": "That intended or actual destination is not legal."}), 400

            if piece.lower() == "n":
                direction = (intended_end[0] > r) - (intended_end[0] < r)
                alternatives = [
                    dest for dest in legal if dest != intended_end
                    and ((dest[0] > r) - (dest[0] < r)) == direction
                ]
            else:
                alternatives = [
                    dest for dest in legal if dest != intended_end
                    and abs(dest[0] - intended_end[0]) <= 1
                    and abs(dest[1] - intended_end[1]) <= 1
                ]
            # Mouseslip applies to every puzzle type. The actual destination
            # must be one of the eligible nearby legal squares (or the intended
            # square when no alternative exists).
            if alternatives and end_square not in alternatives:
                return jsonify({"error": "The actual move is not an eligible mouseslip destination."}), 400
            if not alternatives and end_square != intended_end:
                return jsonify({"error": "There is no eligible mouseslip for this move."}), 400

            # Build a visual preview of the move the player actually made.
            # The saved puzzle state still rewinds on an incorrect attempt.
            if normal_board is not None:
                preview_board = normal_board.copy()
                preview_board.push(actual_chess_move)
                attempted_board = [
                    [
                        preview_board.piece_at(chess.square(col, 7 - row)).symbol()
                        if preview_board.piece_at(chess.square(col, 7 - row)) else "."
                        for col in range(8)
                    ]
                    for row in range(8)
                ]
            else:
                preview_board, _, _ = apply_move_fn(
                    [row[:] for row in board], start_square, end_square,
                    actual.get("promotion") or promotion, ep
                )
                attempted_board = preview_board

            # In a normal chess puzzle, the move that actually lands on the
            # solution square is what matters: the player's intended square may
            # differ because Mouseslip redirected the move. Daily Mouseslip
            # puzzles additionally require the intended move to match.
            correct = actual_ok if puzzle.get("puzzle_type") == "normal_chess" else (intended_ok and actual_ok)
            lives = int(run.get("lives_remaining", 10))
            if not correct:
                lives = max(0, lives - 1)
                board = puzzle.get("starting_position")
                step_index = 0
                side = puzzle.get("side_to_move", "white")
                rights = puzzle.get("castling_rights") or {}
                ep = None
            else:
                reply = step.get("opponent_reply") or step.get("reply")
                if normal_board is not None:
                    normal_board.push(actual_chess_move)
                    if reply:
                        reply_move = normalise_move(reply)
                        reply_uci = reply_move["from"] + reply_move["to"] + reply_move.get("promotion", "")
                        reply_chess_move = chess.Move.from_uci(reply_uci)
                        if reply_chess_move not in normal_board.legal_moves:
                            raise ValueError("Puzzle opponent reply is illegal in normal chess.")
                        normal_board.push(reply_chess_move)
                    board = [
                        [
                            normal_board.piece_at(chess.square(col, 7 - row)).symbol()
                            if normal_board.piece_at(chess.square(col, 7 - row)) else "."
                            for col in range(8)
                        ]
                        for row in range(8)
                    ]
                    side = "white" if normal_board.turn else "black"
                    rights = {
                        "white_kingside": normal_board.has_kingside_castling_rights(chess.WHITE),
                        "white_queenside": normal_board.has_queenside_castling_rights(chess.WHITE),
                        "black_kingside": normal_board.has_kingside_castling_rights(chess.BLACK),
                        "black_queenside": normal_board.has_queenside_castling_rights(chess.BLACK)
                    }
                    ep = (
                        [7 - chess.square_rank(normal_board.ep_square), chess.square_file(normal_board.ep_square)]
                        if normal_board.ep_square is not None else None
                    )
                else:
                    moving_piece = board[r][c]
                    rights = update_castling_rights_fn(rights, moving_piece, start_square, end_square)
                    actual_promotion = actual.get("promotion") or promotion
                    board, ep, captured = apply_move_fn(
                        board, start_square, end_square, actual_promotion, ep
                    )
                    side = "black" if side == "white" else "white"
                    if reply:
                        reply_move = normalise_move(reply)
                        reply_start, reply_end = move_coords(reply_move)
                        rr, rc = reply_start
                        reply_piece = board[rr][rc]
                        if reply_piece == "." or piece_color_fn(reply_piece) != side:
                            raise ValueError("Puzzle opponent reply has the wrong side to move.")
                        reply_legal = pseudo_moves_fn(board, rr, rc, rights, ep)
                        if reply_end not in reply_legal:
                            raise ValueError("Puzzle opponent reply is illegal.")
                        rights = update_castling_rights_fn(rights, reply_piece, reply_start, reply_end)
                        board, ep, _ = apply_move_fn(
                            board, reply_start, reply_end, reply_move.get("promotion", "q"), ep
                        )
                        side = "black" if side == "white" else "white"
                step_index += 1

            completed = correct and step_index >= len(solution)
            puzzle_streak = None
            if completed:
                completed_ids = list(completed_ids)
                completed_ids.append(puzzle_id)
                if puzzle.get("puzzle_type") == "daily_mouseslip":
                    profile_result = supabase.table("player_profiles").select(
                        "puzzle_current_streak,puzzle_longest_streak,last_puzzle_date"
                    ).eq("player_id", str(player["id"])).limit(1).execute()
                    profile = profile_result.data[0] if profile_result.data else {}
                    last_date = profile.get("last_puzzle_date")
                    if str(last_date or "") == today:
                        current_streak = int(profile.get("puzzle_current_streak", 0) or 0)
                    elif str(last_date or "") == (datetime.now(riyadh).date() - timedelta(days=1)).isoformat():
                        current_streak = int(profile.get("puzzle_current_streak", 0) or 0) + 1
                    else:
                        current_streak = 1
                    longest_streak = max(
                        int(profile.get("puzzle_longest_streak", 0) or 0),
                        current_streak
                    )
                    supabase.table("player_profiles").upsert({
                        "player_id": str(player["id"]),
                        "puzzle_current_streak": current_streak,
                        "puzzle_longest_streak": longest_streak,
                        "last_puzzle_date": today,
                        "updated_at": datetime.now(riyadh).isoformat()
                    }, on_conflict="player_id").execute()
                    puzzle_streak = {
                        "current": current_streak, "longest": longest_streak
                    }
            status = "out_of_lives" if lives == 0 else "active"
            update_values = {
                "lives_remaining": lives,
                "puzzles_completed": int(run.get("puzzles_completed", 0)) + (1 if completed else 0),
                "current_puzzle_id": None if completed else puzzle_id,
                "current_position": board,
                "current_side": side,
                "current_rights": rights,
                "current_en_passant": list(ep) if ep else None,
                "current_step": step_index,
                "completed_puzzle_ids": completed_ids,
                "status": status,
                "updated_at": datetime.now(riyadh).isoformat()
            }
            if completed:
                update_values.update({
                    "current_position": None, "current_side": None,
                    "current_rights": {}, "current_en_passant": None,
                    "current_step": 0
                })
            updated = supabase.table("mouseslip_puzzle_runs").update(
                update_values
            ).eq("id", run["id"]).execute()
            supabase.table("mouseslip_puzzle_attempts").insert({
                "run_id": run["id"], "player_id": str(player["id"]),
                "puzzle_id": puzzle_id, "intended_move": intended,
                "actual_move": actual, "correct": correct, "lost_life": not correct
            }).execute()
            return jsonify({
                "success": True, "correct": correct, "lost_life": not correct,
                "lives_remaining": lives, "puzzle_completed": completed,
                "step_index": step_index, "retry_from_start": not correct,
                "board": board, "side_to_move": side,
                "attempted_board": attempted_board,
                "attempted_side_to_move": ("black" if side == "white" else "white") if not correct else side,
                "puzzle_streak": puzzle_streak,
                "run": updated.data[0] if updated.data else update_values
            })
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception:
            return db_error("recording puzzle attempt")

    @bp.get("/api/mega/custom-games")
    def list_custom_games():
        try:
            player, error = player_or_error()
            if error:
                return error
            result = (
                supabase.table("mouseslip_custom_games").select("*")
                .eq("created_by", str(player["id"])).order("updated_at", desc=True).execute()
            )
            return jsonify({"games": result.data or []})
        except Exception:
            return db_error("loading custom games")

    @bp.post("/api/mega/custom-games")
    def create_custom_game():
        try:
            player, error = player_or_error()
            if error:
                return error
            data = request.get_json(silent=True) or {}
            title = str(data.get("title", "")).strip()[:80]
            settings = data.get("settings") or {}
            position = data.get("starting_position")
            visibility = data.get("visibility", "private")
            if not title:
                return jsonify({"error": "Give your custom game a title."}), 400
            if not isinstance(settings, dict) or visibility not in ("private", "friends", "public"):
                return jsonify({"error": "Custom game settings are invalid."}), 400
            if position is not None and (
                not isinstance(position, list) or len(position) != 8
                or any(not isinstance(row, list) or len(row) != 8 for row in position)
                or any(
                    piece not in {".", "p", "n", "b", "r", "q", "k", "P", "N", "B", "R", "Q", "K"}
                    for row in position for piece in row
                )
                or sum(piece == "K" for row in position for piece in row) != 1
                or sum(piece == "k" for row in position for piece in row) != 1
            ):
                return jsonify({"error": "Starting position must be an 8 by 8 board with valid piece codes and exactly one king of each colour."}), 400
            result = supabase.table("mouseslip_custom_games").insert({
                "created_by": str(player["id"]), "title": title,
                "settings": settings, "starting_position": position,
                "visibility": visibility
            }).execute()
            return jsonify({"success": True, "game": result.data[0] if result.data else None})
        except Exception:
            return db_error("creating custom game")

    @bp.post("/api/mega/bot-results")
    def save_bot_game_result():
        try:
            player, error = player_or_error()
            if error:
                return error
            data = request.get_json(silent=True) or {}
            mode = str(data.get("game_mode", "bot"))
            difficulty = data.get("bot_difficulty", 1)
            player_color = str(data.get("player_color", "white"))
            won = data.get("won")
            survival_rounds = data.get("survival_rounds", 0)
            moves = data.get("moves") or []
            starting_position = data.get("starting_position")
            starting_side = str(data.get("starting_side", "white"))
            if starting_position is not None and (
                not isinstance(starting_position, list) or len(starting_position) != 8
                or any(not isinstance(row, list) or len(row) != 8 for row in starting_position)
            ):
                return jsonify({"error": "Starting position is invalid."}), 400
            if starting_side not in ("white", "black"):
                return jsonify({"error": "Starting side is invalid."}), 400
            if not isinstance(moves, list) or len(moves) > 2000 or any(not isinstance(move, dict) for move in moves):
                return jsonify({"error": "Move history is invalid."}), 400
            if mode not in ("bot", "training", "survival", "dailyChallenge"):
                return jsonify({"error": "Invalid game mode."}), 400
            if mode == "survival":
                # Do not persist browser-reported Survival outcomes as records.
                # Competitive Survival stays disabled until server-side replay
                # validation is implemented.
                return jsonify({
                    "error": "Survival results are not being recorded until server-side verification is available.",
                    "verified": False
                }), 409
            if not isinstance(difficulty, int) or not 1 <= difficulty <= 6:
                return jsonify({"error": "Bot difficulty must be between 1 and 6."}), 400
            if player_color not in ("white", "black") or not isinstance(won, bool):
                return jsonify({"error": "Game result is invalid."}), 400
            player_moves = [move for move in moves if move.get("color") == player_color]
            move_count = len(player_moves)
            if not 0 <= move_count <= 1000:
                return jsonify({"error": "Move count is invalid."}), 400
            if not isinstance(survival_rounds, int) or not 0 <= survival_rounds <= 10000:
                return jsonify({"error": "Survival round count is invalid."}), 400
            slips = sum(1 for move in player_moves if move.get("slipped"))
            king_captures = sum(
                1 for move in player_moves
                if str(move.get("captured", ".")).lower() == "k"
            )
            result = supabase.table("mouseslip_bot_game_results").insert({
                "player_id": str(player["id"]), "game_mode": mode,
                "bot_difficulty": difficulty, "player_color": player_color,
                "won": won, "move_count": move_count, "mouseslips": slips,
                "king_captures": king_captures, "moves": moves, "survival_rounds": survival_rounds,
                "starting_position": starting_position, "starting_side": starting_side,
                "created_at": datetime.now(riyadh).isoformat()
            }).execute()
            check_player_achievements_fn(str(player["id"]))
            return jsonify({"success": True, "result": result.data[0] if result.data else None})
        except Exception:
            return db_error("saving bot game result")

    @bp.get("/api/mega/bot-results/<result_id>")
    def get_bot_game_result(result_id):
        try:
            player, error = player_or_error()
            if error:
                return error
            result = supabase.table("mouseslip_bot_game_results").select("*").eq(
                "id", result_id
            ).eq("player_id", str(player["id"])).limit(1).execute()
            if not result.data:
                return jsonify({"error": "Bot replay not found."}), 404
            return jsonify({"game": result.data[0]})
        except Exception:
            return db_error("loading bot game replay")

    @bp.get("/api/mega/survival/leaderboard")
    def survival_leaderboard():
        # Survival results are currently submitted by the browser. Until the
        # server replays and validates every move, publishing these scores
        # would allow fabricated records to appear on a public leaderboard.
        # Keep the endpoint stable for the UI, but do not expose unverified data.
        return jsonify({
            "records": [],
            "verified": False,
            "message": "Survival leaderboards are temporarily unavailable while scores are being verified."
        })

    @bp.get("/api/mega/leaderboard")
    def mega_leaderboard():
        try:
            period = str(request.args.get("period", "alltime"))
            if period not in ("daily", "weekly", "season", "alltime"):
                return jsonify({"error": "Choose daily, weekly, season or alltime."}), 400
            if period == "alltime":
                stats = supabase.table("player_stats").select(
                    "player_id,wins,games_played,longest_win_streak"
                ).order("wins", desc=True).limit(100).execute().data or []
                # Public competitive standings use completed online matches only.
                # Browser-reported bot results are useful for personal history,
                # but are not independently verified and must not affect rankings.
                ids = list({str(row["player_id"]) for row in stats})
                players = supabase.table("players").select("id,username,rating").in_(
                    "id", ids
                ).execute().data if ids else []
                names = {str(row["id"]): row for row in (players or [])}
                stat_by_id = {str(row["player_id"]): row for row in stats}
                rows = []
                for player_id in ids:
                    stat = stat_by_id.get(player_id, {})
                    rows.append({
                        "player_id": player_id,
                        "username": names.get(player_id, {}).get("username", "Player"),
                        "rating": names.get(player_id, {}).get("rating", 0),
                        "wins": int(stat.get("wins", 0) or 0),
                        "games": int(stat.get("games_played", 0) or 0),
                        "streak": int(stat.get("longest_win_streak", 0) or 0)
                    })
            else:
                now = datetime.now(riyadh)
                start = now.replace(hour=0, minute=0, second=0, microsecond=0)
                if period == "weekly":
                    start = start.replace(hour=0) - __import__("datetime").timedelta(days=start.weekday())
                elif period == "season":
                    # Seasons follow calendar months in Saudi Arabia.
                    start = start.replace(day=1)
                games = supabase.table("match_history").select(
                    "white_player,black_player,winner_id,created_at"
                ).gte("created_at", start.isoformat()).order(
                    "created_at", desc=True
                ).limit(2000).execute().data or []
                # Only completed online matches count toward public standings.
                tally = {}
                for game in games:
                    winner = str(game.get("winner_id") or "")
                    if not winner:
                        continue
                    item = tally.setdefault(winner, {"wins": 0, "games": 0})
                    item["wins"] += 1
                for game in games:
                    for key in ("white_player", "black_player"):
                        player_id = str(game.get(key) or "")
                        if player_id:
                            tally.setdefault(player_id, {"wins": 0, "games": 0})["games"] += 1
                ids = list(tally)
                players = supabase.table("players").select("id,username,rating").in_(
                    "id", ids
                ).execute().data if ids else []
                names = {str(row["id"]): row for row in (players or [])}
                rows = [{
                    "player_id": player_id,
                    "username": names.get(player_id, {}).get("username", "Player"),
                    "rating": names.get(player_id, {}).get("rating", 0),
                    "wins": value["wins"], "games": value["games"], "streak": 0
                } for player_id, value in tally.items()]
            rows.sort(key=lambda row: (-row["wins"], -row["rating"], row["username"].lower()))
            return jsonify({"period": period, "leaderboard": rows[:50]})
        except Exception:
            return db_error("loading period leaderboard")

    @bp.get("/api/mega/openings/progress")
    def get_opening_progress():
        try:
            player, error = player_or_error()
            if error:
                return error
            result = supabase.table("mouseslip_opening_progress").select(
                "opening_key,position_index,attempts,successful_attempts,updated_at"
            ).eq("player_id", str(player["id"])).order("updated_at", desc=True).execute()
            return jsonify({"progress": result.data or []})
        except Exception:
            return db_error("loading opening practice progress")

    @bp.post("/api/mega/openings/progress")
    def save_opening_progress():
        try:
            player, error = player_or_error()
            if error:
                return error
            data = request.get_json(silent=True) or {}
            key = str(data.get("opening_key", "")).strip()[:100]
            index = data.get("position_index")
            success = bool(data.get("success"))
            if not key or not isinstance(index, int) or not 0 <= index <= 100:
                return jsonify({"error": "Opening progress is invalid."}), 400
            previous = supabase.table("mouseslip_opening_progress").select("*").eq(
                "player_id", str(player["id"])
            ).eq("opening_key", key).limit(1).execute()
            old = previous.data[0] if previous.data else {}
            values = {
                "player_id": str(player["id"]), "opening_key": key,
                "position_index": max(index, int(old.get("position_index", 0))),
                "attempts": int(old.get("attempts", 0)) + 1,
                "successful_attempts": int(old.get("successful_attempts", 0)) + (1 if success else 0),
                "updated_at": datetime.now(riyadh).isoformat()
            }
            result = supabase.table("mouseslip_opening_progress").upsert(
                values, on_conflict="player_id,opening_key"
            ).execute()
            return jsonify({"success": True, "progress": result.data[0] if result.data else values})
        except Exception:
            return db_error("saving opening practice progress")

    @bp.get("/api/mega/collections")
    def list_collections():
        try:
            player, error = player_or_error()
            if error:
                return error
            own = supabase.table("mouseslip_game_collections").select("*").eq(
                "player_id", str(player["id"])
            ).order("updated_at", desc=True).execute()
            public = supabase.table("mouseslip_game_collections").select(
                "id,player_id,title,description,visibility,created_at,updated_at"
            ).eq("visibility", "public").neq(
                "player_id", str(player["id"])
            ).order("updated_at", desc=True).limit(100).execute()
            ids = list({str(row["player_id"]) for row in (public.data or [])})
            names = {}
            if ids:
                players = supabase.table("players").select("id,username").in_("id", ids).execute()
                names = {str(row["id"]): row["username"] for row in (players.data or [])}
            public_rows = public.data or []
            for row in public_rows:
                row["creator"] = names.get(str(row["player_id"]), "Player")
            return jsonify({
                "collections": own.data or [],
                "public_collections": public_rows
            })
        except Exception:
            return db_error("loading game collections")

    @bp.post("/api/mega/collections")
    def create_collection():
        try:
            player, error = player_or_error()
            if error:
                return error
            data = request.get_json(silent=True) or {}
            title = str(data.get("title", "")).strip()[:80]
            description = str(data.get("description", "")).strip()[:500]
            visibility = data.get("visibility", "private")
            if not title or visibility not in ("private", "public"):
                return jsonify({"error": "Collection details are invalid."}), 400
            result = supabase.table("mouseslip_game_collections").insert({
                "player_id": str(player["id"]), "title": title,
                "description": description, "visibility": visibility
            }).execute()
            return jsonify({"success": True, "collection": result.data[0] if result.data else None})
        except Exception:
            return db_error("creating game collection")

    @bp.post("/api/mega/collections/<collection_id>/games")
    def add_game_to_collection(collection_id):
        try:
            player, error = player_or_error()
            if error:
                return error
            data = request.get_json(silent=True) or {}
            match_id = str(data.get("match_id", "")).strip()[:120]
            if not match_id:
                return jsonify({"error": "A game ID is required."}), 400
            owned = supabase.table("mouseslip_game_collections").select("id,visibility").eq(
                "id", collection_id
            ).eq("player_id", str(player["id"])).limit(1).execute()
            if not owned.data:
                return jsonify({"error": "Collection not found."}), 404
            match = supabase.table("match_history").select(
                "match_id,is_private,white_player,black_player"
            ).eq("match_id", match_id).limit(1).execute()
            if not match.data:
                return jsonify({"error": "Game not found."}), 404
            game = match.data[0]
            if game.get("is_private") and owned.data[0].get("visibility") == "public":
                return jsonify({"error": "Private games cannot be added to public collections."}), 403
            if game.get("is_private") and str(player["id"]) not in (
                str(game.get("white_player")), str(game.get("black_player"))
            ):
                return jsonify({"error": "Private game not found."}), 404
            supabase.table("mouseslip_collection_games").upsert({
                "collection_id": collection_id, "match_id": match_id
            }, on_conflict="collection_id,match_id").execute()
            return jsonify({"success": True})
        except Exception:
            return db_error("adding game to collection")

    @bp.get("/api/mega/collections/<collection_id>/games")
    def get_collection_games(collection_id):
        try:
            player, error = player_or_error()
            if error:
                return error
            collection = supabase.table("mouseslip_game_collections").select(
                "id,player_id,title,description,visibility"
            ).eq("id", collection_id).limit(1).execute()
            if not collection.data:
                return jsonify({"error": "Collection not found."}), 404
            item = collection.data[0]
            if str(item["player_id"]) != str(player["id"]) and item["visibility"] != "public":
                return jsonify({"error": "Collection not found."}), 404
            links = supabase.table("mouseslip_collection_games").select(
                "match_id,added_at"
            ).eq("collection_id", collection_id).order("added_at", desc=True).execute()
            ids = [row["match_id"] for row in (links.data or [])]
            games = []
            if ids:
                game_query = supabase.table("match_history").select(
                    "match_id,white_player,black_player,winner_id,created_at,reason,is_private"
                ).in_("match_id", ids)
                if item["visibility"] == "public":
                    game_query = game_query.eq("is_private", False)
                result = game_query.execute()
                games = result.data or []
            return jsonify({"collection": item, "games": games})
        except Exception:
            return db_error("loading collection games")

    @bp.post("/api/mega/analysis/<match_id>")
    def save_game_analysis(match_id):
        try:
            player, error = player_or_error()
            if error:
                return error
            data = request.get_json(silent=True) or {}
            analysis = data.get("analysis")
            if not isinstance(analysis, dict):
                return jsonify({"error": "Analysis data must be an object."}), 400
            result = supabase.table("mouseslip_game_analysis").upsert({
                "match_id": str(match_id)[:120], "player_id": str(player["id"]),
                "analysis": analysis, "created_at": datetime.now(riyadh).isoformat()
            }, on_conflict="match_id,player_id").execute()
            return jsonify({"success": True, "analysis": result.data[0] if result.data else None})
        except Exception:
            return db_error("saving game analysis")

    @bp.get("/api/mega/analysis/<match_id>")
    def get_game_analysis(match_id):
        try:
            player, error = player_or_error()
            if error:
                return error
            result = supabase.table("mouseslip_game_analysis").select("*").eq(
                "match_id", str(match_id)[:120]
            ).eq("player_id", str(player["id"])).limit(1).execute()
            return jsonify({"analysis": result.data[0] if result.data else None})
        except Exception:
            return db_error("loading game analysis")

    @bp.get("/api/mega/profile/stats")
    def mega_profile_stats():
        try:
            player, error = player_or_error()
            if error:
                return error
            player_id = str(player["id"])

            # Read completed online games and saved bot games. Build every
            # move statistic from the same game records so totals cannot drift
            # away from the per-game counts.
            white_games = supabase.table("match_history").select(
                "match_id,white_player,black_player,winner_id,moves,created_at,is_private,reason"
            ).eq("white_player", player_id).order("created_at", desc=True).limit(500).execute().data or []
            black_games = supabase.table("match_history").select(
                "match_id,white_player,black_player,winner_id,moves,created_at,is_private,reason"
            ).eq("black_player", player_id).order("created_at", desc=True).limit(500).execute().data or []
            by_id = {str(game.get("match_id")): game for game in white_games + black_games}
            online_games = list(by_id.values())

            bot_result_rows = supabase.table("mouseslip_bot_game_results").select(
                "id,game_mode,bot_difficulty,player_color,won,mouseslips,survival_rounds,moves,starting_position,starting_side,created_at"
            ).eq("player_id", player_id).order("created_at", desc=True).limit(500).execute().data or []
            # Survival submissions are not independently verified, so they
            # are excluded from completed-game and move statistics.
            verified_bot_rows = [
                row for row in bot_result_rows if row.get("game_mode") != "survival"
            ]

            completed = []
            for game in online_games:
                completed.append({
                    "kind": "online",
                    "created_at": game.get("created_at") or "",
                    "won": str(game.get("winner_id")) == player_id,
                    "lost": bool(game.get("winner_id")) and str(game.get("winner_id")) != player_id,
                    "moves": game.get("moves") or [],
                    "source": game
                })
            for row in verified_bot_rows:
                completed.append({
                    "kind": "bot",
                    "created_at": row.get("created_at") or "",
                    "won": bool(row.get("won")),
                    "lost": not bool(row.get("won")),
                    "moves": row.get("moves") or [],
                    "source": row
                })
            completed.sort(key=lambda item: item["created_at"], reverse=True)

            wins = sum(1 for game in completed if game["won"])
            losses = sum(1 for game in completed if game["lost"])
            total = len(completed)
            bot_games = len(verified_bot_rows)
            bot_by_difficulty = {}
            piece_counts = {}
            slip_destinations = {}
            opening_counts = {}
            personal_best = []
            total_moves = 0
            normal_moves = 0
            normal_captures = 0
            total_slips = 0
            slipped_captures = 0
            wins_with_mouseslip = 0
            losses_with_mouseslip = 0
            games_with_mouseslip = 0
            max_mouseslips_in_game = 0

            for game in completed:
                source = game["source"]
                moves = game["moves"]
                if isinstance(moves, str):
                    import json
                    try:
                        moves = json.loads(moves)
                    except (TypeError, ValueError):
                        moves = []
                if not isinstance(moves, list):
                    moves = []

                if game["kind"] == "online":
                    own_moves = [
                        move for move in moves
                        if isinstance(move, dict) and str(move.get("player_id")) == player_id
                    ]
                else:
                    own_moves = [
                        move for move in moves
                        if isinstance(move, dict) and move.get("color") == source.get("player_color")
                    ]

                game_slips = 0
                for move in own_moves:
                    total_moves += 1
                    piece = str(move.get("piece", "")).lower()
                    if piece:
                        piece_counts[piece] = piece_counts.get(piece, 0) + 1
                    slipped = bool(move.get("slipped"))
                    captured_piece = str(move.get("captured_piece") or ".")
                    captured = bool(move.get("captured")) or captured_piece != "."
                    if slipped:
                        total_slips += 1
                        game_slips += 1
                        destination = str(move.get("to", "?"))
                        slip_destinations[destination] = slip_destinations.get(destination, 0) + 1
                        if captured:
                            slipped_captures += 1
                    else:
                        normal_moves += 1
                        if captured:
                            normal_captures += 1

                max_mouseslips_in_game = max(max_mouseslips_in_game, game_slips)
                if game_slips:
                    games_with_mouseslip += 1
                    if game["won"]:
                        wins_with_mouseslip += 1
                    elif game["lost"]:
                        losses_with_mouseslip += 1

                if own_moves:
                    first = own_moves[0]
                    opening = str(first.get("intended_to") or first.get("to") or "?")
                    item = opening_counts.setdefault(opening, {"move": opening, "games": 0, "wins": 0})
                    item["games"] += 1
                    if game["won"]:
                        item["wins"] += 1

                if game["won"] and game["kind"] == "online":
                    personal_best.append({
                        "match_id": source.get("match_id"),
                        "created_at": source.get("created_at"),
                        "mouseslips": game_slips,
                        "reason": source.get("reason") or "Completed game"
                    })

                if game["kind"] == "bot":
                    key = str(source.get("bot_difficulty", 1))
                    item = bot_by_difficulty.setdefault(
                        key, {"difficulty": int(key), "games": 0, "wins": 0}
                    )
                    item["games"] += 1
                    item["wins"] += 1 if game["won"] else 0

            current_win_streak = 0
            for game in completed:
                if game["won"]:
                    current_win_streak += 1
                else:
                    break
            longest_win_streak = 0
            running_streak = 0
            for game in reversed(completed):
                if game["won"]:
                    running_streak += 1
                    longest_win_streak = max(longest_win_streak, running_streak)
                else:
                    running_streak = 0

            profile_result = supabase.table("player_profiles").select(
                "puzzle_current_streak,puzzle_longest_streak"
            ).eq("player_id", player_id).limit(1).execute()
            puzzle_profile = profile_result.data[0] if profile_result.data else {}
            survival_best = max(
                (int(row.get("survival_rounds", 0) or 0)
                 for row in bot_result_rows if row.get("game_mode") == "survival"),
                default=0
            )

            favourite = max(piece_counts, key=piece_counts.get) if piece_counts else None
            opening_rows = sorted(
                opening_counts.values(),
                key=lambda row: (-row["wins"], -row["games"], row["move"])
            )[:10]
            slip_rows = sorted(
                ({"square": square, "count": count} for square, count in slip_destinations.items()),
                key=lambda row: (-row["count"], row["square"])
            )[:10]
            personal_best.sort(key=lambda row: (-row["mouseslips"], row["created_at"] or ""))

            return jsonify({
                "games_played": total,
                "wins": wins,
                "losses": losses,
                "win_rate": round((wins / total) * 100, 1) if total else 0,
                "current_win_streak": current_win_streak,
                "longest_win_streak": longest_win_streak,
                "total_moves": total_moves,
                "normal_moves": normal_moves,
                "normal_captures": normal_captures,
                "total_mouseslips": total_slips,
                "slipped_captures": slipped_captures,
                "wins_with_mouseslip": wins_with_mouseslip,
                "losses_in_games_with_mouseslip": losses_with_mouseslip,
                "max_mouseslips_in_game": max_mouseslips_in_game,
                "games_with_mouseslip": games_with_mouseslip,
                "favourite_piece": favourite,
                "piece_move_counts": piece_counts,
                "common_slip_destinations": slip_rows,
                "most_successful_opening_moves": opening_rows,
                "personal_best_games": personal_best[:10],
                "bot_games": bot_games,
                "bot_recent_games": [
                    {
                        "id": row.get("id"),
                        "game_mode": row.get("game_mode"),
                        "bot_difficulty": row.get("bot_difficulty"),
                        "won": bool(row.get("won")),
                        "mouseslips": int(row.get("mouseslips", 0) or 0),
                        "created_at": row.get("created_at")
                    }
                    for row in verified_bot_rows[:10]
                ],
                "win_rates_by_bot_difficulty": [
                    {
                        **row,
                        "win_rate": round((row["wins"] / row["games"]) * 100, 1) if row["games"] else 0
                    }
                    for row in sorted(bot_by_difficulty.values(), key=lambda item: item["difficulty"])
                ],
                "survival_best_round": survival_best,
                "survival_best_verified": False,
                "puzzle_current_streak": int(puzzle_profile.get("puzzle_current_streak", 0) or 0),
                "puzzle_longest_streak": int(puzzle_profile.get("puzzle_longest_streak", 0) or 0)
            })
        except Exception:
            return db_error("loading mega profile statistics")

    return bp
