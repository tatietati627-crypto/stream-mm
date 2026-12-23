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
  parent_pin_hash text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint users_email_lowercase check (email is null or email = lower(email)),
  constraint users_identity_required check (email is not null or telegram_id is not null)
);

-- Safe migration if public.users already existed before Parent PIN support
alter table public.users add column if not exists parent_pin_hash text;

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

-- 2. Family / Child profiles (independent Kids Mode favorites, history & age rating limit)
create table if not exists public.user_profiles (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.users(id) on delete cascade,
  name text not null,
  is_kid boolean not null default true,
  age_limit integer not null default 12 check (age_limit in (0, 6, 12, 16, 18)),
  avatar_color text not null default '#38bdf8',
  favorites_json jsonb not null default '[]'::jsonb,
  progress_json jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_user_profiles_user_id on public.user_profiles (user_id);

drop trigger if exists trg_user_profiles_updated_at on public.user_profiles;
create trigger trg_user_profiles_updated_at
  before update on public.user_profiles
  for each row
  execute function public.set_updated_at();

-- 3. One-time verification codes (stored ONLY as HMAC-SHA256 hashes)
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

-- 4. Server-verified sessions (stored ONLY as HMAC-SHA256 token hashes)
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

-- 5. Short-lived QR login challenges (TV / Desktop scan via phone or Telegram bot)
create table if not exists public.qr_login_sessions (
  id uuid primary key default gen_random_uuid(),
  qr_token_hash text not null unique,
  claim_secret_hash text not null,
  status text not null default 'pending' check (status in ('pending', 'approved', 'denied', 'consumed')),
  user_id uuid references public.users(id) on delete cascade,
  device_label text,
  expires_at timestamptz not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_qr_login_token_hash on public.qr_login_sessions (qr_token_hash);
create index if not exists idx_qr_login_expires on public.qr_login_sessions (expires_at);

-- 6. Optional cleanup helper (can be called manually or via pg_cron)
create or replace function public.cleanup_expired_auth()
returns void
language plpgsql
security definer
as $$
begin
  delete from public.auth_codes where expires_at < now() - interval '1 hour';
  delete from public.user_sessions where expires_at < now();
  delete from public.qr_login_sessions where expires_at < now() - interval '15 minutes';
end;
$$;

-- 7. Strict Row Level Security: only server-side SUPABASE_SERVICE_ROLE_KEY can access
alter table public.users enable row level security;
alter table public.user_profiles enable row level security;
alter table public.auth_codes enable row level security;
alter table public.user_sessions enable row level security;
alter table public.qr_login_sessions enable row level security;

revoke all on table public.users from anon, authenticated;
revoke all on table public.user_profiles from anon, authenticated;
revoke all on table public.auth_codes from anon, authenticated;
revoke all on table public.user_sessions from anon, authenticated;
revoke all on table public.qr_login_sessions from anon, authenticated;

grant usage on schema public to service_role;
grant all on table public.users, public.user_profiles, public.auth_codes, public.user_sessions, public.qr_login_sessions to service_role;

-- =============================================================================
-- 8. Developer API (Free / Pro $5/mo via @send Crypto Pay)
-- =============================================================================

-- 8.1 Developer subscriptions (one row per user; missing row = free plan)
create table if not exists public.api_subscriptions (
  user_id uuid primary key references public.users(id) on delete cascade,
  plan text not null default 'free' check (plan in ('free', 'pro', 'business')),
  status text not null default 'active' check (status in ('active', 'expired', 'canceled')),
  expires_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_api_subscriptions_plan_exp on public.api_subscriptions (plan, expires_at);

drop trigger if exists trg_api_subscriptions_updated_at on public.api_subscriptions;
create trigger trg_api_subscriptions_updated_at
  before update on public.api_subscriptions
  for each row
  execute function public.set_updated_at();

-- 8.2 API keys (raw key is shown ONCE on creation; DB stores ONLY HMAC-SHA256 hash)
create table if not exists public.api_keys (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.users(id) on delete cascade,
  name text not null,
  key_prefix text not null,
  key_hash text not null unique,
  allowed_domains text[] not null default '{}'::text[],
  is_active boolean not null default true,
  last_used_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_api_keys_user_id on public.api_keys (user_id);
create index if not exists idx_api_keys_hash on public.api_keys (key_hash);

drop trigger if exists trg_api_keys_updated_at on public.api_keys;
create trigger trg_api_keys_updated_at
  before update on public.api_keys
  for each row
  execute function public.set_updated_at();

-- 8.3 Crypto Pay (@send) invoices & payments
create table if not exists public.api_payments (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.users(id) on delete cascade,
  invoice_id bigint not null unique,
  plan text not null default 'pro' check (plan in ('pro', 'business')),
  amount_usd numeric(10, 2) not null check (amount_usd > 0),
  currency text not null default 'USD',
  status text not null default 'pending' check (status in ('pending', 'paid', 'expired')),
  pay_url text,
  payload text,
  paid_at timestamptz,
  expires_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_api_payments_user_id on public.api_payments (user_id, created_at desc);
create index if not exists idx_api_payments_status on public.api_payments (status);

drop trigger if exists trg_api_payments_updated_at on public.api_payments;
create trigger trg_api_payments_updated_at
  before update on public.api_payments
  for each row
  execute function public.set_updated_at();

-- 8.4 Daily aggregated API usage per key (flushed in batches from server)
create table if not exists public.api_usage_daily (
  key_id uuid not null references public.api_keys(id) on delete cascade,
  usage_date date not null,
  requests_count integer not null default 0 check (requests_count >= 0),
  player_requests_count integer not null default 0 check (player_requests_count >= 0),
  updated_at timestamptz not null default now(),
  primary key (key_id, usage_date)
);

create index if not exists idx_api_usage_daily_date on public.api_usage_daily (usage_date desc);

-- 8.4b Daily aggregated API usage per account (persists even if API keys are revoked or deleted)
create table if not exists public.api_user_usage_daily (
  user_id uuid not null references public.users(id) on delete cascade,
  usage_date date not null,
  requests_count integer not null default 0 check (requests_count >= 0),
  player_requests_count integer not null default 0 check (player_requests_count >= 0),
  updated_at timestamptz not null default now(),
  primary key (user_id, usage_date)
);

create index if not exists idx_api_user_usage_daily_date on public.api_user_usage_daily (usage_date desc);

-- 8.5 Atomic usage counter increment (updates both per-key telemetry and persistent per-account quota)
create or replace function public.increment_api_usage(
  p_key_id uuid,
  p_date date,
  p_req integer default 1,
  p_player integer default 0
)
returns void
language plpgsql
security definer
as $$
declare
  v_user_id uuid;
  v_req integer := greatest(0, coalesce(p_req, 0));
  v_player integer := greatest(0, coalesce(p_player, 0));
begin
  select user_id into v_user_id
    from public.api_keys
   where id = p_key_id;

  insert into public.api_usage_daily (key_id, usage_date, requests_count, player_requests_count, updated_at)
  values (p_key_id, p_date, v_req, v_player, now())
  on conflict (key_id, usage_date) do update set
    requests_count = public.api_usage_daily.requests_count + excluded.requests_count,
    player_requests_count = public.api_usage_daily.player_requests_count + excluded.player_requests_count,
    updated_at = now();

  if v_user_id is not null then
    insert into public.api_user_usage_daily (user_id, usage_date, requests_count, player_requests_count, updated_at)
    values (v_user_id, p_date, v_req, v_player, now())
    on conflict (user_id, usage_date) do update set
      requests_count = public.api_user_usage_daily.requests_count + excluded.requests_count,
      player_requests_count = public.api_user_usage_daily.player_requests_count + excluded.player_requests_count,
      updated_at = now();
  end if;

  update public.api_keys
     set last_used_at = now()
   where id = p_key_id;
end;
$$;

-- 8.6 Atomic & idempotent paid plan activation (Pro / Business; prevents double-extend on duplicate webhooks)
create or replace function public.activate_pro_payment(
  p_invoice_id bigint,
  p_days integer default 30
)
returns table (
  activated boolean,
  user_id uuid,
  expires_at timestamptz
)
language plpgsql
security definer
as $$
declare
  v_pay public.api_payments%rowtype;
  v_cur_plan text;
  v_cur_exp timestamptz;
  v_target_plan text;
  v_new_exp timestamptz;
begin
  select * into v_pay
    from public.api_payments
   where invoice_id = p_invoice_id
   for update;

  if not found then
    return query select false, null::uuid, null::timestamptz;
    return;
  end if;

  if v_pay.status = 'paid' then
    select s.expires_at into v_cur_exp
      from public.api_subscriptions s
     where s.user_id = v_pay.user_id;
    return query select false, v_pay.user_id, v_cur_exp;
    return;
  end if;

  v_target_plan := case when v_pay.plan = 'business' then 'business' else 'pro' end;

  select s.plan, s.expires_at into v_cur_plan, v_cur_exp
    from public.api_subscriptions s
   where s.user_id = v_pay.user_id
   for update;

  -- Prevent a Pro invoice from overwriting or cheaply extending an active Business plan.
  if v_cur_plan = 'business' and v_cur_exp > now() and v_target_plan = 'pro' then
    update public.api_payments
       set status = 'paid',
           paid_at = now(),
           updated_at = now()
     where id = v_pay.id;
    return query select true, v_pay.user_id, v_cur_exp;
    return;
  end if;

  -- Extend from current expiry only when renewing the same active plan; start fresh on upgrade to Business.
  if v_cur_plan = v_target_plan and v_cur_exp is not null and v_cur_exp > now() then
    v_new_exp := v_cur_exp + make_interval(days => greatest(1, p_days));
  else
    v_new_exp := now() + make_interval(days => greatest(1, p_days));
  end if;

  update public.api_payments
     set status = 'paid',
         paid_at = now(),
         updated_at = now()
   where id = v_pay.id;

  insert into public.api_subscriptions (user_id, plan, status, expires_at, updated_at)
  values (v_pay.user_id, v_target_plan, 'active', v_new_exp, now())
  on conflict (user_id) do update set
    plan = v_target_plan,
    status = 'active',
    expires_at = v_new_exp,
    updated_at = now();

  return query select true, v_pay.user_id, v_new_exp;
end;
$$;

-- 8.7 Optional cleanup helper for old usage rows (keeps 90 days)
create or replace function public.cleanup_old_api_usage()
returns void
language plpgsql
security definer
as $$
begin
  delete from public.api_usage_daily where usage_date < (current_date - 90);
  delete from public.api_user_usage_daily where usage_date < (current_date - 90);
end;
$$;

-- 8.8 Strict RLS & grants: service_role only (no direct browser access)
alter table public.api_subscriptions enable row level security;
alter table public.api_keys enable row level security;
alter table public.api_payments enable row level security;
alter table public.api_usage_daily enable row level security;
alter table public.api_user_usage_daily enable row level security;

revoke all on table public.api_subscriptions from anon, authenticated;
revoke all on table public.api_keys from anon, authenticated;
revoke all on table public.api_payments from anon, authenticated;
revoke all on table public.api_usage_daily from anon, authenticated;
revoke all on table public.api_user_usage_daily from anon, authenticated;

revoke all on function public.increment_api_usage(uuid, date, integer, integer) from public, anon, authenticated;
revoke all on function public.activate_pro_payment(bigint, integer) from public, anon, authenticated;
revoke all on function public.cleanup_old_api_usage() from public, anon, authenticated;

grant all on table public.api_subscriptions, public.api_keys, public.api_payments, public.api_usage_daily, public.api_user_usage_daily to service_role;
grant execute on function public.increment_api_usage(uuid, date, integer, integer) to service_role;
grant execute on function public.activate_pro_payment(bigint, integer) to service_role;
grant execute on function public.cleanup_old_api_usage() to service_role;

-- 8.9 Idempotent upgrade for existing databases (Business tier + persistent per-account usage backfill)
alter table public.api_subscriptions drop constraint if exists api_subscriptions_plan_check;
alter table public.api_subscriptions add constraint api_subscriptions_plan_check check (plan in ('free', 'pro', 'business'));
alter table public.api_payments drop constraint if exists api_payments_plan_check;
alter table public.api_payments add constraint api_payments_plan_check check (plan in ('pro', 'business'));

insert into public.api_user_usage_daily (user_id, usage_date, requests_count, player_requests_count, updated_at)
select k.user_id, u.usage_date, sum(u.requests_count)::integer, sum(u.player_requests_count)::integer, now()
  from public.api_usage_daily u
  join public.api_keys k on k.id = u.key_id
 group by k.user_id, u.usage_date
on conflict (user_id, usage_date) do update set
  requests_count = greatest(public.api_user_usage_daily.requests_count, excluded.requests_count),
  player_requests_count = greatest(public.api_user_usage_daily.player_requests_count, excluded.player_requests_count),
  updated_at = now();
