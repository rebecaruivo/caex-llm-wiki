-- Permissões da API nas tabelas do projeto. Rode no SQL Editor do Supabase (pode rodar de novo
-- sem problema: só concede o que falta).
--
-- Por quê: projetos novos do Supabase (desde 2026) não expõem mais as tabelas do schema public
-- à API de dados automaticamente. Sem um GRANT explícito, a API responde 403 com o código 42501
-- ("permission denied for table"), e o site não consegue salvar o histórico, ler o cache,
-- registrar avaliações nem guardar as tarefas do zelador.
--
-- Só o papel service_role (a chave secreta usada pelo site, no servidor) recebe acesso.
-- anon e authenticated continuam sem nada: o navegador nunca fala direto com o banco.
-- O RLS continua ligado em todas as tabelas.

do $$
declare
  tabela text;
begin
  foreach tabela in array array[
    'chats', 'mensagens', 'respostas_cache',
    'zelador_tarefas', 'zelador_ciclos', 'zelador_estado',
    'ingest_jobs', 'ingest_estado', 'limites_ingest', 'ingest_eventos', 'ingest_hashes'
  ] loop
    if to_regclass('public.' || tabela) is not null then
      execute format('grant select, insert, update, delete on public.%I to service_role', tabela);
    end if;
  end loop;
end $$;

-- Colunas "generated always as identity" usam sequências: o insert precisa delas.
grant usage, select on all sequences in schema public to service_role;

-- Para conferir (deve listar as tabelas acima com service_role):
-- select table_name, privilege_type from information_schema.role_table_grants
--   where grantee = 'service_role' and table_schema = 'public' order by table_name;
