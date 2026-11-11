#!/usr/bin/env bash
# Inicia o Drive Player no Linux usando um ambiente virtual próprio (.venv).
# Na primeira execução cria o ambiente e instala as dependências.
set -e
cd "$(dirname "$(readlink -f "$0")")"

if ! python3 -c "import tkinter" 2>/dev/null; then
  echo "Falta o Tkinter. Instale com: sudo apt install python3-tk"
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "Criando ambiente virtual em .venv…"
  python3 -m venv .venv || { echo "Instale o venv com: sudo apt install python3-venv"; exit 1; }
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

exec .venv/bin/python drive_player.py "$@"
