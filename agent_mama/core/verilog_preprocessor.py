"""Verilog/SystemVerilog Preprocessor and Design-Source Filelist Resolver.

Layer 1 module: imports Python stdlib and Layer 0 (``agent_mama.errors``) only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Iterable, Sequence

from agent_mama.errors import ElaborationError, SourceSpan, VerilogSyntaxError

DEFAULT_TESSENT_MACROS: dict[str, str] = {
    "TESSENT": "1",
    "MGC_TESSENT": "1",
    "SYNTHESIS": "1",
}
DEFAULT_PRAGMA_PREFIXES: tuple[str, ...] = (
    "synthesis",
    "synopsys",
    "pragma",
    "tessent",
)
DEFAULT_LIB_EXTENSIONS: tuple[str, ...] = (".v", ".sv", ".vg")

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


@dataclass(frozen=True, slots=True)
class LineOrigin:
    """Exact original source coordinate for an emitted preprocessed line."""

    file: str
    line: int
    included_from: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class MacroDef:
    """Preprocessor `` `define `` macro definition."""

    name: str
    params: tuple[str, ...] | None
    body: str
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class PragmaDirective:
    """Captured synthesis/tool pragma annotation with source location."""

    prefix: str
    directive: str
    span: SourceSpan


@dataclass(slots=True)
class DesignSourcesConfig:
    """Normalized ``set_design_sources`` + ``-f``/``-y``/``-v``/``+libext+`` configuration."""

    files: list[Path] = field(default_factory=list)
    library_files: list[Path] = field(default_factory=list)
    library_dirs: list[Path] = field(default_factory=list)
    library_extensions: tuple[str, ...] = DEFAULT_LIB_EXTENSIONS
    include_dirs: list[Path] = field(default_factory=list)
    macros: dict[str, str] = field(default_factory=dict)
    pragma_list: tuple[str, ...] = DEFAULT_PRAGMA_PREFIXES
    format_hint: str | None = None

    def discover_library_module(self, module_name: str) -> Path | None:
        """Search ``-y`` directories across ``+libext+`` extensions for ``module_name``."""
        for lib_dir in self.library_dirs:
            for ext in self.library_extensions:
                norm_ext = ext if ext.startswith(".") else f".{ext}"
                candidate = lib_dir / f"{module_name}{norm_ext}"
                if candidate.is_file():
                    return candidate
        return None


@dataclass(slots=True)
class PreprocessedSource:
    """Preprocessed Verilog/SV source text with exact line-origin tracking."""

    text: str
    line_map: tuple[LineOrigin, ...]
    timescale: str | None = None
    macros: dict[str, MacroDef] = field(default_factory=dict)
    pragmas: list[PragmaDirective] = field(default_factory=list)
    included_files: tuple[str, ...] = ()
    celldefine_spans: tuple[tuple[int, int], ...] = ()

    def resolve_span(self, output_line: int, col: int = 1) -> SourceSpan:
        """Map a 1-based line number in ``self.text`` back to its original ``SourceSpan``."""
        if not self.line_map:
            return SourceSpan(None, output_line, col)
        idx = max(0, min(output_line - 1, len(self.line_map) - 1))
        origin = self.line_map[idx]
        return SourceSpan(origin.file, origin.line, col)


def _expand_env_vars(token: str) -> str:
    return _ENV_VAR_RE.sub(
        lambda m: os.environ.get(m.group(1) or m.group(2), m.group(0)),
        token,
    )


def _strip_filelist_comments(text: str) -> str:
    # Strip /* ... */ and // / # line comments while preserving quoted strings.
    out: list[str] = []
    i = 0
    n = len(text)
    in_quote = False
    while i < n:
        ch = text[i]
        if in_quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                raise VerilogSyntaxError("Unterminated /* ... */ comment in filelist.", code="VLOG-010")
            newlines = text[i : end + 2].count("\n")
            out.extend("\n" * newlines)
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _tokenize_filelist(text: str) -> list[str]:
    """Windows-safe tokenizer for ``.f`` filelists (preserves backslashes)."""
    cleaned = _strip_filelist_comments(text)
    tokens: list[str] = []
    i = 0
    n = len(cleaned)
    while i < n:
        while i < n and cleaned[i].isspace():
            i += 1
        if i >= n:
            break
        if cleaned[i] == '"':
            i += 1
            start = i
            while i < n and cleaned[i] != '"':
                i += 1
            tokens.append(cleaned[start:i])
            if i < n:
                i += 1
        else:
            start = i
            while i < n and not cleaned[i].isspace():
                i += 1
            tokens.append(cleaned[start:i])
    return tokens


def parse_filelist(
    filelist_path: str | Path,
    *,
    relative_to_filelist: bool = False,
    base_dir: str | Path | None = None,
    _visited: set[Path] | None = None,
    _config: DesignSourcesConfig | None = None,
) -> DesignSourcesConfig:
    """Parse a Verilog ``-f`` / ``-F`` filelist recursively into ``DesignSourcesConfig``."""
    fpath = Path(filelist_path).resolve()
    if not fpath.is_file():
        raise ElaborationError(f"Filelist not found: {fpath}", code="VLOG-404")

    visited = _visited if _visited is not None else set()
    if fpath in visited:
        raise ElaborationError(f"Recursive filelist cycle detected: {fpath}", code="VLOG-011")
    visited.add(fpath)

    cfg = _config if _config is not None else DesignSourcesConfig()
    anchor = fpath.parent if relative_to_filelist else (Path(base_dir).resolve() if base_dir else Path.cwd())

    tokens = _tokenize_filelist(fpath.read_text(encoding="utf-8"))
    idx = 0
    while idx < len(tokens):
        tok = _expand_env_vars(tokens[idx])
        idx += 1

        if tok in ("-f", "-F"):
            if idx >= len(tokens):
                raise ElaborationError(f"Missing path after '{tok}' in {fpath}.", code="VLOG-011")
            sub = Path(_expand_env_vars(tokens[idx]))
            idx += 1
            sub_resolved = sub if sub.is_absolute() else (anchor / sub)
            parse_filelist(
                sub_resolved,
                relative_to_filelist=(tok == "-F"),
                base_dir=anchor,
                _visited=visited,
                _config=cfg,
            )
            continue

        if tok == "-y":
            if idx >= len(tokens):
                raise ElaborationError(f"Missing directory after '-y' in {fpath}.", code="VLOG-011")
            d = Path(_expand_env_vars(tokens[idx]))
            idx += 1
            cfg.library_dirs.append((d if d.is_absolute() else (anchor / d)).resolve())
            continue

        if tok == "-v":
            if idx >= len(tokens):
                raise ElaborationError(f"Missing file after '-v' in {fpath}.", code="VLOG-011")
            lf = Path(_expand_env_vars(tokens[idx]))
            idx += 1
            cfg.library_files.append((lf if lf.is_absolute() else (anchor / lf)).resolve())
            continue

        if tok.startswith("+incdir+"):
            for raw_dir in tok[len("+incdir+") :].split("+"):
                if not raw_dir:
                    continue
                inc = Path(_expand_env_vars(raw_dir))
                cfg.include_dirs.append((inc if inc.is_absolute() else (anchor / inc)).resolve())
            continue

        if tok.startswith("+libext+"):
            exts = tuple(
                (e if e.startswith(".") else f".{e}")
                for e in tok[len("+libext+") :].split("+")
                if e
            )
            if exts:
                cfg.library_extensions = exts
            continue

        if tok.startswith("+define+"):
            for item in tok[len("+define+") :].split("+"):
                if not item:
                    continue
                if "=" in item:
                    k, v = item.split("=", 1)
                    cfg.macros[k.strip()] = v.strip()
                else:
                    cfg.macros[item.strip()] = "1"
            continue

        if tok in ("-sv", "-sverilog"):
            cfg.format_hint = "sv"
            continue
        if tok in ("-v2k", "-v2001"):
            cfg.format_hint = "v2001"
            continue
        if tok in ("-v95", "-v1995"):
            cfg.format_hint = "v1995"
            continue
        if tok.startswith("-"):
            continue

        src = Path(tok)
        cfg.files.append((src if src.is_absolute() else (anchor / src)).resolve())

    visited.remove(fpath)
    return cfg


def resolve_design_sources(
    sources: Iterable[str | Path] = (),
    *,
    filelists: Iterable[str | Path] = (),
    include_directories: Iterable[str | Path] = (),
    library_directories: Iterable[str | Path] = (),
    library_files: Iterable[str | Path] = (),
    library_extensions: Sequence[str] = DEFAULT_LIB_EXTENSIONS,
    macros: dict[str, str] | None = None,
    pragma_list: Sequence[str] = DEFAULT_PRAGMA_PREFIXES,
    base_dir: str | Path | None = None,
) -> DesignSourcesConfig:
    """Build a unified ``DesignSourcesConfig`` mirroring ``set_design_sources``."""
    cfg = DesignSourcesConfig(
        library_extensions=tuple(
            (e if e.startswith(".") else f".{e}") for e in library_extensions
        ),
        pragma_list=tuple(p.lower() for p in pragma_list),
    )
    anchor = Path(base_dir).resolve() if base_dir else Path.cwd()

    for inc in include_directories:
        p = Path(inc)
        cfg.include_dirs.append((p if p.is_absolute() else (anchor / p)).resolve())
    for ld in library_directories:
        p = Path(ld)
        cfg.library_dirs.append((p if p.is_absolute() else (anchor / p)).resolve())
    for lf in library_files:
        p = Path(lf)
        cfg.library_files.append((p if p.is_absolute() else (anchor / p)).resolve())
    for fl in filelists:
        parse_filelist(fl, base_dir=anchor, _config=cfg)
    for src in sources:
        p = Path(src)
        cfg.files.append((p if p.is_absolute() else (anchor / p)).resolve())
    if macros:
        cfg.macros.update(macros)
    return cfg


@dataclass(slots=True)
class _IfFrame:
    parent_active: bool
    branch_taken: bool
    current_active: bool
    seen_else: bool
    span: SourceSpan


class VerilogPreprocessor:
    """Verilog/SV preprocessor with exact original file/line provenance."""

    def __init__(
        self,
        *,
        include_dirs: Sequence[str | Path] = (),
        macros: dict[str, str] | None = None,
        use_default_tessent_macros: bool = True,
        pragma_list: Sequence[str] = DEFAULT_PRAGMA_PREFIXES,
    ) -> None:
        self.include_dirs: list[Path] = [Path(d).resolve() for d in include_dirs]
        self.pragma_prefixes = tuple(p.lower() for p in pragma_list)
        self.macros: dict[str, MacroDef] = {}
        if use_default_tessent_macros:
            for k, v in DEFAULT_TESSENT_MACROS.items():
                self.macros[k] = MacroDef(name=k, params=None, body=v)
        if macros:
            for k, v in macros.items():
                self.macros[k] = MacroDef(name=k, params=None, body=str(v))

        self._if_stack: list[_IfFrame] = []
        self._translate_off = False
        self._timescale: str | None = None
        self._pragmas: list[PragmaDirective] = []
        self._included_files: list[str] = []
        self._celldefine_spans: list[tuple[int, int]] = []
        self._celldefine_start: int | None = None
        self._out_lines: list[str] = []
        self._line_map: list[LineOrigin] = []

    def _is_active(self) -> bool:
        if not self._if_stack:
            return True
        return self._if_stack[-1].current_active

    def preprocess_text(
        self,
        text: str,
        *,
        filename: str = "<verilog>",
        current_dir: Path | None = None,
    ) -> PreprocessedSource:
        """Preprocess Verilog/SV text and return ``PreprocessedSource``."""
        self._if_stack.clear()
        self._translate_off = False
        self._timescale = None
        self._pragmas.clear()
        self._included_files.clear()
        self._celldefine_spans.clear()
        self._celldefine_start = None
        self._out_lines.clear()
        self._line_map.clear()

        self._process_unit(
            text,
            filename=filename,
            current_dir=current_dir or Path.cwd(),
            include_stack=[],
            included_from=None,
        )

        if self._if_stack:
            unclosed = self._if_stack[-1]
            raise VerilogSyntaxError(
                "Unterminated `ifdef/`ifndef directive (missing `endif).",
                code="VLOG-013",
                span=unclosed.span,
            )

        return PreprocessedSource(
            text="\n".join(self._out_lines),
            line_map=tuple(self._line_map),
            timescale=self._timescale,
            macros=dict(self.macros),
            pragmas=list(self._pragmas),
            included_files=tuple(self._included_files),
            celldefine_spans=tuple(self._celldefine_spans),
        )

    def preprocess_files(self, files: Sequence[str | Path]) -> PreprocessedSource:
        """Preprocess multiple Verilog/SV files sequentially into one compilation unit."""
        self._if_stack.clear()
        self._translate_off = False
        self._timescale = None
        self._pragmas.clear()
        self._included_files.clear()
        self._celldefine_spans.clear()
        self._celldefine_start = None
        self._out_lines.clear()
        self._line_map.clear()

        for file_item in files:
            p = Path(file_item).resolve()
            if not p.is_file():
                raise ElaborationError(f"Verilog source file not found: {p}", code="VLOG-404")
            self._process_unit(
                p.read_text(encoding="utf-8"),
                filename=str(p),
                current_dir=p.parent,
                include_stack=[p],
                included_from=None,
            )
            if self._if_stack:
                unclosed = self._if_stack[-1]
                raise VerilogSyntaxError(
                    f"Unterminated `ifdef/`ifndef in '{p}' (missing `endif).",
                    code="VLOG-013",
                    span=unclosed.span,
                )

        return PreprocessedSource(
            text="\n".join(self._out_lines),
            line_map=tuple(self._line_map),
            timescale=self._timescale,
            macros=dict(self.macros),
            pragmas=list(self._pragmas),
            included_files=tuple(self._included_files),
            celldefine_spans=tuple(self._celldefine_spans),
        )

    def _emit_line(self, line_text: str, origin: LineOrigin) -> None:
        self._out_lines.append(line_text)
        self._line_map.append(origin)

    def _process_unit(
        self,
        text: str,
        *,
        filename: str,
        current_dir: Path,
        include_stack: list[Path],
        included_from: SourceSpan | None,
    ) -> None:
        raw_lines = text.splitlines()
        in_block_comment = False
        idx = 0
        total = len(raw_lines)

        while idx < total:
            line_num = idx + 1
            raw_line = raw_lines[idx]
            origin = LineOrigin(file=filename, line=line_num, included_from=included_from)

            cleaned, in_block_comment = self._scan_comments_and_pragmas(
                raw_line,
                in_block_comment=in_block_comment,
                filename=filename,
                line_num=line_num,
            )

            stripped = cleaned.strip()
            if stripped.startswith("`"):
                # Handle multiline `define continuations (`\`)
                logical = cleaned
                extra_lines = 0
                while logical.rstrip().endswith("\\") and (idx + extra_lines + 1) < total:
                    extra_lines += 1
                    nxt_clean, in_block_comment = self._scan_comments_and_pragmas(
                        raw_lines[idx + extra_lines],
                        in_block_comment=in_block_comment,
                        filename=filename,
                        line_num=line_num + extra_lines,
                    )
                    logical = logical.rstrip()[:-1] + " " + nxt_clean.lstrip()

                handled_directive = self._handle_directive_line(
                    logical,
                    origin=origin,
                    current_dir=current_dir,
                    include_stack=include_stack,
                )
                if handled_directive:
                    idx += 1 + extra_lines
                    continue

            if not self._is_active() or self._translate_off:
                self._emit_line("", origin)
                idx += 1
                continue

            expanded = self._expand_macros_in_line(cleaned, origin)
            for exp_line in expanded.split("\n"):
                self._emit_line(exp_line, origin)
            idx += 1

        if in_block_comment:
            raise VerilogSyntaxError(
                f"Unterminated /* ... */ block comment in '{filename}'.",
                code="VLOG-010",
                span=SourceSpan(filename, total or 1, 1),
            )

    def _scan_comments_and_pragmas(
        self,
        raw_line: str,
        *,
        in_block_comment: bool,
        filename: str,
        line_num: int,
    ) -> tuple[str, bool]:
        """Strip comments from ``raw_line`` while extracting pragmas and translate_off/on."""
        out: list[str] = []
        i = 0
        n = len(raw_line)
        in_quote = False

        while i < n:
            if in_block_comment:
                end = raw_line.find("*/", i)
                if end == -1:
                    self._check_pragma_text(raw_line[i:], filename, line_num, i + 1)
                    return "".join(out), True
                self._check_pragma_text(raw_line[i:end], filename, line_num, i + 1)
                in_block_comment = False
                i = end + 2
                continue

            ch = raw_line[i]
            if in_quote:
                out.append(ch)
                if ch == "\\" and i + 1 < n:
                    out.append(raw_line[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    in_quote = False
                i += 1
                continue

            if ch == '"':
                in_quote = True
                out.append(ch)
                i += 1
                continue

            if ch == "/" and i + 1 < n and raw_line[i + 1] == "/":
                self._check_pragma_text(raw_line[i + 2 :], filename, line_num, i + 1)
                break

            if ch == "/" and i + 1 < n and raw_line[i + 1] == "*":
                end = raw_line.find("*/", i + 2)
                if end == -1:
                    self._check_pragma_text(raw_line[i + 2 :], filename, line_num, i + 1)
                    in_block_comment = True
                    break
                self._check_pragma_text(raw_line[i + 2 : end], filename, line_num, i + 1)
                out.append(" ")
                i = end + 2
                continue

            out.append(ch)
            i += 1

        return "".join(out), in_block_comment

    def _check_pragma_text(self, comment_text: str, filename: str, line_num: int, col: int) -> None:
        s = comment_text.strip()
        if not s:
            return
        parts = s.split(None, 1)
        head = parts[0].lower()
        if head in self.pragma_prefixes and len(parts) == 2:
            directive = parts[1].strip()
            dir_l = directive.lower()
            if "translate_off" in dir_l or dir_l == "synthesis_off":
                self._translate_off = True
            elif "translate_on" in dir_l or dir_l == "synthesis_on":
                self._translate_off = False
            self._pragmas.append(
                PragmaDirective(
                    prefix=head,
                    directive=directive,
                    span=SourceSpan(filename, line_num, col),
                )
            )

    def _handle_directive_line(
        self,
        line: str,
        *,
        origin: LineOrigin,
        current_dir: Path,
        include_stack: list[Path],
    ) -> bool:
        stripped = line.strip()
        if not stripped.startswith("`"):
            return False

        m = _IDENT_RE.match(stripped, 1)
        if not m:
            return False
        kw = m.group(0)
        rest = stripped[m.end() :].strip()
        span = SourceSpan(origin.file, origin.line, 1)

        # Conditional directives execute even in inactive branches to balance nesting!
        if kw in ("ifdef", "ifndef"):
            macro_name = rest.split()[0] if rest else ""
            defined = macro_name in self.macros
            cond = defined if kw == "ifdef" else not defined
            parent_act = self._is_active()
            self._if_stack.append(
                _IfFrame(
                    parent_active=parent_act,
                    branch_taken=cond,
                    current_active=parent_act and cond,
                    seen_else=False,
                    span=span,
                )
            )
            self._emit_line("", origin)
            return True

        if kw == "elsif":
            if not self._if_stack:
                raise VerilogSyntaxError("Unmatched `elsif directive.", code="VLOG-013", span=span)
            frame = self._if_stack[-1]
            if frame.seen_else:
                raise VerilogSyntaxError("`elsif cannot follow `else.", code="VLOG-013", span=span)
            macro_name = rest.split()[0] if rest else ""
            cond = (macro_name in self.macros) and not frame.branch_taken
            if cond:
                frame.branch_taken = True
            frame.current_active = frame.parent_active and cond
            self._emit_line("", origin)
            return True

        if kw == "else":
            if not self._if_stack:
                raise VerilogSyntaxError("Unmatched `else directive.", code="VLOG-013", span=span)
            frame = self._if_stack[-1]
            if frame.seen_else:
                raise VerilogSyntaxError("Duplicate `else in `ifdef block.", code="VLOG-013", span=span)
            frame.seen_else = True
            frame.current_active = frame.parent_active and (not frame.branch_taken)
            frame.branch_taken = True
            self._emit_line("", origin)
            return True

        if kw == "endif":
            if not self._if_stack:
                raise VerilogSyntaxError("Unmatched `endif directive.", code="VLOG-013", span=span)
            self._if_stack.pop()
            self._emit_line("", origin)
            return True

        if not self._is_active() or self._translate_off:
            self._emit_line("", origin)
            return True

        if kw == "define":
            self._parse_define(rest, span)
            self._emit_line("", origin)
            return True

        if kw == "undef":
            if rest:
                self.macros.pop(rest.split()[0], None)
            self._emit_line("", origin)
            return True

        if kw == "undefineall":
            self.macros.clear()
            self._emit_line("", origin)
            return True

        if kw == "include":
            self._handle_include(rest, origin, current_dir, include_stack)
            return True

        if kw == "timescale":
            self._timescale = rest
            self._emit_line("", origin)
            return True

        if kw == "celldefine":
            self._celldefine_start = len(self._out_lines) + 1
            self._emit_line("", origin)
            return True

        if kw == "endcelldefine":
            if self._celldefine_start is not None:
                self._celldefine_spans.append((self._celldefine_start, len(self._out_lines) + 1))
                self._celldefine_start = None
            self._emit_line("", origin)
            return True

        if kw in ("default_nettype", "resetall", "nounconnected_drive", "unconnected_drive"):
            self._emit_line("", origin)
            return True

        # Otherwise it's a macro invocation on its own line (`MY_MACRO ...) -> expand normally!
        return False

    def _parse_define(self, rest: str, span: SourceSpan) -> None:
        m = _IDENT_RE.match(rest)
        if not m:
            raise VerilogSyntaxError("Malformed `define directive.", code="VLOG-014", span=span)
        name = m.group(0)
        after = rest[m.end() :]
        params: tuple[str, ...] | None = None
        if after.startswith("("):
            close = after.find(")")
            if close == -1:
                raise VerilogSyntaxError(f"Unterminated macro parameter list on '{name}'.", code="VLOG-014", span=span)
            raw_params = after[1:close]
            params = tuple(p.strip() for p in raw_params.split(",") if p.strip())
            body = after[close + 1 :].strip()
        else:
            body = after.strip()
        self.macros[name] = MacroDef(name=name, params=params, body=body, span=span)

    def _handle_include(
        self,
        rest: str,
        origin: LineOrigin,
        current_dir: Path,
        include_stack: list[Path],
    ) -> None:
        span = SourceSpan(origin.file, origin.line, 1)
        m = re.match(r'^["<]([^">]+)[">]', rest)
        if not m:
            raise VerilogSyntaxError(f"Malformed `include path: '{rest}'.", code="VLOG-012", span=span)
        inc_rel = m.group(1)

        search_roots = [current_dir, *self.include_dirs]
        resolved: Path | None = None
        cand_path = Path(inc_rel)
        if cand_path.is_absolute() and cand_path.is_file():
            resolved = cand_path.resolve()
        else:
            for root in search_roots:
                candidate = (root / cand_path).resolve()
                if candidate.is_file():
                    resolved = candidate
                    break

        if resolved is None:
            raise ElaborationError(
                f"`include file not found: '{inc_rel}'.",
                code="VLOG-404",
                span=span,
            )
        if resolved in include_stack:
            raise ElaborationError(
                f"Recursive `include cycle involving '{resolved}'.",
                code="VLOG-012",
                span=span,
            )

        self._included_files.append(str(resolved))
        include_stack.append(resolved)
        try:
            self._process_unit(
                resolved.read_text(encoding="utf-8"),
                filename=str(resolved),
                current_dir=resolved.parent,
                include_stack=include_stack,
                included_from=span,
            )
        finally:
            include_stack.pop()

    def _expand_macros_in_line(
        self,
        line: str,
        origin: LineOrigin,
        *,
        depth: int = 0,
    ) -> str:
        if "`" not in line:
            return line
        if depth > 32:
            raise VerilogSyntaxError(
                "Macro expansion recursion limit exceeded (possible cyclic `define).",
                code="VLOG-015",
                span=SourceSpan(origin.file, origin.line, 1),
            )

        out: list[str] = []
        i = 0
        n = len(line)
        in_quote = False

        while i < n:
            ch = line[i]
            if in_quote:
                out.append(ch)
                if ch == "\\" and i + 1 < n:
                    out.append(line[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    in_quote = False
                i += 1
                continue

            if ch == '"':
                in_quote = True
                out.append(ch)
                i += 1
                continue

            if ch == "`":
                m = _IDENT_RE.match(line, i + 1)
                if m:
                    mname = m.group(0)
                    macro = self.macros.get(mname)
                    if macro is not None:
                        after_idx = m.end()
                        if macro.params is not None:
                            arg_vals, next_idx = self._consume_macro_args(line, after_idx, origin, mname)
                            if len(arg_vals) != len(macro.params):
                                raise VerilogSyntaxError(
                                    f"Macro '{mname}' expects {len(macro.params)} argument(s), got {len(arg_vals)}.",
                                    code="VLOG-014",
                                    span=SourceSpan(origin.file, origin.line, i + 1),
                                )
                            body = macro.body
                            for p, val in zip(macro.params, arg_vals):
                                body = re.sub(rf"\b{re.escape(p)}\b", lambda _m, v=val: v, body)
                            out.append(self._expand_macros_in_line(body, origin, depth=depth + 1))
                            i = next_idx
                            continue
                        out.append(self._expand_macros_in_line(macro.body, origin, depth=depth + 1))
                        i = after_idx
                        continue

            out.append(ch)
            i += 1

        return "".join(out)

    @staticmethod
    def _consume_macro_args(
        line: str,
        start_idx: int,
        origin: LineOrigin,
        macro_name: str,
    ) -> tuple[list[str], int]:
        n = len(line)
        i = start_idx
        while i < n and line[i].isspace():
            i += 1
        if i >= n or line[i] != "(":
            raise VerilogSyntaxError(
                f"Function-like macro '{macro_name}' requires '(...)' arguments.",
                code="VLOG-014",
                span=SourceSpan(origin.file, origin.line, start_idx + 1),
            )
        i += 1
        args: list[str] = []
        curr: list[str] = []
        paren_depth = 0
        in_quote = False
        while i < n:
            ch = line[i]
            if in_quote:
                curr.append(ch)
                if ch == "\\" and i + 1 < n:
                    curr.append(line[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    in_quote = False
                i += 1
                continue
            if ch == '"':
                in_quote = True
                curr.append(ch)
            elif ch == "(":
                paren_depth += 1
                curr.append(ch)
            elif ch == ")":
                if paren_depth == 0:
                    args.append("".join(curr).strip())
                    return args, i + 1
                paren_depth -= 1
                curr.append(ch)
            elif ch == "," and paren_depth == 0:
                args.append("".join(curr).strip())
                curr = []
            else:
                curr.append(ch)
            i += 1
        raise VerilogSyntaxError(
            f"Unterminated argument list for macro '{macro_name}'.",
            code="VLOG-014",
            span=SourceSpan(origin.file, origin.line, start_idx + 1),
        )


def preprocess_verilog_text(
    text: str,
    *,
    filename: str = "<verilog>",
    include_dirs: Sequence[str | Path] = (),
    macros: dict[str, str] | None = None,
    pragma_list: Sequence[str] = DEFAULT_PRAGMA_PREFIXES,
    current_dir: Path | None = None,
) -> PreprocessedSource:
    """Convenience wrapper preprocessing Verilog/SV text."""
    return VerilogPreprocessor(
        include_dirs=include_dirs,
        macros=macros,
        pragma_list=pragma_list,
    ).preprocess_text(text, filename=filename, current_dir=current_dir)


def preprocess_verilog_files(
    sources: DesignSourcesConfig | Sequence[str | Path],
) -> PreprocessedSource:
    """Preprocess files from a ``DesignSourcesConfig`` or file path sequence."""
    if isinstance(sources, DesignSourcesConfig):
        return VerilogPreprocessor(
            include_dirs=sources.include_dirs,
            macros=sources.macros,
            pragma_list=sources.pragma_list,
        ).preprocess_files(sources.files)
    return VerilogPreprocessor().preprocess_files(sources)


__all__ = [
    "DEFAULT_LIB_EXTENSIONS",
    "DEFAULT_PRAGMA_PREFIXES",
    "DEFAULT_TESSENT_MACROS",
    "DesignSourcesConfig",
    "LineOrigin",
    "MacroDef",
    "PragmaDirective",
    "PreprocessedSource",
    "VerilogPreprocessor",
    "parse_filelist",
    "preprocess_verilog_files",
    "preprocess_verilog_text",
    "resolve_design_sources",
]
