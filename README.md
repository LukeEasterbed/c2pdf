# c2pdf

Tool da riga di comando in Python che converte file sorgenti `.c` e `.h` (o intere cartelle di progetto) in un file PDF pronto per la stampa.

## Caratteristiche

- **Accoppiamento automatico**: ordina i file alfabeticamente e posiziona i file `.h` subito prima dei corrispondenti `.c` omonimi (prima nella stessa cartella, poi eventuali coppie tra cartelle diverse come `include/` e `src/`).
- **Impaginazione per la stampa**: ogni file inizia su una nuova pagina con un'intestazione completa (nome del file, numero di righe totali e percorso relativo se viene passata una cartella). Le pagine successive dello stesso file riportano un'intestazione compatta `(continua)` e il piè di pagina `Pagina X di Y`.
- **Numeri di riga e a capo automatico**: le righe che superano il margine destro vanno a capo senza ripetere il numero di riga.
- **Font Ubuntu Mono**: utilizza il font monospaziato **Ubuntu Mono** incluso nel pacchetto (con fallback automatico su `Courier` se assente).
- **Syntax highlighting**: colorazione basata su `Pygments` con temi `github` (default) e `vscode`, oppure modalità monocromatica in bianco e nero (`--no-color`).
- **Controlli di layout**: dimensioni separate per font del codice e dell'intestazione, formato pagina (`A4` / `Letter`), orientamento (`portrait` / `landscape`), margini, interlinea e dimensione tabulazione.

## Struttura del progetto

```text
c2pdf/
├── .gitignore
├── README.md
├── pyproject.toml
└── c2pdf/
    ├── __init__.py
    ├── cli.py
    └── fonts/
        ├── UbuntuMono-Regular.ttf
        └── UbuntuMono-Bold.ttf
```

## Installazione

Clona il repository ed entra nella cartella del progetto:

```bash
git clone https://github.com/<TUO_USERNAME>/c2pdf.git
cd c2pdf
```

### Metodo 1: Ambiente virtuale (`venv` + `pip`)

#### macOS e Ubuntu (Linux)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Per rendere il comando `c2pdf` eseguibile da qualsiasi cartella senza attivare ogni volta il `.venv`:

```bash
mkdir -p ~/.local/bin
ln -sf "$(pwd)/.venv/bin/c2pdf" ~/.local/bin/c2pdf
```

Se aprendo un nuovo terminale il comando non viene trovato, aggiungi `~/.local/bin` al tuo `PATH` nel file `~/.zshrc` (macOS) o `~/.bashrc` (Ubuntu):

```bash
export PATH="$HOME/.local/bin:$PATH"
```

#### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

*(Se PowerShell blocca l'esecuzione dello script di attivazione, puoi installare direttamente con `.venv\Scripts\pip.exe install -e .`.)*

Per usare `c2pdf` da qualsiasi cartella su Windows, crea un file `c2pdf.bat` in una cartella già presente nel `PATH` (ad esempio `C:\tools`) con questo contenuto:

```bat
@"C:\percorso\assoluto\a\c2pdf\.venv\Scripts\c2pdf.exe" %*
```

> **Nota:** tieni la cartella `c2pdf/` e il suo `.venv` in un percorso fisso, perché l'installazione editable (`-e`) e il collegamento simbolico puntano a quella posizione.

### Metodo 2: `pipx` (alternativa rapida)

Se hai installato `pipx`, dalla cartella `c2pdf/` puoi eseguire direttamente:

```bash
pipx install .
```

`pipx` crea automaticamente un ambiente isolato e rende il comando `c2pdf` disponibile ovunque nel file system.

## Utilizzo

```bash
# Intera cartella di progetto (mostra i percorsi relativi nell'intestazione)
c2pdf . -o progetto.pdf

# Singoli file (vengono comunque ordinati e accoppiati .h -> .c)
c2pdf main.c utils.c utils.h -o sorgenti.pdf

# Controllo grandezza font, tema colori e orientamento orizzontale
c2pdf ./mio_progetto -o stampa.pdf --code-size 7.5 --header-size 10 --theme vscode --orientation landscape

# Stampa monocromatica in bianco e nero escludendo cartelle di build
c2pdf . --exclude build dist --no-color -o stampa_bn.pdf
```

### Opzioni principali

| Opzione | Default | Descrizione |
| --- | --- | --- |
| `-o`, `--output` | `codice.pdf` | Percorso del file PDF di output |
| `--code-size` | `8.5` | Dimensione del font del codice in pt |
| `--header-size` | `11.0` | Dimensione del font dell'intestazione in pt |
| `--theme` | `github` | Tema colori per la sintassi (`github`, `vscode`) |
| `--no-color` | off | Stampa monocromatica in bianco e nero |
| `--page-size` | `a4` | Formato pagina (`a4`, `letter`) |
| `--orientation` | `portrait` | Orientamento (`portrait`, `landscape`) |
| `--margin` | `15.0` | Margine pagina in millimetri |
| `--line-spacing` | `1.25` | Moltiplicatore interlinea del codice |
| `--tab-size` | `4` | Numero di spazi per ogni tabulazione |
| `--exclude` | — | Nomi di cartelle extra da ignorare durante la scansione |
| `--version` | — | Mostra la versione del tool |

Per l'elenco completo delle opzioni:

```bash
c2pdf --help
```

## Dipendenze

- Python `>= 3.9`
- [ReportLab](https://www.reportlab.com/) `>= 4.0`
- [Pygments](https://pygments.org/) `>= 2.15`