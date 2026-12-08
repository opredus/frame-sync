<p align="center">
  <img src="assets/icon.png" width="110" alt="Frame Sync">
</p>

<h1 align="center">Frame Sync</h1>
<p align="center"><b>Sincronize câmeras e áudio pela forma de onda e exporte para Premiere Pro ou DaVinci Resolve.</b><br>
Gratuito e de código aberto · <b>Made by <a href="https://instagram.com/pedrovieirafilm">@pedrovieirafilm</a></b> · Frame Club</p>

---

Gravou com várias câmeras e um gravador de áudio separado? O Frame Sync escuta o som de cada arquivo,
descobre onde cada um se encaixa e entrega uma sequência pronta, com tudo alinhado — no estilo do PluralEyes.

## Instalação

1. Baixe o **`FrameSync-Setup-x.y.z.exe`** na página de [Releases](../../releases).
2. Dê dois cliques e avance. Não precisa ser administrador.
3. Abra o **Frame Sync** pelo menu Iniciar ou pelo atalho na área de trabalho.

> O Windows pode mostrar "O Windows protegeu o computador" porque o programa não tem assinatura digital paga.
> Clique em **Mais informações › Executar assim mesmo**.

## Como usar

1. **Arraste** as pastas ou arquivos para a janela. Cada pasta vira uma faixa (uma câmera ou um gravador),
   e cada mídia já começa a carregar na hora, com a própria barra de progresso e a forma de onda.
   Organize como preferir: arraste um clipe para outra faixa (ou para a área tracejada, criando uma nova),
   dê duplo clique no nome da faixa para renomear e use o botão direito para mais opções.
2. Clique em **Sincronizar** — os clipes deslizam até a posição certa. Pode clicar mesmo antes de tudo carregar:
   ele espera e sincroniza sozinho.
3. Clique em **Exportar XML** e salve.
4. Importe no seu editor:
   - **Premiere Pro:** *Arquivo › Importar…* e escolha o `.xml`. A sequência sincronizada aparece no painel Projeto.
   - **DaVinci Resolve:** *File › Import › Timeline…* e escolha o `.xml`.

Dicas:
- Quantas câmeras e áudios quiser: celular, GoPro, mirrorless, gravador Zoom/Tascam, lapela…
- Todas as mídias precisam ter algum som do ambiente (o microfone interno da câmera já basta).
- Clipes que não encontram par ficam na ordem da faixa, logo depois do clipe anterior, marcados em rosa. Ao exportar, o programa pergunta se você prefere mandá-los para o fim da sequência.

### Drift (relógios que se afastam)

Gravadores de áudio e câmeras têm relógios ligeiramente diferentes: numa gravação longa, o som do gravador
vai "escorregando" alguns milissegundos em relação ao vídeo. O Frame Sync mede isso em vários pontos de cada
gravação. **Se encontrar drift**, aparece um aviso laranja com a opção **Corrigir drift**:

- Ao exportar, ele cria cópias do áudio ajustadas ao relógio da câmera principal (WAV 24 bits, mesma taxa e
  mesmos canais), numa pasta `<nome do xml>_audio_corrigido` ao lado do XML. Os arquivos originais não são tocados.
- O XML já aponta para essas cópias. Mantenha a pasta junto com o XML.
- Desmarcando a opção, o áudio é alinhado pelo meio do clipe (o erro fica dividido entre começo e fim).
- Vídeo não é corrigido: se uma segunda câmera tiver drift em relação à principal, ela é alinhada pelo meio do clipe.

Se não houver drift, o aviso nem aparece.
- Não mova os arquivos de lugar entre exportar e importar o XML.

## Como funciona

1. O áudio de cada arquivo é decodificado em mono, 8 kHz.
2. Gera-se uma "assinatura" dos ataques do som (spectral flux em 40 bandas), que ignora diferenças de volume e de microfone.
3. Os clipes de dispositivos diferentes são comparados por correlação cruzada (FFT) e cada ligação recebe uma nota de confiança.
4. As ligações mais confiáveis formam uma árvore que posiciona tudo numa única linha do tempo. Em cada ligação, o encaixe
   é medido em vários trechos da forma de onda (GCC-PHAT): isso dá precisão no nível da amostra e mostra se o
   deslocamento muda com o tempo (drift). Os relógios de cada aparelho são estimados por mínimos quadrados.
5. Com a correção ligada, o áudio com drift é reamostrado (sinc janelada de 32 pontos) para o relógio mestre.
6. O resultado vira um XML Final Cut Pro 7 (xmeml v4), aceito pelo Premiere e pelo DaVinci.

## Rodar a partir do código

Requer Python 3.10+ (testado com 3.12).

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python main.py
```

Gerar o executável e o instalador (precisa do [Inno Setup 6](https://jrsoftware.org/isinfo.php)):

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

Ao criar uma tag `v*` no GitHub, o workflow `.github/workflows/release.yml` gera o instalador e publica na Release.

Testes com mídias sintéticas (precisa do `ffmpeg` no PATH):

```powershell
.\.venv\Scripts\python tests\make_test_media.py C:\temp\fs_teste          # sem drift
.\.venv\Scripts\python tests\make_test_media.py C:\temp\fs_drift 300      # gravador com 300 ppm de drift
.\.venv\Scripts\python tests\test_sync.py C:\temp\fs_teste
.\.venv\Scripts\python tests\test_sync.py C:\temp\fs_drift
```

## Limitações conhecidas

- A correção de drift vale para arquivos de áudio; vídeo com drift é só alinhado pelo meio.
- O drift é tratado como constante (o caso normal: um relógio um pouco mais rápido que o outro).
- A sequência usa o formato (fps/resolução) da câmera com mais material; o áudio é posicionado no frame mais próximo.
- Versão para Windows. O código é multiplataforma (Python + Qt), mas ainda não há instalador para macOS.

## Licença

[MIT](LICENSE) — use, modifique e distribua à vontade, mantendo o crédito **Made by @pedrovieirafilm**.

Componentes de terceiros: [PySide6/Qt](https://www.qt.io/) (LGPL v3), [PyAV](https://github.com/PyAV-Org/PyAV) (BSD) com
[FFmpeg](https://ffmpeg.org/) (LGPL), [NumPy](https://numpy.org/) (BSD).
