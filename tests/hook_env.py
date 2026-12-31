"""Ambiente isolado para os hooks sob teste.

CLAUDE_CONTEXT_LIMIT e as outras variáveis CLAUDE_* mudam o limite e os
limiares. Os testes do handoff já as descartavam; os do guard e do pacote
herdavam o ambiente e falhavam na máquina de quem usa o plugin.
"""
import os


def hook_env(**overrides):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    env.update(overrides)
    return env
