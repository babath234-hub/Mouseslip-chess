-- Mouseslip Chess mega-update: additive database migration.
-- Run once in the Supabase SQL Editor before deploying the matching backend.
-- Existing tables and rows are not dropped or rewritten.

create extension if not exists pgcrypto;

create table if not exists public.mouseslip_puzzles (
    id uuid primary key default gen_random_uuid(),
    puzzle_type text not null check (puzzle_type in ('daily_mouseslip','normal_chess')),
    title text not null default '',
    description text not null default '',
    starting_position jsonb not null,
    side_to_move text not null check (side_to_move in ('white','black')),
    solution jsonb not null,
    solution_plies integer not null check (solution_plies between 2 and 8),
    difficulty integer not null default 1 check (difficulty between 1 and 5),
    published_date date,
    is_active boolean not null default true,
    created_at timestamptz not null default now(),
    constraint daily_mouseslip_date_unique unique (puzzle_type, published_date)
);

create index if not exists mouseslip_puzzles_active_idx
    on public.mouseslip_puzzles (puzzle_type, is_active, published_date);

create table if not exists public.mouseslip_puzzle_runs (
    id uuid primary key default gen_random_uuid(),
    player_id uuid not null references public.players(id) on delete cascade,
    run_date date not null default (timezone('Asia/Riyadh', now()))::date,
    lives_remaining integer not null default 10 check (lives_remaining between 0 and 10),
    puzzles_completed integer not null default 0,
    current_puzzle_id uuid references public.mouseslip_puzzles(id) on delete set null,
    completed_puzzle_ids jsonb not null default '[]'::jsonb,
    status text not null default 'active' check (status in ('active','completed','out_of_lives')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (player_id, run_date)
);

create table if not exists public.mouseslip_puzzle_attempts (
    id uuid primary key default gen_random_uuid(),
    run_id uuid references public.mouseslip_puzzle_runs(id) on delete cascade,
    player_id uuid not null references public.players(id) on delete cascade,
    puzzle_id uuid not null references public.mouseslip_puzzles(id) on delete cascade,
    intended_move jsonb not null,
    actual_move jsonb,
    correct boolean not null,
    lost_life boolean not null default false,
    created_at timestamptz not null default now()
);

create index if not exists mouseslip_puzzle_attempts_player_idx
    on public.mouseslip_puzzle_attempts (player_id, created_at desc);

create table if not exists public.mouseslip_game_analysis (
    id uuid primary key default gen_random_uuid(),
    match_id text not null,
    player_id uuid references public.players(id) on delete cascade,
    analysis jsonb not null,
    created_at timestamptz not null default now(),
    unique (match_id, player_id)
);

create table if not exists public.mouseslip_replay_decisions (
    id uuid primary key default gen_random_uuid(),
    match_id text not null,
    ply integer not null,
    random_seed bigint not null,
    decision jsonb not null,
    created_at timestamptz not null default now(),
    unique (match_id, ply)
);

create table if not exists public.mouseslip_custom_games (
    id uuid primary key default gen_random_uuid(),
    created_by uuid not null references public.players(id) on delete cascade,
    title text not null,
    settings jsonb not null default '{}'::jsonb,
    starting_position jsonb,
    visibility text not null default 'private' check (visibility in ('private','friends','public')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.mouseslip_survival_records (
    id uuid primary key default gen_random_uuid(),
    player_id uuid not null references public.players(id) on delete cascade,
    rounds_survived integer not null default 0,
    highest_difficulty integer not null default 1,
    run_data jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);

create index if not exists mouseslip_survival_player_idx
    on public.mouseslip_survival_records (player_id, rounds_survived desc);

create table if not exists public.mouseslip_opening_progress (
    id uuid primary key default gen_random_uuid(),
    player_id uuid not null references public.players(id) on delete cascade,
    opening_key text not null,
    position_index integer not null default 0,
    attempts integer not null default 0,
    successful_attempts integer not null default 0,
    updated_at timestamptz not null default now(),
    unique (player_id, opening_key)
);

create table if not exists public.mouseslip_game_collections (
    id uuid primary key default gen_random_uuid(),
    player_id uuid not null references public.players(id) on delete cascade,
    title text not null,
    description text not null default '',
    visibility text not null default 'private' check (visibility in ('private','public')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.mouseslip_collection_games (
    collection_id uuid not null references public.mouseslip_game_collections(id) on delete cascade,
    match_id text not null,
    added_at timestamptz not null default now(),
    primary key (collection_id, match_id)
);

-- All new tables are accessed by the Flask server using the Supabase secret key.
-- RLS stays enabled; no anonymous/public policies are created.
do $$
declare
    table_name text;
begin
    foreach table_name in array array[
        'mouseslip_puzzles',
        'mouseslip_puzzle_runs',
        'mouseslip_puzzle_attempts',
        'mouseslip_game_analysis',
        'mouseslip_replay_decisions',
        'mouseslip_custom_games',
        'mouseslip_survival_records',
        'mouseslip_opening_progress',
        'mouseslip_game_collections',
        'mouseslip_collection_games'
    ]
    loop
        execute format('alter table public.%I enable row level security', table_name);
        execute format('grant select, insert, update, delete on table public.%I to service_role', table_name);
    end loop;
end $$;

grant usage on schema public to service_role;

-- Ensure the existing account profile table exists and has server privileges.
create table if not exists public.player_profiles (
    player_id text primary key,
    avatar_type text not null default 'preset'
        check (avatar_type in ('preset', 'upload')),
    avatar_value text not null default 'pawn',
    current_daily_streak integer not null default 0 check (current_daily_streak >= 0),
    longest_daily_streak integer not null default 0 check (longest_daily_streak >= 0),
    last_game_date date,
    updated_at timestamptz not null default now()
);
-- Upgrade an existing profile table as well as supporting fresh installations.
alter table public.player_profiles
    add column if not exists avatar_type text not null default 'preset',
    add column if not exists avatar_value text not null default 'pawn',
    add column if not exists current_daily_streak integer not null default 0,
    add column if not exists longest_daily_streak integer not null default 0,
    add column if not exists last_game_date date,
    add column if not exists updated_at timestamptz not null default now();
alter table public.player_profiles enable row level security;
grant select, insert, update, delete on table public.player_profiles to service_role;


-- Ensure the existing customisation table is present for fresh installations.
create table if not exists public.player_customizations (
    player_id text primary key,
    board_theme text not null default 'classic',
    piece_theme text not null default 'classic'
);

-- Persist a site background choice alongside existing board and piece themes.
alter table public.player_customizations
    add column if not exists background_theme text not null default 'midnight';
alter table public.player_customizations enable row level security;
grant select, insert, update, delete on table public.player_customizations to service_role;


-- Optional user-supplied HTTPS background image URL.
alter table public.player_customizations add column if not exists background_url text not null default '';


-- Record local bot/training/survival results for player statistics.
create table if not exists public.mouseslip_bot_game_results (
    id uuid primary key default gen_random_uuid(),
    player_id uuid not null references public.players(id) on delete cascade,
    game_mode text not null check (game_mode in ('bot','training','survival','dailyChallenge')),
    bot_difficulty integer not null default 1 check (bot_difficulty between 1 and 6),
    player_color text not null check (player_color in ('white','black')),
    won boolean not null default false,
    move_count integer not null default 0 check (move_count >= 0),
    mouseslips integer not null default 0 check (mouseslips >= 0),
    survival_rounds integer not null default 0 check (survival_rounds >= 0),
    created_at timestamptz not null default now()
);
create index if not exists mouseslip_bot_results_player_idx
    on public.mouseslip_bot_game_results (player_id, created_at desc);

-- Preserve the original setup for replaying local bot, training and survival games.
alter table public.mouseslip_bot_game_results
    add column if not exists starting_position jsonb,
    add column if not exists starting_side text not null default 'white';
alter table public.mouseslip_bot_game_results enable row level security;
grant select, insert, update, delete on table public.mouseslip_bot_game_results to service_role;


-- Persist the player's in-progress position and move index for multi-move puzzles.
alter table public.mouseslip_puzzle_runs
    add column if not exists current_position jsonb,
    add column if not exists current_side text,
    add column if not exists current_rights jsonb not null default '{}'::jsonb,
    add column if not exists current_en_passant jsonb,
    add column if not exists current_step integer not null default 0;


-- Optional castling rights for authored puzzle positions.
alter table public.mouseslip_puzzles add column if not exists castling_rights jsonb not null default '{}'::jsonb;


-- Upgrade the difficulty range safely if the bot-results table already existed.
alter table public.mouseslip_bot_game_results drop constraint if exists mouseslip_bot_game_results_bot_difficulty_check;
alter table public.mouseslip_bot_game_results add constraint mouseslip_bot_game_results_bot_difficulty_check check (bot_difficulty between 1 and 6);


-- Track puzzle-specific daily completion streaks separately from game activity.
alter table public.player_profiles
    add column if not exists puzzle_current_streak integer not null default 0 check (puzzle_current_streak >= 0),
    add column if not exists puzzle_longest_streak integer not null default 0 check (puzzle_longest_streak >= 0),
    add column if not exists last_puzzle_date date;


alter table public.mouseslip_bot_game_results add column if not exists king_captures integer not null default 0 check (king_captures >= 0);

-- Ensure the king-capture check is also present on an existing bot-results table.
alter table public.mouseslip_bot_game_results drop constraint if exists mouseslip_bot_game_results_king_captures_check;
alter table public.mouseslip_bot_game_results add constraint mouseslip_bot_game_results_king_captures_check check (king_captures >= 0);


alter table public.mouseslip_bot_game_results add column if not exists moves jsonb not null default '[]'::jsonb;


-- Seed one verified two-move daily Mouseslip puzzle for the day after this migration is run.
-- White's knight e4 intends f6 but has only one eligible slip: d6.
-- Black's king then moves f8-f7, allowing the knight to capture it from d6.
insert into public.mouseslip_puzzles (
    puzzle_type, title, description, starting_position, side_to_move,
    castling_rights, solution, solution_plies, difficulty, published_date, is_active
)
values (
    'daily_mouseslip',
    'The Forced Knight Slip',
    'Find the knight move, follow the forced king reply, and capture the king. The first knight move has exactly one eligible mouseslip destination.',
    '[
      [".",".","N",".","N","k",".","."],
      [".","P",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".","P",".",".",".","P","."],
      [".",".",".",".","N",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      ["K",".",".",".",".",".",".","."]
    ]'::jsonb,
    'white',
    '{}'::jsonb,
    '[
      {
        "intended":{"from":"e4","to":"f6"},
        "actual":{"from":"e4","to":"d6"},
        "opponent_reply":{"from":"f8","to":"f7"}
      },
      {
        "intended":{"from":"d6","to":"f7"},
        "actual":{"from":"d6","to":"f7"}
      }
    ]'::jsonb,
    3,
    2,
    (timezone('Asia/Riyadh', now())::date + 1),
    true
)
on conflict (puzzle_type, published_date) do nothing;

-- Seed a reusable normal-chess tactics puzzle. The rook's intended move
-- creates a queen-winning capture opportunity, but the final mouseslip must
-- land on h7 rather than f7 to take the queen.
insert into public.mouseslip_puzzles (
    puzzle_type, title, description, starting_position, side_to_move,
    castling_rights, solution, solution_plies, difficulty, published_date, is_active
)
select
    'normal_chess',
    'Win the Queen',
    'Find the rook manoeuvre and win the queen. Your final intended move has two eligible mouseslip destinations; only one captures the queen.',
    '[
      [".",".",".",".",".",".",".","k"],
      [".",".",".",".",".",".",".","q"],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".","B",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      ["R",".",".",".","K",".",".","."]
    ]'::jsonb,
    'white',
    '{}'::jsonb,
    '[
      {
        "intended":{"from":"a1","to":"a8"},
        "actual":{"from":"a1","to":"a7"},
        "opponent_reply":{"from":"h8","to":"g8"}
      },
      {
        "intended":{"from":"a7","to":"g7"},
        "actual":{"from":"a7","to":"h7"}
      }
    ]'::jsonb,
    3,
    2,
    null,
    true
where not exists (
    select 1 from public.mouseslip_puzzles
    where puzzle_type = 'normal_chess' and title = 'Win the Queen'
);


-- Preserve the initial board and side to move so custom-position friend games replay correctly.
alter table public.match_history
    add column if not exists starting_position jsonb,
    add column if not exists starting_side text not null default 'white';


-- Additional verified normal-chess Mouseslip puzzles with different defenders and board orientation.
insert into public.mouseslip_puzzles (
    puzzle_type, title, description, starting_position, side_to_move,
    castling_rights, solution, solution_plies, difficulty, published_date, is_active
)
select
    'normal_chess',
    'Win the Queen — Knight Guard',
    'The knight protects the queen. Find the rook route that forces the king away, then capture the queen with the rook.',
    '[
      [".",".",".",".",".","N",".","k"],
      [".",".",".",".",".",".",".","q"],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      ["R",".",".",".","K",".",".","."]
    ]'::jsonb,
    'white',
    '{}'::jsonb,
    '[
      {"intended":{"from":"a1","to":"a8"},"actual":{"from":"a1","to":"a7"},"opponent_reply":{"from":"h8","to":"g8"}},
      {"intended":{"from":"a7","to":"g7"},"actual":{"from":"a7","to":"h7"}}
    ]'::jsonb,
    3, 2, null, true
where not exists (
    select 1 from public.mouseslip_puzzles
    where puzzle_type='normal_chess' and title='Win the Queen — Knight Guard'
);

insert into public.mouseslip_puzzles (
    puzzle_type, title, description, starting_position, side_to_move,
    castling_rights, solution, solution_plies, difficulty, published_date, is_active
)
select
    'normal_chess',
    'Win the Queen — Bishop Guard',
    'The bishop protects the queen. Use a rook mouseslip to reach the queen after the king steps away.',
    '[
      [".",".",".",".",".",".",".","k"],
      [".",".",".",".",".",".",".","q"],
      [".",".",".",".",".",".","B","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      ["R",".",".",".","K",".",".","."]
    ]'::jsonb,
    'white',
    '{}'::jsonb,
    '[
      {"intended":{"from":"a1","to":"a8"},"actual":{"from":"a1","to":"a7"},"opponent_reply":{"from":"h8","to":"g8"}},
      {"intended":{"from":"a7","to":"g7"},"actual":{"from":"a7","to":"h7"}}
    ]'::jsonb,
    3, 2, null, true
where not exists (
    select 1 from public.mouseslip_puzzles
    where puzzle_type='normal_chess' and title='Win the Queen — Bishop Guard'
);

insert into public.mouseslip_puzzles (
    puzzle_type, title, description, starting_position, side_to_move,
    castling_rights, solution, solution_plies, difficulty, published_date, is_active
)
select
    'normal_chess',
    'Win the Queen — Mirrored Position',
    'The same tactical idea appears on the other side of the board. Use the rook to capture the queen after the king moves.',
    '[
      ["k",".",".",".",".",".",".","."],
      ["q",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".","B",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".",".",".",".",".","."],
      [".",".",".","K",".",".",".","R"]
    ]'::jsonb,
    'white',
    '{}'::jsonb,
    '[
      {"intended":{"from":"h1","to":"h8"},"actual":{"from":"h1","to":"h7"},"opponent_reply":{"from":"a8","to":"b8"}},
      {"intended":{"from":"h7","to":"b7"},"actual":{"from":"h7","to":"a7"}}
    ]'::jsonb,
    3, 2, null, true
where not exists (
    select 1 from public.mouseslip_puzzles
    where puzzle_type='normal_chess' and title='Win the Queen — Mirrored Position'
);
