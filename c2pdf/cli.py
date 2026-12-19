from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import os
from pathlib import Path
import sys

from pygments import lex
from pygments.lexers import CLexer
from pygments.token import Token
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape, letter
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

try:
    from clang import cindex

    _HAS_CLANG = True
except ImportError:
    _HAS_CLANG = False

# ========== Registrazione automatica del font Ubuntu Mono ===========
CODE_FONT_REGULAR = "Courier"
CODE_FONT_BOLD = "Courier-Bold"


def register_code_font() -> tuple[str, str]:
    """Cerca e registra Ubuntu Mono (.ttf); se assente ripiega su Courier."""
    global CODE_FONT_REGULAR, CODE_FONT_BOLD

    pkg_fonts = Path(__file__).resolve().parent / "fonts"
    candidates = [
        pkg_fonts,
        Path("/usr/share/fonts/truetype/ubuntu"),
        Path("/usr/local/share/fonts"),
        Path.home() / "Library/Fonts",
        Path("/Library/Fonts"),
    ]

    for folder in candidates:
        reg = folder / "UbuntuMono-Regular.ttf"
        bold = folder / "UbuntuMono-Bold.ttf"
        if reg.exists():
            try:
                pdfmetrics.registerFont(TTFont("UbuntuMono", str(reg)))
                CODE_FONT_REGULAR = "UbuntuMono"
                if bold.exists():
                    pdfmetrics.registerFont(TTFont("UbuntuMono-Bold", str(bold)))
                    CODE_FONT_BOLD = "UbuntuMono-Bold"
                else:
                    CODE_FONT_BOLD = "UbuntuMono"
                return CODE_FONT_REGULAR, CODE_FONT_BOLD
            except Exception:
                pass

    return CODE_FONT_REGULAR, CODE_FONT_BOLD


# ========= Analisi semantica opzionale via libclang ==========
def _extract_flags_from_compdb(compdb_dir: Path, target_file: Path) -> list[str]:
    """Estrae i flag di compilazione per target_file da compile_commands.json."""
    try:
        compdb = cindex.CompilationDatabase.fromDirectory(str(compdb_dir))
        lookup_path = target_file.resolve()
        commands = compdb.getCompileCommands(str(lookup_path))
        # Se è un .h non presente nel compdb, prova il .c omonimo
        if not commands and target_file.suffix.lower() == ".h":
            c_sibling = target_file.with_suffix(".c")
            if c_sibling.is_file():
                lookup_path = c_sibling.resolve()
                commands = compdb.getCompileCommands(str(lookup_path))
    except Exception:
        return []

    if not commands:
        return []

    cmd = commands[0]
    cmd_dir = Path(cmd.directory) if cmd.directory else compdb_dir
    raw_args = list(cmd.arguments)
    flags: list[str] = []
    skip_next = False
    lookup_resolved = lookup_path.resolve()

    for arg in raw_args[1:]:
        if skip_next:
            skip_next = False
            continue
        if arg in ("-o", "-MF", "-MT", "-MQ"):
            skip_next = True
            continue
        if arg in ("-c", "-MD", "-MMD", "--"):
            continue
        # Rende assoluti i percorsi -I relativi
        if arg.startswith("-I") and len(arg) > 2:
            inc = Path(arg[2:])
            if not inc.is_absolute():
                arg = f"-I{(cmd_dir / inc).resolve()}"
            flags.append(arg)
            continue
        # Ignora il percorso del file sorgente stesso (relativo o assoluto)
        if not arg.startswith("-"):
            cand = Path(arg)
            if not cand.is_absolute():
                cand = cmd_dir / cand
            try:
                if cand.resolve() == lookup_resolved:
                    continue
            except OSError:
                pass
        flags.append(arg)

    return flags


def _load_compile_flags(target_file: Path) -> list[str]:
    """Cerca compile_commands.json o compile_flags.txt risalendo le cartelle."""
    current = target_file.resolve().parent
    for folder in (current, *current.parents):
        if (folder / "compile_commands.json").is_file():
            flags = _extract_flags_from_compdb(folder, target_file)
            if flags:
                return flags
        cf = folder / "compile_flags.txt"
        if cf.is_file():
            return [
                line.strip()
                for line in cf.read_text(encoding="utf-8", errors="ignore").splitlines()
                if line.strip() and not line.strip().startswith("#")
            ]
    return []


def collect_semantic_map(path: Path) -> dict[tuple[int, int], object]:
    """Restituisce {(riga_1based, col_1based): Token.*} usando libclang."""
    if not _HAS_CLANG:
        return {}

    flags = _load_compile_flags(path)
    if path.suffix.lower() == ".h" and "-x" not in flags:
        flags = ["-x", "c", *flags]

    try:
        index = cindex.Index.create()
        tu = index.parse(
            str(path),
            args=flags,
            options=cindex.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD,
        )
    except Exception:
        return {}

    semantic_map: dict[tuple[int, int], object] = {}
    target_path = path.resolve()

    for tok in tu.get_tokens(extent=tu.cursor.extent):
        if tok.kind != cindex.TokenKind.IDENTIFIER:
            continue
        loc = tok.location
        if loc.file is None:
            continue
        try:
            if Path(loc.file.name).resolve() != target_path:
                continue
        except OSError:
            continue

        kind = tok.cursor.kind
        pos = (loc.line, loc.column)

        if kind in (
            cindex.CursorKind.TYPE_REF,
            cindex.CursorKind.TYPEDEF_DECL,
            cindex.CursorKind.STRUCT_DECL,
            cindex.CursorKind.ENUM_DECL,
            cindex.CursorKind.UNION_DECL,
        ):
            semantic_map[pos] = Token.Keyword.Type
        elif kind in (
            cindex.CursorKind.FUNCTION_DECL,
            cindex.CursorKind.CALL_EXPR,
        ):
            semantic_map[pos] = Token.Name.Function
        elif kind in (
            cindex.CursorKind.MACRO_DEFINITION,
            cindex.CursorKind.MACRO_INSTANTIATION,
            cindex.CursorKind.ENUM_CONSTANT_DECL,
        ):
            semantic_map[pos] = Token.Name.Constant

    return semantic_map


# ========= c2pdf ==========
DEFAULT_IGNORE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
}

FOOTER_RESERVE = 18.0  # pt riservati in basso per il piè di pagina


@dataclass(frozen=True)
class SourceFile:
    path: Path
    display_rel_path: str | None


class NumberedCanvas(canvas.Canvas):
    """Canvas che aggiunge 'Pagina X di Y' e il nome file nel piè di pagina."""

    def __init__(
        self,
        *args,
        doc_margin: float,
        footer_font_size: float,
        monochrome: bool,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []
        self._doc_margin = doc_margin
        self._footer_font_size = footer_font_size
        self._monochrome = monochrome
        self._footer_label = ""

    def set_footer_label(self, label: str) -> None:
        self._footer_label = label

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, total_pages: int) -> None:
        page_w, _ = self._pagesize
        margin = self._doc_margin
        y_line = margin + 12.0
        y_text = margin + 2.5

        rule_color = (
            colors.HexColor("#888888")
            if self._monochrome
            else colors.HexColor("#CBD5E1")
        )
        text_color = colors.black if self._monochrome else colors.HexColor("#64748B")

        self.saveState()
        self.setStrokeColor(rule_color)
        self.setLineWidth(0.4)
        self.line(margin, y_line, page_w - margin, y_line)

        self.setFont("Helvetica", self._footer_font_size)
        self.setFillColor(text_color)

        page_text = f"Pagina {self._pageNumber} di {total_pages}"
        page_text_w = pdfmetrics.stringWidth(
            page_text, "Helvetica", self._footer_font_size
        )
        self.drawRightString(page_w - margin, y_text, page_text)

        max_label_w = max(0.0, (page_w - 2 * margin) - page_text_w - 12.0)
        label = truncate_text(
            self._footer_label,
            "Helvetica",
            self._footer_font_size,
            max_label_w,
            from_left=True,
        )
        if label:
            self.drawString(margin, y_text, label)
        self.restoreState()


def truncate_text(
    text: str,
    font_name: str,
    font_size: float,
    max_width: float,
    *,
    from_left: bool = False,
) -> str:
    if max_width <= 0:
        return ""
    if pdfmetrics.stringWidth(text, font_name, font_size) <= max_width:
        return text

    ellipsis = "..."
    if pdfmetrics.stringWidth(ellipsis, font_name, font_size) >= max_width:
        return ""

    low, high = 0, len(text)
    best = ""
    while low <= high:
        mid = (low + high) // 2
        candidate = (
            f"{ellipsis}{text[len(text) - mid:]}" if from_left else f"{text[:mid]}{ellipsis}"
        )
        if pdfmetrics.stringWidth(candidate, font_name, font_size) <= max_width:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    return best


def collect_files(raw_inputs: list[str], extra_excludes: set[str]) -> list[SourceFile]:
    ignore_dirs = DEFAULT_IGNORE_DIRS | extra_excludes
    seen: set[Path] = set()
    collected: list[SourceFile] = []

    for item in raw_inputs:
        target = Path(item).expanduser()
        if not target.exists():
            print(f"Avviso: percorso non trovato, ignorato -> {item}", file=sys.stderr)
            continue

        if target.is_dir():
            root = target.resolve()
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in ignore_dirs)
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    if fpath.suffix.lower() not in {".c", ".h"}:
                        continue
                    resolved = fpath.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        rel = resolved.relative_to(root).as_posix()
                        collected.append(SourceFile(path=resolved, display_rel_path=rel))
        elif target.is_file():
            if target.suffix.lower() not in {".c", ".h"}:
                print(
                    f"Avviso: estensione non supportata (.c/.h), ignorato -> {item}",
                    file=sys.stderr,
                )
                continue
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                collected.append(SourceFile(path=resolved, display_rel_path=None))

    return collected


def sort_and_pair_files(files: list[SourceFile]) -> list[SourceFile]:
    """Ordina per nome base; per omonimi accoppia prima stessa cartella (.h poi .c),
    poi eventuali coppie tra cartelle diverse (es. include/ e src/)."""
    by_stem: dict[str, list[SourceFile]] = defaultdict(list)
    for sf in files:
        by_stem[sf.path.stem.lower()].append(sf)

    ordered: list[SourceFile] = []
    for stem in sorted(by_stem.keys()):
        group = by_stem[stem]
        headers = [f for f in group if f.path.suffix.lower() == ".h"]
        sources = [f for f in group if f.path.suffix.lower() == ".c"]

        headers_by_dir: dict[Path, list[SourceFile]] = defaultdict(list)
        sources_by_dir: dict[Path, list[SourceFile]] = defaultdict(list)
        for h in sorted(headers, key=lambda x: str(x.path)):
            headers_by_dir[h.path.parent].append(h)
        for c in sorted(sources, key=lambda x: str(x.path)):
            sources_by_dir[c.path.parent].append(c)

        common_dirs = sorted(
            set(headers_by_dir.keys()) & set(sources_by_dir.keys()),
            key=str,
        )
        used_headers: set[Path] = set()
        used_sources: set[Path] = set()

        for d in common_dirs:
            for h in headers_by_dir[d]:
                ordered.append(h)
                used_headers.add(h.path)
            for c in sources_by_dir[d]:
                ordered.append(c)
                used_sources.add(c.path)

        rem_headers = sorted(
            (h for h in headers if h.path not in used_headers),
            key=lambda x: str(x.path),
        )
        rem_sources = sorted(
            (c for c in sources if c.path not in used_sources),
            key=lambda x: str(x.path),
        )
        ordered.extend(rem_headers)
        ordered.extend(rem_sources)

    return ordered


def sanitize_line(text: str) -> str:
    cleaned = "".join(ch if (ch >= " " and ch != "\x7f") else " " for ch in text)
    return cleaned.encode("cp1252", errors="replace").decode("cp1252")


def read_source_lines(path: Path, tab_size: int) -> list[str]:
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raw = path.read_text(encoding="latin-1", errors="replace")

    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    return [sanitize_line(line.expandtabs(tab_size)) for line in lines]


# =============== COLOR THEME ================
THEMES: dict[str, dict[str, str]] = {
    "github": {
        "preproc": "#8250DF",   # viola morbido (#include, #define)
        "comment": "#6E7781",   # grigio pulito
        "type": "#0550AE",      # blu profondo (int, char, struct, uint32_t)
        "keyword": "#CF222E",   # rosso rubino (if, for, return, while)
        "string": "#0A3069",    # blu scuro ("testo", 'a')
        "number": "#953800",    # ambra scuro (0, 42, 0xFF)
        "function": "#6639BA",  # indaco (nomi di funzione)
        "constant": "#0550AE",  # blu (MACRO_COSTANTI)
        "default": "#24292F",   # quasi nero (più riposante del nero puro)
    },
    "vscode": {
        "preproc": "#AF00DB",
        "comment": "#008000",
        "type": "#267F99",
        "keyword": "#0000FF",
        "string": "#A31515",
        "number": "#098658",
        "function": "#795E26",
        "constant": "#0070C1",
        "default": "#1F1F1F",
    },
}


def style_for_token(
    ttype, monochrome: bool, theme: str = "github"
) -> tuple[colors.Color, str]:
    if monochrome:
        font = CODE_FONT_BOLD if ttype in Token.Keyword else CODE_FONT_REGULAR
        return colors.black, font

    pal = THEMES.get(theme, THEMES["github"])

    if ttype in Token.Comment.Preproc or ttype in Token.Comment.PreprocFile:
        return colors.HexColor(pal["preproc"]), CODE_FONT_REGULAR
    if ttype in Token.Comment:
        return colors.HexColor(pal["comment"]), CODE_FONT_REGULAR
    if ttype in Token.Keyword.Type:
        return colors.HexColor(pal["type"]), CODE_FONT_BOLD
    if ttype in Token.Keyword:
        return colors.HexColor(pal["keyword"]), CODE_FONT_BOLD
    if ttype in Token.Literal.String:
        return colors.HexColor(pal["string"]), CODE_FONT_REGULAR
    if ttype in Token.Literal.Number:
        return colors.HexColor(pal["number"]), CODE_FONT_REGULAR
    if ttype in Token.Name.Function:
        return colors.HexColor(pal["function"]), CODE_FONT_REGULAR
    if ttype in Token.Name.Constant:
        return colors.HexColor(pal["constant"]), CODE_FONT_BOLD
    return colors.HexColor(pal["default"]), CODE_FONT_REGULAR


# ============== COLOR THEME FIN ==================


def tokenize_lines(
    lines: list[str],
    monochrome: bool,
    theme: str = "github",
    semantic_map: dict[tuple[int, int], object] | None = None,
) -> list[list[tuple[str, colors.Color, str]]]:
    if not lines:
        return []
    full_code = "\n".join(lines)
    lexer = CLexer(stripnl=False, ensurenl=False)
    result: list[list[tuple[str, colors.Color, str]]] = [[]]

    line_no = 1
    col_no = 1
    sem = semantic_map or {}

    for ttype, value in lex(full_code, lexer):
        if ttype in Token.Name and (line_no, col_no) in sem:
            ttype = sem[(line_no, col_no)]

        color, font_name = style_for_token(ttype, monochrome, theme)
        parts = value.split("\n")
        for i, part in enumerate(parts):
            if i > 0:
                result.append([])
                line_no += 1
                col_no = 1
            if part:
                result[-1].append((part, color, font_name))
                col_no += len(part)

    if len(result) < len(lines):
        result.extend([] for _ in range(len(lines) - len(result)))
    return result[: len(lines)]


def wrap_tokenized_line(
    segments: list[tuple[str, colors.Color, str]],
    max_chars: int,
) -> list[list[tuple[str, colors.Color, str]]]:
    if max_chars < 1:
        max_chars = 1
    if not segments:
        return [[]]

    rows: list[list[tuple[str, colors.Color, str]]] = []
    current_row: list[tuple[str, colors.Color, str]] = []
    col = 0

    for text, color, font_name in segments:
        idx = 0
        n = len(text)
        while idx < n:
            remaining = max_chars - col
            if remaining <= 0:
                rows.append(current_row)
                current_row = []
                col = 0
                remaining = max_chars
            piece = text[idx : idx + remaining]
            current_row.append((piece, color, font_name))
            col += len(piece)
            idx += len(piece)

    if current_row or not rows:
        rows.append(current_row)
    return rows


def format_line_count(total_lines: int) -> str:
    return "1 riga" if total_lines == 1 else f"{total_lines} righe"


def draw_file_header(
    c: NumberedCanvas,
    *,
    sf: SourceFile,
    total_lines: int,
    left: float,
    right: float,
    top: float,
    header_size: float,
    monochrome: bool,
) -> float:
    has_rel = sf.display_rel_path is not None
    pad_x = 8.0
    pad_y = max(5.0, header_size * 0.45)
    top_line_h = header_size * 1.25
    sub_size = max(header_size * 0.78, 6.0)
    count_size = max(header_size * 0.85, 6.0)
    gap_between = (header_size * 0.2) if has_rel else 0.0
    sub_line_h = (sub_size * 1.3) if has_rel else 0.0
    header_height = pad_y * 2 + top_line_h + gap_between + sub_line_h

    box_bottom = top - header_height
    bg_color = colors.HexColor("#F2F2F2") if monochrome else colors.HexColor("#F1F5F9")
    border_color = colors.HexColor("#666666") if monochrome else colors.HexColor("#CBD5E1")
    accent_color = colors.black if monochrome else colors.HexColor("#1E3A5F")
    title_color = colors.black if monochrome else colors.HexColor("#0F172A")
    meta_color = colors.black if monochrome else colors.HexColor("#475569")

    c.saveState()
    c.setFillColor(bg_color)
    c.setStrokeColor(border_color)
    c.setLineWidth(0.6)
    c.rect(left, box_bottom, right - left, header_height, fill=1, stroke=1)

    c.setFillColor(accent_color)
    c.rect(left, box_bottom, 3.0, header_height, fill=1, stroke=0)

    inner_left = left + pad_x + 2.0
    inner_right = right - pad_x
    inner_w = inner_right - inner_left

    row1_y = top - pad_y - header_size * 0.88
    count_text = format_line_count(total_lines)
    count_w = pdfmetrics.stringWidth(count_text, "Helvetica", count_size)

    c.setFont("Helvetica", count_size)
    c.setFillColor(meta_color)
    c.drawRightString(inner_right, row1_y, count_text)

    max_title_w = max(0.0, inner_w - count_w - 12.0)
    title_text = truncate_text(sf.path.name, "Helvetica-Bold", header_size, max_title_w)
    c.setFont("Helvetica-Bold", header_size)
    c.setFillColor(title_color)
    c.drawString(inner_left, row1_y, title_text)

    if has_rel and sf.display_rel_path is not None:
        rel_display = (
            sf.display_rel_path
            if "/" in sf.display_rel_path
            else f"./{sf.display_rel_path}"
        )
        rel_text = f"Percorso: {rel_display}"
        rel_text = truncate_text(
            rel_text, "Helvetica", sub_size, inner_w, from_left=True
        )
        row2_y = box_bottom + pad_y + sub_size * 0.2
        c.setFont("Helvetica", sub_size)
        c.setFillColor(meta_color)
        c.drawString(inner_left, row2_y, rel_text)

    c.restoreState()
    return box_bottom


def draw_continuation_header(
    c: NumberedCanvas,
    *,
    sf: SourceFile,
    total_lines: int,
    left: float,
    right: float,
    top: float,
    header_size: float,
    monochrome: bool,
) -> float:
    cont_size = max(header_size * 0.8, 6.0)
    bar_h = cont_size * 1.4 + 4.0
    bottom = top - bar_h
    text_y = bottom + 4.0

    line_color = colors.HexColor("#888888") if monochrome else colors.HexColor("#CBD5E1")
    text_color = colors.black if monochrome else colors.HexColor("#475569")

    c.saveState()
    c.setFont("Helvetica", cont_size)
    c.setFillColor(text_color)

    count_text = format_line_count(total_lines)
    count_w = pdfmetrics.stringWidth(count_text, "Helvetica", cont_size)
    c.drawRightString(right, text_y, count_text)

    max_title_w = max(0.0, (right - left) - count_w - 12.0)
    title_text = truncate_text(
        f"{sf.path.name}  (continua)", "Helvetica-Bold", cont_size, max_title_w
    )
    c.setFont("Helvetica-Bold", cont_size)
    c.drawString(left, text_y, title_text)

    c.setStrokeColor(line_color)
    c.setLineWidth(0.5)
    c.line(left, bottom, right, bottom)
    c.restoreState()
    return bottom


def render_file(
    c: NumberedCanvas,
    sf: SourceFile,
    *,
    page_w: float,
    page_h: float,
    margin: float,
    code_size: float,
    header_size: float,
    line_spacing: float,
    tab_size: int,
    monochrome: bool,
    theme: str,
) -> None:
    c.set_footer_label(sf.display_rel_path or sf.path.name)

    lines = read_source_lines(sf.path, tab_size)
    total_lines = len(lines)
    semantic_map = collect_semantic_map(sf.path)
    tokenized = tokenize_lines(lines, monochrome, theme, semantic_map=semantic_map)

    content_left = margin
    content_right = page_w - margin
    content_top = page_h - margin
    code_bottom = margin + FOOTER_RESERVE

    line_height = code_size * line_spacing
    char_width = pdfmetrics.stringWidth("M", CODE_FONT_REGULAR, code_size)
    num_digits = max(3, len(str(max(total_lines, 1))))
    ln_col_w = num_digits * char_width + 6.0
    divider_x = content_left + ln_col_w + 4.0
    code_x = divider_x + 6.0
    available_code_w = content_right - code_x
    if available_code_w < char_width:
        raise ValueError(
            "Spazio orizzontale insufficiente per il codice: "
            "riduci --code-size, riduci --margin oppure usa --orientation landscape."
        )
    max_chars = int(available_code_w // char_width)

    header_bottom = draw_file_header(
        c,
        sf=sf,
        total_lines=total_lines,
        left=content_left,
        right=content_right,
        top=content_top,
        header_size=header_size,
        monochrome=monochrome,
    )
    code_gap = 8.0
    divider_top = header_bottom - 4.0
    y = header_bottom - code_gap - code_size * 0.85
    last_y: float | None = None

    if total_lines == 0:
        c.setFont("Helvetica-Oblique", code_size)
        c.setFillColor(colors.black if monochrome else colors.HexColor("#64748B"))
        c.drawString(content_left + 4.0, y, "(file vuoto - 0 righe)")
        c.showPage()
        return

    line_num_color = colors.black if monochrome else colors.HexColor("#64748B")
    divider_color = (
        colors.HexColor("#888888") if monochrome else colors.HexColor("#CBD5E1")
    )

    def finish_page(page_top: float, page_last: float | None) -> None:
        if page_last is not None:
            c.saveState()
            c.setStrokeColor(divider_color)
            c.setLineWidth(0.5)
            c.line(divider_x, page_top, divider_x, page_last - code_size * 0.25)
            c.restoreState()
        c.showPage()

    for line_idx, segments in enumerate(tokenized, start=1):
        wrapped_rows = wrap_tokenized_line(segments, max_chars)
        for wrap_idx, row in enumerate(wrapped_rows):
            if y < code_bottom:
                finish_page(divider_top, last_y)
                header_bottom = draw_continuation_header(
                    c,
                    sf=sf,
                    total_lines=total_lines,
                    left=content_left,
                    right=content_right,
                    top=content_top,
                    header_size=header_size,
                    monochrome=monochrome,
                )
                divider_top = header_bottom - 4.0
                y = header_bottom - code_gap - code_size * 0.85
                last_y = None

            if wrap_idx == 0:
                c.setFont(CODE_FONT_REGULAR, code_size)
                c.setFillColor(line_num_color)
                c.drawRightString(divider_x - 5.0, y, str(line_idx))

            x = code_x
            for piece, color, font_name in row:
                c.setFont(font_name, code_size)
                c.setFillColor(color)
                c.drawString(x, y, piece)
                x += len(piece) * char_width

            last_y = y
            y -= line_height

    finish_page(divider_top, last_y)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="c2pdf",
        description="Converte file .c/.h o cartelle progetto in un PDF pronto per la stampa.",
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        help="Uno o più file .c/.h oppure una o più cartelle di progetto.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="codice.pdf",
        help="Percorso del file PDF di output (default: codice.pdf).",
    )
    parser.add_argument(
        "--code-size",
        type=float,
        default=8.5,
        help="Dimensione del font del codice in pt (default: 8.5).",
    )
    parser.add_argument(
        "--header-size",
        type=float,
        default=11.0,
        help="Dimensione del font dell'intestazione in pt (default: 11.0).",
    )
    parser.add_argument(
        "--page-size",
        type=str.lower,
        choices=["a4", "letter"],
        default="a4",
        help="Formato pagina (default: a4).",
    )
    parser.add_argument(
        "--orientation",
        type=str.lower,
        choices=["portrait", "landscape"],
        default="portrait",
        help="Orientamento pagina (default: portrait).",
    )
    parser.add_argument(
        "--margin",
        type=float,
        default=15.0,
        help="Margine pagina in millimetri (default: 15).",
    )
    parser.add_argument(
        "--line-spacing",
        type=float,
        default=1.25,
        help="Moltiplicatore interlinea del codice (default: 1.25).",
    )
    parser.add_argument(
        "--tab-size",
        type=int,
        default=4,
        help="Numero di spazi per tabulazione (default: 4).",
    )
    parser.add_argument(
        "--exclude",
        nargs="*",
        default=[],
        help="Nomi di cartelle extra da ignorare durante la scansione (es. build dist).",
    )
    parser.add_argument(
        "--theme",
        type=str.lower,
        choices=list(THEMES.keys()),
        default="github",
        help="Tema colori per il codice (default: github).",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Stampa monocromatica in bianco e nero (parole chiave in grassetto).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s 1.1.0",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.code_size <= 0:
        parser.error("--code-size deve essere maggiore di 0.")
    if args.header_size <= 0:
        parser.error("--header-size deve essere maggiore di 0.")
    if args.margin < 0:
        parser.error("--margin non può essere negativo.")
    if args.line_spacing < 1.0:
        parser.error("--line-spacing deve essere >= 1.0.")
    if args.tab_size < 1:
        parser.error("--tab-size deve essere >= 1.")

    files = collect_files(args.inputs, set(args.exclude))
    if not files:
        print("Errore: nessun file .c o .h valido trovato.", file=sys.stderr)
        return 1

    ordered_files = sort_and_pair_files(files)

    base_size = A4 if args.page_size == "a4" else letter
    page_size = landscape(base_size) if args.orientation == "landscape" else base_size
    page_w, page_h = page_size
    margin_pt = args.margin * mm
    footer_font_size = max(6.5, min(args.header_size * 0.75, 9.0))

    output_path = Path(args.output).expanduser()
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        pdf = NumberedCanvas(
            str(output_path),
            pagesize=page_size,
            doc_margin=margin_pt,
            footer_font_size=footer_font_size,
            monochrome=args.no_color,
        )
        pdf.setTitle(output_path.stem)

        register_code_font()

        for sf in ordered_files:
            render_file(
                pdf,
                sf,
                page_w=page_w,
                page_h=page_h,
                margin=margin_pt,
                code_size=args.code_size,
                header_size=args.header_size,
                line_spacing=args.line_spacing,
                tab_size=args.tab_size,
                monochrome=args.no_color,
                theme=args.theme,
            )

        pdf.save()
    except (OSError, ValueError) as exc:
        print(f"Errore durante la generazione del PDF: {exc}", file=sys.stderr)
        return 1

    print(f"PDF creato: {output_path.resolve()} ({len(ordered_files)} file)")
    for i, sf in enumerate(ordered_files, start=1):
        label = sf.display_rel_path or str(sf.path)
        print(f"  {i:2d}. {label}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
