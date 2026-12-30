-- Histórico compartilhado do Oráculo do CAEX.
-- Rode uma vez no SQL Editor do Supabase.

-- Uma linha por conversa
create table chats (
  id uuid primary key default gen_random_uuid(),
  titulo text not null check (char_length(titulo) between 3 and 500),
  criado_em timestamptz not null default now(),
  atualizado_em timestamptz not null default now()
);

-- Uma linha por pergunta + resposta
create table mensagens (
  id bigint generated always as identity primary key,
  chat_id uuid not null references chats(id) on delete cascade,
  pergunta text not null check (char_length(pergunta) between 3 and 500),
  resposta text not null,
  fontes jsonb not null default '[]',
  citacoes_invalidas jsonb not null default '[]',
  criado_em timestamptz not null default now()
);

create index mensagens_por_chat on mensagens (chat_id, criado_em);

-- Quando entra uma mensagem nova, o chat sobe para o topo do histórico
create function tocar_chat() returns trigger language plpgsql as $$
begin
  update chats set atualizado_em = now() where id = new.chat_id;
  return new;
end $$;

create trigger mensagem_nova after insert on mensagens
for each row execute function tocar_chat();

-- Sem políticas: só a chave secreta, usada pela API, acessa as tabelas
alter table chats enable row level security;
alter table mensagens enable row level security;

-- Versão completa da pergunta, quando ela dependia das anteriores (passo de reescrita)
alter table mensagens add column pergunta_interpretada text check (char_length(pergunta_interpretada) <= 500);

-- Cache de respostas: mesma pergunta completa + mesma wiki + mesmo modelo
create table respostas_cache (
  chave text primary key check (chave ~ '^[0-9a-f]{64}$'),
  pergunta text not null,
  versao text not null,
  modelo text not null,
  resposta text not null,
  fontes jsonb not null default '[]',
  criado_em timestamptz not null default now()
);
alter table respostas_cache enable row level security;

-- Marca as mensagens respondidas pelo cache, para medir a economia
alter table mensagens add column do_cache boolean not null default false;

-- Projetos novos do Supabase não expõem tabelas à API sem GRANT (erro 42501).
-- Só a chave secreta do servidor (service_role) recebe acesso; o RLS continua ligado.
grant select, insert, update, delete on public.chats to service_role;
grant select, insert, update, delete on public.mensagens to service_role;
grant select, insert, update, delete on public.respostas_cache to service_role;
grant usage, select on all sequences in schema public to service_role;
