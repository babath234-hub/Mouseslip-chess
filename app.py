import os
import re
import time
import uuid
import json
import random
import secrets
import string
import logging
import threading
import urllib.request

from datetime import datetime, timezone, date, timedelta
from zoneinfo import ZoneInfo
from flask import Flask, render_template, request, jsonify, session, send_from_directory
from flask_socketio import SocketIO, emit, join_room, leave_room
from werkzeug.security import generate_password_hash, check_password_hash
from supabase import create_client

# ============================================================
# MOUSESLIP CHESS — COMPLETE BACKEND
# PART 1 OF 3: SETUP, ACCOUNTS, PROFILES, COMMUNITY
# ============================================================

logging.basicConfig(level=logging.INFO)

app = Flask(__name__)

# Keep the Stockfish engine and WebAssembly binary on the same origin as
# the site. This avoids browser-side CDN/CORS failures when a player starts a bot.
def ensure_stockfish_assets():
    static_dir = os.path.join(os.path.dirname(__file__), "static")
    os.makedirs(static_dir, exist_ok=True)
    assets = [
        {
            "filename": "stockfish-engine.js",
            "package_file": "stockfish-19-lite-single.js",
            "valid": lambda data: len(data) > 10000 and b"stockfish" in data[:200000].lower(),
        },
        {
            "filename": "stockfish-engine.wasm",
            "package_file": "stockfish-19-lite-single.wasm",
            "valid": lambda data: data.startswith(b"\x00asm") and len(data) > 1000000,
        },
    ]
    bases = [
        "https://unpkg.com/stockfish@19.0.1/bin/",
        "https://cdn.jsdelivr.net/npm/stockfish@19.0.1/bin/",
    ]

    for asset in assets:
        path = os.path.join(static_dir, asset["filename"])
        if os.path.isfile(path):
            with open(path, "rb") as existing:
                if asset["valid"](existing.read()):
                    logging.info("Stockfish asset ready: %s", asset["filename"])
                    continue

        last_error = None
        for base in bases:
            url = base + asset["package_file"]
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mouseslip-Chess/1.0"})
                with urllib.request.urlopen(req, timeout=30) as response:
                    data = response.read()
                if not asset["valid"](data):
                    raise ValueError("Downloaded Stockfish asset is invalid or incomplete.")
                with open(path, "wb") as asset_file:
                    asset_file.write(data)
                logging.info("Stockfish asset ready: %s (%s bytes)", asset["filename"], len(data))
                break
            except Exception as error:
                last_error = error
                logging.warning("Could not download %s from %s: %s", asset["filename"], url, error)
        else:
            logging.error("Stockfish asset %s is unavailable: %s", asset["filename"], last_error)


ensure_stockfish_assets()
app.config["SECRET_KEY"] = os.environ["FLASK_SECRET_KEY"]
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=182)
app.config["SESSION_REFRESH_EACH_REQUEST"] = False

socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode="threading"
)

supabase = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_SECRET_KEY"]
)

lock = threading.RLock()

rooms = {}
sid_room = {}
waiting_players = []
connected_sids = set()
online_sids = set()
tournament_waiting = {}
player_sids = {}
spectator_rooms = {}
rematch_requests = {}
game_invites = {}
disconnect_timers = {}

tournament_lock = threading.RLock()
_firebase_app = None
RIYADH = ZoneInfo("Asia/Riyadh")
SITE_URL = "https://mouseslip-chess-1.onrender.com/"


# ============================================================
# FIREBASE WEB PUSH
# ============================================================

def get_firebase_messaging():
    global _firebase_app

    import firebase_admin
    from firebase_admin import credentials, messaging

    if _firebase_app is None:
        raw_key = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
        if not raw_key:
            raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON is not configured.")

        certificate = credentials.Certificate(json.loads(raw_key))

        try:
            _firebase_app = firebase_admin.get_app()
        except ValueError:
            _firebase_app = firebase_admin.initialize_app(certificate)

    return messaging


def send_tournament_push(tournament_id, title, body):
    entries = tournament_entries(tournament_id)
    player_ids = list({
        entry["player_id"] for entry in entries
    })

    if not player_ids:
        return 0

    subscriptions = (
        supabase.table("push_subscriptions")
        .select("fcm_token")
        .in_("player_id", player_ids)
        .execute()
    )
    tokens = list(dict.fromkeys(
        item["fcm_token"] for item in (subscriptions.data or [])
        if item.get("fcm_token")
    ))

    if not tokens:
        return 0

    messaging = get_firebase_messaging()
    message = messaging.MulticastMessage(
        tokens=tokens,
        notification=messaging.Notification(title=title, body=body),
        data={"url": SITE_URL},
        webpush=messaging.WebpushConfig(
            notification=messaging.WebpushNotification(
                title=title,
                body=body,
                icon="/favicon.ico"
            ),
            fcm_options=messaging.WebpushFCMOptions(link=SITE_URL)
        )
    )

    response = messaging.send_each_for_multicast(message)
    for index, result in enumerate(response.responses):
        if result.success:
            continue
        error_code = getattr(result.exception, "code", "")
        if error_code in (
            "messaging/registration-token-not-registered",
            "messaging/invalid-registration-token"
        ):
            supabase.table("push_subscriptions").delete().eq(
                "fcm_token", tokens[index]
            ).execute()

    return response.success_count


def parse_tournament_datetime(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def process_scheduled_tournaments():
    now = datetime.now(timezone.utc)
    result = (
        supabase.table("monthly_tournaments")
        .select("*")
        .eq("status", "registration")
        .not_.is_("scheduled_at", "null")
        .execute()
    )

    for tournament in result.data or []:
        scheduled = parse_tournament_datetime(tournament.get("scheduled_at"))
        if not scheduled:
            continue

        scheduled_local = scheduled.astimezone(RIYADH)
        date_label = scheduled_local.strftime("%A, %d %B %Y at 5:00 PM")

        if not tournament.get("announcement_sent", False):
            send_tournament_push(
                tournament["id"],
                "Mouseslip Chess tournament scheduled!",
                f"The 32-player tournament is scheduled for {date_label} Saudi time."
            )
            supabase.table("monthly_tournaments").update({
                "announcement_sent": True
            }).eq("id", tournament["id"]).execute()
            tournament["announcement_sent"] = True

        if now < scheduled:
            hours_left = (scheduled - now).total_seconds() / 3600

            if hours_left <= 24 and not tournament.get("reminder_24h_sent", False):
                send_tournament_push(
                    tournament["id"],
                    "Tournament reminder: 24 hours to go!",
                    f"The Mouseslip Chess tournament begins {date_label} Saudi time."
                )
                supabase.table("monthly_tournaments").update({
                    "reminder_24h_sent": True
                }).eq("id", tournament["id"]).execute()
                tournament["reminder_24h_sent"] = True

            if hours_left <= 1 and not tournament.get("reminder_1h_sent", False):
                send_tournament_push(
                    tournament["id"],
                    "Tournament starts in 1 hour!",
                    f"Get ready. The tournament begins at 5:00 PM Saudi time."
                )
                supabase.table("monthly_tournaments").update({
                    "reminder_1h_sent": True
                }).eq("id", tournament["id"]).execute()

        if now >= scheduled:
            start_tournament(tournament)


def tournament_scheduler():
    while True:
        try:
            process_scheduled_tournaments()
        except Exception:
            app.logger.exception("Tournament scheduler check failed.")
        socketio.sleep(30)


# ============================================================
# GENERAL HELPERS
# ============================================================

def database_error(action):
    app.logger.exception("Database error: %s", action)
    return jsonify({
        "error": "Database error. Check the Render logs."
    }), 500


def current_player():
    player_id = session.get("player_id")

    if not player_id:
        return None

    result = (
        supabase.table("players")
        .select("id, username, rating, is_admin")
        .eq("id", player_id)
        .limit(1)
        .execute()
    )

    return result.data[0] if result.data else None


def require_player():
    player = current_player()

    if not player:
        return None, (
            jsonify({"error": "You must log in first."}),
            401
        )

    return player, None


def require_admin():
    player = current_player()

    if not player or not player.get("is_admin"):
        return None, (
            jsonify({"error": "Admin access required."}),
            403
        )

    return player, None


def valid_username(username):
    return bool(
        re.fullmatch(r"[A-Za-z0-9_]{3,16}", username)
    )


def get_player_profile_data(player_id):
    result = (
        supabase.table("player_profiles")
        .select("avatar_type, avatar_value, current_daily_streak, longest_daily_streak, last_game_date")
        .eq("player_id", str(player_id))
        .limit(1)
        .execute()
    )
    row = result.data[0] if result.data else {}
    last_value = row.get("last_game_date")
    last_day = date.fromisoformat(str(last_value)[:10]) if last_value else None
    today = datetime.now(RIYADH).date()
    current_streak = int(row.get("current_daily_streak", 0) or 0)
    if last_day and last_day < today - timedelta(days=1):
        current_streak = 0
    return {
        "avatar": {
            "type": row.get("avatar_type") or "preset",
            "value": row.get("avatar_value") or "pawn"
        },
        "daily_streak": current_streak,
        "longest_daily_streak": int(row.get("longest_daily_streak", 0) or 0),
        "last_game_date": last_value
    }


def account_response(player):
    profile = get_player_profile_data(player["id"])
    return {
        "id": player["id"],
        "username": player["username"],
        "rating": player["rating"],
        "is_admin": bool(player.get("is_admin", False)),
        **profile
    }


def get_player_by_username(username):
    result = (
        supabase.table("players")
        .select("*")
        .eq("username", username)
        .limit(1)
        .execute()
    )

    return result.data[0] if result.data else None


def get_player_by_id(player_id):
    if not player_id:
        return None

    result = (
        supabase.table("players")
        .select("id, username, rating, is_admin")
        .eq("id", player_id)
        .limit(1)
        .execute()
    )

    return result.data[0] if result.data else None


def get_player_stats(player_id):
    result = (
        supabase.table("player_stats")
        .select("*")
        .eq("player_id", player_id)
        .limit(1)
        .execute()
    )

    if result.data:
        return result.data[0]

    return {
        "player_id": player_id,
        "games_played": 0,
        "wins": 0,
        "losses": 0,
        "current_win_streak": 0,
        "longest_win_streak": 0
    }


def get_player_move_stats(player_id):
    result = (
        supabase.table("player_move_stats")
        .select("*")
        .eq("player_id", player_id)
        .limit(1)
        .execute()
    )

    stats = result.data[0] if result.data else {}

    normal_moves = int(stats.get("normal_moves", 0) or 0)
    mouseslips = int(stats.get("mouseslips", 0) or 0)

    return {
        "normal_moves": normal_moves,
        "normal_captures": int(
            stats.get("normal_captures", 0) or 0
        ),
        "mouseslips": mouseslips,
        "slipped_captures": int(
            stats.get("slipped_captures", 0) or 0
        ),
        "wins_with_mouseslip": int(
            stats.get("wins_with_mouseslip", 0) or 0
        ),
        "losses_in_games_with_mouseslip": int(
            stats.get("losses_in_games_with_mouseslip", 0) or 0
        ),
        "max_mouseslips_in_game": int(
            stats.get("max_mouseslips_in_game", 0) or 0
        ),
        "games_with_mouseslip": int(
            stats.get("games_with_mouseslip", 0) or 0
        ),
        "total_moves": normal_moves + mouseslips
    }


def get_combined_player_stats(player_id):
    stats = get_player_stats(player_id)
    stats.update(get_player_move_stats(player_id))
    return stats


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def record_daily_game(player_id):
    """Count at most one completed game per player per Saudi calendar day."""
    if not player_id:
        return
    today = datetime.now(RIYADH).date()
    table = supabase.table("player_profiles")
    result = (
        table.select("*")
        .eq("player_id", str(player_id))
        .limit(1)
        .execute()
    )
    row = result.data[0] if result.data else {}
    last_value = row.get("last_game_date")
    last_day = date.fromisoformat(str(last_value)[:10]) if last_value else None
    current = int(row.get("current_daily_streak", 0) or 0)
    longest = int(row.get("longest_daily_streak", 0) or 0)

    if last_day == today:
        return
    if last_day == today - timedelta(days=1):
        current += 1
    else:
        current = 1
    longest = max(longest, current)
    values = {
        "player_id": str(player_id),
        "current_daily_streak": current,
        "longest_daily_streak": longest,
        "last_game_date": today.isoformat(),
        "updated_at": utc_now()
    }
    table.upsert(values, on_conflict="player_id").execute()


# ============================================================
# MAIN WEBSITE
# ============================================================

@app.route("/")
def home():
    return render_template("index.html")


@app.route("/firebase-messaging-sw.js")
def firebase_messaging_service_worker():
    return send_from_directory(
        os.path.join(app.root_path, "static"),
        "firebase-messaging-sw.js",
        mimetype="application/javascript",
        max_age=0
    )


@app.route("/robots.txt")
def robots_txt():
    rules = """User-agent: *
Allow: /
Disallow: /api/
Disallow: /health

Sitemap: https://mouseslip-chess-1.onrender.com/sitemap.xml
"""
    return app.response_class(rules, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url>
<loc>https://mouseslip-chess-1.onrender.com/</loc>
<changefreq>weekly</changefreq>
<priority>1.0</priority>
</url>
</urlset>"""

    return app.response_class(
        xml,
        mimetype="application/xml"
    )


# ============================================================
# ACCOUNTS
# ============================================================

@app.route("/api/register", methods=["POST"])
def register():
    try:
        data = request.get_json(silent=True) or {}

        username = str(
            data.get("username", "")
        ).strip().lower()

        password = str(data.get("password", ""))

        if not valid_username(username):
            return jsonify({
                "error": (
                    "Username must be 3–16 characters "
                    "and use only letters, numbers or underscores."
                )
            }), 400

        if len(password) < 8 or len(password) > 128:
            return jsonify({
                "error": "Password must be between 8 and 128 characters."
            }), 400

        if get_player_by_username(username):
            return jsonify({
                "error": "That username is already taken."
            }), 409

        result = supabase.table("players").insert({
            "username": username,
            "password_hash": generate_password_hash(password),
            "rating": 1000,
            "is_admin": False
        }).execute()

        if not result.data:
            raise Exception("Account was not created.")

        player = result.data[0]

        session.clear()
        session.permanent = True
        session["player_id"] = player["id"]

        return jsonify({
            "success": True,
            "player": account_response(player)
        })

    except Exception:
        return database_error("registration")


@app.route("/api/login", methods=["POST"])
def login():
    try:
        data = request.get_json(silent=True) or {}

        username = str(
            data.get("username", "")
        ).strip().lower()

        password = str(data.get("password", ""))

        player = get_player_by_username(username)

        if not player or not check_password_hash(
            player["password_hash"],
            password
        ):
            return jsonify({
                "error": "Incorrect username or password."
            }), 401

        session.clear()
        session.permanent = True
        session["player_id"] = player["id"]

        return jsonify({
            "success": True,
            "player": account_response(player)
        })

    except Exception:
        return database_error("login")


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True})


@app.route("/api/me")
def me():
    try:
        player = current_player()

        if not player:
            return jsonify({"logged_in": False})

        return jsonify({
            "logged_in": True,
            "player": account_response(player)
        })

    except Exception:
        return database_error("loading account")


@app.route("/api/change-username", methods=["POST"])
def change_username():
    try:
        player, error = require_player()

        if error:
            return error

        data = request.get_json(silent=True) or {}

        username = str(
            data.get("username", "")
        ).strip().lower()

        if not valid_username(username):
            return jsonify({
                "error": (
                    "Username must be 3–16 characters "
                    "and use only letters, numbers or underscores."
                )
            }), 400

        existing = get_player_by_username(username)

        if existing and existing["id"] != player["id"]:
            return jsonify({
                "error": "That username is already taken."
            }), 409

        result = (
            supabase.table("players")
            .update({"username": username})
            .eq("id", player["id"])
            .execute()
        )

        if not result.data:
            raise Exception("Username was not updated.")

        return jsonify({
            "success": True,
            "player": account_response(result.data[0])
        })

    except Exception:
        return database_error("changing username")


# ============================================================
# PLAYER PROFILES
# ============================================================

@app.route("/api/profile/<username>")
def player_profile(username):
    try:
        username = str(username).strip().lower()

        result = (
            supabase.table("players")
            .select("id, username, rating, created_at")
            .eq("username", username)
            .limit(1)
            .execute()
        )

        if not result.data:
            return jsonify({
                "error": "Player not found."
            }), 404

        player = result.data[0]
        stats = dict(get_combined_player_stats(player["id"]))
        bot_results = supabase.table("mouseslip_bot_game_results").select(
            "id,game_mode,bot_difficulty,won,mouseslips,king_captures,survival_rounds,created_at"
        ).eq("player_id", str(player["id"])).order("created_at", desc=True).limit(500).execute().data or []
        # Survival outcomes are browser-reported and are not verified game results.
        # Keep them out of ordinary bot-game totals and win-rate calculations.
        verified_mode_results = [
            item for item in bot_results
            if item.get("game_mode") != "survival"
        ]
        bot_games = len(verified_mode_results)
        bot_wins = sum(1 for item in verified_mode_results if item.get("won"))
        bot_slips = sum(int(item.get("mouseslips", 0) or 0) for item in verified_mode_results)
        stats["games_played"] = int(stats.get("games_played", 0) or 0) + bot_games
        stats["wins"] = int(stats.get("wins", 0) or 0) + bot_wins
        stats["losses"] = max(0, stats["games_played"] - stats["wins"])
        stats["win_rate"] = round((stats["wins"] / stats["games_played"]) * 100, 1) if stats["games_played"] else 0
        stats["mouseslips"] = int(stats.get("mouseslips", 0) or 0) + bot_slips
        stats["bot_games"] = bot_games
        stats["bot_win_rates"] = {}
        for item in verified_mode_results:
            key = str(item.get("bot_difficulty", 1))
            value = stats["bot_win_rates"].setdefault(key, {"games": 0, "wins": 0})
            value["games"] += 1
            value["wins"] += 1 if item.get("won") else 0
        for value in stats["bot_win_rates"].values():
            value["win_rate"] = round((value["wins"] / value["games"]) * 100, 1) if value["games"] else 0
        stats["survival_best_round"] = max(
            (int(item.get("survival_rounds", 0) or 0) for item in bot_results if item.get("game_mode") == "survival"),
            default=0
        )
        stats["survival_best_verified"] = False
        puzzle_profile = supabase.table("player_profiles").select(
            "puzzle_current_streak,puzzle_longest_streak"
        ).eq("player_id", str(player["id"])).limit(1).execute()
        puzzle_profile_data = puzzle_profile.data[0] if puzzle_profile.data else {}
        stats["puzzle_current_streak"] = int(puzzle_profile_data.get("puzzle_current_streak", 0) or 0)
        stats["puzzle_longest_streak"] = int(puzzle_profile_data.get("puzzle_longest_streak", 0) or 0)

        all_players = (
            supabase.table("players")
            .select("id, rating")
            .order("rating", desc=True)
            .execute()
        )

        rank = 1

        for item in all_players.data or []:
            if item["id"] == player["id"]:
                break
            rank += 1

        achievements_result = (
            supabase.table("player_achievements")
            .select("*")
            .eq("player_id", player["id"])
            .execute()
        )
        achievement_rows = achievements_result.data or []
        killer_result = (
            supabase.table("player_killer_progress")
            .select("piece_type, king_captures")
            .eq("player_id", player["id"])
            .execute()
        )
        killer_progress = {
            item["piece_type"]: int(item.get("king_captures", 0) or 0)
            for item in (killer_result.data or [])
        }
        achievement_ids = [
            item.get("achievement_id") for item in achievement_rows
            if item.get("achievement_id")
        ]
        if achievement_ids:
            catalog_result = (
                supabase.table("achievements")
                .select("*")
                .in_("id", achievement_ids)
                .execute()
            )
            catalog = {
                str(item["id"]): item
                for item in (catalog_result.data or [])
            }
            for item in achievement_rows:
                detail = catalog.get(str(item.get("achievement_id")), {})
                item["name"] = detail.get("name") or item.get("name") or "Achievement"
                item["description"] = detail.get("description") or item.get("description") or ""
                item["icon"] = detail.get("icon") or item.get("icon") or "🏅"
        achievement_rows.extend(get_unlocked_achievements(player["id"]))
        viewer = current_player()
        history_query = (
            supabase.table("match_history")
            .select("*")
            .or_(
                f"white_player.eq.{player['id']},"
                f"black_player.eq.{player['id']}"
            )
            .order("created_at", desc=True)
            .limit(100)
        )
        # Players can review all their own games. Other visitors only see
        # public games; private-lobby replays are never exposed by username search.
        if not viewer or str(viewer["id"]) != str(player["id"]):
            history_query = history_query.eq("is_private", False)
        history_result = history_query.execute()
        profile_data = get_player_profile_data(player["id"])
        profile = {
            "id": player["id"],
            "username": player["username"],
            "rating": player["rating"],
            "rank": rank,
            "created_at": player.get("created_at"),
            "stats": stats,
            **profile_data
        }
        return jsonify({
            "profile": profile,
            "player": profile,
            "stats": stats,
            "achievements": achievement_rows,
            "killer_progress": killer_progress,
            "history": history_result.data or [],
            "bot_history": bot_results
        })

    except Exception:
        return database_error("loading player profile")


@app.route("/api/players/search")
def search_players():
    try:
        query_text = str(request.args.get("q", "")).strip().lower()[:16]
        if len(query_text) < 2:
            return jsonify({"players": []})
        result = (
            supabase.table("players")
            .select("id, username, rating")
            .ilike("username", f"%{query_text}%")
            .order("username")
            .limit(20)
            .execute()
        )
        players = result.data or []
        ids = [str(item["id"]) for item in players]
        profiles = {}
        if ids:
            profile_result = (
                supabase.table("player_profiles")
                .select("player_id, avatar_type, avatar_value, current_daily_streak")
                .in_("player_id", ids)
                .execute()
            )
            profiles = {str(row["player_id"]): row for row in (profile_result.data or [])}
        for item in players:
            profile = profiles.get(str(item["id"]), {})
            item["avatar"] = {
                "type": profile.get("avatar_type") or "preset",
                "value": profile.get("avatar_value") or "pawn"
            }
            item["daily_streak"] = int(profile.get("current_daily_streak", 0) or 0)
        return jsonify({"players": players})
    except Exception:
        return database_error("searching players")


@app.route("/api/player/daily-activity", methods=["POST"])
def record_daily_activity():
    try:
        player, error = require_player()
        if error:
            return error
        record_daily_game(player["id"])
        return jsonify({"success": True, **get_player_profile_data(player["id"])})
    except Exception:
        return database_error("recording daily game activity")


@app.route("/api/player/avatar", methods=["POST"])
def update_player_avatar():
    try:
        player, error = require_player()
        if error:
            return error
        data = request.get_json(silent=True) or {}
        avatar_type = str(data.get("type", "preset"))
        avatar_value = str(data.get("value", "pawn"))
        presets = {"pawn", "knight", "bishop", "rook", "queen", "king", "crown", "star", "flame", "lightning"}
        if avatar_type == "preset":
            if avatar_value not in presets:
                return jsonify({"error": "Choose an avatar from the platform collection."}), 400
        elif avatar_type == "upload":
            import base64
            import binascii
            match = re.fullmatch(r"data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=]+)", avatar_value)
            if not match:
                return jsonify({"error": "Upload a PNG, JPG, GIF or WebP image."}), 400
            try:
                image_bytes = base64.b64decode(match.group(2), validate=True)
            except (ValueError, binascii.Error):
                return jsonify({"error": "That image could not be read."}), 400
            if not image_bytes or len(image_bytes) > 2 * 1024 * 1024:
                return jsonify({"error": "Images must be 2 MB or smaller."}), 400
            mime = match.group(1)
            valid_image = (
                (mime == "image/png" and image_bytes.startswith(b"\x89PNG\r\n\x1a\n")) or
                (mime == "image/jpeg" and image_bytes.startswith(b"\xff\xd8\xff")) or
                (mime == "image/webp" and image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP") or
                (mime == "image/gif" and image_bytes[:6] in (b"GIF87a", b"GIF89a"))
            )
            if not valid_image:
                return jsonify({"error": "The file contents do not match a supported image."}), 400
        else:
            return jsonify({"error": "Invalid avatar type."}), 400

        profile_table = supabase.table("player_profiles")
        player_id = str(player["id"])
        existing = (
            profile_table.select("player_id")
            .eq("player_id", player_id)
            .limit(1)
            .execute()
        )
        avatar_update = {
            "avatar_type": avatar_type,
            "avatar_value": avatar_value,
            "updated_at": utc_now()
        }
        if existing.data:
            profile_table.update(avatar_update).eq("player_id", player_id).execute()
        else:
            profile_table.insert({
                "player_id": player_id,
                **avatar_update
            }).execute()

        # Read the saved values back so the UI only reports success if they persisted.
        saved = (
            profile_table.select("avatar_type, avatar_value")
            .eq("player_id", player_id)
            .limit(1)
            .execute()
        )
        if not saved.data or saved.data[0].get("avatar_type") != avatar_type or saved.data[0].get("avatar_value") != avatar_value:
            return jsonify({"error": "The avatar could not be confirmed as saved. Please try again."}), 500
        return jsonify({"success": True, "avatar": {"type": avatar_type, "value": avatar_value}})
    except Exception:
        return database_error("saving account avatar")


@app.route("/api/player/stats")
def my_stats():
    try:
        player, error = require_player()

        if error:
            return error

        return jsonify({
            "username": player["username"],
            "rating": player["rating"],
            "stats": get_combined_player_stats(player["id"])
        })

    except Exception:
        return database_error("loading player statistics")


# ============================================================
# GLOBAL LEADERBOARD
# ============================================================

@app.route("/api/leaderboard")
def leaderboard():
    try:
        search = str(
            request.args.get("q", "")
        ).strip()[:16]

        query = (
            supabase.table("players")
            .select("id, username, rating")
        )

        if search:
            query = query.ilike(
                "username",
                f"%{search}%"
            )

        result = (
            query
            .order("rating", desc=True)
            .order("username")
            .limit(100)
            .execute()
        )

        players = result.data or []
        player_ids = [str(item["id"]) for item in players]
        profiles = {}
        if player_ids:
            profile_result = (
                supabase.table("player_profiles")
                .select("player_id, avatar_type, avatar_value")
                .in_("player_id", player_ids)
                .execute()
            )
            profiles = {str(row["player_id"]): row for row in (profile_result.data or [])}
        for index, player in enumerate(players, start=1):
            player["rank"] = index
            profile = profiles.get(str(player["id"]), {})
            player["avatar"] = {
                "type": profile.get("avatar_type") or "preset",
                "value": profile.get("avatar_value") or "pawn"
            }

        return jsonify({"players": players})

    except Exception:
        return database_error("loading leaderboard")


# ============================================================
# MATCH HISTORY
# ============================================================

@app.route("/api/player/history")
def match_history():
    try:
        player, error = require_player()

        if error:
            return error

        result = (
            supabase.table("match_history")
            .select("*")
            .or_(
                f"white_player.eq.{player['id']},"
                f"black_player.eq.{player['id']}"
            )
            .order("created_at", desc=True)
            .limit(100)
            .execute()
        )

        return jsonify({
            "games": result.data or []
        })

    except Exception:
        return database_error("loading match history")


@app.route("/api/match/<match_id>")
def get_match_details(match_id):
    try:
        result = (
            supabase.table("match_history")
            .select("*")
            .eq("match_id", match_id)
            .limit(1)
            .execute()
        )

        if not result.data:
            return jsonify({
                "error": "Game not found."
            }), 404

        game = result.data[0]
        if game.get("is_private"):
            viewer = current_player()
            viewer_id = str(viewer["id"]) if viewer else ""
            participants = {
                str(game.get("white_player") or ""),
                str(game.get("black_player") or "")
            }
            if viewer_id not in participants:
                return jsonify({"error": "This private game can only be reviewed by its players."}), 403

        return jsonify({
            "game": game
        })

    except Exception:
        return database_error("loading game details")


# ============================================================
# PUBLIC COMMUNITY COMMENTS
# ============================================================

@app.route("/api/comments", methods=["GET", "POST"])
def comments():
    try:
        if request.method == "GET":
            result = (
                supabase.table("comments")
                .select("id, username, message, created_at")
                .order("created_at", desc=True)
                .limit(50)
                .execute()
            )

            return jsonify({
                "comments": result.data or []
            })

        player, error = require_player()

        if error:
            return error

        data = request.get_json(silent=True) or {}

        message = str(
            data.get("message", "")
        ).strip()

        if not message or len(message) > 500:
            return jsonify({
                "error": "Comments must be between 1 and 500 characters."
            }), 400

        result = supabase.table("comments").insert({
            "player_id": player["id"],
            "username": player["username"],
            "message": message
        }).execute()

        return jsonify({
            "success": True,
            "comment": result.data[0] if result.data else None
        })

    except Exception:
        return database_error("comments")


# ============================================================
# PRIVATE FEEDBACK AND ADMIN INBOX
# ============================================================

@app.route("/api/feedback", methods=["POST"])
def send_feedback():
    try:
        player, error = require_player()

        if error:
            return error

        data = request.get_json(silent=True) or {}

        message = str(
            data.get("message", "")
        ).strip()

        if not message or len(message) > 2000:
            return jsonify({
                "error": "Feedback must be between 1 and 2000 characters."
            }), 400

        supabase.table("feedback").insert({
            "player_id": player["id"],
            "username": player["username"],
            "message": message
        }).execute()

        return jsonify({"success": True})

    except Exception:
        return database_error("sending feedback")


@app.route("/api/admin/feedback")
def admin_feedback():
    try:
        player, error = require_admin()

        if error:
            return error

        result = (
            supabase.table("feedback")
            .select("*")
            .order("created_at", desc=True)
            .limit(100)
            .execute()
        )

        return jsonify({
            "feedback": result.data or []
        })

    except Exception:
        return database_error("loading feedback inbox")


@app.route(
    "/api/admin/feedback/<int:feedback_id>/reply",
    methods=["POST"]
)
def reply_feedback(feedback_id):
    try:
        player, error = require_admin()

        if error:
            return error

        data = request.get_json(silent=True) or {}

        reply = str(
            data.get("reply", "")
        ).strip()

        if not reply or len(reply) > 2000:
            return jsonify({
                "error": "Replies must be between 1 and 2000 characters."
            }), 400

        result = (
            supabase.table("feedback")
            .update({
                "admin_reply": reply,
                "replied_at": utc_now()
            })
            .eq("id", feedback_id)
            .execute()
        )

        return jsonify({
            "success": True,
            "feedback": result.data or []
        })

    except Exception:
        return database_error("replying to feedback")


# ============================================================
# FRIEND REQUESTS
# ============================================================

@app.route("/api/friends", methods=["GET", "POST"])
def friends():
    try:
        player, error = require_player()

        if error:
            return error

        if request.method == "GET":
            result = (
                supabase.table("friend_requests")
                .select("*")
                .or_(
                    f"sender_id.eq.{player['id']},"
                    f"receiver_id.eq.{player['id']}"
                )
                .order("created_at", desc=True)
                .limit(200)
                .execute()
            )

            records = result.data or []
            friends_list = []
            incoming = []
            outgoing = []
            for item in records:
                status = item.get("status")
                if status == "accepted":
                    other_id = (
                        item["receiver_id"]
                        if item.get("sender_id") == player["id"]
                        else item["sender_id"]
                    )
                    other = get_player_by_id(other_id)
                    if other:
                        friends_list.append({
                            "id": other["id"],
                            "username": other["username"]
                        })
                elif status == "pending":
                    if item.get("receiver_id") == player["id"]:
                        sender = get_player_by_id(item.get("sender_id"))
                        if sender:
                            incoming.append({
                                "id": item["id"],
                                "username": sender["username"]
                            })
                    elif item.get("sender_id") == player["id"]:
                        receiver = get_player_by_id(item.get("receiver_id"))
                        if receiver:
                            outgoing.append({
                                "id": item["id"],
                                "username": receiver["username"]
                            })
            return jsonify({
                "friends": friends_list,
                "requests": incoming,
                "outgoing_requests": outgoing
            })

        data = request.get_json(silent=True) or {}

        username = str(
            data.get("username", "")
        ).strip().lower()

        target = get_player_by_username(username)

        if not target:
            return jsonify({
                "error": "Player not found."
            }), 404

        if target["id"] == player["id"]:
            return jsonify({
                "error": "You cannot add yourself."
            }), 400

        existing = (
            supabase.table("friend_requests")
            .select("id")
            .or_(
                f"and(sender_id.eq.{player['id']},"
                f"receiver_id.eq.{target['id']}),"
                f"and(sender_id.eq.{target['id']},"
                f"receiver_id.eq.{player['id']})"
            )
            .limit(1)
            .execute()
        )

        if existing.data:
            return jsonify({
                "error": "A request already exists."
            }), 409

        result = supabase.table("friend_requests").insert({
            "sender_id": player["id"],
            "receiver_id": target["id"],
            "status": "pending"
        }).execute()

        return jsonify({
            "success": True,
            "request": result.data[0] if result.data else None
        })

    except Exception:
        return database_error("friend requests")


@app.route(
    "/api/friends/<request_id>/respond",
    methods=["POST"]
)
def respond_friend_request(request_id):
    try:
        player, error = require_player()

        if error:
            return error

        data = request.get_json(silent=True) or {}

        action = str(
            data.get("action", "")
        ).lower()

        if action not in ("accept", "decline"):
            return jsonify({
                "error": "Choose accept or decline."
            }), 400

        status = (
            "accepted" if action == "accept"
            else "declined"
        )

        result = (
            supabase.table("friend_requests")
            .update({"status": status})
            .eq("id", request_id)
            .eq("receiver_id", player["id"])
            .eq("status", "pending")
            .execute()
        )

        if not result.data:
            return jsonify({
                "error": "Request not found or already handled."
            }), 404

        return jsonify({"success": True})

    except Exception:
        return database_error("responding to friend request")


# ============================================================
# PLAYER CUSTOMISATION
# ============================================================

@app.route(
    "/api/player/customization",
    methods=["GET", "POST"]
)
def customization():
    try:
        player, error = require_player()

        if error:
            return error

        if request.method == "GET":
            result = (
                supabase.table("player_customizations")
                .select("*")
                .eq("player_id", player["id"])
                .limit(1)
                .execute()
            )

            settings = result.data[0] if result.data else {
                "board_theme": "classic",
                "piece_theme": "classic",
                "background_theme": "midnight"
            }

            return jsonify({
                "customization": settings
            })

        data = request.get_json(silent=True) or {}

        board = str(
            data.get("board_theme", "classic")
        )

        pieces = str(
            data.get("piece_theme", "classic")
        )
        background = str(data.get("background_theme", "midnight"))
        background_url = str(data.get("background_url", "")).strip()[:1000]
        if background_url and (not background_url.startswith("https://") or any(ch in background_url for ch in ['"', "'", "(", ")", "<", ">", "\\", " "])):
            return jsonify({"error": "Background image must be a direct HTTPS URL without spaces or special CSS characters."}), 400

        allowed_boards = {
            "classic", "blue", "green", "purple", "dark",
            "wood", "red", "teal", "marble"
        }
        allowed_backgrounds = {
            "midnight", "slate", "forest", "sand", "violet"
        }

        allowed_pieces = {
            "classic", "modern", "bold", "mono", "outline", "simple"
        }

        if board not in allowed_boards:
            return jsonify({
                "error": "Invalid board theme."
            }), 400

        if pieces not in allowed_pieces:
            return jsonify({
                "error": "Invalid piece theme."
            }), 400

        if background not in allowed_backgrounds:
            return jsonify({
                "error": "Invalid background theme."
            }), 400

        values = {
            "player_id": player["id"],
            "board_theme": board,
            "piece_theme": pieces,
            "background_theme": background,
            "background_url": background_url
        }

        existing = (
            supabase.table("player_customizations")
            .select("player_id")
            .eq("player_id", player["id"])
            .limit(1)
            .execute()
        )

        if existing.data:
            result = (
                supabase.table("player_customizations")
                .update(values)
                .eq("player_id", player["id"])
                .execute()
            )
        else:
            result = (
                supabase.table("player_customizations")
                .insert(values)
                .execute()
            )

        return jsonify({
            "success": True,
            "customization": (
                result.data[0] if result.data else values
            )
        })

    except Exception:
        return database_error("saving customisation")


# ============================================================
# ACHIEVEMENTS
# ============================================================

@app.route("/api/player/achievements")
def player_achievements():
    try:
        player, error = require_player()

        if error:
            return error

        result = (
            supabase.table("player_achievements")
            .select("*")
            .eq("player_id", player["id"])
            .order("unlocked_at", desc=True)
            .execute()
        )

        killer_result = (
            supabase.table("player_killer_progress")
            .select("piece_type, king_captures")
            .eq("player_id", player["id"])
            .execute()
        )
        achievement_rows = result.data or []
        achievement_rows.extend(get_unlocked_achievements(player["id"]))
        return jsonify({
            "achievements": achievement_rows,
            "killer_progress": {
                item["piece_type"]: int(item.get("king_captures", 0) or 0)
                for item in (killer_result.data or [])
            }
        })

    except Exception:
        return database_error("loading achievements")


# ============================================================
# SEASONAL LEADERBOARD
# ============================================================

@app.route("/api/seasonal-leaderboard")
def seasonal_leaderboard():
    try:
        now = datetime.now(timezone.utc)

        month_start = now.replace(
            day=1,
            hour=0,
            minute=0,
            second=0,
            microsecond=0
        ).isoformat()

        games = (
            supabase.table("match_history")
            .select("winner_id")
            .gte("created_at", month_start)
            .execute()
        )

        wins = {}

        for game in games.data or []:
            winner = game.get("winner_id")

            if winner:
                wins[winner] = wins.get(winner, 0) + 1

        players_result = (
            supabase.table("players")
            .select("id, username, rating")
            .execute()
        )

        players = []

        for player in players_result.data or []:
            count = wins.get(player["id"], 0)

            if count:
                players.append({
                    "id": player["id"],
                    "username": player["username"],
                    "rating": player["rating"],
                    "monthly_wins": count
                })

        players.sort(
            key=lambda p: (
                -p["monthly_wins"],
                -p["rating"],
                p["username"]
            )
        )

        for index, player in enumerate(players, start=1):
            player["rank"] = index

        return jsonify({
            "players": players[:100]
        })

    except Exception:
        return database_error("loading seasonal leaderboard")


# ============================================================
# HALL OF FAME
# ============================================================

@app.route("/api/hall-of-fame")
def hall_of_fame():
    try:
        highest = (
            supabase.table("players")
            .select("id, username, rating")
            .order("rating", desc=True)
            .limit(10)
            .execute()
        )

        stats_result = (
            supabase.table("player_stats")
            .select("*")
            .execute()
        )

        stats = stats_result.data or []

        player_ids = [
            item["player_id"]
            for item in stats
        ]

        names = {}

        if player_ids:
            player_result = (
                supabase.table("players")
                .select("id, username")
                .in_("id", player_ids)
                .execute()
            )

            names = {
                p["id"]: p["username"]
                for p in player_result.data or []
            }

        def leaders(field):
            ordered = sorted(
                stats,
                key=lambda item: int(item.get(field) or 0),
                reverse=True
            )

            result = []

            for item in ordered[:10]:
                player_id = item["player_id"]

                if player_id in names:
                    result.append({
                        "username": names[player_id],
                        "value": item.get(field, 0)
                    })

            return result

        most_games = leaders("games_played")
        return jsonify({
            "highest_rated": highest.data or [],
            "longest_win_streaks": leaders("longest_win_streak"),
            "most_games_played": most_games,
            "most_games": most_games
        })

    except Exception:
        return database_error("loading Hall of Fame")


# ============================================================
# PART 2 STARTS BELOW
# ============================================================
# ============================================================
# CHESS ENGINE
# ============================================================

FILES = "abcdefgh"
PROMOTIONS = ["q", "r", "b", "n"]


def initial_board():
    return [
        list("rnbqkbnr"),
        list("pppppppp"),
        list("........"),
        list("........"),
        list("........"),
        list("........"),
        list("PPPPPPPP"),
        list("RNBQKBNR")
    ]


def inside(r, c):
    return 0 <= r < 8 and 0 <= c < 8


def piece_color(piece):
    if piece == ".":
        return None
    return "white" if piece.isupper() else "black"


def opponent(color):
    return "black" if color == "white" else "white"


def square_name(r, c):
    return FILES[c] + str(8 - r)


def parse_square(square):
    if not isinstance(square, str) or len(square) != 2:
        return None

    if square[0] not in FILES or square[1] not in "12345678":
        return None

    return 8 - int(square[1]), FILES.index(square[0])


def copy_board(board):
    return [row[:] for row in board]


def get_piece(board, r, c):
    if not inside(r, c):
        return "."
    return board[r][c]


def is_enemy(board, r, c, color):
    piece = get_piece(board, r, c)
    return piece != "." and piece_color(piece) != color


KNIGHT_STEPS = [
    (-2, -1), (-2, 1),
    (-1, -2), (-1, 2),
    (1, -2), (1, 2),
    (2, -1), (2, 1)
]

KING_STEPS = [
    (-1, -1), (-1, 0), (-1, 1),
    (0, -1), (0, 1),
    (1, -1), (1, 0), (1, 1)
]

ROOK_DIRS = [
    (-1, 0), (1, 0), (0, -1), (0, 1)
]

BISHOP_DIRS = [
    (-1, -1), (-1, 1), (1, -1), (1, 1)
]


def pseudo_moves(board, r, c, rights=None, en_passant=None):
    piece = get_piece(board, r, c)

    if piece == ".":
        return []

    color = piece_color(piece)
    kind = piece.lower()
    moves = []

    def add(nr, nc):
        if not inside(nr, nc):
            return

        target = board[nr][nc]

        if target == "." or piece_color(target) != color:
            moves.append((nr, nc))

    if kind == "p":
        direction = -1 if color == "white" else 1
        start_row = 6 if color == "white" else 1

        nr = r + direction

        if inside(nr, c) and board[nr][c] == ".":
            moves.append((nr, c))

            nr2 = r + 2 * direction

            if (
                r == start_row
                and inside(nr2, c)
                and board[nr2][c] == "."
            ):
                moves.append((nr2, c))

        for dc in (-1, 1):
            nr = r + direction
            nc = c + dc

            if inside(nr, nc):
                target = board[nr][nc]

                if target != "." and piece_color(target) != color:
                    moves.append((nr, nc))

                if en_passant == (nr, nc):
                    moves.append((nr, nc))

    elif kind == "n":
        for dr, dc in KNIGHT_STEPS:
            add(r + dr, c + dc)

    elif kind == "k":
        for dr, dc in KING_STEPS:
            add(r + dr, c + dc)

        if rights:
            row = 7 if color == "white" else 0

            if r == row and c == 4:
                rook = "R" if color == "white" else "r"

                if rights.get(color + "_kingside"):
                    if (
                        board[row][5] == "."
                        and board[row][6] == "."
                        and board[row][7] == rook
                    ):
                        moves.append((row, 6))

                if rights.get(color + "_queenside"):
                    if (
                        board[row][1] == "."
                        and board[row][2] == "."
                        and board[row][3] == "."
                        and board[row][0] == rook
                    ):
                        moves.append((row, 2))

    elif kind in ("r", "b", "q"):
        directions = []

        if kind in ("r", "q"):
            directions.extend(ROOK_DIRS)

        if kind in ("b", "q"):
            directions.extend(BISHOP_DIRS)

        for dr, dc in directions:
            nr, nc = r + dr, c + dc

            while inside(nr, nc):
                target = board[nr][nc]

                if target == ".":
                    moves.append((nr, nc))
                else:
                    if piece_color(target) != color:
                        moves.append((nr, nc))
                    break

                nr += dr
                nc += dc

    return moves


def update_castling_rights(rights, piece, start, end):
    rights = dict(rights or {})

    r, c = start
    nr, nc = end
    color = piece_color(piece)

    if piece.lower() == "k":
        rights[color + "_kingside"] = False
        rights[color + "_queenside"] = False

    if piece.lower() == "r":
        if color == "white":
            if (r, c) == (7, 0):
                rights["white_queenside"] = False
            if (r, c) == (7, 7):
                rights["white_kingside"] = False
        else:
            if (r, c) == (0, 0):
                rights["black_queenside"] = False
            if (r, c) == (0, 7):
                rights["black_kingside"] = False

    if (nr, nc) == (7, 0):
        rights["white_queenside"] = False
    if (nr, nc) == (7, 7):
        rights["white_kingside"] = False
    if (nr, nc) == (0, 0):
        rights["black_queenside"] = False
    if (nr, nc) == (0, 7):
        rights["black_kingside"] = False

    return rights


def apply_move(board, start, end, promotion="q", en_passant=None):
    board = copy_board(board)

    r, c = start
    nr, nc = end

    piece = board[r][c]
    target = board[nr][nc]

    if piece == ".":
        raise ValueError("No piece on starting square.")

    color = piece_color(piece)
    kind = piece.lower()

    board[r][c] = "."

    if (
        kind == "p"
        and en_passant == (nr, nc)
        and c != nc
        and target == "."
    ):
        board[r][nc] = "."

    if kind == "k" and abs(nc - c) == 2:
        if nc == 6:
            board[r][5] = board[r][7]
            board[r][7] = "."
        else:
            board[r][3] = board[r][0]
            board[r][0] = "."

    if kind == "p" and nr in (0, 7):
        promotion = str(promotion).lower()

        if promotion not in PROMOTIONS:
            promotion = "q"

        piece = promotion.upper() if color == "white" else promotion

    board[nr][nc] = piece

    new_ep = None

    if kind == "p" and abs(nr - r) == 2:
        new_ep = ((r + nr) // 2, c)

    return board, new_ep, target


def legal_destinations(board, r, c, rights=None, en_passant=None):
    return pseudo_moves(
        board,
        r,
        c,
        rights,
        en_passant
    )


# ============================================================
# MAKE MOVE — RECORDS INTENDED AND ACTUAL DESTINATIONS
# ============================================================

def make_move(
    room,
    start,
    end,
    promotion="q",
    player_id=None,
    intended_end=None
):
    board = room["board"]

    r, c = start
    nr, nc = end

    piece = board[r][c]

    if piece == ".":
        raise ValueError("Empty starting square.")

    color = piece_color(piece)

    destinations = pseudo_moves(
        board,
        r,
        c,
        room["rights"],
        room.get("en_passant")
    )

    if end not in destinations:
        raise ValueError("Illegal destination.")

    if intended_end is None:
        intended_end = end

    if intended_end not in destinations:
        raise ValueError("Your intended destination is not legal.")

    # The browser sends the intended destination and a provisional legal
    # destination for compatibility. The server independently selects the
    # actual random slip below, so clients cannot choose a favourable outcome.
    if piece.lower() == "n":
        intended_direction = (intended_end[0] > r) - (intended_end[0] < r)
        alternatives = [
            destination for destination in destinations
            if destination != intended_end
            and ((destination[0] > r) - (destination[0] < r)) == intended_direction
        ]
    else:
        # Non-knight slips must land next to the intended destination.
        alternatives = [
            destination for destination in destinations
            if destination != intended_end
            and abs(destination[0] - intended_end[0]) <= 1
            and abs(destination[1] - intended_end[1]) <= 1
        ]

    # The server, not the browser, chooses the random mouseslip destination.
    # This prevents a player from choosing a favourable alternative manually.
    # The chosen destination and seed are stored with the move for exact replay.
    random_seed = secrets.randbits(63)
    move_rng = random.Random(random_seed)
    if alternatives:
        end = move_rng.choice(alternatives)
    else:
        end = intended_end

    # Save the position that would have resulted from the exact intended
    # destination. Analysis can compare this with the actual slipped position.
    intended_fen_board, _, _ = apply_move(
        board, start, intended_end, promotion, room.get("en_passant")
    )

    nr, nc = end

    # Promotion itself also mouseslips: selecting one piece results in
    # a randomly selected different promotion piece.
    if piece.lower() == "p" and nr in (0, 7):
        promotion = move_rng.choice([
            option for option in PROMOTIONS if option != promotion
        ])

    old_en_passant = room.get("en_passant")

    # Correctly detect normal captures and en passant captures.
    captured_piece = board[nr][nc]

    if (
        piece.lower() == "p"
        and old_en_passant == (nr, nc)
        and c != nc
        and captured_piece == "."
    ):
        captured_piece = board[r][nc]

    # Keep a complete explanation with every move so the move list,
    # analysis panel and replay can reproduce why the destination was eligible.
    all_destinations = list(destinations)
    eligible_destinations = list(alternatives)
    excluded_destinations = []
    destination_eligibility = []
    for destination in all_destinations:
        destination_name = square_name(destination[0], destination[1])
        destination_row, destination_col = destination
        is_en_passant_destination = (
            piece.lower() == "p"
            and tuple(room.get("en_passant") or ()) == destination
            and c != destination_col
            and board[destination_row][destination_col] == "."
        )
        is_capture_destination = (
            board[destination_row][destination_col] != "."
            or is_en_passant_destination
        )
        if destination == intended_end:
            status = "intended"
            reason = "This was the destination you intended; it is not counted as an alternative."
        elif destination in eligible_destinations:
            status = "eligible"
            reason = (
                "Eligible: the knight slip continues in the permitted forward rank direction."
                if piece.lower() == "n" else
                "Eligible: this legal square is within one square of the intended destination."
            )
        else:
            status = "excluded"
            reason = (
                "Excluded by the knight exception: this square goes behind the piece or does not continue in the intended rank direction."
                if piece.lower() == "n" else
                "Excluded because this legal square is more than one square away from the intended destination."
            )
            excluded_destinations.append({
                "square": destination_name,
                "reason": reason
            })
        if is_capture_destination:
            reason += " This destination is also a legal capture."
        destination_eligibility.append({
            "square": destination_name,
            "status": status,
            "reason": reason,
            "capture": is_capture_destination
        })

    # The server determines whether the move slipped.
    slipped = intended_end != end
    probability = (1 / len(eligible_destinations)) if eligible_destinations else 0
    slip_explanation = (
        f"{len(eligible_destinations)} eligible alternative destination(s); "
        f"each had a {probability:.1%} selection chance."
        if eligible_destinations else
        "No eligible alternative destination existed, so the intended square was used."
    )

    new_board, new_ep, _ = apply_move(
        board,
        start,
        end,
        promotion,
        old_en_passant
    )

    room["rights"] = update_castling_rights(
        room["rights"],
        piece,
        start,
        end
    )

    room["board"] = new_board
    room["en_passant"] = new_ep
    room["turn"] = opponent(color)

    move = {
        "from": square_name(r, c),
        "to": square_name(nr, nc),
        "intended_to": square_name(
            intended_end[0],
            intended_end[1]
        ),
        "piece": piece,
        "player_id": player_id,
        "random_seed": random_seed,
        "slipped": slipped,
        "eligible_destinations": [
            square_name(destination[0], destination[1])
            for destination in eligible_destinations
        ],
        "excluded_destinations": excluded_destinations,
        "destination_eligibility": destination_eligibility,
        "slip_probability": probability,
        "slip_explanation": slip_explanation,
        "captured": captured_piece != ".",
        "captured_piece": captured_piece,
        "promotion": (
            promotion
            if piece.lower() == "p" and nr in (0, 7)
            else None
        ),
        "fen_board": new_board,
        "intended_fen_board": intended_fen_board
    }

    room["moves"].append(move)

    return move


# ============================================================
# GAME ROOMS
# ============================================================

def new_room(
    white,
    black,
    seconds,
    increment,
    rated,
    white_id=None,
    black_id=None,
    tournament_id=None,
    tournament_match_id=None,
    private=False,
    starting_position=None,
    starting_side="white",
    starting_rights=None
):
    code = "".join(
        secrets.choice(string.ascii_uppercase + string.digits)
        for _ in range(6)
    )

    while code in rooms:
        code = "".join(
            secrets.choice(string.ascii_uppercase + string.digits)
            for _ in range(6)
        )

    now = time.time()

    room = {
        "code": code,
        "match_id": str(uuid.uuid4()),
        "white": white,
        "black": black,
        "white_id": white_id,
        "black_id": black_id,
        "board": copy_board(starting_position) if starting_position is not None else initial_board(),
        "starting_position": copy_board(starting_position) if starting_position is not None else initial_board(),
        "starting_side": starting_side,
        "rights": dict(starting_rights) if starting_rights is not None else ({
            "white_kingside": True,
            "white_queenside": True,
            "black_kingside": True,
            "black_queenside": True
        } if starting_position is None else {
            "white_kingside": False,
            "white_queenside": False,
            "black_kingside": False,
            "black_queenside": False
        }),
        "en_passant": None,
        "turn": starting_side,
        "moves": [],
        "halfmove_clock": 0,
        "position_counts": {},
        "seconds": max(1, int(seconds)),
        "increment": max(0, int(increment)),
        "white_time": max(1, int(seconds)),
        "black_time": max(1, int(seconds)),
        "last": time.monotonic(),
        "started": now,
        # A private lobby's clock must not run until the second player joins.
        "active": bool(black),
        "over": False,
        "rated": bool(rated),
        "unlimited": int(seconds) == 0,
        "last_clock_emit": time.monotonic(),
        "tournament_id": tournament_id,
        "tournament_match_id": tournament_match_id,
        "private": bool(private)
    }

    room["position_counts"][position_key(room)] = 1
    rooms[code] = room

    if white:
        sid_room[white] = code

    if black:
        sid_room[black] = code

    return room


def position_key(room):
    return (
        tuple("".join(row) for row in room["board"]),
        room["turn"],
        tuple(sorted(room["rights"].items())),
        tuple(room["en_passant"]) if room.get("en_passant") else None
    )


def replay_tournament_room(room):
    room["board"] = initial_board()
    room["rights"] = {
        "white_kingside": True, "white_queenside": True,
        "black_kingside": True, "black_queenside": True
    }
    room["en_passant"] = None
    room["turn"] = "white"
    room["moves"] = []
    room["halfmove_clock"] = 0
    room["position_counts"] = {position_key(room): 1}
    room["white_time"] = room["seconds"]
    room["black_time"] = room["seconds"]
    room["last"] = time.monotonic()
    room["last_clock_emit"] = time.monotonic()
    room["match_id"] = str(uuid.uuid4())
    room["over"] = False
    room["active"] = True
    room.pop("winner", None)
    room.pop("reason", None)
    socketio.emit("match_replayed", {
        "message": "Draw by the 50-move rule or threefold repetition. The tournament match is restarting."
    }, room=room["code"])
    socketio.emit("game_started", room_snapshot(room), room=room["code"])


def room_snapshot(room):
    return {
        "room": room["code"],
        "board": room["board"],
        "turn": room["turn"],
        "white_time": room["white_time"],
        "black_time": room["black_time"],
        "increment": room["increment"],
        "rated": room["rated"],
        "unlimited": room["unlimited"],
        "tournament": bool(room.get("tournament_match_id")),
        "over": room["over"],
        "moves": room["moves"]
    }




ACHIEVEMENT_DEFINITIONS = {
    "first_victory": {
        "name": "First Victory",
        "description": "Win your first game.",
        "icon": "🏆"
    },
    "getting_started": {
        "name": "Getting Started",
        "description": "Play 10 games.",
        "icon": "🎮"
    },
    "veteran": {
        "name": "Veteran",
        "description": "Play 100 games.",
        "icon": "⭐"
    },
    "winning_streak": {
        "name": "Perfect Record",
        "description": "Win 5 games in a row.",
        "icon": "🔥"
    },
    "king_hunter": {
        "name": "King Hunter",
        "description": "Capture 10 kings.",
        "icon": "👑"
    },
    "daily_dedication": {
        "name": "Daily Player",
        "description": "Complete 7 Daily Challenges.",
        "icon": "📅"
    },
    "online_champion": {
        "name": "Online Champion",
        "description": "Win 25 online games.",
        "icon": "👑"
    },
    "tournament_debut": {
        "name": "Tournament Debut",
        "description": "Play your first tournament match, win or lose.",
        "icon": "🏅"
    },
    "rating_rush": {
        "name": "Rating Rush",
        "description": "Finish a tournament with at least 30 more rating points than when you entered.",
        "icon": "⚡"
    }
}


def unlock_player_achievement(player_id, achievement_key):
    definition = ACHIEVEMENT_DEFINITIONS.get(achievement_key)
    if not player_id or not definition:
        return

    try:
        table = supabase.table("player_achievement_unlocks")
        existing = (
            table.select("id")
            .eq("player_id", player_id)
            .eq("achievement_key", achievement_key)
            .limit(1)
            .execute()
        )
        if existing.data:
            return

        table.insert({
            "player_id": player_id,
            "achievement_key": achievement_key
        }).execute()
    except Exception:
        app.logger.exception(
            "Could not unlock achievement %s for player %s.",
            achievement_key,
            player_id
        )


def check_player_achievements(player_id):
    if not player_id:
        return

    try:
        stats = get_player_stats(player_id)
        online_games = int(stats.get("games_played", 0) or 0)
        online_wins = int(stats.get("wins", 0) or 0)
        bot_rows = supabase.table("mouseslip_bot_game_results").select(
            "won,king_captures"
        ).eq("player_id", player_id).execute().data or []
        games = online_games + len(bot_rows)
        wins = online_wins + sum(1 for row in bot_rows if row.get("won"))
        streak = int(
            stats.get("longest_win_streak", 0)
            or stats.get("longest_win_streak", 0)
            or 0
        )

        if wins >= 1:
            unlock_player_achievement(player_id, "first_victory")
        if games >= 10:
            unlock_player_achievement(player_id, "getting_started")
        if games >= 100:
            unlock_player_achievement(player_id, "veteran")
        if streak >= 5:
            unlock_player_achievement(player_id, "winning_streak")
        if online_wins >= 25:
            unlock_player_achievement(player_id, "online_champion")

        daily = (
            supabase.table("daily_challenge_queue_completions")
            .select("id", count="exact")
            .eq("player_id", player_id)
            .execute()
        )
        if int(daily.count or 0) >= 7:
            unlock_player_achievement(player_id, "daily_dedication")

        killer_result = (
            supabase.table("player_killer_progress")
            .select("king_captures")
            .eq("player_id", player_id)
            .execute()
        )
        total_king_captures = sum(
            int(row.get("king_captures", 0) or 0)
            for row in (killer_result.data or [])
        ) + sum(int(row.get("king_captures", 0) or 0) for row in bot_rows)
        if total_king_captures >= 10:
            unlock_player_achievement(player_id, "king_hunter")
    except Exception:
        app.logger.exception(
            "Could not evaluate achievements for player %s.",
            player_id
        )


def get_unlocked_achievements(player_id):
    try:
        result = (
            supabase.table("player_achievement_unlocks")
            .select("achievement_key, unlocked_at")
            .eq("player_id", player_id)
            .execute()
        )
        unlocked = []
        for row in result.data or []:
            definition = ACHIEVEMENT_DEFINITIONS.get(row.get("achievement_key"))
            if definition:
                unlocked.append({
                    "achievement_id": row["achievement_key"],
                    "name": definition["name"],
                    "description": definition["description"],
                    "icon": definition["icon"],
                    "unlocked_at": row.get("unlocked_at")
                })
        return unlocked
    except Exception:
        app.logger.exception(
            "Could not load achievements for player %s.",
            player_id
        )
        return []


def record_killer_awards(moves):
    """Count king captures by the piece that made them for each logged-in player."""
    piece_names = {"r": "rook", "n": "knight", "b": "bishop", "q": "queen", "p": "pawn", "k": "king"}
    for move in moves or []:
        captured_piece = str(move.get("captured_piece") or ".")
        piece = str(move.get("piece") or ".").lower()
        player_id = move.get("player_id")
        if captured_piece.lower() != "k" or piece not in piece_names or not player_id:
            continue
        try:
            table = supabase.table("player_killer_progress")
            existing = (
                table.select("king_captures")
                .eq("player_id", player_id)
                .eq("piece_type", piece_names[piece])
                .limit(1)
                .execute()
            )
            if existing.data:
                count = int(existing.data[0].get("king_captures", 0) or 0) + 1
                table.update({"king_captures": count, "updated_at": utc_now()}) \
                    .eq("player_id", player_id) \
                    .eq("piece_type", piece_names[piece]).execute()
            else:
                table.insert({"player_id": player_id, "piece_type": piece_names[piece], "king_captures": 1}).execute()
        except Exception:
            app.logger.exception("Could not update Killer award progress for player %s.", player_id)


def finish_room(code, winner, reason):
    with lock:
        room = rooms.get(code)

        if not room or room["over"]:
            return

        room["over"] = True
        room["active"] = False
        room["winner"] = winner
        room["reason"] = reason

        match_id = room["match_id"]

        winner_id = (
            room["white_id"] if winner == "white"
            else room["black_id"] if winner == "black"
            else None
        )

        try:
            supabase.rpc(
                "finalize_match",
                {
                    "p_match_id": match_id,
                    "p_white": room["white_id"],
                    "p_black": room["black_id"],
                    "p_winner_side": {"white": "w", "black": "b"}.get(winner),
                    "p_reason": reason,
                    "p_rated": room["rated"],
                    "p_moves": room["moves"]
                }
            ).execute()
            supabase.table("match_history").update({
                "starting_position": room.get("starting_position") or initial_board(),
                "starting_side": room.get("starting_side", "white")
            }).eq("match_id", match_id).execute()

        except Exception:
            app.logger.exception(
                "Could not save completed match through finalize_match."
            )

        # All private-lobby games are saved to featured-game/history data, but
        # their replay visibility is restricted to the players themselves.
        if room.get("private"):
            try:
                existing_history = (
                    supabase.table("match_history")
                    .select("match_id")
                    .eq("match_id", match_id)
                    .limit(1)
                    .execute()
                )
                if existing_history.data:
                    supabase.table("match_history").update({
                        "is_private": True
                    }).eq("match_id", match_id).execute()
                else:
                    supabase.table("match_history").insert({
                        "match_id": match_id,
                        "white_player": room.get("white_id"),
                        "black_player": room.get("black_id"),
                        "winner_id": winner_id,
                        "winner_side": {"white": "w", "black": "b"}.get(winner),
                        "reason": reason,
                        "rated": bool(room.get("rated")),
                        "moves": room.get("moves", []),
                        "starting_position": room.get("starting_position") or initial_board(),
                        "starting_side": room.get("starting_side", "white"),
                        "is_private": True,
                        "created_at": utc_now()
                    }).execute()
            except Exception:
                app.logger.exception(
                    "Could not save private-lobby game to match history."
                )

        for player_id in (room.get("white_id"), room.get("black_id")):
            if player_id:
                try:
                    record_daily_game(player_id)
                except Exception:
                    app.logger.exception("Could not update daily streak for player %s.", player_id)

        # Only logged-in players have saved achievements and Killer Awards.
        record_killer_awards(room.get("moves", []))
        for player_id in (room.get("white_id"), room.get("black_id")):
            if player_id:
                check_player_achievements(player_id)

        ratings = {}

        for side in ("white", "black"):
            player_id = room.get(side + "_id")

            if player_id:
                try:
                    player = get_player_by_id(player_id)
                    if player:
                        ratings[side] = player["rating"]
                except Exception:
                    pass

        result = {
            "winner": winner,
            "reason": reason,
            "match_id": match_id,
            "ratings": ratings
        }

        socketio.emit(
            "match_result",
            result,
            room=code
        )

        if room.get("tournament_match_id") and winner_id:
            # Both players earn Tournament Debut after completing their first
            # tournament match, regardless of who won.
            for player_id in (room.get("white_id"), room.get("black_id")):
                if player_id:
                    unlock_player_achievement(player_id, "tournament_debut")

            complete_tournament_match(
                room["tournament_match_id"],
                winner_id
            )


# ============================================================
# CLOCKS
# ============================================================

def advance_room_clock(room, now=None):
    """Apply elapsed server time to the side whose turn is active."""
    if room["over"] or not room["active"] or room["unlimited"]:
        return False

    now = time.monotonic() if now is None else now
    elapsed = max(0.0, now - room["last"])
    room["last"] = now
    clock_key = room["turn"] + "_time"
    room[clock_key] = max(0.0, room[clock_key] - elapsed)
    return room[clock_key] <= 0


def clock_worker():
    while True:
        socketio.sleep(0.25)

        with lock:
            now = time.monotonic()

            for code, room in list(rooms.items()):
                if room["over"] or not room["active"]:
                    continue

                if room["unlimited"]:
                    room["last"] = now
                    continue

                if advance_room_clock(room, now):
                    losing_side = room["turn"]
                    finish_room(code, opponent(losing_side), "time")

                if (
                    not room["over"]
                    and now - room.get("last_clock_emit", 0) >= 1
                ):
                    room["last_clock_emit"] = now
                    socketio.emit(
                        "clock_update",
                        {
                            "white_time": max(0, room["white_time"]),
                            "black_time": max(0, room["black_time"]),
                            "turn": room["turn"]
                        },
                        room=code
                    )


# ============================================================
# SOCKET PRESENCE, SPECTATING, FRIEND INVITES AND REMATCHES
# ============================================================

def restore_player_game(player):
    if not player:
        return
    for code, room in list(rooms.items()):
        if room.get("over"):
            continue
        side = next((s for s in ("white", "black") if room.get(s + "_id") == player["id"]), None)
        if not side:
            continue
        old_sid = room.get(side)
        timer = disconnect_timers.pop((code, side), None)
        if timer:
            timer.cancel()
        if old_sid:
            sid_room.pop(old_sid, None)
        room[side] = request.sid
        sid_room[request.sid] = code
        player_sids[player["id"]] = request.sid
        join_room(code)
        emit("reconnected_game", {"message": "Reconnected to your game."})
        emit("game_started", room_snapshot(room))
        break


def expire_disconnected_game(code, side, old_sid):
    with lock:
        room = rooms.get(code)
        if not room or room.get("over") or room.get(side) != old_sid:
            return
        disconnect_timers.pop((code, side), None)
        finish_room(code, opponent(side), "disconnect timeout")


@socketio.on("connect")
def socket_connected(auth=None):
    online_sids.add(request.sid)
    player = current_player()
    if player:
        player_sids[player["id"]] = request.sid
        connected_sids.add(request.sid)
        restore_player_game(player)
    socketio.emit("online_count", {"count": len(online_sids)})


@socketio.on("register_presence")
def register_socket_presence():
    player = current_player()
    if player:
        player_sids[player["id"]] = request.sid
        connected_sids.add(request.sid)
        restore_player_game(player)


@socketio.on("unregister_presence")
def unregister_socket_presence():
    player = current_player()
    if player and player_sids.get(player["id"]) == request.sid:
        player_sids.pop(player["id"], None)
    connected_sids.discard(request.sid)


@socketio.on("request_game_state")
def request_game_state(data):
    code = str((data or {}).get("room", "")).strip().upper()
    room = rooms.get(code)
    if not room or room["over"]:
        emit("match_error", {"error": "Game is no longer active."})
        return
    if sid_room.get(request.sid) != code and spectator_rooms.get(request.sid) != code:
        emit("match_error", {"error": "You are not allowed to view this game."})
        return
    emit("game_started", room_snapshot(room))


@socketio.on("spectate_game")
def spectate_game(data):
    code = str((data or {}).get("room", "")).strip().upper()
    room = rooms.get(code)
    if not room or room["over"] or room.get("private") or not room.get("black"):
        emit("spectator_error", {"error": "This game cannot be spectated."})
        return
    spectator_rooms[request.sid] = code
    join_room(code)
    emit("game_started", room_snapshot(room))


@socketio.on("request_rematch")
def request_rematch(data):
    code = str((data or {}).get("room", "")).strip().upper()
    room = rooms.get(code)
    if not room or not room["over"] or room.get("tournament_match_id"):
        emit("rematch_error", {"error": "A rematch is not available."})
        return
    if request.sid not in (room.get("white"), room.get("black")):
        emit("rematch_error", {"error": "You were not a player in this game."})
        return
    opponent_sid = room["black"] if room["white"] == request.sid else room["white"]
    if not opponent_sid or sid_room.get(opponent_sid) != code:
        emit("rematch_error", {"error": "Your opponent is no longer connected."})
        return
    rematch_requests[code] = request.sid
    player = current_player()
    socketio.emit("rematch_offer", {
        "room": code,
        "username": player["username"] if player else "Your opponent"
    }, to=opponent_sid)
    emit("rematch_status", {"message": "Rematch request sent."})


@socketio.on("respond_rematch")
def respond_rematch(data):
    data = data or {}
    code = str(data.get("room", "")).strip().upper()
    room = rooms.get(code)
    requester_sid = rematch_requests.get(code)
    if not room or not room["over"] or not requester_sid or requester_sid == request.sid:
        emit("rematch_error", {"error": "This rematch request is no longer available."})
        return
    if request.sid not in (room.get("white"), room.get("black")):
        emit("rematch_error", {"error": "You were not a player in this game."})
        return
    if not data.get("accept"):
        rematch_requests.pop(code, None)
        socketio.emit("rematch_status", {"message": "Your opponent declined the rematch."}, to=requester_sid)
        return
    if sid_room.get(requester_sid) != code or sid_room.get(request.sid) != code:
        rematch_requests.pop(code, None)
        emit("rematch_error", {"error": "Both players must still be connected."})
        return

    rematch_requests.pop(code, None)
    if random.choice([True, False]):
        white_sid, black_sid = requester_sid, request.sid
        white_id, black_id = room["white_id"] if room["white"] == requester_sid else room["black_id"], room["black_id"] if room["black"] == request.sid else room["white_id"]
    else:
        white_sid, black_sid = request.sid, requester_sid
        white_id, black_id = room["white_id"] if room["white"] == request.sid else room["black_id"], room["white_id"] if room["white"] == requester_sid else room["black_id"]

    seconds = 0 if room["unlimited"] else room["seconds"]
    new_game = new_room(
        white_sid, black_sid, seconds, room["increment"], room["rated"],
        white_id, black_id, private=room.get("private", False)
    )
    join_room(new_game["code"], sid=white_sid)
    join_room(new_game["code"], sid=black_sid)
    for side, sid, opponent_id in (
        ("white", white_sid, black_id),
        ("black", black_sid, white_id)
    ):
        opponent = get_player_by_id(opponent_id)
        socketio.emit("match_found", {
            "room": new_game["code"],
            "color": side,
            "seconds": seconds,
            "increment": new_game["increment"],
            "rated": new_game["rated"],
            "unlimited": new_game["unlimited"],
            "opponent": opponent["username"] if opponent else "Opponent"
        }, to=sid)
    socketio.emit("game_started", room_snapshot(new_game), room=new_game["code"])


@socketio.on("invite_friend")
def invite_friend(data):
    player, error = require_player()
    if error:
        emit("invite_error", {"error": "Log in before inviting a friend."})
        return
    friend_id = str((data or {}).get("friend_id", "")).strip()
    if not friend_id or friend_id == player["id"]:
        emit("invite_error", {"error": "Choose a valid friend."})
        return
    friendship = (
        supabase.table("friend_requests")
        .select("id")
        .or_(
            f"and(sender_id.eq.{player['id']},receiver_id.eq.{friend_id}),"
            f"and(sender_id.eq.{friend_id},receiver_id.eq.{player['id']})"
        )
        .eq("status", "accepted")
        .limit(1)
        .execute()
    )
    if not friendship.data:
        emit("invite_error", {"error": "You can only invite accepted friends."})
        return
    target_sid = player_sids.get(friend_id)
    if not target_sid:
        emit("invite_error", {"error": "That friend is not online right now."})
        return
    invite_id = str(uuid.uuid4())
    game_invites[invite_id] = {
        "from_id": player["id"], "from_sid": request.sid,
        "to_id": friend_id, "seconds": 300, "increment": 0,
        "expires": time.time() + 120
    }
    socketio.emit("game_invite", {
        "invite_id": invite_id, "username": player["username"],
        "time_control": "5 minutes"
    }, to=target_sid)
    emit("invite_status", {"message": "Game invitation sent."})


@socketio.on("respond_game_invite")
def respond_game_invite(data):
    player, error = require_player()
    if error:
        emit("invite_error", {"error": "Log in before responding."})
        return
    data = data or {}
    invite_id = str(data.get("invite_id", ""))
    invite = game_invites.get(invite_id)
    if not invite or invite["to_id"] != player["id"] or invite["expires"] < time.time():
        game_invites.pop(invite_id, None)
        emit("invite_error", {"error": "This game invitation has expired."})
        return
    game_invites.pop(invite_id, None)
    inviter_sid = invite["from_sid"]
    if not data.get("accept"):
        socketio.emit("invite_declined", {"message": player["username"] + " declined your invitation."}, to=inviter_sid)
        return
    if player_sids.get(invite["from_id"]) != inviter_sid:
        emit("invite_error", {"error": "Your friend is no longer online."})
        return
    inviter = get_player_by_id(invite["from_id"])
    if not inviter:
        emit("invite_error", {"error": "The inviting account is unavailable."})
        return
    room = new_room(
        inviter_sid, request.sid, invite["seconds"], invite["increment"],
        False, invite["from_id"], player["id"], private=True
    )
    join_room(room["code"], sid=inviter_sid)
    join_room(room["code"], sid=request.sid)
    for side, sid, opponent_name in (
        ("white", inviter_sid, player["username"]),
        ("black", request.sid, inviter["username"])
    ):
        socketio.emit("match_found", {
            "room": room["code"], "color": side,
            "seconds": room["seconds"], "increment": room["increment"],
            "rated": False, "unlimited": False, "opponent": opponent_name
        }, to=sid)
    socketio.emit("game_started", room_snapshot(room), room=room["code"])


# ============================================================
# MATCHMAKING
# ============================================================

@app.route("/api/live-games")
def live_games():
    try:
        games = []
        for room in list(rooms.values()):
            if room["over"] or not room["active"] or room.get("private") or not room.get("black"):
                continue
            white = get_player_by_id(room.get("white_id"))
            black = get_player_by_id(room.get("black_id"))
            games.append({
                "room": room["code"],
                "white": white["username"] if white else "White",
                "black": black["username"] if black else "Black",
                "turn": room["turn"],
                "white_time": room["white_time"],
                "black_time": room["black_time"],
                "rated": room["rated"],
                "tournament": bool(room.get("tournament_match_id"))
            })
        return jsonify({"games": games})
    except Exception:
        return database_error("loading live games")


@app.route("/api/online/leave", methods=["POST"])
def leave_queue():
    player, error = require_player()

    if error:
        return error

    with lock:
        waiting_players[:] = [
            item for item in waiting_players
            if item.get("player_id") != player["id"]
        ]

    return jsonify({"success": True})


@socketio.on("find_match")
def find_match(data):
    player = current_player()

    if not player:
        emit("match_error", {
            "error": "Log in before playing online."
        })
        return

    data = data or {}

    try:
        seconds = int(data.get("seconds", 300))
        increment = int(data.get("increment", 0))
    except (TypeError, ValueError):
        emit("match_error", {"error": "Invalid time control."})
        return

    if seconds < 0 or seconds > 7200:
        emit("match_error", {"error": "Invalid time control."})
        return

    if increment < 0 or increment > 60:
        emit("match_error", {"error": "Invalid increment."})
        return

    with lock:
        waiting_players[:] = [
            item for item in waiting_players
            if item["sid"] != request.sid
            and item["player_id"] != player["id"]
        ]

        rating = int(player["rating"])
        now = time.time()

        opponent_entry = None
        fallback_entries = []

        for item in waiting_players:
            waited = now - item["joined"]
            allowed_difference = 200 + int(waited * 25)

            other_player = get_player_by_id(item["player_id"])

            if not other_player:
                continue

            if item["seconds"] != seconds or item["increment"] != increment:
                continue

            if abs(other_player["rating"] - rating) <= allowed_difference:
                opponent_entry = item
                break

            # After 30 seconds, stop restricting matchmaking by rating.
            if waited >= 30:
                fallback_entries.append(item)

        if opponent_entry is None and fallback_entries:
            opponent_entry = random.choice(fallback_entries)

        if opponent_entry:
            waiting_players.remove(opponent_entry)

            other_sid = opponent_entry["sid"]
            other_player = get_player_by_id(
                opponent_entry["player_id"]
            )

            if not other_player:
                emit("match_error", {
                    "error": "Opponent account unavailable."
                })
                return

            if random.choice([True, False]):
                white_sid, black_sid = request.sid, other_sid
                white_id, black_id = player["id"], other_player["id"]
            else:
                white_sid, black_sid = other_sid, request.sid
                white_id, black_id = other_player["id"], player["id"]

            room = new_room(
                white_sid,
                black_sid,
                seconds,
                increment,
                True,
                white_id,
                black_id
            )

            join_room(room["code"], sid=white_sid)
            join_room(room["code"], sid=black_sid)

            socketio.emit(
                "match_found",
                {
                    "room": room["code"],
                    "color": "white",
                    "seconds": seconds,
                    "increment": increment,
                    "rated": True,
                    "unlimited": room["unlimited"],
                    "opponent": other_player["username"]
                },
                to=white_sid
            )

            socketio.emit(
                "match_found",
                {
                    "room": room["code"],
                    "color": "black",
                    "seconds": seconds,
                    "increment": increment,
                    "rated": True,
                    "unlimited": room["unlimited"],
                    "opponent": player["username"]
                },
                to=black_sid
            )

        else:
            waiting_players.append({
                "sid": request.sid,
                "player_id": player["id"],
                "seconds": seconds,
                "increment": increment,
                "joined": now
            })

            emit("queue_joined", {
                "message": "Searching for an opponent..."
            })


# ============================================================
# PRIVATE LOBBIES
# ============================================================

@socketio.on("create_private_lobby")
def create_private_lobby(data):
    player = current_player()

    if not player:
        emit("match_error", {
            "error": "Log in before creating a private game."
        })
        return

    data = data or {}

    rated = bool(data.get("rated", False))
    starting_position = data.get("starting_position")
    starting_side = str(data.get("side_to_move", "white"))
    starting_rights = data.get("castling_rights")
    if starting_side not in ("white", "black"):
        emit("match_error", {"error": "Invalid side to move."})
        return
    if starting_position is not None:
        allowed_pieces = {".", "p", "n", "b", "r", "q", "k", "P", "N", "B", "R", "Q", "K"}
        if (
            not isinstance(starting_position, list) or len(starting_position) != 8
            or any(not isinstance(row, list) or len(row) != 8 for row in starting_position)
            or any(piece not in allowed_pieces for row in starting_position for piece in row)
            or sum(piece == "K" for row in starting_position for piece in row) != 1
            or sum(piece == "k" for row in starting_position for piece in row) != 1
        ):
            emit("match_error", {"error": "Custom positions must be an 8 by 8 board with exactly one king of each colour."})
            return
        starting_rights = starting_rights if isinstance(starting_rights, dict) else {
            "white_kingside": False, "white_queenside": False,
            "black_kingside": False, "black_queenside": False
        }
        starting_rights = {
            key: bool(starting_rights.get(key, False))
            for key in ("white_kingside", "white_queenside", "black_kingside", "black_queenside")
        }

    try:
        seconds = int(data.get("seconds", 300))
        increment = int(data.get("increment", 0))
    except (TypeError, ValueError):
        emit("match_error", {"error": "Invalid time control."})
        return

    if seconds < 0 or seconds > 7200 or increment < 0 or increment > 60:
        emit("match_error", {
            "error": "Invalid time control."
        })
        return

    room = new_room(
        request.sid,
        None,
        seconds,
        increment,
        rated,
        player["id"],
        None,
        private=True,
        starting_position=starting_position,
        starting_side=starting_side,
        starting_rights=starting_rights
    )

    join_room(room["code"])

    emit("private_lobby_created", {
        "room": room["code"],
        "code": room["code"],
        "rated": rated,
        "seconds": seconds,
        "increment": increment
    })


@socketio.on("join_private_lobby")
def join_private_lobby(data):
    player = current_player()

    if not player:
        emit("match_error", {
            "error": "Log in before joining a private game."
        })
        return

    data = data or {}
    code = str(data.get("code", "")).strip().upper()

    with lock:
        room = rooms.get(code)

        if not room or room["over"]:
            emit("match_error", {
                "error": "Lobby not found."
            })
            return

        if room["black"]:
            emit("match_error", {
                "error": "This lobby is already full."
            })
            return

        if room["white_id"] == player["id"]:
            emit("match_error", {
                "error": "You cannot join your own lobby."
            })
            return

        room["black"] = request.sid
        room["black_id"] = player["id"]
        room["last"] = time.monotonic()
        room["active"] = True

        sid_room[request.sid] = code
        join_room(code)

        white_player = get_player_by_id(room["white_id"])

        socketio.emit(
            "match_found",
            {
                "room": code,
                "color": "white",
                "seconds": room["seconds"],
                "increment": room["increment"],
                "rated": room["rated"],
                "unlimited": room["unlimited"],
                "opponent": player["username"]
            },
            to=room["white"]
        )

        emit("match_found", {
            "room": code,
            "color": "black",
            "seconds": room["seconds"],
            "increment": room["increment"],
            "rated": room["rated"],
            "unlimited": room["unlimited"],
            "opponent": (
                white_player["username"]
                if white_player else "Opponent"
            )
        })

        socketio.emit(
            "game_started",
            room_snapshot(room),
            room=code
        )


# ============================================================
# TOURNAMENT MATCH CONNECTION
# ============================================================

@socketio.on("join_tournament_match")
def join_tournament_match(data):
    player = current_player()
    if not player:
        emit("match_error", {"error": "Log in before joining a tournament match."})
        return

    match_id = str((data or {}).get("match_id", "")).strip()
    if not match_id:
        emit("match_error", {"error": "Tournament match ID is missing."})
        return

    try:
        result = (
            supabase.table("tournament_matches")
            .select("*")
            .eq("id", match_id)
            .limit(1)
            .execute()
        )
        if not result.data:
            emit("match_error", {"error": "Tournament match not found."})
            return
        match = result.data[0]
        if player["id"] not in (match["player1_id"], match["player2_id"]):
            emit("match_error", {"error": "You are not part of this tournament match."})
            return
        if match.get("status") == "completed":
            emit("match_error", {"error": "This tournament match is complete."})
            return
        if match.get("status") not in ("ready", "playing"):
            emit("match_error", {"error": "This tournament round is not ready."})
            return
        if match.get("game_match_id"):
            emit("match_error", {"error": "This tournament match already has a game in progress."})
            return

        with tournament_lock:
            waiting = tournament_waiting.setdefault(match_id, {})
            waiting[player["id"]] = request.sid
            required = (match["player1_id"], match["player2_id"])
            if not all(player_id in waiting for player_id in required):
                emit("tournament_waiting", {
                    "message": "Waiting for your tournament opponent to open the match."
                })
                return

            white_sid = waiting[match["player1_id"]]
            black_sid = waiting[match["player2_id"]]
            white_player = get_player_by_id(match["player1_id"])
            black_player = get_player_by_id(match["player2_id"])
            if not white_player or not black_player:
                emit("match_error", {"error": "A tournament player account could not be loaded."})
                return

            room = new_room(
                white_sid, black_sid, 300, 0, False,
                match["player1_id"], match["player2_id"],
                match["tournament_id"], match_id
            )
            join_room(room["code"], sid=white_sid)
            join_room(room["code"], sid=black_sid)
            supabase.table("tournament_matches").update({
                "status": "playing",
                "game_match_id": room["match_id"]
            }).eq("id", match_id).execute()
            tournament_waiting.pop(match_id, None)

            socketio.emit("match_found", {
                "room": room["code"], "color": "white",
                "seconds": 300, "increment": 0, "rated": False,
                "unlimited": False, "tournament": True,
                "opponent": black_player["username"]
            }, to=white_sid)
            socketio.emit("match_found", {
                "room": room["code"], "color": "black",
                "seconds": 300, "increment": 0, "rated": False,
                "unlimited": False, "tournament": True,
                "opponent": white_player["username"]
            }, to=black_sid)
            socketio.emit("game_started", room_snapshot(room), room=room["code"])
    except Exception:
        app.logger.exception("Could not start tournament match.")
        emit("match_error", {"error": "Could not start the tournament match. Please try again."})


# ============================================================
# ONLINE MOVES — TRACKS INTENDED AND ACTUAL DESTINATIONS
# ============================================================

@socketio.on("online_move")
def online_move(data):
    data = data or {}

    with lock:
        code = sid_room.get(request.sid)
        room = rooms.get(code) if code else None

        if not room or room["over"] or not room["black"]:
            emit("move_error", {
                "error": "Game is not active."
            })
            return

        color = (
            "white" if room["white"] == request.sid
            else "black" if room["black"] == request.sid
            else None
        )

        # Reconcile the authoritative clock before accepting a move. This
        # prevents a move arriving between worker ticks from reviving an
        # already-expired clock.
        if advance_room_clock(room):
            losing_side = room["turn"]
            finish_room(code, opponent(losing_side), "time")
            emit("move_error", {"error": "Your clock has expired."})
            return

        if not color or color != room["turn"]:
            emit("move_error", {
                "error": "It is not your turn."
            })
            return

        start = parse_square(data.get("from"))
        end = parse_square(data.get("to"))

        intended_end = parse_square(
            data.get("intended_to", data.get("to"))
        )

        if not start or not end or not intended_end:
            emit("move_error", {
                "error": "Invalid square."
            })
            return

        piece = room["board"][start[0]][start[1]]

        if piece == "." or piece_color(piece) != color:
            emit("move_error", {
                "error": "You cannot move that piece."
            })
            return

        promotion = str(
            data.get("promotion", "q")
        ).lower()

        if promotion not in PROMOTIONS:
            promotion = "q"

        player_id = room.get(color + "_id")

        try:
            move = make_move(
                room,
                start,
                end,
                promotion,
                player_id,
                intended_end
            )
        except ValueError as exc:
            emit("move_error", {
                "error": str(exc)
            })
            return

        if not room["unlimited"]:
            if color == "white":
                room["white_time"] += room["increment"]
            else:
                room["black_time"] += room["increment"]

        room["last"] = time.monotonic()

        if color == "white":
            room["white_time"] = max(0, room["white_time"])
        else:
            room["black_time"] = max(0, room["black_time"])

        # Always broadcast the completed move first so both players and
        # spectators see the king capture on the board before the result.
        socketio.emit(
            "move_made",
            {
                "board": room["board"],
                "move": {
                    "from": move["from"],
                    "to": move["to"],
                    "piece": move["piece"],
                    "captured": move["captured_piece"],
                    "promotion": move["promotion"],
                    "intended_to": move.get("intended_to"),
                    "slipped": move.get("slipped", False),
                    "is_castle": (
                        str(move.get("piece", "")).lower() == "k"
                        and abs(parse_square(move["to"])[1] - parse_square(move["from"])[1]) == 2
                    )
                },
                "turn": room["turn"],
                "white_time": room["white_time"],
                "black_time": room["black_time"],
                "moves": room["moves"]
            },
            room=code
        )

        if move["captured_piece"] in ("k", "K"):
            finish_room(code, color, "king captured")
            return

        if str(move.get("piece", "")).lower() == "p" or move.get("captured_piece") != ".":
            room["halfmove_clock"] = 0
        else:
            room["halfmove_clock"] = int(room.get("halfmove_clock", 0)) + 1

        key = position_key(room)
        counts = room.setdefault("position_counts", {})
        counts[key] = counts.get(key, 0) + 1
        draw_reason = None
        if room["halfmove_clock"] >= 100:
            draw_reason = "50-move rule"
        elif counts[key] >= 3:
            draw_reason = "threefold repetition"

        if draw_reason:
            if room.get("tournament_match_id"):
                replay_tournament_room(room)
            else:
                finish_room(code, None, draw_reason)


# ============================================================
# RESIGNATION AND LEAVING
# ============================================================

@socketio.on("offer_draw")
def offer_draw():
    code = sid_room.get(request.sid)
    room = rooms.get(code) if code else None
    if not room or room["over"]:
        emit("draw_error", {"error": "There is no active game."})
        return
    if room.get("tournament_match_id"):
        emit("draw_error", {"error": "Draw offers are disabled in tournament matches."})
        return
    if request.sid not in (room.get("white"), room.get("black")):
        emit("draw_error", {"error": "Only players can offer a draw."})
        return
    opponent_sid = room["black"] if room["white"] == request.sid else room["white"]
    player = current_player()
    socketio.emit("draw_offer", {
        "room": code,
        "username": player["username"] if player else "Your opponent"
    }, to=opponent_sid)
    emit("draw_status", {"message": "Draw offer sent."})


@socketio.on("respond_draw")
def respond_draw(data):
    data = data or {}
    code = str(data.get("room", "")).strip().upper()
    room = rooms.get(code)
    if not room or room["over"] or room.get("tournament_match_id"):
        emit("draw_error", {"error": "Draw offers are unavailable for this game."})
        return
    if request.sid not in (room.get("white"), room.get("black")):
        emit("draw_error", {"error": "Only players can respond to a draw offer."})
        return
    if data.get("accept"):
        finish_room(code, None, "draw by agreement")
    else:
        socketio.emit("draw_status", {"message": "Your opponent declined the draw."}, room=code)


@socketio.on("resign")
def resign():
    code = sid_room.get(request.sid)
    room = rooms.get(code) if code else None

    if not room or room["over"]:
        return

    if room["white"] == request.sid:
        finish_room(code, "black", "resignation")
    elif room["black"] == request.sid:
        finish_room(code, "white", "resignation")


@socketio.on("leave_game")
def leave_game():
    spectator_code = spectator_rooms.pop(request.sid, None)
    if spectator_code:
        leave_room(spectator_code)
        return
    code = sid_room.get(request.sid)

    if not code:
        return

    with lock:
        room = rooms.get(code)

        if room and not room["over"] and room["black"]:
            if room["white"] == request.sid:
                finish_room(code, "black", "opponent left")
            elif room["black"] == request.sid:
                finish_room(code, "white", "opponent left")

        sid_room.pop(request.sid, None)
        leave_room(code)


@socketio.on("disconnect")
def disconnected():
    online_sids.discard(request.sid)
    with lock:
        connected_sids.discard(request.sid)
        for player_id, sid in list(player_sids.items()):
            if sid == request.sid:
                player_sids.pop(player_id, None)
        spectator_code = spectator_rooms.pop(request.sid, None)
        if spectator_code:
            leave_room(spectator_code)
        for invite_id, invite in list(game_invites.items()):
            if invite["from_sid"] == request.sid:
                game_invites.pop(invite_id, None)
        waiting_players[:] = [
            item for item in waiting_players
            if item["sid"] != request.sid
        ]
        for match_id, waiting in list(tournament_waiting.items()):
            for player_id, sid in list(waiting.items()):
                if sid == request.sid:
                    waiting.pop(player_id, None)
            if not waiting:
                tournament_waiting.pop(match_id, None)

        code = sid_room.get(request.sid)
        room = rooms.get(code) if code else None

        if room and not room["over"] and room["black"]:
            side = "white" if room["white"] == request.sid else "black" if room["black"] == request.sid else None
            if side:
                timer = threading.Timer(45, expire_disconnected_game, args=(code, side, request.sid))
                timer.daemon = True
                disconnect_timers[(code, side)] = timer
                timer.start()

        connected_sids.discard(request.sid)

    socketio.emit("online_count", {"count": len(online_sids)})


# ============================================================
# GAME CHAT
# ============================================================

@socketio.on("send_chat")
def send_chat(data):
    player = current_player()

    if not player:
        emit("chat_error", {
            "error": "Log in to send messages."
        })
        return

    data = data or {}

    code = sid_room.get(request.sid)
    room = rooms.get(code) if code else None

    if not room:
        return

    message = str(
        data.get("message", "")
    ).strip()

    if not message or len(message) > 300:
        return

    message_data = {
        "room": code,
        "player_id": player["id"],
        "username": player["username"],
        "message": message,
        "created_at": utc_now()
    }

    socketio.emit(
        "chat_message",
        message_data,
        room=code
    )

    try:
        supabase.table("game_messages").insert({
            "match_id": code,
            "player_id": player["id"],
            "username": player["username"],
            "message": message
        }).execute()
    except Exception:
        app.logger.exception("Could not save game chat.")


# ============================================================
# PART 3 STARTS BELOW
# ============================================================
# ============================================================
# TOURNAMENT HELPERS
# ============================================================

def current_month_start():
    today = datetime.now(RIYADH).date()
    return today.replace(day=1).isoformat()


def get_or_create_monthly_tournament():
    month = current_month_start()

    result = (
        supabase.table("monthly_tournaments")
        .select("*")
        .eq("month_start", month)
        .limit(1)
        .execute()
    )

    if result.data:
        return result.data[0]

    created = (
        supabase.table("monthly_tournaments")
        .insert({
            "month_start": month,
            "status": "registration"
        })
        .execute()
    )

    return created.data[0] if created.data else None


def tournament_entries(tournament_id):
    result = (
        supabase.table("tournament_entries")
        .select("*")
        .eq("tournament_id", tournament_id)
        .order("joined_at")
        .execute()
    )

    return result.data or []


def create_tournament_round(tournament, players, round_number):
    random.shuffle(players)

    match_rows = []

    for index in range(0, len(players), 2):
        player1 = players[index]
        player2 = players[index + 1]

        match_rows.append({
            "tournament_id": tournament["id"],
            "round_number": round_number,
            "match_number": index // 2 + 1,
            "player1_id": player1,
            "player2_id": player2,
            "status": "ready"
        })

    if match_rows:
        supabase.table("tournament_matches").insert(
            match_rows
        ).execute()


def start_tournament(tournament):
    with tournament_lock:
        existing = (
            supabase.table("monthly_tournaments")
            .select("*")
            .eq("id", tournament["id"])
            .limit(1)
            .execute()
        )

        if not existing.data:
            return

        tournament = existing.data[0]

        if tournament["status"] != "registration":
            return

        entries = tournament_entries(tournament["id"])
        scheduled = parse_tournament_datetime(tournament.get("scheduled_at"))

        if len(entries) != 32 or not all(item.get("is_ready") for item in entries):
            return
        if not scheduled or datetime.now(timezone.utc) < scheduled:
            return

        player_ids = [item["player_id"] for item in entries]
        random.shuffle(player_ids)

        for index, entry in enumerate(entries):
            supabase.table("tournament_entries").update({
                "seed": index + 1
            }).eq("id", entry["id"]).execute()

        supabase.table("monthly_tournaments").update({
            "status": "in_progress"
        }).eq("id", tournament["id"]).execute()

        create_tournament_round(tournament, player_ids, 1)


# ============================================================
# TOURNAMENT REGISTRATION
# ============================================================

@app.route("/api/tournament")
def tournament_info():
    try:
        tournament = get_or_create_monthly_tournament()

        if not tournament:
            return jsonify({
                "error": "Could not load tournament."
            }), 500

        entries = tournament_entries(tournament["id"])

        matches_result = (
            supabase.table("tournament_matches")
            .select("*")
            .eq("tournament_id", tournament["id"])
            .order("round_number")
            .order("match_number")
            .execute()
        )

        names = {}
        player_ids = set()

        for entry in entries:
            player_ids.add(entry["player_id"])

        for match in matches_result.data or []:
            if match.get("player1_id"):
                player_ids.add(match["player1_id"])

            if match.get("player2_id"):
                player_ids.add(match["player2_id"])

        for player_id in player_ids:
            player = get_player_by_id(player_id)

            if player:
                names[player_id] = player["username"]

        logged_in_player = current_player()
        my_entry = next(
            (item for item in entries
             if logged_in_player and item["player_id"] == logged_in_player["id"]),
            None
        )

        return jsonify({
            "tournament": tournament,
            "players": [
                {
                    "username": names.get(
                        item["player_id"],
                        "Player"
                    ),
                    "seed": item.get("seed"),
                    "eliminated_round": item.get("eliminated_round")
                }
                for item in entries
            ],
            "matches": matches_result.data or [],
            "player_names": names,
            "maximum_players": 32,
            "joined": len(entries),
            "ready": sum(1 for item in entries if item.get("is_ready")),
            "my_entry_joined": bool(my_entry),
            "my_entry_ready": bool(my_entry and my_entry.get("is_ready"))
        })

    except Exception:
        return database_error("loading tournament")


@app.route("/api/tournament/join", methods=["POST"])
def join_tournament():
    try:
        player, error = require_player()

        if error:
            return error

        tournament = get_or_create_monthly_tournament()

        if not tournament:
            return jsonify({
                "error": "Tournament unavailable."
            }), 500

        if tournament["status"] != "registration":
            return jsonify({
                "error": "This tournament has already started."
            }), 409

        entries = tournament_entries(tournament["id"])

        if any(
            item["player_id"] == player["id"]
            for item in entries
        ):
            return jsonify({
                "error": "You have already joined."
            }), 409

        if len(entries) >= 32:
            return jsonify({
                "error": "The tournament is full."
            }), 409

        supabase.table("tournament_entries").insert({
            "tournament_id": tournament["id"],
            "player_id": player["id"],
            "rating_before": int(player.get("rating", 1000) or 1000)
        }).execute()

        entries = tournament_entries(tournament["id"])

        return jsonify({
            "success": True,
            "joined": len(entries),
            "started": False
        })

    except Exception:
        return database_error("joining tournament")


@app.route("/api/tournament/ready", methods=["POST"])
def ready_for_tournament():
    try:
        player, error = require_player()
        if error:
            return error

        tournament = get_or_create_monthly_tournament()
        if not tournament or tournament.get("status") != "registration":
            return jsonify({"error": "Registration is closed."}), 409

        entries = tournament_entries(tournament["id"])
        entry = next(
            (item for item in entries if item["player_id"] == player["id"]),
            None
        )
        if not entry:
            return jsonify({"error": "Join the tournament before checking in."}), 409
        if len(entries) != 32:
            return jsonify({"error": "All 32 players must join before anyone can check in."}), 409

        if not entry.get("is_ready"):
            supabase.table("tournament_entries").update({
                "is_ready": True,
                "ready_at": utc_now()
            }).eq("id", entry["id"]).execute()

        entries = tournament_entries(tournament["id"])
        ready_count = sum(1 for item in entries if item.get("is_ready"))
        scheduled_at = tournament.get("scheduled_at")

        if ready_count == 32 and not scheduled_at:
            local_now = datetime.now(RIYADH)
            tournament_day = (local_now.date() + timedelta(days=7))
            scheduled_local = datetime(
                tournament_day.year, tournament_day.month, tournament_day.day,
                17, 0, 0, tzinfo=RIYADH
            )
            scheduled_at = scheduled_local.astimezone(timezone.utc).isoformat()
            supabase.table("monthly_tournaments").update({
                "scheduled_at": scheduled_at,
                "announcement_sent": False,
                "reminder_24h_sent": False,
                "reminder_1h_sent": False
            }).eq("id", tournament["id"]).execute()

            try:
                process_scheduled_tournaments()
            except Exception:
                app.logger.exception("Could not send tournament announcement.")

        return jsonify({
            "success": True,
            "ready": True,
            "ready_count": ready_count,
            "scheduled_at": scheduled_at
        })
    except Exception:
        return database_error("checking in for tournament")


@app.route("/api/push/subscribe", methods=["POST"])
def subscribe_push():
    try:
        player, error = require_player()
        if error:
            return error

        data = request.get_json(silent=True) or {}
        token = str(data.get("token", "")).strip()
        if not token or len(token) > 4096:
            return jsonify({"error": "Invalid notification token."}), 400

        supabase.table("push_subscriptions").upsert({
            "player_id": player["id"],
            "fcm_token": token,
            "updated_at": utc_now()
        }, on_conflict="fcm_token").execute()

        return jsonify({"success": True})
    except Exception:
        return database_error("saving push subscription")


@app.route("/api/push/unsubscribe", methods=["POST"])
def unsubscribe_push():
    try:
        player, error = require_player()
        if error:
            return error

        data = request.get_json(silent=True) or {}
        token = str(data.get("token", "")).strip()
        if token:
            supabase.table("push_subscriptions").delete().eq(
                "player_id", player["id"]
            ).eq("fcm_token", token).execute()

        return jsonify({"success": True})
    except Exception:
        return database_error("removing push subscription")


# ============================================================
# TOURNAMENT MATCH COMPLETION
# ============================================================

def award_tournament_rating_rush(tournament_id, player_id):
    """Award Rating Rush if the player's rating rose by at least 30 since joining."""
    try:
        entry_result = (
            supabase.table("tournament_entries")
            .select("rating_before")
            .eq("tournament_id", tournament_id)
            .eq("player_id", player_id)
            .limit(1)
            .execute()
        )
        if not entry_result.data:
            return

        rating_before = entry_result.data[0].get("rating_before")
        player = get_player_by_id(player_id)
        if rating_before is None or not player:
            return

        rating_gain = int(player.get("rating", 0) or 0) - int(rating_before)
        if rating_gain >= 30:
            unlock_player_achievement(player_id, "rating_rush")
    except Exception:
        app.logger.exception(
            "Could not evaluate Rating Rush for player %s.",
            player_id
        )


def complete_tournament_match(match_id, winner_id):
    with tournament_lock:
        result = (
            supabase.table("tournament_matches")
            .select("*")
            .eq("id", match_id)
            .limit(1)
            .execute()
        )

        if not result.data:
            return

        match = result.data[0]

        if match["status"] == "completed":
            return

        if winner_id not in (
            match["player1_id"],
            match["player2_id"]
        ):
            return

        supabase.table("tournament_matches").update({
            "winner_id": winner_id,
            "status": "completed",
            "completed_at": utc_now()
        }).eq("id", match_id).execute()

        loser_id = (
            match["player2_id"]
            if winner_id == match["player1_id"]
            else match["player1_id"]
        )

        supabase.table("tournament_entries").update({
            "eliminated_round": match["round_number"]
        }).eq(
            "tournament_id", match["tournament_id"]
        ).eq(
            "player_id", loser_id
        ).execute()

        award_tournament_rating_rush(match["tournament_id"], loser_id)

        round_matches = (
            supabase.table("tournament_matches")
            .select("*")
            .eq("tournament_id", match["tournament_id"])
            .eq("round_number", match["round_number"])
            .execute()
        )

        matches = round_matches.data or []

        # Wait until every match in this round is completed.
        if not matches or any(
            item["status"] != "completed"
            for item in matches
        ):
            return

        winners = [
            item["winner_id"]
            for item in matches
            if item.get("winner_id")
        ]

        if len(winners) == 1:
            supabase.table("monthly_tournaments").update({
                "status": "completed",
                "champion_id": winners[0]
            }).eq(
                "id", match["tournament_id"]
            ).execute()
            award_tournament_rating_rush(
                match["tournament_id"], winners[0]
            )
            return

        next_round = match["round_number"] + 1

        if next_round > 5:
            return

        create_tournament_round(
            {"id": match["tournament_id"]},
            winners,
            next_round
        )


# ============================================================
# TOURNAMENT GAME START
# ============================================================

@app.route(
    "/api/tournament/match/<match_id>/start",
    methods=["POST"]
)
def start_tournament_match(match_id):
    try:
        player, error = require_player()

        if error:
            return error

        result = (
            supabase.table("tournament_matches")
            .select("*")
            .eq("id", match_id)
            .limit(1)
            .execute()
        )

        if not result.data:
            return jsonify({
                "error": "Tournament match not found."
            }), 404

        match = result.data[0]

        if player["id"] not in (
            match["player1_id"],
            match["player2_id"]
        ):
            return jsonify({
                "error": "You are not in this match."
            }), 403

        if match["status"] == "completed":
            return jsonify({
                "error": "This match is already complete."
            }), 409

        if match["status"] not in ("ready", "playing"):
            return jsonify({
                "error": "This round is not ready."
            }), 409

        opponent_id = (
            match["player2_id"]
            if player["id"] == match["player1_id"]
            else match["player1_id"]
        )

        opponent_player = get_player_by_id(opponent_id)

        if not opponent_player:
            return jsonify({
                "error": "Opponent unavailable."
            }), 404

        return jsonify({
            "success": True,
            "opponent": opponent_player["username"],
            "match_id": match_id,
            "status": match["status"]
        })

    except Exception:
        return database_error("starting tournament match")


# ============================================================
# DAILY CHALLENGE QUEUE
# ============================================================

def active_daily_challenge():
    today = datetime.now(RIYADH).date().isoformat()
    active = (
        supabase.table("daily_challenge_queue")
        .select("*")
        .eq("published_date", today)
        .eq("status", "published")
        .limit(1)
        .execute()
    )
    if active.data:
        return active.data[0]

    pending = (
        supabase.table("daily_challenge_queue")
        .select("*")
        .eq("status", "pending")
        .order("created_at")
        .limit(1)
        .execute()
    )
    if not pending.data:
        return None

    challenge = pending.data[0]
    published = (
        supabase.table("daily_challenge_queue")
        .update({
            "status": "published",
            "published_date": today
        })
        .eq("id", challenge["id"])
        .eq("status", "pending")
        .execute()
    )
    if published.data:
        return published.data[0]

    retry = (
        supabase.table("daily_challenge_queue")
        .select("*")
        .eq("published_date", today)
        .eq("status", "published")
        .limit(1)
        .execute()
    )
    return retry.data[0] if retry.data else None


@app.route("/api/daily-challenge")
def daily_challenge():
    try:
        player = current_player()
        challenge = active_daily_challenge()
        if not challenge:
            return jsonify({"challenge": None, "completed": False, "queue_count": 0})

        completed = False
        if player:
            completion = (
                supabase.table("daily_challenge_queue_completions")
                .select("id")
                .eq("challenge_id", challenge["id"])
                .eq("player_id", player["id"])
                .limit(1)
                .execute()
            )
            completed = bool(completion.data)

        queue_result = (
            supabase.table("daily_challenge_queue")
            .select("id", count="exact")
            .eq("status", "pending")
            .execute()
        )
        return jsonify({
            "challenge": challenge,
            "completed": completed,
            "queue_count": queue_result.count or 0
        })
    except Exception:
        return database_error("loading daily challenge")


@app.route("/api/daily-challenge/submit", methods=["POST"])
def submit_daily_challenge():
    try:
        player, error = require_player()
        if error:
            return error

        data = request.get_json(silent=True) or {}
        position = data.get("position")
        goal = str(data.get("goal", "")).title()
        difficulty = data.get("difficulty")
        side_to_move = str(data.get("side_to_move", "white")).lower()
        title = str(data.get("title", "")).strip()[:80]

        allowed_pieces = set("KQRBNPkqrbnp.")
        if (
            not isinstance(position, list)
            or len(position) != 8
            or any(not isinstance(row, list) or len(row) != 8 for row in position)
            or any(piece not in allowed_pieces for row in position for piece in row)
        ):
            return jsonify({"error": "The board position is invalid."}), 400

        flat = [piece for row in position for piece in row]
        if flat.count("K") != 1 or flat.count("k") != 1:
            return jsonify({"error": "A position must contain exactly one white king and one black king."}), 400
        if goal not in ("Win", "Lose"):
            return jsonify({"error": "Choose Win or Lose."}), 400
        if difficulty not in (1, 2, 3, 4):
            return jsonify({"error": "Choose a valid bot difficulty."}), 400
        if side_to_move not in ("white", "black"):
            return jsonify({"error": "Choose which colour moves first."}), 400

        created = supabase.table("daily_challenge_queue").insert({
            "created_by": player["id"],
            "creator_username": player["username"],
            "title": title or f"{goal} against the {['', 'Easy', 'Normal', 'Hard', 'Expert'][difficulty]} bot",
            "position": position,
            "goal": goal,
            "difficulty": difficulty,
            "side_to_move": side_to_move,
            "status": "pending"
        }).execute()

        if not created.data:
            raise Exception("Challenge submission did not return a row.")

        queue_result = (
            supabase.table("daily_challenge_queue")
            .select("id", count="exact")
            .eq("status", "pending")
            .execute()
        )
        return jsonify({
            "success": True,
            "queue_count": queue_result.count or 0
        })
    except Exception:
        return database_error("submitting daily challenge")


@app.route("/api/daily-challenge/complete", methods=["POST"])
def complete_daily_challenge():
    try:
        player, error = require_player()
        if error:
            return error

        challenge = active_daily_challenge()
        if not challenge:
            return jsonify({"error": "No daily challenge today."}), 404

        existing = (
            supabase.table("daily_challenge_queue_completions")
            .select("id")
            .eq("challenge_id", challenge["id"])
            .eq("player_id", player["id"])
            .limit(1)
            .execute()
        )
        if existing.data:
            return jsonify({"success": True, "already_completed": True})

        supabase.table("daily_challenge_queue_completions").insert({
            "challenge_id": challenge["id"],
            "player_id": player["id"]
        }).execute()
        check_player_achievements(player["id"])
        return jsonify({"success": True})
    except Exception:
        return database_error("completing daily challenge")


# ============================================================
# FEATURED GAMES
# ============================================================

@app.route("/api/game-of-the-day")
def game_of_the_day():
    try:
        # Use a bounded recent sample so the homepage stays responsive.
        result = (
            supabase.table("match_history")
            .select("*")
            .order("created_at", desc=True)
            .limit(1000)
            .execute()
        )
        games = result.data or []

        if not games:
            return jsonify({
                "game": None,
                "most_mouseslips": None,
                "fewest_mouseslips": None
            })

        def move_list(game):
            moves = game.get("moves") or []
            if isinstance(moves, str):
                try:
                    moves = json.loads(moves)
                except (TypeError, ValueError):
                    return []
            return moves if isinstance(moves, list) else []

        def slip_count(game):
            return sum(
                1 for move in move_list(game)
                if isinstance(move, dict) and bool(move.get("slipped"))
            )

        # The same random game is shown throughout each Saudi calendar day.
        today = datetime.now(RIYADH).date().isoformat()
        daily_random = random.Random(today)
        game_of_day = daily_random.choice(games)

        counts = [(game, slip_count(game)) for game in games]
        most_count = max(count for _, count in counts)
        fewest_count = min(count for _, count in counts)
        most_games = [game for game, count in counts if count == most_count]
        fewest_games = [game for game, count in counts if count == fewest_count]

        return jsonify({
            "game": game_of_day,
            "most_mouseslips": {
                "game": daily_random.choice(most_games),
                "count": most_count
            },
            "fewest_mouseslips": {
                "game": daily_random.choice(fewest_games),
                "count": fewest_count
            }
        })

    except Exception:
        return database_error("loading featured games")


# ============================================================
# HEALTH CHECK AND STARTUP
# ============================================================

@app.route("/health")
def health():
    return jsonify({
        "status": "ok",
        "application": "Mouseslip Chess"
    })


# Register additive routes from the mega-update module after the existing helpers exist.
from mega_features import create_mega_blueprint
app.register_blueprint(create_mega_blueprint(
    supabase, require_player, current_player,
    pseudo_moves, apply_move, update_castling_rights, piece_color,
    check_player_achievements
))


if __name__ == "__main__":
    socketio.start_background_task(clock_worker)
    socketio.start_background_task(tournament_scheduler)

    port = int(os.environ.get("PORT", 5000))

    socketio.run(
        app,
        host="0.0.0.0",
        port=port,
        allow_unsafe_werkzeug=True
    )
