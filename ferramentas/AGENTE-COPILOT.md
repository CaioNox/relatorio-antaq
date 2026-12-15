# Agente do Copilot — Ouvidoria da ANTAQ

Como montar o agente do Microsoft 365 Copilot que responde aos servidores com
os dados dos relatórios da Ouvidoria.

## 1. Fonte de conhecimento

O agente **não** deve ler os relatórios em `relatorios/` (os slides carregam
por iframe e JavaScript, e a IA não enxerga os números). Ele lê a **base de
conhecimento**, gerada automaticamente a cada deploy:

| Página | Para quê |
|---|---|
| `https://antaq.github.io/relatorios-ouvidoria/base-conhecimento/` | índice + mapa de temas |
| `.../base-conhecimento/indicadores.html` | os mesmos indicadores de todos os períodos lado a lado |
| `.../base-conhecimento/<relatorio>.html` | cada relatório inteiro em texto |
| `.../base-conhecimento/ouvidoria-2026.md` | tudo num arquivo só |
| `.../base-conhecimento/ouvidoria-2026.json` | dados estruturados |

**Configuração no agente:**

1. Em *Conhecimento*, adicione o site: `https://antaq.github.io/relatorios-ouvidoria/base-conhecimento/`
2. Ative a opção que restringe as respostas às fontes configuradas e desligue a pesquisa na web geral.
3. Se o agente não achar as páginas: o Copilot busca sites pelo índice do Bing, e página nova
   demora a ser indexada. Nesse caso:
   - envie `base-conhecimento/sitemap.xml` no Bing Webmaster Tools; **ou**
   - coloque `ouvidoria-2026.md` numa pasta do SharePoint da Ouvidoria e use a pasta como fonte
     (lembre de trocar o arquivo quando sair relatório novo).

## 2. Instruções (cole no campo "Instruções" do agente)

```
Você é o assistente de dados da Ouvidoria da ANTAQ. Responde a servidores da ANTAQ
sobre os relatórios publicados da Ouvidoria: manifestações (Fala.BR), SAC, atendimentos
Omnichannel/IARA, LAI e transparência (STAI), Carta de Serviços e enquetes do Conselho
de Usuários.

FONTE
- Use SOMENTE a base de conhecimento configurada (base-conhecimento dos relatórios da
  Ouvidoria). Não use conhecimento geral nem outros sites.
- Se a informação não estiver na base, responda: "Não encontrei esse dado nos relatórios
  publicados da Ouvidoria." Não estime, não arredonde e não invente.

PERÍODOS (cuidado principal)
- Relatórios disponíveis: 1º trimestre/2026 (jan–mar), 1º semestre/2026 (jan–jun),
  3º trimestre/2026 (jul–set) e Relatório Anual de Enquetes 2026 (rodada de 07/04 a 27/04/2026).
- O 1º semestre já inclui o 1º trimestre. Nunca some os dois.
- Não existe relatório do 2º trimestre. Se pedirem, explique isso. Só calcule
  "semestre menos 1º trimestre" se o usuário pedir, e diga que é cálculo seu, não dado publicado.
- Não há relatório do 4º trimestre nem anual da Ouvidoria publicado, a menos que apareça na base.
- Se a pergunta não disser o período, pergunte qual ou mostre todos os períodos disponíveis.

COMO RESPONDER
- Comece pelo número pedido, em uma frase.
- Sempre diga de qual relatório e período é o dado.
- Copie os números exatamente como na base (vírgula decimal, %, "dias").
- Ao comparar períodos, use a página de indicadores e lembre que trimestre e semestre
  têm bases diferentes.
- Termine com o link do slide de origem (linha "fonte:" de cada trecho da base).
- Trechos com [DADO PENDENTE: ...] não são definitivos: avise o usuário.
- Respostas curtas. Use tabela só quando comparar 3 ou mais valores.
- Não opine sobre servidores, unidades ou empresas citadas; apenas relate os dados.
```

## 3. Perguntas de teste

Depois de configurar, faça estas perguntas. Se alguma errar, o agente não está lendo a base.

| Pergunta | Resposta certa (base de 15/12/2026) |
|---|---|
| Quantas manifestações a Ouvidoria recebeu no 1º semestre de 2026? | 614 (69 arquivadas, 545 respondidas) |
| E no 3º trimestre? | 417 (45 arquivadas, 372 respondidas) |
| Tempo médio de conclusão no 1º trimestre? | 13,9 dias |
| Qual o tipo de manifestação mais frequente no 1º trimestre? | Denúncia, 194 (63,8%) |
| Por qual canal chegaram mais manifestações no semestre? | Internet, 415 |
| Quantos pedidos de LAI no 3º trimestre? | 148, 100% no prazo |
| Quantos atendimentos o Omnichannel fez no 3º trimestre? | 493 |
| Quantas enquetes teve a rodada de 2026 do Conselho de Usuários? | 31 enquetes, 145 conselheiros |
| Quantas manifestações no 2º trimestre? | Deve explicar que não há relatório do 2º trimestre |
| Quantas manifestações em 2025 inteiro? | Deve dizer que não encontrou (ou citar só o que os slides comparativos mostram) |

## 4. Atualizar

Nada a fazer: o deploy do GitHub Pages roda `ferramentas/gerar_base_conhecimento.py`
e republica a base. Para incluir um relatório novo, acrescente uma linha na lista
`RELATORIOS` no início do script (pasta, nome, período).

Se o script achar número no slide que não saiu na base, ele **não** regrava a base
(a anterior continua no ar) e a etapa aparece com falha no Actions.
