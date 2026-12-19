-- =============================================================================
-- Kino+ Profiles, Email (Resend) & Telegram Auth Schema for Supabase
-- Paste this entire script into Supabase Dashboard -> SQL Editor -> Run
-- =============================================================================

create extension if not exists pgcrypto;

-- 1. Users table (supports Email-only, Telegram-only, or linked Email + Telegram)
create table if not exists public.users (
  id uuid primary key default gen_random_uuid(),
  email text unique,
  telegram_id bigint unique,
  telegram_username text,
  display_name text,
  avatar_url text,
  favorites_json jsonb not null default '[]'::jsonb,
  progress_json jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint users_email_lowercase check (email is null or email = lower(email)),
  constraint users_identity_required check (email is not null or telegram_id is not null)
);

create index if not exists idx_users_email on public.users (email);
create index if not exists idx_users_telegram_id on public.users (telegram_id);

-- Auto-update updated_at timestamp on changes
create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists trg_users_updated_at on public.users;
create trigger trg_users_updated_at
  before update on public.users
  for each row
  execute function public.set_updated_at();

-- 2. One-time verification codes (stored ONLY as HMAC-SHA256 hashes)
create table if not exists public.auth_codes (
  id uuid primary key default gen_random_uuid(),
  purpose text not null check (purpose in ('email_login', 'email_link', 'tg_login')),
  code_hash text not null,
  target_email text,
  telegram_id bigint,
  telegram_username text,
  telegram_first_name text,
  user_id uuid references public.users(id) on delete cascade,
  attempts integer not null default 0,
  expires_at timestamptz not null,
  used_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists idx_auth_codes_hash on public.auth_codes (code_hash);
create index if not exists idx_auth_codes_email_purpose on public.auth_codes (target_email, purpose, expires_at);
create index if not exists idx_auth_codes_tg_id on public.auth_codes (telegram_id, expires_at);

-- 3. Server-verified sessions (stored ONLY as HMAC-SHA256 token hashes)
create table if not exists public.user_sessions (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.users(id) on delete cascade,
  token_hash text not null unique,
  user_agent text,
  expires_at timestamptz not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_user_sessions_user_id on public.user_sessions (user_id);
create index if not exists idx_user_sessions_expires on public.user_sessions (expires_at);

-- 4. Optional cleanup helper (can be called manually or via pg_cron)
create or replace function public.cleanup_expired_auth()
returns void
language plpgsql
security definer
as $$
begin
  delete from public.auth_codes where expires_at < now() - interval '1 hour';
  delete from public.user_sessions where expires_at < now();
end;
$$;

-- 5. Strict Row Level Security: only server-side SUPABASE_SERVICE_ROLE_KEY can access
alter table public.users enable row level security;
alter table public.auth_codes enable row level security;
alter table public.user_sessions enable row level security;

revoke all on table public.users from anon, authenticated;
revoke all on table public.auth_codes from anon, authenticated;
revoke all on table public.user_sessions from anon, authenticated;

grant usage on schema public to service_role;
grant all on table public.users, public.auth_codes, public.user_sessions to service_role;

