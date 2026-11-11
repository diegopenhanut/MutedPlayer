# Drive Player

Mini player de MP3 e podcasts para desktop, do tamanho da barra de tarefas do Windows.
Toca músicas de uma pasta pública do Google Drive e podcasts por RSS. Alvo principal:
Windows. Também roda no Linux (X11).

O usuário fala português: textos da interface, mensagens e comentários são em português.

## Arquivos

- `drive_player.py`: app principal (classe `DrivePlayer`). Contém a janela Tkinter, a
  biblioteca do Drive, o cache de músicas, os atalhos globais e o laço principal (`tick`).
- `podcasts.py`: `PodcastMixin`, herdado por `DrivePlayer`. Leitura de RSS, downloads,
  posição dos episódios, menu de podcasts e busca no Apple Podcasts.
- `requirements.txt`: pygame-ce, pynput, requests, gdown.
- `run.sh`: inicia no Linux usando um `.venv` (o Debian/Ubuntu bloqueia o pip no sistema).
- `README.md`: instruções para o usuário final.

## Rodar e gerar o executável

```powershell
python -m pip install -r requirements.txt
python drive_player.py
python -m PyInstaller --onefile --noconsole --name DrivePlayer `
  --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 drive_player.py
```

## Arquitetura e decisões

- **Threads:** tudo que acessa a rede roda em threads. As threads nunca mexem no Tk:
  elas enviam `self.cmds.put(("nome", *args))`, e o `tick()` chama `self.on_nome(*args)`
  na thread principal.
- **`self.token`:** é incrementado a cada nova reprodução para descartar carregamentos
  antigos que terminem depois.
- **Áudio:** `pygame.mixer.music`. O fim da faixa é detectado no `tick()` via
  `get_busy()`. A posição de podcast é `ep_start + get_pos()/1000`, e o seek é feito com
  `play(start=...)`. O pygame não muda a velocidade de reprodução.
- **`self.mode`:** vale `"music"` ou `"podcast"`. Em podcast, anterior e próxima pulam
  ±`podcast_skip_s` segundos. `leave_podcast()` salva a posição ao voltar para as músicas.
- **Listagem do Drive:** sem chave de API, usa `gdown` (máximo de 50 arquivos por pasta).
  Com chave, usa a Drive API v3, recursiva. A última lista lida é salva em
  `library.json` para funcionar offline.
- **Cache de músicas:** um arquivo `<id do Drive>.mp3` por faixa, com limite de
  `cache_limit_mb` (padrão 1024). Ao passar do limite, apaga as faixas usadas há mais
  tempo, pelo mtime, que é atualizado a cada reprodução. A faixa atual e a próxima nunca
  são apagadas.
- **Cache de podcasts:** pasta separada, fora do limite das músicas. Só o episódio mais
  recente de cada feed é baixado sozinho. `pod_cleanup()` mantém o mais recente, os
  baixados manualmente, os em andamento e o que está tocando.
- **Janela:** `overrideredirect` e topmost. `keep_on_top()` reafirma `HWND_TOPMOST` a
  cada 300 ms (a barra de tarefas do Windows passa por cima ao receber clique), mas
  pula esse passo quando `popup_active()` detecta um menu (classe Win32 `#32768`), um
  diálogo ou um Toplevel aberto. Sem isso, o player cobre os próprios menus.
- **Modo discreto:** `watch_hover()` verifica a posição do ponteiro a cada 120 ms, porque
  os eventos Enter/Leave não são confiáveis em janela sem borda no Windows. As cores
  fazem transição entre `ACTIVE_COLORS` e `IDLE_COLORS`.

## Configuração e dados

- **Configuração** (`config.json`): fica em `%APPDATA%\drive-player` ou em
  `~/.config/drive-player`. Guarda pasta, chave de API, volume, atalhos, podcasts e
  limites. Também ficam ali `library.json` e `podcasts.json` (episódios, posições e
  marcas de ouvido).
- **Cache:** fica em `%LOCALAPPDATA%\drive-player\cache` (músicas) e `...\podcasts`. No
  Linux, em `~/.cache/drive-player` e na subpasta `podcasts`.

## Estado e pendências

- Testado apenas com dados simulados. A leitura de pastas reais do Drive e dos feeds
  reais (WAN Show via ID 1062997995 da Apple e Vergecast em
  feeds.megaphone.fm/vergecast) ainda não foi conferida.
- No Linux sob Wayland, o pynput não captura atalhos globais.
- Velocidade de reprodução exigiria trocar o pygame por outro backend (ex.: mpv).
