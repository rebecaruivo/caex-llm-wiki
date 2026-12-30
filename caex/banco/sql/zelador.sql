-- Tabelas do zelador. Rode no SQL Editor depois de schema.sql.
-- Como as outras tabelas: RLS ligado e nenhuma política pública; só a API (chave secreta) acessa.

create table zelador_tarefas (
  id text primary key check (id ~ '^[0-9a-f]{12}$'),
  status text not null default 'aberta' check (status in ('aberta', 'feita', 'descartada')),
  dados jsonb not null,
  criada_em timestamptz not null default now(),
  atualizada_em timestamptz
);
create index zelador_tarefas_status on zelador_tarefas (status, criada_em desc);

create table zelador_ciclos (
  id bigint generated always as identity primary key,
  criado_em timestamptz not null default now(),
  relatorio jsonb not null
);

create table zelador_estado (
  chave text primary key,
  valor jsonb not null
);

alter table zelador_tarefas enable row level security;
alter table zelador_ciclos enable row level security;
alter table zelador_estado enable row level security;

-- Projetos novos do Supabase não expõem tabelas à API sem GRANT (erro 42501).
-- Só a chave secreta do servidor (service_role) recebe acesso; o RLS continua ligado.
grant select, insert, update, delete on public.zelador_tarefas to service_role;
grant select, insert, update, delete on public.zelador_ciclos to service_role;
grant select, insert, update, delete on public.zelador_estado to service_role;
grant usage, select on all sequences in schema public to service_role;
