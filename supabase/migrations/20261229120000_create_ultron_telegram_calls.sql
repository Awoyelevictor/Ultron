create table if not exists public.ultron_telegram_calls (
  id uuid primary key default gen_random_uuid(),
  owner_telegram_id text not null,
  peer_telegram_id text,
  peer_username text,
  peer_display_name text,
  direction text not null check (direction in ('incoming','outgoing')),
  call_state text not null default 'requested' check (call_state in ('requested','ringing','accepted','active','completed','missed','declined','busy','failed','cancelled')),
  telegram_call_id text unique,
  initiated_at timestamptz not null default now(),
  accepted_at timestamptz,
  ended_at timestamptz,
  duration_seconds integer check (duration_seconds is null or duration_seconds >= 0),
  transcript text,
  summary text,
  error_code text,
  error_message text,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists ultron_telegram_calls_owner_created_idx
  on public.ultron_telegram_calls (owner_telegram_id, created_at desc);
create index if not exists ultron_telegram_calls_state_created_idx
  on public.ultron_telegram_calls (call_state, created_at desc);

alter table public.ultron_telegram_calls enable row level security;
revoke all on table public.ultron_telegram_calls from anon, authenticated;
grant select, insert, update, delete on table public.ultron_telegram_calls to service_role;
