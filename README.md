# Drive Player

Mini player de MP3 que toca uma pasta pública do Google Drive. A janela tem a altura da
barra de tarefas, fica sempre por cima das outras e pode ser arrastada pelo título.

## Instalar e rodar

```bash
pip install -r requirements.txt   # usa pygame-ce, que tem pacotes prontos para Pythons recentes
python drive_player.py        # no Windows, use pythonw para não abrir console
```

No Linux (Debian, Ubuntu, Mint e derivados), o pip não instala pacotes no Python do
sistema. Use o script `run.sh`, que cria um ambiente virtual na primeira vez:

```bash
sudo apt install python3-venv python3-tk
chmod +x run.sh
./run.sh
```

Depois disso, basta rodar `./run.sh` para abrir o app.

Na primeira execução, clique no texto da janela e cole o link da pasta. A pasta precisa
estar compartilhada como "Qualquer pessoa com o link".

## Organizar por artista e álbum

O app lê as subpastas em qualquer nível. Uma estrutura como esta funciona direto:

```
Música/
├── Pink Floyd/
│   ├── The Wall/
│   └── Animals/
└── Legião Urbana/
    └── Dois/
```

No botão direito → **Tocar pasta**, o menu repete essa estrutura. Dá para tocar tudo,
só um artista ou só um álbum, e a escolha fica salva. O título mostra "Álbum — Música".

## Podcasts

O app também toca podcasts por RSS. Ele já vem com **The WAN Show** e **The Vergecast**.
No botão direito → **Podcasts** aparecem os 5 episódios mais recentes de cada um.

- **Download:** só o episódio mais recente é baixado sozinho. Os outros têm a opção
  "Baixar" no menu, ou são baixados quando você manda tocar.
- **Continuar de onde parou:** a posição de cada episódio é salva a cada 5 segundos,
  ao pausar e ao fechar o app.
- **Pular trechos:** durante um podcast, os botões e atalhos de anterior e próxima
  voltam e avançam 30 segundos (`podcast_skip_s` no `config.json`).
- **Novos podcasts:** use "Buscar podcast…", que pesquisa no catálogo do Apple Podcasts,
  ou "Adicionar por link ou RSS…".
- **Limpeza automática:** o app guarda no disco o episódio mais recente, os que você
  baixou e os que você começou a ouvir. O resto é apagado sozinho, inclusive episódios
  que saíram da lista dos 5 mais recentes. Os podcasts não contam no limite de 1 GB das
  músicas.
- **Atualização:** a lista de episódios é atualizada ao abrir o app e de hora em hora.

## Controles

| Ação               | Atalho global          | Na janela             |
|--------------------|------------------------|-----------------------|
| Pausar / continuar | Ctrl + Alt + Espaço    | botão ▶ / ‖           |
| Aumentar volume    | Ctrl + Alt + ↑         | roda do mouse / barra |
| Diminuir volume    | Ctrl + Alt + ↓         | roda do mouse / barra |
| Próxima            | Ctrl + Alt + →         | botão ▶\|             |
| Anterior           | Ctrl + Alt + ←         | botão \|◀             |

Botão direito abre o menu (trocar pasta, ordem aleatória, limpar cache, sair).

Os atalhos ficam em `config.json` (Windows: `%APPDATA%\drive-player`, Linux:
`~/.config/drive-player`). Use a sintaxe do pynput, por exemplo `<ctrl>+<shift>+p`.

## Mais de 50 músicas

Sem chave, o app usa o `gdown`, que lê no máximo 50 arquivos por pasta. Para pastas
maiores, crie uma chave de API:

1. No Google Cloud Console, crie um projeto e ative a **Google Drive API**.
2. Em Credenciais, crie uma **Chave de API** (restrinja-a à Drive API).
3. No app: botão direito → "Chave de API (opcional)…".

## Gerar um .exe (Windows)

No PowerShell, dentro da pasta do projeto:

```powershell
python -m pip install pyinstaller
python -m PyInstaller --onefile --noconsole --name DrivePlayer `
  --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 `
  drive_player.py
```

Use `python -m PyInstaller` (com P e I maiúsculos): assim funciona mesmo que a pasta
Scripts do Python não esteja no PATH. Se `python` não for reconhecido, troque por `py`.

O executável fica em `dist\DrivePlayer.exe`. Para iniciar com o Windows, coloque um
atalho dele em `shell:startup`.

## Observações

- As faixas são baixadas para um cache local na primeira vez que tocam; a próxima da
  fila é baixada em segundo plano. O cache tem limite de 1 GB: ao passar disso, as
  músicas ouvidas há mais tempo são apagadas (a atual e a próxima nunca). Ajuste em
  `cache_limit_mb` no `config.json` (`0` = sem limite).
- No Linux, os atalhos globais funcionam no X11. No Wayland, o pynput não consegue
  capturar teclas globais; use os controles da janela ou crie atalhos no sistema.
