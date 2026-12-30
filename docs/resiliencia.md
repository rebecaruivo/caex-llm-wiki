# Chat que não quebra por limite de uso

**Papel:** o chat não devolver erro quando a cota do modelo acaba ou o serviço falha.
**Não faz:** não inventa resposta. Sem modelo, só indica páginas.

A cota diária do Gemini é por projeto do Google e por modelo. Quando ela acaba, o chat segue esta ordem:

1. **Cache.** Procura uma resposta guardada de qualquer modelo da lista.
2. **Modelo reserva.** `GEMINI_MODELOS_RESERVA` (padrão `gemini-3.5-flash`) assume se o principal falhar.
3. **Modo sem modelo.** Indica as páginas da wiki com mais palavras em comum com a pergunta e avisa que
   não é uma resposta. Isso não vai para o cache nem para o histórico.

O trabalho em lote pode usar `GEMINI_API_KEY_INGEST`, de outro projeto do Google, para não gastar a cota do chat.
Testes: `tests/test_resiliencia.py`.
