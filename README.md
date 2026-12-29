# Contexto 300k

Plugin para Claude Code, Codex e Antigravity. Conversas muito longas custam mais e tendem a perder qualidade. Ele faz duas coisas:

- **No Claude Code, limita a conversa a 300 mil tokens.** Perto desse ponto, o programa resume a conversa e continua. Isso se chama compactação.
- **Salva um handoff antes do resumo.** O agente anota em um arquivo o objetivo, o estado atual, as decisões e os próximos passos. Depois da compactação, essas anotações voltam para a conversa.

| | Quando compacta | Handoff |
|---|---|---|
| Claude Code | Perto de 300 mil tokens, definido pelo plugin | Automático |
| Codex | No ponto nativo: 90% da janela do modelo | Automático |
| Antigravity | Em 300 mil, o agente avisa e você roda `/compact` | Automático |

O Antigravity não oferece uma configuração para mudar o ponto de compactação. Por isso, nele o plugin avisa em vez de compactar.

## Antes de instalar

Você precisa do [Python 3.8 ou mais novo](https://www.python.org/downloads/). No Windows, instale também o [Git para Windows](https://git-scm.com/downloads/win).

## Instalar no Claude Code

Dentro do Claude Code, rode um comando de cada vez:

```
/plugin marketplace add oalanicolas/contexto-300k
/plugin install contexto-300k@alan-nicolas
```

Feche e abra o Claude Code duas vezes: na primeira o plugin ajusta a configuração, na segunda ela já vale desde o começo. Para conferir, rode `/autocompact` sem nenhum valor. Deve aparecer 300 mil.

## Instalar no Codex

No terminal:

```
codex plugin marketplace add oalanicolas/contexto-300k
codex plugin add contexto-300k@alan-nicolas
```

Abra o Codex, rode `/hooks` e aprove os hooks do contexto-300k. **Sem essa aprovação, o plugin não funciona.** Depois, feche e abra o Codex.

O plugin não muda o ponto de compactação do Codex. O handoff é gravado em 60% e atualizado em 85% desse ponto, seja qual for o modelo.

## Instalar no Antigravity

No terminal:

```
agy plugin install https://github.com/oalanicolas/contexto-300k
```

Feche e abra o Antigravity.

## O que ele muda no seu computador

- **Claude Code:** liga a compactação automática e define o limite em `~/.claude/settings.json`. Se um projeto usar outro valor, anula isso no `.claude/settings.local.json` do projeto.
- **Codex e Antigravity:** não muda nenhuma configuração.
- Antes da primeira mudança em cada arquivo, guarda uma cópia com o final `.bak-contexto-300k`.
- Os handoffs ficam em `.agent-handoffs/`, dentro do projeto em que a conversa roda, um por conversa. A pasta leva um `.gitignore` próprio e não entra nos seus commits. Sem projeto, ficam em `~/.agent-handoffs`. Eles podem conter detalhes do seu trabalho. O plugin não os envia a lugar nenhum e não os apaga: remova os antigos quando quiser.

## Usar outro limite

Vale para Claude Code e Antigravity. Defina a variável de ambiente `CLAUDE_CONTEXT_LIMIT`, por exemplo `400000`. O mínimo é 100000. No Claude Code, ela pode ficar em `env`, no `~/.claude/settings.json`.

Se o seu modelo no Claude Code tem uma janela menor, ele compacta antes desse limite. O plugin aprende esse ponto na primeira compactação automática e passa a pedir o handoff mais cedo.

## Como o handoff funciona

1. Em 60% do ponto de compactação, o plugin pede ao agente que salve o handoff.
2. Em 85%, pede que atualize. Se ele ainda não salvou, pede que salve antes de continuar.
3. Depois da compactação, o plugin devolve o handoff, o `git status` e os últimos commits. Se o arquivo não foi atualizado desde a compactação anterior, avisa o agente de que ele é antigo.

O plugin só libera sem perguntar o arquivo de handoff da própria conversa. Qualquer outro arquivo segue as permissões normais.

## Atualizar

- Claude Code: `claude plugin marketplace update alan-nicolas` e `claude plugin update contexto-300k@alan-nicolas`, no terminal
- Codex: `codex plugin marketplace upgrade alan-nicolas` e `codex plugin add contexto-300k@alan-nicolas`. Depois, aprove os hooks de novo em `/hooks`.
- Antigravity: rode o comando de instalação de novo

## Remover

- Claude Code: `/plugin uninstall contexto-300k@alan-nicolas`
- Codex: `codex plugin remove contexto-300k@alan-nicolas`
- Antigravity: `agy plugin uninstall contexto-300k`

No Claude Code, o limite continua configurado depois disso. Para tirá-lo, apague `autoCompactWindow` e `CLAUDE_CODE_AUTO_COMPACT_WINDOW` do `settings.json`.

## Limites

O plugin foi usado em sessões reais no macOS. No Windows e no Linux, os scripts passam nos testes automáticos, mas ainda não houve teste dentro dos programas.

O plugin não vale para sessões do Claude Code na nuvem (claude.ai/code). Nelas, rode `/autocompact 300k`.

---

Criado por Alan Nicolas: [YouTube](https://www.youtube.com/@oalanicolas) | [X](https://x.com/oalanicolas) | [Instagram](https://www.instagram.com/oalanicolas)
