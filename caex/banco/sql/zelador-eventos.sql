-- Gatilho por evento do zelador.
-- Quando o chat não sabe responder, ou um membro marca uma resposta como lacuna,
-- o próprio banco avisa o site, que acorda o zelador na hora.
-- Rode no SQL Editor depois de schema.sql, avaliacoes.sql e zelador.sql.

-- 1. Extensão que deixa o banco fazer chamadas HTTP (já vem no Supabase; aqui só liga).
create extension if not exists pg_net;

-- 2. Guarde o segredo e o endereço no Vault (o cofre do Supabase), nunca no código.
--    Troque os valores entre aspas e rode estas duas linhas UMA vez:
-- select vault.create_secret('COLE_AQUI_O_MESMO_CRON_SECRET_DA_VERCEL', 'zelador_cron_secret');
-- select vault.create_secret('https://caex-llm-wiki.vercel.app/api/zelador/evento', 'zelador_url_evento');

-- 3. A função que avisa o site. Roda depois da gravação e não atrasa o chat:
--    o pg_net só enfileira a chamada.
create or replace function avisar_zelador() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  segredo text;
  url text;
  tipo text;
begin
  if tg_op = 'INSERT' then
    if not (new.fontes = '[]'::jsonb or new.resposta like 'Não encontrei%') then
      return new;
    end if;
    tipo := 'pergunta_sem_resposta';
  else
    if new.avaliacao is distinct from 'lacuna' or old.avaliacao is not distinct from 'lacuna' then
      return new;
    end if;
    tipo := 'lacuna_marcada';
  end if;

  select decrypted_secret into segredo from vault.decrypted_secrets where name = 'zelador_cron_secret';
  select decrypted_secret into url from vault.decrypted_secrets where name = 'zelador_url_evento';
  if segredo is null or url is null then
    return new;  -- sem configuração, não faz nada (o cron diário cobre)
  end if;

  perform net.http_post(
    url := url,
    body := jsonb_build_object('tipo', tipo, 'mensagem_id', new.id),
    headers := jsonb_build_object('Content-Type', 'application/json', 'Authorization', 'Bearer ' || segredo),
    timeout_milliseconds := 60000
  );
  return new;
end $$;

-- 4. Os dois eventos.
drop trigger if exists zelador_pergunta_sem_resposta on mensagens;
create trigger zelador_pergunta_sem_resposta after insert on mensagens
for each row execute function avisar_zelador();

drop trigger if exists zelador_lacuna_marcada on mensagens;
create trigger zelador_lacuna_marcada after update of avaliacao on mensagens
for each row execute function avisar_zelador();

-- Para conferir se o banco está chamando o site (últimas chamadas e respostas):
-- select id, status_code, content, created from net._http_response order by created desc limit 10;
