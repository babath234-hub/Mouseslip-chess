-- Mouseslip Chess: account avatars and daily streaks
-- Run this once in the Supabase SQL Editor before using the new account features.

create table if not exists public.player_profiles (
    player_id text primary key,
    avatar_type text not null default 'preset'
        check (avatar_type in ('preset', 'upload')),
    avatar_value text not null default 'pawn',
    current_daily_streak integer not null default 0
        check (current_daily_streak >= 0),
    longest_daily_streak integer not null default 0
        check (longest_daily_streak >= 0),
    last_game_date date,
    updated_at timestamptz not null default now()
);

alter table public.match_history
    add column if not exists is_private boolean not null default false;

create index if not exists player_profiles_daily_streak_idx
    on public.player_profiles (current_daily_streak desc);

create index if not exists match_history_private_idx
    on public.match_history (is_private, created_at desc);
