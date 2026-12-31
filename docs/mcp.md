# A wiki como servidor MCP

**Papel:** deixar o Claude ler a wiki como ferramenta. **Não faz:** não escreve nada.

MCP (Model Context Protocol) é um padrão para um assistente de IA usar ferramentas externas. `tools/mcp_wiki.py` transforma a wiki do CAEX num servidor MCP. Quem estiver com o Claude Desktop ou o Claude Code pergunta sobre o CAEX, e o Claude busca na wiki sozinho, cita as fontes e vê as tarefas do zelador.

## Ferramentas

| Ferramenta | O que faz |
|---|---|
| `buscar_wiki(termo)` | Linhas que contêm o termo, com a página de origem (sem acento e sem diferenciar maiúsculas) |
| `ler_pagina(caminho)` | Uma página de `wiki/`. Caminhos fora de `wiki/` são recusados |
| `ler_fonte(id)` | O texto de uma fonte do manifesto |
| `listar_pendencias()` | Contradições registradas e documentos faltando |
| `tarefas_do_zelador(status)` | O que o zelador propôs (Supabase, se configurado; senão, `zelador/`) |

Todas são só de leitura. Escrever na wiki continua sendo tarefa de uma pessoa.

## Conectar no Claude Desktop

Em Configurações > Desenvolvedor > Editar configuração, acrescente (troque o caminho pelo da pasta no seu computador):

```json
{
  "mcpServers": {
    "wiki-caex": {
      "command": "python3",
      "args": ["/caminho/para/caex-llm-wiki/tools/mcp_wiki.py"]
    }
  }
}
```

No Windows, use `"command": "python"` e o caminho com barras duplas (`C:\\Users\\...`). Reinicie o Claude Desktop. As ferramentas aparecem no menu de conectores da conversa.

No Claude Code: `claude mcp add wiki-caex -- python3 /caminho/para/caex-llm-wiki/tools/mcp_wiki.py`.

## Privacidade
O conteúdo que o Claude lê pelas ferramentas vai para o provedor do modelo, como qualquer conversa. Por isso o servidor só expõe as páginas da wiki e as fontes do manifesto.

## Como funciona por dentro
São mensagens JSON-RPC 2.0, uma por linha, entre o cliente e o processo (stdin/stdout). O servidor responde a `initialize` (diz quem é e o que oferece), `tools/list` (as cinco ferramentas, com o esquema dos argumentos) e `tools/call` (executa uma). Não precisa de biblioteca: o protocolo cabe em ~150 linhas de Python, o que ajuda a entender o MCP sem mágica.
