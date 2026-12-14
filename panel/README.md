# Painel local do tracker

O painel mostra as chamadas que **chegaram ao arquivo**, agrupadas por tarefa
anônima e categoria de ferramenta. Ele destaca resultados ausentes, falhas
informadas e duração medida; não presume sucesso após uma chamada. A soma
de tempos considera somente as medições disponíveis. O intervalo entre
hooks pode incluir espera e aprovações; não é tempo de CPU nem tempo
corrido da tarefa (chamadas podem se sobrepor).

Não confirma que uma
chamada foi executada só porque o Codex relatou que executou, nem que o hook
está ativo só porque há registros antigos.

## Abrir

Com Python 3.10+ e sem instalar dependências, execute na raiz do pacote:

```powershell
python panel/dashboard.py --project CAMINHO_DA_PASTA_DE_TESTE
```

Abra **http://127.0.0.1:8765**. Para outro arquivo sanitizado, passe o caminho
com `--log` e, se necessário, o sintético separado com `--synthetic-log`;
para usar outra porta local, passe `--port`. Use Ctrl+C para
encerrar. O painel fica restrito a loopback e não grava nem envia eventos.
Aponte apenas para o arquivo sanitizado da captura do projeto, não para o
histórico do Codex nem um log que guarde prompts e saídas.

Com `--project`, o painel lê `.hook-tracker/events.jsonl` (real),
`.hook-tracker/synthetic.jsonl` (demonstração) e a janela local de captura.
Essa janela não informa se a interface do Codex aprovou o hook. Se
`SessionStart` chegou mas `PostToolUse` não, o diagnóstico distingue os dois.

## Verificar a captura

Habilite uma janela local, revise os hooks no Codex e execute uma chamada
de ferramenta que faça parte do trabalho. Confira se o horário da última
chamada e a contagem de operações mudaram. O painel não executa comandos.

A bateria descartável de 30 casos é exclusiva de desenvolvimento e não
aparece na interface. Consulte `python collector.py status --project CAMINHO --json`
no projeto descartável para confirmar os IDs, faltantes e duplicados.
