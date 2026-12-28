#!/bin/sh
# Acha um Python 3 que funcione (no Windows, "python3" pode ser só um atalho da loja).
name="$1"
script="$(dirname "$0")/$name"
shift
for candidate in python3 python py; do
  # No macOS sem as ferramentas da Apple, este atalho abre uma janela de instalação.
  if [ "$(command -v "$candidate")" = /usr/bin/python3 ] && [ -x /usr/bin/xcode-select ] &&
    ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
    continue
  fi
  if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 8))' </dev/null >/dev/null 2>&1; then
    exec "$candidate" -B "$script" "$@"
  fi
done
if [ "$name" = "context_limit_guard.py" ]; then
  printf '%s\n' '{"systemMessage":"[contexto-300k] Python 3.8 ou mais novo não encontrado. Instale em https://www.python.org/downloads/ e abra o programa de novo."}'
fi
exit 0
