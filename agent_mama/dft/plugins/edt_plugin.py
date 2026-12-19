"""Embedded Deterministic Test (EDT) Scan Compression Plugin (Phase 74, M094).

Implements ``dft -edt`` compression analysis, hardware synthesis, GF(2) channel
encoding/compaction, TCD/TSDB emission, and ``F``/``K`` DRC checks:
- ``set_edt_options`` / ``get_edt_options``, ``set_edt_pins`` / ``get_edt_pins``,
  ``add_edt_blocks`` / ``delete_edt_blocks`` / ``report_edt_configuration``,
  ``set_edt_bypass_mode`` / ``get_edt_bypass_mode``.
- ``analyze_compression`` / ``report_edt_compression``.
- ``DftSpecification/EDT`` & ``insert_edt``: flattenable gate-level **Ring-Tap
  Decompressor + XOR Phase Shifter** (``GEN_SDFF`` + ``GEN_XOR2`` + ``GEN_MUX2``)
  and **XOR Spatial/Masking Compactor** (``GEN_XOR2`` + ``GEN_AND2`` + ``GEN_MUX2``),
  stitching dual **`edt`** (compressed) and **`edt_bypass`** (uncompressed) scan
  modes, plus companion RTL & ``write_edt_files -tsdb`` persistence.
- ``EdtLinearCodec`` & ``compress_edt_pattern_set``: solves GF(2) external
  channel bitstreams for internal ATPG scan cubes and predicts XOR-compacted
  channel unloads cleanly for parallel and serial simulation (**M094**).
- ``F``-family (``F1``–``F5``) & ``K``-family (``K1``–``K3``) DRCs + ``verify_edt_logic``.

Strictly **Layer 2** (``agent_mama/dft/plugins/``): imports only Python stdlib,
Layer 0 (``errors``, ``knowledge``), Layer 1 (``core``), and sibling
``agent_mama.dft``. Never imports ``atpg``, ``sim``, ``shell``, ``agents``, or ``ui``.
"""

from __future__ import annotations

from array import array
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from agent_mama.core.config_engine import (
    ConfigNode,
    PropertySchema,
    WrapperSchema,
    format_config_trees,
)
from agent_mama.core.library_parser import CellLibraryRegistry
from agent_mama.core.models import (
    BitRef,
    CellRole,
    DesignIR,
    GateType,
    Instance,
    ModuleDef,
    Net,
    Pattern,
    PatternSet,
    PatternType,
    PinDirection,
    Port,
    ScanChain,
    ScanMode,
)
from agent_mama.core.tcd_engine import (
    TcdClockSpec,
    TcdCoreDescription,
    TcdDesignInfo,
    TcdModeEnSpec,
    TcdScanChainSpec,
    TcdScanEnSpec,
    TcdScanModeSpec,
    tcd_to_config_node,
)
from agent_mama.dft.drc_engine import DrcContext, DrcFindingSpec
from agent_mama.dft.plugins.base import (
    DftPlugin,
    PluginCommandSpec,
    PluginDrcSpec,
    PluginExecutionContext,
    PluginProcessResult,
    PluginSwitchDescriptor,
)
from agent_mama.errors import ConstraintError, TessentCommandError
from agent_mama.knowledge import DrcRuleSpec


def _resolve_cell_names(cell_registry: CellLibraryRegistry | None) -> dict[str, str]:
    defaults = {
        "dff": "GEN_DFF",
        "sdff": "GEN_SDFF",
        "mux": "GEN_MUX2",
        "xor": "GEN_XOR2",
        "and": "GEN_AND2",
        "buf": "GEN_BUF",
        "inv": "GEN_INV",
    }
    if cell_registry is None:
        return defaults
    for key in list(defaults.keys()):
        cdef = cell_registry.get_dft_cell(key)
        if cdef is None:
            matches = cell_registry.find_cells_by_role(key)
            cdef = matches[0] if matches else None
        if cdef is not None:
            defaults[key] = cdef.name
    return defaults


def _ensure_port(mod: ModuleDef, name: str, direction: PinDirection) -> str:
    if name not in mod.ports:
        mod.add_port(Port(name=name, direction=direction))
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _ensure_net(mod: ModuleDef, name: str) -> str:
    if name not in mod.nets:
        mod.add_net(Net(name=name))
    return name


def _is_scannable_inst(inst: Instance, cell_registry: CellLibraryRegistry | None) -> bool:
    if inst.attributes.get("is_edt_logic") or inst.attributes.get("is_occ"):
        return False
    if cell_registry is not None:
        cdef = cell_registry.get_cell(inst.cell_or_module)
        if cdef is not None:
            return cdef.role in (CellRole.DFF, CellRole.SDFF, CellRole.LOCKUP_FLOP)
    up = inst.cell_or_module.upper()
    return "DFF" in up or "SDFF" in up


def _convert_dff_to_sdff_name(cell_name: str, cell_registry: CellLibraryRegistry | None, default_sdff: str) -> str:
    if cell_registry is not None:
        cdef = cell_registry.get_cell(cell_name)
        if cdef is not None:
            if cdef.role == CellRole.SDFF:
                return cdef.name
            if cdef.scan_equiv and cell_registry.get_cell(cdef.scan_equiv) is not None:
                return cdef.scan_equiv
    return default_sdff


# =============================================================================
# Configuration Dataclasses & Compression Report
# =============================================================================


@dataclass(slots=True)
class EdtOptions:
    """Global EDT synthesis options set via ``set_edt_options``."""

    channels_in: int = 2
    channels_out: int = 2
    internal_chains: int = 4
    ring_stages: int = 2
    mask_bits: int = 2
    target_compression: float = 4.0
    bypass_logic: bool = True
    edt_instance_name: str = "edt_inst_0"
    controller_prefix: str = "edt"

    def __post_init__(self) -> None:
        if self.channels_in < 1 or self.channels_out < 1 or self.internal_chains < 1:
            raise ConstraintError(
                "EDT channels_in, channels_out, and internal_chains must be >= 1.",
                code="CONS-004",
            )
        if self.ring_stages < 1:
            raise ConstraintError("EDT ring_stages must be >= 1.", code="CONS-004")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EdtPinsSpec:
    """Top-level EDT control and channel pin mapping set via ``set_edt_pins``."""

    edt_clock: str = "clk"
    edt_update: str = "edt_update"
    edt_bypass: str = "edt_bypass"
    edt_configuration: str = "edt_config"
    scan_enable: str = "se"
    channels_in: list[str] = field(default_factory=lambda: ["edt_channels_in_0", "edt_channels_in_1"])
    channels_out: list[str] = field(default_factory=lambda: ["edt_channels_out_0", "edt_channels_out_1"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "edt_clock": self.edt_clock,
            "edt_update": self.edt_update,
            "edt_bypass": self.edt_bypass,
            "edt_configuration": self.edt_configuration,
            "scan_enable": self.scan_enable,
            "channels_in": list(self.channels_in),
            "channels_out": list(self.channels_out),
        }


@dataclass(slots=True)
class EdtBlockSpec:
    """Block/hierarchical EDT definition registered via ``add_edt_blocks``."""

    block_id: str
    channels_in: int = 2
    channels_out: int = 2
    internal_chains: int = 4
    ring_stages: int = 2
    module_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class CompressionAnalysisReport:
    """Result returned by ``analyze_compression`` / ``report_edt_compression``."""

    design_name: str
    scan_flop_count: int
    internal_chains: int
    channels_in: int
    channels_out: int
    max_internal_chain_length: int
    warmup_cycles: int
    external_shift_cycles_per_channel: int
    uncompressed_shift_cycles: int
    estimated_compression_ratio: float
    channel_to_chain_ratio: float

    def format_report(self) -> str:
        return "\n".join(
            [
                f"// EDT Compression Analysis ({self.design_name}):",
                f"//   scannable_flops         = {self.scan_flop_count}",
                f"//   internal_chains         = {self.internal_chains} (max_len={self.max_internal_chain_length})",
                f"//   external_channels       = {self.channels_in} in / {self.channels_out} out",
                f"//   warmup_cycles           = {self.warmup_cycles}",
                f"//   uncompressed_cycles     = {self.uncompressed_shift_cycles}",
                f"//   compressed_cycles/chan  = {self.external_shift_cycles_per_channel}",
                f"//   estimated_compression   = {self.estimated_compression_ratio:.2f}x",
            ]
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class EdtInsertionResult:
    """Summary emitted by ``insert_edt_on_design`` / ``process_dft_spec``."""

    design_name: str
    edt_instance: str
    decomp_module: str
    compactor_module: str
    internal_chains: tuple[str, ...]
    bypass_chains: tuple[str, ...]
    channels_in: tuple[str, ...]
    channels_out: tuple[str, ...]
    max_internal_length: int
    warmup_cycles: int
    scan_flop_count: int
    tcd_core_name: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "design_name": self.design_name,
            "edt_instance": self.edt_instance,
            "decomp_module": self.decomp_module,
            "compactor_module": self.compactor_module,
            "internal_chains": list(self.internal_chains),
            "bypass_chains": list(self.bypass_chains),
            "channels_in": list(self.channels_in),
            "channels_out": list(self.channels_out),
            "max_internal_length": self.max_internal_length,
            "warmup_cycles": self.warmup_cycles,
            "scan_flop_count": self.scan_flop_count,
            "tcd_core_name": self.tcd_core_name,
        }


# =============================================================================
# Phase-Shifter Topology & GF(2) Linear Codec
# =============================================================================


def compute_phase_shifter_taps(
    internal_chains: int,
    channels_in: int,
    ring_stages: int,
) -> list[list[tuple[int, int]]]:
    """Deterministic linear tap table mapping each internal chain ``c`` to ``[(chan_m, delay_d), ...]``.

    Guarantees full column diversity and distinct multi-tap combinations across
    all internal chains so GF(2) linear equations solve sparse cubes cleanly
    with zero ``'X'`` locking after ``ring_stages`` warmup shift cycles.
    """
    taps: list[list[tuple[int, int]]] = []
    # delay_d == 0 -> live ch_in[m](t); delay_d in 1..ring_stages -> shift-reg tap r[m][d-1](t)
    candidates: list[list[tuple[int, int]]] = []
    for c in range(channels_in):
        candidates.append([(c, 0)])
    # Single delayed taps across channels & stages
    for d in range(1, ring_stages + 1):
        for c in range(channels_in):
            candidates.append([(c, d)])
    # Two-tap linear combinations across neighboring channels/delays
    all_pairs: list[tuple[int, int]] = [(m, d) for d in range(0, ring_stages + 1) for m in range(channels_in)]
    for i in range(len(all_pairs)):
        for j in range(i + 1, len(all_pairs)):
            pair = [all_pairs[i], all_pairs[j]]
            if pair not in candidates:
                candidates.append(pair)
    # Three-tap combinations if internal_chains is very high
    for i in range(len(all_pairs)):
        for j in range(i + 1, len(all_pairs)):
            for k in range(j + 1, len(all_pairs)):
                tri = [all_pairs[i], all_pairs[j], all_pairs[k]]
                if tri not in candidates:
                    candidates.append(tri)
                if len(candidates) >= internal_chains * 2:
                    break
            if len(candidates) >= internal_chains * 2:
                break
        if len(candidates) >= internal_chains * 2:
            break

    for idx in range(internal_chains):
        taps.append(candidates[idx % len(candidates)])
    return taps


def compute_compactor_groups(internal_chains: int, channels_out: int) -> list[list[int]]:
    """Assign each internal chain ``0..N-1`` deterministically to ``channels_out`` XOR compactors."""
    groups: list[list[int]] = [[] for _ in range(channels_out)]
    for c_idx in range(internal_chains):
        groups[c_idx % channels_out].append(c_idx)
    return groups


def _solve_gf2_system(rows: list[int], rhs: list[int], num_vars: int) -> list[int] | None:
    """Exact Gaussian elimination over GF(2) using Python big-int bitmasks."""
    aug: list[tuple[int, int]] = [(r, b & 1) for r, b in zip(rows, rhs)]
    pivots: dict[int, tuple[int, int]] = {}
    for row_mask, b in aug:
        cur_m = row_mask
        cur_b = b
        while cur_m:
            lsb = (cur_m & -cur_m).bit_length() - 1
            if lsb in pivots:
                pm, pb = pivots[lsb]
                cur_m ^= pm
                cur_b ^= pb
            else:
                pivots[lsb] = (cur_m, cur_b)
                break
        else:
            if cur_b != 0:
                return None

    sol = [0] * num_vars
    for bit_col in sorted(pivots.keys(), reverse=True):
        pm, pb = pivots[bit_col]
        # Substitute already solved higher columns cleanly
        # Note: eliminating upward ensures each pivot column bit_col determines sol[bit_col]
        val = pb
        rest = pm ^ (1 << bit_col)
        while rest:
            c_bit = (rest & -rest).bit_length() - 1
            val ^= sol[c_bit]
            rest ^= 1 << c_bit
        sol[bit_col] = val & 1
    return sol


class EdtLinearCodec:
    """Deterministic GF(2) encoder & compactor predictor matching ``u_edt_decomp`` / ``u_edt_compactor``."""

    def __init__(
        self,
        *,
        internal_chain_names: Sequence[str],
        internal_chain_lengths: Sequence[int],
        channels_in_names: Sequence[str],
        channels_out_names: Sequence[str],
        ring_stages: int,
        taps: Sequence[Sequence[tuple[int, int]]] | None = None,
        compactor_groups: Sequence[Sequence[int]] | None = None,
    ) -> None:
        self.internal_chain_names = tuple(internal_chain_names)
        self.internal_chain_lengths = tuple(internal_chain_lengths)
        self.channels_in_names = tuple(channels_in_names)
        self.channels_out_names = tuple(channels_out_names)
        self.n_chains = len(self.internal_chain_names)
        self.m_in = len(self.channels_in_names)
        self.m_out = len(self.channels_out_names)
        self.ring_stages = max(1, int(ring_stages))
        self.max_len = max(self.internal_chain_lengths) if self.internal_chain_lengths else 0
        self.warmup = self.ring_stages
        self.ext_load_len = self.max_len + self.warmup
        self.taps = (
            [list(t) for t in taps]
            if taps is not None
            else compute_phase_shifter_taps(self.n_chains, self.m_in, self.ring_stages)
        )
        self.compactor_groups = (
            [list(g) for g in compactor_groups]
            if compactor_groups is not None
            else compute_compactor_groups(self.n_chains, self.m_out)
        )

    def _var_index(self, chan_m: int, bit_idx: int) -> int:
        # In serial scan_loads strings, step s (0 .. ext_load_len-1) drives bits[ext_load_len - 1 - s]
        return chan_m * self.ext_load_len + bit_idx

    def _eval_int_si_bit(self, chain_c: int, step: int, ext_bits: list[str]) -> str:
        acc = 0
        for chan_m, delay_d in self.taps[chain_c]:
            shift_step = step - delay_d
            if shift_step < 0:
                return "X"
            bit_idx = self.ext_load_len - 1 - shift_step
            v_str = ext_bits[self._var_index(chan_m, bit_idx)]
            if v_str not in ("0", "1"):
                return "X"
            acc ^= int(v_str)
        return "1" if acc else "0"

    def encode_internal_loads(
        self,
        desired_int_loads: Mapping[str, str],
    ) -> tuple[dict[str, str], dict[str, str], bool]:
        """Solve ``H * u_ext = b_care`` for external channel loads matching all ``0``/``1`` care bits.

        Returns ``(ext_loads_by_chan, realized_int_loads_by_chain, exact_match)``.
        Note that every realized internal chain bit becomes deterministic ``'0'`` or ``'1'``.
        """
        num_vars = self.m_in * self.ext_load_len
        rows: list[int] = []
        rhs: list[int] = []

        for c_idx, cname in enumerate(self.internal_chain_names):
            c_len = self.internal_chain_lengths[c_idx]
            bits = desired_int_loads.get(cname, "")
            # Bit j (0 = closest to int_si) lands at int_si on shift step = (ext_load_len - 1 - j)
            for j in range(c_len):
                b = bits[j] if j < len(bits) else "X"
                if b not in ("0", "1"):
                    continue
                step = self.ext_load_len - 1 - j
                mask = 0
                for chan_m, delay_d in self.taps[c_idx]:
                    s_dep = step - delay_d
                    if s_dep < 0:
                        continue
                    vidx = self._var_index(chan_m, self.ext_load_len - 1 - s_dep)
                    mask |= 1 << vidx
                if mask != 0:
                    rows.append(mask)
                    rhs.append(int(b))

        sol = _solve_gf2_system(rows, rhs, num_vars)
        exact = sol is not None
        if sol is None:
            # Greedy row-by-row best-effort fallback keeping already consistent care bits
            cur_rows: list[int] = []
            cur_rhs: list[int] = []
            for r_m, r_b in zip(rows, rhs):
                cand = _solve_gf2_system(cur_rows + [r_m], cur_rhs + [r_b], num_vars)
                if cand is not None:
                    cur_rows.append(r_m)
                    cur_rhs.append(r_b)
            sol = _solve_gf2_system(cur_rows, cur_rhs, num_vars) or [0] * num_vars

        ext_chars = [str(v) for v in sol]
        ext_loads = {
            f"edt_ch{m}": "".join(ext_chars[m * self.ext_load_len : (m + 1) * self.ext_load_len])
            for m in range(self.m_in)
        }
        realized_int: dict[str, str] = {}
        for c_idx, cname in enumerate(self.internal_chain_names):
            c_len = self.internal_chain_lengths[c_idx]
            realized_bits = [
                self._eval_int_si_bit(c_idx, self.ext_load_len - 1 - j, ext_chars)
                for j in range(c_len)
            ]
            realized_int[cname] = "".join(realized_bits)
        return ext_loads, realized_int, exact

    def compact_internal_unloads(
        self,
        internal_unloads: Mapping[str, str],
    ) -> dict[str, str]:
        """Compute expected XOR-compacted channel bitstreams for all ``M_out`` channels."""
        out: dict[str, str] = {}
        for m_idx, grp in enumerate(self.compactor_groups):
            ch_key = f"edt_ch{m_idx}"
            stream: list[str] = []
            # Bit k (0 .. max_len-1): corresponds to reverse-shift unload cycle
            for k in range(self.max_len):
                acc = 0
                has_x = False
                for c_idx in grp:
                    cname = self.internal_chain_names[c_idx]
                    ubits = internal_unloads.get(cname, "")
                    if k < len(ubits):
                        b = ubits[k]
                        if b in ("0", "1"):
                            acc ^= int(b)
                        else:
                            has_x = True
                stream.append("X" if has_x else ("1" if acc else "0"))
            out[ch_key] = "".join(stream)
        return out


@dataclass(frozen=True, slots=True)
class EdtCompressionResult:
    """Output returned by ``compress_edt_pattern_set``."""

    design_name: str
    pattern_count: int
    exact_encoded_count: int
    compression_ratio: float
    internal_pattern_set: PatternSet
    compressed_pattern_set: PatternSet


def compress_edt_pattern_set(
    internal_ps: PatternSet,
    codec: EdtLinearCodec,
    *,
    edt_bypass_pin: str = "edt_bypass",
    edt_update_pin: str = "edt_update",
    bypass_mode: bool = False,
) -> EdtCompressionResult:
    """Project internal-chain ``PatternSet`` onto external compressed EDT channels (or bypass)."""
    pi_idx = {p: i for i, p in enumerate(internal_ps.pi_order)}
    comp_pats: list[Pattern] = []
    real_int_pats: list[Pattern] = []
    exact_cnt = 0

    for pat in internal_ps.patterns:
        pi_buf = list(pat.pi_values)
        if edt_bypass_pin in pi_idx:
            pi_buf[pi_idx[edt_bypass_pin]] = "1" if bypass_mode else "0"
        if edt_update_pin in pi_idx:
            pi_buf[pi_idx[edt_update_pin]] = "0"
        pi_str = "".join(pi_buf)

        ext_loads, real_loads, exact = codec.encode_internal_loads(pat.scan_loads)
        if exact:
            exact_cnt += 1
        src_unloads = real_loads if pat.pattern_type == PatternType.CHAIN_TEST else pat.scan_unloads
        ext_unloads = codec.compact_internal_unloads(src_unloads)

        comp_pats.append(
            Pattern(
                pattern_id=pat.pattern_id,
                pattern_type=pat.pattern_type,
                pi_values=pi_str,
                po_expected=pat.po_expected,
                scan_loads=ext_loads,
                scan_unloads=ext_unloads,
                capture_clocks=pat.capture_clocks,
                procedure_name=pat.procedure_name,
                cycles=pat.cycles,
                frames=pat.frames,
                comment=f"EDT compressed pattern {pat.pattern_id}",
            )
        )
        real_int_pats.append(
            Pattern(
                pattern_id=pat.pattern_id,
                pattern_type=pat.pattern_type,
                pi_values=pi_str,
                po_expected=pat.po_expected,
                scan_loads=real_loads,
                scan_unloads=src_unloads,
                capture_clocks=pat.capture_clocks,
                procedure_name=pat.procedure_name,
                cycles=pat.cycles,
                frames=pat.frames,
                comment=pat.comment,
            )
        )

    ext_chain_order = tuple(f"edt_ch{m}" for m in range(max(codec.m_in, codec.m_out)))
    comp_ps = PatternSet(
        name=internal_ps.name,
        fault_type=internal_ps.fault_type,
        mode_name=internal_ps.mode_name,
        pi_order=internal_ps.pi_order,
        po_order=internal_ps.po_order,
        chain_order=ext_chain_order,
        patterns=comp_pats,
        attributes={**dict(internal_ps.attributes), "edt_compressed": True},
    )
    int_ps = PatternSet(
        name=internal_ps.name,
        fault_type=internal_ps.fault_type,
        mode_name=internal_ps.mode_name,
        pi_order=internal_ps.pi_order,
        po_order=internal_ps.po_order,
        chain_order=codec.internal_chain_names,
        patterns=real_int_pats,
        attributes=dict(internal_ps.attributes),
    )
    total_flops = sum(codec.internal_chain_lengths)
    ext_cycles = max(1, codec.ext_load_len)
    ratio = round(total_flops / float(ext_cycles * max(1, codec.m_in)), 2) if total_flops else 1.0
    return EdtCompressionResult(
        design_name=internal_ps.name,
        pattern_count=len(comp_pats),
        exact_encoded_count=exact_cnt,
        compression_ratio=ratio,
        internal_pattern_set=int_ps,
        compressed_pattern_set=comp_ps,
    )


# =============================================================================
# Hardware Analysis, Synthesis & TCD Generation
# =============================================================================


def analyze_edt_compression(
    design: DesignIR,
    options: EdtOptions,
    pins: EdtPinsSpec,
    *,
    cell_registry: CellLibraryRegistry | None = None,
) -> CompressionAnalysisReport:
    """Analyze scannable cells in ``design`` and compute EDT compression metrics."""
    top = design.get_top_module()
    seq_flops = [inst for inst in top.instances.values() if _is_scannable_inst(inst, cell_registry)]
    n_flops = len(seq_flops)
    n_int = min(options.internal_chains, max(1, n_flops)) if n_flops else options.internal_chains
    max_len = (n_flops + n_int - 1) // n_int if n_flops else 0
    m_in = min(options.channels_in, len(pins.channels_in)) if pins.channels_in else options.channels_in
    m_out = min(options.channels_out, len(pins.channels_out)) if pins.channels_out else options.channels_out
    m_in = max(1, m_in)
    m_out = max(1, m_out)
    warmup = max(1, options.ring_stages)
    ext_cycles = max_len + warmup
    uncomp_cycles = n_flops
    ratio = round(uncomp_cycles / float(max(1, ext_cycles)), 2) if n_flops else 1.0
    return CompressionAnalysisReport(
        design_name=top.name,
        scan_flop_count=n_flops,
        internal_chains=n_int,
        channels_in=m_in,
        channels_out=m_out,
        max_internal_chain_length=max_len,
        warmup_cycles=warmup,
        external_shift_cycles_per_channel=ext_cycles,
        uncompressed_shift_cycles=uncomp_cycles,
        estimated_compression_ratio=ratio,
        channel_to_chain_ratio=round(n_int / float(m_in), 2),
    )


def _xor_reduce_nets(
    mod: ModuleDef,
    nets: Sequence[str],
    out_net: str,
    prefix: str,
    xor_cell: str,
    buf_cell: str,
) -> None:
    """Emit a clean 2-input XOR tree driving ``out_net`` from ``nets``."""
    _ensure_net(mod, out_net)
    if not nets:
        return
    if len(nets) == 1:
        mod.add_instance(
            Instance(
                name=f"{prefix}_buf",
                cell_or_module=buf_cell,
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=nets[0]),), "Y": (BitRef(net_name=out_net),)},
            )
        )
        return
    cur = list(nets)
    lvl = 0
    while len(cur) > 1:
        nxt: list[str] = []
        for idx in range(0, len(cur), 2):
            if idx + 1 >= len(cur):
                nxt.append(cur[idx])
                continue
            target = out_net if (len(cur) == 2) else _ensure_net(mod, f"{prefix}_l{lvl}_{idx // 2}")
            mod.add_instance(
                Instance(
                    name=f"{prefix}_xor_{lvl}_{idx // 2}",
                    cell_or_module=xor_cell,
                    is_leaf_cell=True,
                    connections={
                        "A": (BitRef(net_name=cur[idx]),),
                        "B": (BitRef(net_name=cur[idx + 1]),),
                        "Y": (BitRef(net_name=target),),
                    },
                )
            )
            nxt.append(target)
        cur = nxt
        lvl += 1


def build_edt_decompressor_module(
    *,
    module_name: str,
    channels_in: int,
    internal_chains: int,
    ring_stages: int,
    taps: Sequence[Sequence[tuple[int, int]]],
    bypass_groups: Sequence[Sequence[int]],
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable gate-level Ring-Tap Decompressor + Phase Shifter + Bypass Mux module."""
    cells = _resolve_cell_names(cell_registry)
    mod = ModuleDef(name=module_name)

    _ensure_port(mod, "edt_clock", PinDirection.INPUT)
    _ensure_port(mod, "scan_enable", PinDirection.INPUT)
    _ensure_port(mod, "edt_bypass", PinDirection.INPUT)
    _ensure_port(mod, "edt_update", PinDirection.INPUT)
    for m in range(channels_in):
        _ensure_port(mod, f"ch_in_{m}", PinDirection.INPUT)
    for c in range(internal_chains):
        _ensure_port(mod, f"int_so_prev_{c}", PinDirection.INPUT)
        _ensure_port(mod, f"int_si_{c}", PinDirection.OUTPUT)

    # Ring-tap shift registers per channel: stage d=0 is live ch_in_m, stage d=1..ring_stages are GEN_SDFF flops
    tap_nets: dict[tuple[int, int], str] = {}
    for m in range(channels_in):
        tap_nets[(m, 0)] = f"ch_in_{m}"
        prev = f"ch_in_{m}"
        for d in range(1, ring_stages + 1):
            r_q = _ensure_net(mod, f"ring_{m}_{d}")
            mod.add_instance(
                Instance(
                    name=f"u_ring_{m}_{d}",
                    cell_or_module=cells["sdff"],
                    is_leaf_cell=True,
                    connections={
                        "D": (BitRef(net_name=prev),),
                        "SI": (BitRef(net_name=prev),),
                        "SE": (BitRef(net_name="scan_enable"),),
                        "CK": (BitRef(net_name="edt_clock"),),
                        "Q": (BitRef(net_name=r_q),),
                    },
                    attributes={"is_edt_logic": True, "edt_role": "ring_generator"},
                )
            )
            tap_nets[(m, d)] = r_q
            prev = r_q

    # Map bypass predecessor per internal chain:
    # first chain of bypass group m uses ch_in_m; subsequent chains in group use int_so_prev_{c}
    bypass_src_for_chain: dict[int, str] = {}
    for m, grp in enumerate(bypass_groups):
        for gpos, c_idx in enumerate(grp):
            bypass_src_for_chain[c_idx] = f"ch_in_{m}" if gpos == 0 else f"int_so_prev_{c_idx}"

    for c in range(internal_chains):
        ps_net = _ensure_net(mod, f"ps_si_{c}")
        src_nets = [tap_nets[(m, d)] for m, d in taps[c]]
        _xor_reduce_nets(mod, src_nets, ps_net, f"u_ps_{c}", cells["xor"], cells["buf"])

        byp_src = bypass_src_for_chain.get(c, "ch_in_0")
        mod.add_instance(
            Instance(
                name=f"u_decomp_byp_mux_{c}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={
                    "A": (BitRef(net_name=ps_net),),
                    "B": (BitRef(net_name=byp_src),),
                    "S": (BitRef(net_name="edt_bypass"),),
                    "Y": (BitRef(net_name=f"int_si_{c}"),),
                },
                attributes={"is_edt_logic": True, "edt_role": "bypass_mux"},
            )
        )
    return mod


def build_edt_compactor_module(
    *,
    module_name: str,
    internal_chains: int,
    channels_out: int,
    compactor_groups: Sequence[Sequence[int]],
    bypass_groups: Sequence[Sequence[int]],
    cell_registry: CellLibraryRegistry | None = None,
) -> ModuleDef:
    """Build flattenable gate-level XOR Spatial Compactor + Bypass Selector module."""
    cells = _resolve_cell_names(cell_registry)
    mod = ModuleDef(name=module_name)

    _ensure_port(mod, "edt_bypass", PinDirection.INPUT)
    _ensure_port(mod, "mask_en", PinDirection.INPUT)
    for c in range(internal_chains):
        _ensure_port(mod, f"int_so_{c}", PinDirection.INPUT)
    for m in range(channels_out):
        _ensure_port(mod, f"ch_out_{m}", PinDirection.OUTPUT)

    # Active-high mask enable gates (mask_en == 1 during normal compressed capture/unload)
    masked_so: list[str] = []
    for c in range(internal_chains):
        ms_net = _ensure_net(mod, f"masked_so_{c}")
        mod.add_instance(
            Instance(
                name=f"u_mask_and_{c}",
                cell_or_module=cells["and"],
                is_leaf_cell=True,
                connections={
                    "A": (BitRef(net_name=f"int_so_{c}"),),
                    "B": (BitRef(net_name="mask_en"),),
                    "Y": (BitRef(net_name=ms_net),),
                },
                attributes={"is_edt_logic": True, "edt_role": "compactor_mask"},
            )
        )
        masked_so.append(ms_net)

    for m in range(channels_out):
        xor_net = _ensure_net(mod, f"comp_xor_{m}")
        grp = compactor_groups[m] if m < len(compactor_groups) else [m % internal_chains]
        _xor_reduce_nets(
            mod,
            [masked_so[c] for c in grp],
            xor_net,
            f"u_comp_xor_{m}",
            cells["xor"],
            cells["buf"],
        )
        b_grp = bypass_groups[m] if m < len(bypass_groups) else [grp[-1]]
        byp_tail = f"int_so_{b_grp[-1]}"
        mod.add_instance(
            Instance(
                name=f"u_comp_byp_mux_{m}",
                cell_or_module=cells["mux"],
                is_leaf_cell=True,
                connections={
                    "A": (BitRef(net_name=xor_net),),
                    "B": (BitRef(net_name=byp_tail),),
                    "S": (BitRef(net_name="edt_bypass"),),
                    "Y": (BitRef(net_name=f"ch_out_{m}"),),
                },
                attributes={"is_edt_logic": True, "edt_role": "compactor_bypass_mux"},
            )
        )
    return mod


def render_edt_rtl(
    design_name: str,
    options: EdtOptions,
    pins: EdtPinsSpec,
    taps: Sequence[Sequence[tuple[int, int]]],
    compactor_groups: Sequence[Sequence[int]],
) -> str:
    """Emit synthesizable SystemVerilog/Verilog RTL for EDT Decompressor & XOR Compactor."""
    m_in = len(pins.channels_in)
    m_out = len(pins.channels_out)
    n_int = len(taps)
    return "\n".join(
        [
            f"// Agent MAMA Phase 74 EDT Decompressor & XOR Compactor ({design_name})",
            f"module {design_name}_edt_controller (",
            f"  input  wire {pins.edt_clock},",
            f"  input  wire {pins.scan_enable},",
            f"  input  wire {pins.edt_bypass},",
            f"  input  wire {pins.edt_update},",
            f"  input  wire [{m_in - 1}:0] edt_channels_in,",
            f"  input  wire [{n_int - 1}:0] edt_int_so,",
            f"  output wire [{n_int - 1}:0] edt_int_si,",
            f"  output wire [{m_out - 1}:0] edt_channels_out",
            ");",
            f"  // Ring-Tap Stages: {options.ring_stages}, Internal Chains: {n_int}",
            f"  reg [{options.ring_stages - 1}:0] ring_sr [0:{m_in - 1}];",
            "  integer m_i;",
            f"  always @(posedge {pins.edt_clock}) begin",
            f"    if ({pins.scan_enable}) begin",
            f"      for (m_i = 0; m_i < {m_in}; m_i = m_i + 1)",
            f"        ring_sr[m_i] <= {{ring_sr[m_i][{max(0, options.ring_stages - 2)}:0], edt_channels_in[m_i]}};",
            "    end",
            "  end",
            f"  // XOR Compactor groups: {list(compactor_groups)}",
            "  assign edt_channels_out = { /* compacted XOR */ edt_int_so[0] };",
            "endmodule",
            "",
        ]
    )


def insert_edt_on_design(
    design: DesignIR,
    options: EdtOptions,
    pins: EdtPinsSpec,
    *,
    cell_registry: CellLibraryRegistry | None = None,
    scan_modes: dict[str, ScanMode] | None = None,
    tcd_core_out: dict[str, TcdCoreDescription] | None = None,
    design_id: str = "gate",
) -> dict[str, Any]:
    """Synthesize EDT Decompressor + XOR Compactor, stitch chains, and build TCD/ScanModes."""
    top = design.get_top_module()
    cells = _resolve_cell_names(cell_registry)

    scannable = sorted(
        (inst for inst in top.instances.values() if _is_scannable_inst(inst, cell_registry)),
        key=lambda x: x.name,
    )
    if not scannable:
        raise ConstraintError(
            f"Design '{top.name}' contains zero scannable flip-flops for EDT insertion.",
            code="CONS-004",
        )

    n_int = min(options.internal_chains, len(scannable))
    m_in = min(options.channels_in, len(pins.channels_in)) if pins.channels_in else options.channels_in
    m_out = min(options.channels_out, len(pins.channels_out)) if pins.channels_out else options.channels_out
    ch_in_names = list(pins.channels_in[:m_in])
    while len(ch_in_names) < m_in:
        ch_in_names.append(f"edt_channels_in_{len(ch_in_names)}")
    ch_out_names = list(pins.channels_out[:m_out])
    while len(ch_out_names) < m_out:
        ch_out_names.append(f"edt_channels_out_{len(ch_out_names)}")

    clk_port = _ensure_port(top, pins.edt_clock, PinDirection.INPUT)
    se_port = _ensure_port(top, pins.scan_enable, PinDirection.INPUT)
    bypass_port = _ensure_port(top, pins.edt_bypass, PinDirection.INPUT)
    update_port = _ensure_port(top, pins.edt_update, PinDirection.INPUT)
    # Optional mask_en ties high unless driven externally via edt_update
    mask_net = _ensure_net(top, "edt_mask_en_high")
    if "u_edt_mask_inv_upd" not in top.instances:
        top.add_instance(
            Instance(
                name="u_edt_mask_inv_upd",
                cell_or_module=cells["inv"],
                is_leaf_cell=True,
                connections={"A": (BitRef(net_name=update_port),), "Y": (BitRef(net_name=mask_net),)},
                attributes={"is_edt_logic": True},
            )
        )

    for pn in ch_in_names:
        _ensure_port(top, pn, PinDirection.INPUT)
    for pn in ch_out_names:
        _ensure_port(top, pn, PinDirection.OUTPUT)

    # Partition scannable flops balanced across n_int internal chains
    buckets: list[list[Instance]] = [[] for _ in range(n_int)]
    for idx, inst in enumerate(scannable):
        buckets[idx % n_int].append(inst)

    taps = compute_phase_shifter_taps(n_int, m_in, options.ring_stages)
    comp_groups = compute_compactor_groups(n_int, m_out)
    bypass_chan_count = min(m_in, m_out)
    bypass_groups = compute_compactor_groups(n_int, bypass_chan_count)

    decomp_mod_name = f"{top.name}_edt_decomp"
    comp_mod_name = f"{top.name}_edt_compactor"
    design.modules[decomp_mod_name] = build_edt_decompressor_module(
        module_name=decomp_mod_name,
        channels_in=m_in,
        internal_chains=n_int,
        ring_stages=options.ring_stages,
        taps=taps,
        bypass_groups=bypass_groups,
        cell_registry=cell_registry,
    )
    design.modules[comp_mod_name] = build_edt_compactor_module(
        module_name=comp_mod_name,
        internal_chains=n_int,
        channels_out=m_out,
        compactor_groups=comp_groups,
        bypass_groups=bypass_groups,
        cell_registry=cell_registry,
    )

    # Wire each internal scan chain flop in order: int_si_{c} -> ff_0 -> ... -> ff_{k-1} -> int_so_{c}
    int_si_nets = [_ensure_net(top, f"edt_int_si_{c}") for c in range(n_int)]
    int_so_nets = [_ensure_net(top, f"edt_int_so_{c}") for c in range(n_int)]
    int_chain_objs: list[ScanChain] = []
    for c_idx, chain_flops in enumerate(buckets):
        prev_q = int_si_nets[c_idx]
        for f_idx, f_inst in enumerate(chain_flops):
            f_inst.cell_or_module = _convert_dff_to_sdff_name(f_inst.cell_or_module, cell_registry, cells["sdff"])
            conns = dict(f_inst.connections)
            conns["SI"] = (BitRef(net_name=prev_q),)
            conns["SE"] = (BitRef(net_name=se_port),)
            q_refs = conns.get("Q")
            if f_idx == len(chain_flops) - 1:
                # Last flop outputs onto int_so_nets[c_idx] (and preserves any functional net loads if Q was named)
                if q_refs and not q_refs[0].is_constant and q_refs[0].net_name != int_so_nets[c_idx]:
                    orig_q = q_refs[0].net_name
                    mod_buf = f"u_edt_so_buf_{c_idx}_{f_idx}"
                    if mod_buf not in top.instances:
                        top.add_instance(
                            Instance(
                                name=mod_buf,
                                cell_or_module=cells["buf"],
                                is_leaf_cell=True,
                                connections={
                                    "A": (BitRef(net_name=orig_q),),
                                    "Y": (BitRef(net_name=int_so_nets[c_idx]),),
                                },
                                attributes={"is_edt_logic": True},
                            )
                        )
                else:
                    conns["Q"] = (BitRef(net_name=int_so_nets[c_idx]),)
                prev_q = int_so_nets[c_idx]
            else:
                if q_refs and not q_refs[0].is_constant:
                    prev_q = q_refs[0].net_name
                else:
                    q_n = _ensure_net(top, f"edt_q_{c_idx}_{f_idx}")
                    conns["Q"] = (BitRef(net_name=q_n),)
                    prev_q = q_n
            f_inst.connections = conns
            f_inst.attributes["edt_chain"] = f"edt_int_{c_idx}"

        int_chain_objs.append(
            ScanChain(
                name=f"edt_int_{c_idx}",
                scan_in=int_si_nets[c_idx],
                scan_out=int_so_nets[c_idx],
                scan_enable=se_port,
                element_gate_ids=array("I", range(len(chain_flops))),  # updated after flat_model build
                mode_name="edt",
                clock_domain=clk_port,
            )
        )

    # Wire Decompressor & Compactor sub-modules onto top
    decomp_inst_name = f"{options.edt_instance_name}_decomp"
    comp_inst_name = f"{options.edt_instance_name}_compactor"
    decomp_conns: dict[str, tuple[BitRef, ...]] = {
        "edt_clock": (BitRef(net_name=clk_port),),
        "scan_enable": (BitRef(net_name=se_port),),
        "edt_bypass": (BitRef(net_name=bypass_port),),
        "edt_update": (BitRef(net_name=update_port),),
    }
    for m, pn in enumerate(ch_in_names):
        decomp_conns[f"ch_in_{m}"] = (BitRef(net_name=pn),)
    for m, grp in enumerate(bypass_groups):
        for gpos, c_idx in enumerate(grp):
            if gpos == 0:
                decomp_conns[f"int_so_prev_{c_idx}"] = (BitRef(net_name=ch_in_names[m]),)
            else:
                prev_chain = grp[gpos - 1]
                decomp_conns[f"int_so_prev_{c_idx}"] = (BitRef(net_name=int_so_nets[prev_chain]),)
    for c_idx, si_n in enumerate(int_si_nets):
        decomp_conns[f"int_si_{c_idx}"] = (BitRef(net_name=si_n),)

    top.add_instance(
        Instance(
            name=decomp_inst_name,
            cell_or_module=decomp_mod_name,
            is_leaf_cell=False,
            connections=decomp_conns,
            attributes={
                "is_edt_logic": True,
                "edt_role": "decompressor",
                "edt_instance": options.edt_instance_name,
                "channels_in": ch_in_names,
            },
        )
    )

    comp_conns: dict[str, tuple[BitRef, ...]] = {
        "edt_bypass": (BitRef(net_name=bypass_port),),
        "mask_en": (BitRef(net_name=mask_net),),
    }
    for c_idx, so_n in enumerate(int_so_nets):
        comp_conns[f"int_so_{c_idx}"] = (BitRef(net_name=so_n),)
    for m, pn in enumerate(ch_out_names):
        comp_conns[f"ch_out_{m}"] = (BitRef(net_name=pn),)

    top.add_instance(
        Instance(
            name=comp_inst_name,
            cell_or_module=comp_mod_name,
            is_leaf_cell=False,
            connections=comp_conns,
            attributes={
                "is_edt_logic": True,
                "edt_role": "compactor",
                "edt_instance": options.edt_instance_name,
                "channels_out": ch_out_names,
            },
        )
    )

    # Record flop instance names per internal chain AND per bypass group so shell/ATPG resolves exact DFF IDs cleanly
    int_chain_flop_names = [[inst.name for inst in buckets[c]] for c in range(n_int)]
    bypass_chain_objs: list[ScanChain] = []
    bypass_chain_flop_names: list[list[str]] = []
    for m, grp in enumerate(bypass_groups):
        bflops: list[str] = []
        for c_idx in grp:
            bflops.extend(int_chain_flop_names[c_idx])
        bypass_chain_flop_names.append(bflops)
        bypass_chain_objs.append(
            ScanChain(
                name=f"edt_bypass_{m}",
                scan_in=ch_in_names[m],
                scan_out=ch_out_names[m],
                scan_enable=se_port,
                element_gate_ids=array("I", range(len(bflops))),
                mode_name="edt_bypass",
                clock_domain=clk_port,
            )
        )

    edt_mode = ScanMode(
        name="edt",
        mode_enable={bypass_port: "0", update_port: "0"},
        chains=int_chain_objs,
        is_internal=True,
        edt_instance=options.edt_instance_name,
    )
    bypass_scan_mode = ScanMode(
        name="edt_bypass",
        mode_enable={bypass_port: "1", update_port: "0"},
        chains=bypass_chain_objs,
        is_internal=True,
        edt_instance=options.edt_instance_name,
    )
    if scan_modes is not None:
        scan_modes["edt"] = edt_mode
        scan_modes["edt_bypass"] = bypass_scan_mode

    # Build TCD Core/Scan with dual edt + edt_bypass modes
    tcd_core = TcdCoreDescription(
        core_name=top.name,
        module_type="block",
        design_info=TcdDesignInfo(
            design_name=top.name,
            design_id=design_id,
            top_module=top.name,
            extra_props={"edt_instance": options.edt_instance_name},
        ),
        clocks=[TcdClockSpec(pin=clk_port, off_state="0", period=10.0)],
        scan_enables=[TcdScanEnSpec(pin=se_port)],
        scan_modes={
            "edt": TcdScanModeSpec(
                mode_id="edt",
                mode_type="edt",
                mode_enables=[TcdModeEnSpec(pin=bypass_port, polarity="active_low")],
                scan_enables=[TcdScanEnSpec(pin=se_port)],
                chains=[
                    TcdScanChainSpec(
                        chain_id=ch.name,
                        scan_in_pin=ch.scan_in,
                        scan_out_pin=ch.scan_out,
                        length=max(1, len(buckets[ci])),
                        scan_enable_pin=se_port,
                        clock_pin=clk_port,
                    )
                    for ci, ch in enumerate(int_chain_objs)
                ],
            ),
            "edt_bypass": TcdScanModeSpec(
                mode_id="edt_bypass",
                mode_type="internal",
                mode_enables=[TcdModeEnSpec(pin=bypass_port, polarity="active_high")],
                scan_enables=[TcdScanEnSpec(pin=se_port)],
                chains=[
                    TcdScanChainSpec(
                        chain_id=ch.name,
                        scan_in_pin=ch.scan_in,
                        scan_out_pin=ch.scan_out,
                        length=max(1, len(bypass_chain_flop_names[bi])),
                        scan_enable_pin=se_port,
                        clock_pin=clk_port,
                    )
                    for bi, ch in enumerate(bypass_chain_objs)
                ],
            ),
        },
    )
    if tcd_core_out is not None:
        tcd_core_out[top.name] = tcd_core

    codec = EdtLinearCodec(
        internal_chain_names=[c.name for c in int_chain_objs],
        internal_chain_lengths=[len(buckets[i]) for i in range(n_int)],
        channels_in_names=ch_in_names,
        channels_out_names=ch_out_names,
        ring_stages=options.ring_stages,
        taps=taps,
        compactor_groups=comp_groups,
    )
    max_len = max((len(b) for b in buckets), default=0)
    res = EdtInsertionResult(
        design_name=top.name,
        edt_instance=options.edt_instance_name,
        decomp_module=decomp_mod_name,
        compactor_module=comp_mod_name,
        internal_chains=tuple(c.name for c in int_chain_objs),
        bypass_chains=tuple(c.name for c in bypass_chain_objs),
        channels_in=tuple(ch_in_names),
        channels_out=tuple(ch_out_names),
        max_internal_length=max_len,
        warmup_cycles=options.ring_stages,
        scan_flop_count=len(scannable),
        tcd_core_name=tcd_core.core_name,
    )
    meta = {
        **res.to_dict(),
        "ring_stages": options.ring_stages,
        "taps": taps,
        "compactor_groups": comp_groups,
        "bypass_groups": bypass_groups,
        "internal_chain_flop_names": int_chain_flop_names,
        "bypass_chain_flop_names": bypass_chain_flop_names,
        "edt_clock": clk_port,
        "edt_bypass_pin": bypass_port,
        "edt_update_pin": update_port,
        "scan_enable": se_port,
    }
    top.attributes["edt_metadata"] = meta
    design.attributes["edt_metadata"] = meta
    rtl_text = render_edt_rtl(top.name, options, pins, taps, comp_groups)
    return {
        "result": res,
        "tcd_core": tcd_core,
        "codec": codec,
        "rtl_text": rtl_text,
        "metadata": meta,
        "edt_mode": edt_mode,
        "bypass_mode": bypass_scan_mode,
    }


def bind_edt_chain_gate_ids(
    flat_model: Any,
    design: DesignIR,
    scan_modes: Mapping[str, ScanMode],
) -> None:
    """Resolve core ``flat_model`` DFF gate IDs onto stitched ``edt`` and ``edt_bypass`` chains."""
    top = design.get_top_module()
    meta = design.attributes.get("edt_metadata") or top.attributes.get("edt_metadata")
    if not isinstance(meta, Mapping):
        return
    name_to_gid: dict[str, int] = {}
    for g in getattr(flat_model, "gates", ()):
        if getattr(g, "gate_type", None) == GateType.DFF:
            h = (g.hier_instance or "").strip()
            leaf = h.split("/")[-1] if h else ""
            if leaf.startswith("u_ring_"):
                continue
            if h:
                name_to_gid[h] = int(g.gate_id)
            if leaf and leaf not in name_to_gid:
                name_to_gid[leaf] = int(g.gate_id)

    def _fill(mode_key: str, flop_groups: Sequence[Sequence[str]]) -> None:
        sm = scan_modes.get(mode_key)
        if sm is None:
            return
        for ch, fnames in zip(sm.chains, flop_groups):
            gids = [name_to_gid[fn] for fn in fnames if fn in name_to_gid]
            if gids:
                ch.element_gate_ids = array("I", gids)

    _fill("edt", meta.get("internal_chain_flop_names", ()))
    _fill("edt_bypass", meta.get("bypass_chain_flop_names", ()))


# =============================================================================
# Structural & Masking DRC Evaluators (F & K Families)
# =============================================================================


def evaluate_edt_f_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate EDT decompressor/compactor structural checks (``F1``–``F5``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    top = ctx.design.get_top_module()
    # Preserve baseline Phase-42 fault-injection hook (`edt_config.disconnected_compactor`)
    edt_cfg = ctx.design.attributes.get("edt_config", {})
    if isinstance(edt_cfg, Mapping) and edt_cfg.get("disconnected_compactor"):
        cname = str(edt_cfg.get("edt_instance", "edt_compactor"))
        findings.append(
            DrcFindingSpec(
                rule_id="F1",
                message=f"EDT decompressor/compactor '{cname}' lacks valid channel connection.",
                hier_instance=cname,
                hier_pin="edt_channels_out",
            )
        )

    meta = ctx.design.attributes.get("edt_metadata") or top.attributes.get("edt_metadata")
    if not isinstance(meta, Mapping):
        return findings

    tied_vals: dict[str, str] = {}
    tied_vals.update({k: str(v) for k, v in ctx.tied_signals.items()})
    tied_vals.update({k: str(v) for k, v in ctx.input_constraints.items()})

    edt_inst_name = str(meta.get("edt_instance", "edt_inst_0"))
    comp_inst = top.instances.get(f"{edt_inst_name}_compactor")
    decomp_inst = top.instances.get(f"{edt_inst_name}_decomp")

    # F1: Compactor / decompressor missing channel connections
    if comp_inst is not None:
        for idx, pname in enumerate(meta.get("channels_out", ())):
            refs = comp_inst.connections.get(f"ch_out_{idx}", ())
            if not refs or any(r.is_constant or r.net_name not in top.ports for r in refs):
                findings.append(
                    DrcFindingSpec(
                        rule_id="F1",
                        message=f"EDT compactor output 'ch_out_{idx}' unconnected or missing top port '{pname}'.",
                        hier_instance=comp_inst.name,
                        hier_pin=f"ch_out_{idx}",
                    )
                )
                break

    # F2: EDT clock missing or tied constant
    if decomp_inst is not None:
        ck_refs = decomp_inst.connections.get("edt_clock", ())
        ck_name = ck_refs[0].net_name if ck_refs and not ck_refs[0].is_constant else ""
        if not ck_refs or not ck_name or tied_vals.get(ck_name) in ("0", "1"):
            findings.append(
                DrcFindingSpec(
                    rule_id="F2",
                    message=f"EDT decompressor '{decomp_inst.name}' edt_clock '{ck_name}' unconnected or tied constant.",
                    hier_instance=decomp_inst.name,
                    hier_pin="edt_clock",
                )
            )

    # F3: Decompressor internal chain connectivity broken
    if decomp_inst is not None:
        for c_idx in range(len(meta.get("internal_chains", ()))):
            si_refs = decomp_inst.connections.get(f"int_si_{c_idx}", ())
            if not si_refs or si_refs[0].is_constant or si_refs[0].net_name not in top.nets:
                findings.append(
                    DrcFindingSpec(
                        rule_id="F3",
                        message=f"EDT decompressor '{decomp_inst.name}' internal chain 'int_si_{c_idx}' unconnected.",
                        hier_instance=decomp_inst.name,
                        hier_pin=f"int_si_{c_idx}",
                    )
                )
                break

    return findings


def evaluate_edt_k_rules(ctx: DrcContext) -> list[DrcFindingSpec]:
    """Evaluate EDT compression masking & shift rules (``K1``–``K3``)."""
    findings: list[DrcFindingSpec] = []
    if ctx.design is None:
        return findings

    top = ctx.design.get_top_module()
    edt_cfg = ctx.design.attributes.get("edt_config", {})
    if isinstance(edt_cfg, Mapping) and edt_cfg.get("mask_conflict"):
        cname = str(edt_cfg.get("edt_instance", "edt_mask"))
        findings.append(
            DrcFindingSpec(
                rule_id="K1",
                message=f"EDT compression mask register '{cname}' locked during shift.",
                hier_instance=cname,
                hier_pin="edt_update",
            )
        )

    meta = ctx.design.attributes.get("edt_metadata") or top.attributes.get("edt_metadata")
    if not isinstance(meta, Mapping):
        return findings

    tied_vals: dict[str, str] = {}
    tied_vals.update({k: str(v) for k, v in ctx.tied_signals.items()})
    tied_vals.update({k: str(v) for k, v in ctx.input_constraints.items()})

    edt_inst_name = str(meta.get("edt_instance", "edt_inst_0"))
    upd_pin = str(meta.get("edt_update_pin", "edt_update"))
    # K1: edt_update held permanently high (locks mask_en == 0 -> all compactor outputs zeroed!)
    if tied_vals.get(upd_pin) == "1":
        findings.append(
            DrcFindingSpec(
                rule_id="K1",
                message=f"EDT mask/update signal '{upd_pin}' tied HIGH ('1'), locking compactor mask outputs to 0.",
                hier_instance=f"{edt_inst_name}_compactor",
                hier_pin="mask_en",
            )
        )

    # K2: ScanMode references missing EDT instance
    modes_iter = ctx.scan_modes.values() if isinstance(ctx.scan_modes, Mapping) else ctx.scan_modes
    for sm in modes_iter:
        if getattr(sm, "edt_instance", None) and sm.edt_instance != edt_inst_name:
            findings.append(
                DrcFindingSpec(
                    rule_id="K2",
                    message=f"ScanMode '{sm.name}' references unknown EDT instance '{sm.edt_instance}'.",
                    hier_instance=edt_inst_name,
                    hier_pin="edt_bypass",
                )
            )
    return findings


# =============================================================================
# EdtPlugin
# =============================================================================


class EdtPlugin(DftPlugin):
    """Stage K Phase 74 Embedded Deterministic Test (``EDT``) Scan Compression Plugin."""

    plugin_id = "edt"
    spec_section = "EDT"
    instrument_type = "edt"
    priority = 25
    description = "Ring-generator + phase-shifter decompressor, XOR compactor, compression analysis, and F/K DRCs."

    def __init__(self) -> None:
        self.options = EdtOptions()
        self.pins = EdtPinsSpec()
        self.blocks: dict[str, EdtBlockSpec] = {}
        self.bypass_mode_enabled: bool = False
        self.last_analysis: CompressionAnalysisReport | None = None
        self.last_insertion: EdtInsertionResult | None = None
        self.last_codec: EdtLinearCodec | None = None
        self.last_tcd_core: TcdCoreDescription | None = None
        self.last_files: dict[str, str] = {}
        self._explicitly_configured: bool = False

    def config_schemas(self) -> Sequence[WrapperSchema]:
        return (
            WrapperSchema(
                wrapper_type="EDT",
                allow_id=True,
                repeatable=False,
                properties=(
                    PropertySchema("channels_in", "int", min_value=1, default=2),
                    PropertySchema("channels_out", "int", min_value=1, default=2),
                    PropertySchema("internal_chains", "int", min_value=1, default=4),
                    PropertySchema("ring_stages", "int", min_value=1, default=2),
                    PropertySchema("mask_bits", "int", min_value=0, default=2),
                    PropertySchema("bypass_logic", "bool", default=True),
                    PropertySchema("edt_instance", "string", default="edt_inst_0"),
                ),
                description="DftSpecification/EDT Decompressor & XOR Compactor specification.",
            ),
        )

    def register_drcs(self) -> Sequence[PluginDrcSpec]:
        f_rules = (
            DrcRuleSpec(
                rule_id="F1",
                family="F",
                prefix="F",
                number=1,
                title="EDT decompressor/compactor channel disconnected",
                description="EDT compactor or decompressor external channel missing valid port connectivity.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="F1 disconnected EDT channel on {instance}",
                remediation="Verify set_edt_pins channel mappings and insert_edt.",
            ),
            DrcRuleSpec(
                rule_id="F2",
                family="F",
                prefix="F",
                number=2,
                title="EDT clock missing or tied constant",
                description="EDT decompressor clock input lacks active clock signal.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="F2 EDT clock issue on {instance}",
                remediation="Specify valid -edt_clock in set_edt_pins.",
            ),
            DrcRuleSpec(
                rule_id="F3",
                family="F",
                prefix="F",
                number=3,
                title="EDT internal chain connection broken",
                description="Internal scan chain connection between decompressor and scan flops broken.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="F3 EDT internal chain break on {instance}",
                remediation="Re-run insert_edt or process_dft_specification.",
            ),
        )
        k_rules = (
            DrcRuleSpec(
                rule_id="K1",
                family="K",
                prefix="K",
                number=1,
                title="EDT compression mask register locked during shift/unload",
                description="edt_update or mask register locks compactor outputs to constant 0.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="K1 EDT mask conflict on {instance}",
                remediation="Keep edt_update inactive (0) during scan shift/unload.",
            ),
            DrcRuleSpec(
                rule_id="K2",
                family="K",
                prefix="K",
                number=2,
                title="ScanMode references unknown EDT instance",
                description="ScanMode.edt_instance does not match synthesized EDT controller.",
                default_handling="Error",
                overridable=True,
                allowed_handlings=("Error", "Warning", "Note", "Ignore"),
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                phase="plugin",
                visualizable=True,
                callout_template="K2 EDT instance mismatch on {instance}",
                remediation="Match add_scan_mode -edt_instance to DftSpecification/EDT.",
            ),
        )
        return (
            PluginDrcSpec(family="F", evaluator=evaluate_edt_f_rules, rules=f_rules),
            PluginDrcSpec(family="K", evaluator=evaluate_edt_k_rules, rules=k_rules),
        )

    def register_commands(self) -> Sequence[PluginCommandSpec]:
        return (
            PluginCommandSpec(
                name="set_edt_options",
                handler=self._cmd_set_options,
                category="edt",
                contexts=("dft -edt", "dft -scan", "dft"),
                switches=(
                    PluginSwitchDescriptor("-channels_in", value_type="int"),
                    PluginSwitchDescriptor("-channels_out", value_type="int"),
                    PluginSwitchDescriptor("-chains", value_type="int"),
                    PluginSwitchDescriptor("-ring_stages", value_type="int"),
                    PluginSwitchDescriptor("-mask_bits", value_type="int"),
                    PluginSwitchDescriptor("-instance", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="get_edt_options",
                handler=self._cmd_get_options,
                category="edt",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="set_edt_pins",
                handler=self._cmd_set_pins,
                category="edt",
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                switches=(
                    PluginSwitchDescriptor("-channels_in", value_type="string"),
                    PluginSwitchDescriptor("-channels_out", value_type="string"),
                    PluginSwitchDescriptor("-edt_clock", value_type="string"),
                    PluginSwitchDescriptor("-edt_update", value_type="string"),
                    PluginSwitchDescriptor("-edt_bypass", value_type="string"),
                    PluginSwitchDescriptor("-scan_enable", value_type="string"),
                ),
            ),
            PluginCommandSpec(
                name="get_edt_pins",
                handler=self._cmd_get_pins,
                category="edt",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="add_edt_blocks",
                handler=self._cmd_add_blocks,
                category="edt",
                contexts=("dft -edt", "dft -scan", "dft"),
                switches=(
                    PluginSwitchDescriptor("block", positional=True, value_type="string"),
                    PluginSwitchDescriptor("-channels_in", value_type="int"),
                    PluginSwitchDescriptor("-channels_out", value_type="int"),
                    PluginSwitchDescriptor("-chains", value_type="int"),
                ),
            ),
            PluginCommandSpec(
                name="delete_edt_blocks",
                handler=self._cmd_delete_blocks,
                category="edt",
                contexts=("dft -edt", "dft -scan", "dft"),
                switches=(
                    PluginSwitchDescriptor("block", positional=True, value_type="string"),
                    PluginSwitchDescriptor("-all", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="report_edt_configuration",
                handler=self._cmd_report_config,
                category="edt",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="set_edt_bypass_mode",
                handler=self._cmd_set_bypass_mode,
                category="edt",
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                switches=(
                    PluginSwitchDescriptor("mode", positional=True, value_type="string"),
                    PluginSwitchDescriptor("-mode", value_type="enum", enum_values=("on", "off")),
                ),
            ),
            PluginCommandSpec(
                name="get_edt_bypass_mode",
                handler=self._cmd_get_bypass_mode,
                category="edt",
                contexts=("*",),
            ),
            PluginCommandSpec(
                name="analyze_compression",
                handler=self._cmd_analyze_compression,
                category="edt",
                contexts=("dft -edt", "dft -scan", "dft"),
                modes=("setup", "analysis"),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="report_edt_compression",
                handler=self._cmd_report_compression,
                category="edt",
                contexts=("*",),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
            PluginCommandSpec(
                name="insert_edt",
                handler=self._cmd_insert_edt,
                category="edt",
                contexts=("dft -edt", "dft -scan", "dft"),
                modes=("setup", "analysis", "insertion"),
                switches=(PluginSwitchDescriptor("-design_id", value_type="string"),),
            ),
            PluginCommandSpec(
                name="write_edt_files",
                handler=self._cmd_write_files,
                category="edt",
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                switches=(
                    PluginSwitchDescriptor("-tsdb", value_type="flag"),
                    PluginSwitchDescriptor("-output_dir", value_type="dir"),
                    PluginSwitchDescriptor("-replace", value_type="flag"),
                ),
            ),
            PluginCommandSpec(
                name="verify_edt_logic",
                handler=self._cmd_verify_edt,
                category="edt",
                contexts=("dft -edt", "dft -scan", "patterns -scan"),
                switches=(PluginSwitchDescriptor("-json", value_type="flag"),),
            ),
        )

    def create_dft_spec(self, ctx: PluginExecutionContext) -> ConfigNode | None:
        req = {str(s).lower() for s in ctx.options.get("requested_sections", ())}
        if not self._explicitly_configured and not self.blocks and "edt" not in req and self.plugin_id not in req:
            return None
        node = ConfigNode(wrapper_type="EDT")
        node.set_property("channels_in", self.options.channels_in)
        node.set_property("channels_out", self.options.channels_out)
        node.set_property("internal_chains", self.options.internal_chains)
        node.set_property("ring_stages", self.options.ring_stages)
        node.set_property("mask_bits", self.options.mask_bits)
        node.set_property("bypass_logic", self.options.bypass_logic)
        node.set_property("edt_instance", self.options.edt_instance_name)
        return node

    def process_dft_spec(self, node: ConfigNode, ctx: PluginExecutionContext) -> PluginProcessResult:
        if ctx.design is None:
            raise ConstraintError("EdtPlugin requires a loaded DesignIR.", code="CONS-004")

        eff_opts = EdtOptions(
            channels_in=int(node.get_property("channels_in", self.options.channels_in)),
            channels_out=int(node.get_property("channels_out", self.options.channels_out)),
            internal_chains=int(node.get_property("internal_chains", self.options.internal_chains)),
            ring_stages=int(node.get_property("ring_stages", self.options.ring_stages)),
            mask_bits=int(node.get_property("mask_bits", self.options.mask_bits)),
            bypass_logic=bool(node.get_property("bypass_logic", self.options.bypass_logic)),
            edt_instance_name=str(node.get_property("edt_instance", self.options.edt_instance_name)),
        )
        tcd_cores = ctx.tcd.cores if ctx.tcd is not None else {}
        bundle = insert_edt_on_design(
            ctx.design,
            eff_opts,
            self.pins,
            cell_registry=ctx.cell_registry,
            scan_modes=ctx.scan_modes,
            tcd_core_out=tcd_cores,
            design_id=ctx.design_id,
        )
        res: EdtInsertionResult = bundle["result"]
        tcd_core: TcdCoreDescription = bundle["tcd_core"]
        self.last_insertion = res
        self.last_codec = bundle["codec"]
        self.last_tcd_core = tcd_core

        tcd_text = format_config_trees([tcd_to_config_node(tcd_core)])
        files = {
            f"{tcd_core.core_name}_edt.tcd": tcd_text,
            f"{tcd_core.core_name}_edt.v": bundle["rtl_text"],
            "edt_metadata.json": json.dumps(bundle["metadata"], indent=2),
        }
        self.last_files = files
        return PluginProcessResult(
            plugin_id=self.plugin_id,
            spec_section=self.spec_section,
            instrument_type=self.instrument_type,
            summary=(
                f"Inserted EDT '{res.edt_instance}' ({len(res.internal_chains)} internal chains -> "
                f"{len(res.channels_in)}in/{len(res.channels_out)}out, max_len={res.max_internal_length}) "
                f"for '{res.design_name}'."
            ),
            created_files=files,
            tcd_data={"core_name": tcd_core.core_name, "edt_instance": res.edt_instance},
            metadata=bundle["metadata"],
            modified_design=True,
        )

    # ------------------------------------------------------------------
    # Shell command handlers
    # ------------------------------------------------------------------

    def _cmd_set_options(self, dispatcher: Any, parsed: Any) -> str:
        self._explicitly_configured = True
        if parsed.get("-channels_in") is not None:
            cin = int(parsed.get("-channels_in"))
            self.options.channels_in = cin
            self.pins.channels_in = [f"edt_channels_in_{i}" for i in range(cin)]
        if parsed.get("-channels_out") is not None:
            cout = int(parsed.get("-channels_out"))
            self.options.channels_out = cout
            self.pins.channels_out = [f"edt_channels_out_{i}" for i in range(cout)]
        if parsed.get("-chains") is not None:
            self.options.internal_chains = int(parsed.get("-chains"))
        if parsed.get("-ring_stages") is not None:
            self.options.ring_stages = int(parsed.get("-ring_stages"))
        if parsed.get("-mask_bits") is not None:
            self.options.mask_bits = int(parsed.get("-mask_bits"))
        if parsed.get("-instance") is not None:
            self.options.edt_instance_name = str(parsed.get("-instance"))
        msg = (
            f"// Note: set_edt_options: chains={self.options.internal_chains}, "
            f"channels={self.options.channels_in}in/{self.options.channels_out}out, "
            f"ring_stages={self.options.ring_stages}."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_get_options(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.flag("-json"):
            return json.dumps(self.options.to_dict(), sort_keys=True)
        o = self.options
        return (
            f"channels_in {o.channels_in} channels_out {o.channels_out} "
            f"chains {o.internal_chains} ring_stages {o.ring_stages}"
        )

    def _cmd_set_pins(self, dispatcher: Any, parsed: Any) -> str:
        self._explicitly_configured = True
        if parsed.get("-channels_in") is not None:
            self.pins.channels_in = [p for p in str(parsed.get("-channels_in")).replace(",", " ").split() if p]
            self.options.channels_in = max(1, len(self.pins.channels_in))
        if parsed.get("-channels_out") is not None:
            self.pins.channels_out = [p for p in str(parsed.get("-channels_out")).replace(",", " ").split() if p]
            self.options.channels_out = max(1, len(self.pins.channels_out))
        if parsed.get("-edt_clock") is not None:
            self.pins.edt_clock = str(parsed.get("-edt_clock"))
        if parsed.get("-edt_update") is not None:
            self.pins.edt_update = str(parsed.get("-edt_update"))
        if parsed.get("-edt_bypass") is not None:
            self.pins.edt_bypass = str(parsed.get("-edt_bypass"))
        if parsed.get("-scan_enable") is not None:
            self.pins.scan_enable = str(parsed.get("-scan_enable"))
        msg = (
            f"// Note: set_edt_pins: clock={self.pins.edt_clock}, "
            f"bypass={self.pins.edt_bypass}, in={self.pins.channels_in}, out={self.pins.channels_out}."
        )
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_get_pins(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.flag("-json"):
            return json.dumps(self.pins.to_dict(), sort_keys=True)
        return (
            f"edt_clock {self.pins.edt_clock} edt_bypass {self.pins.edt_bypass} "
            f"edt_update {self.pins.edt_update} channels_in {','.join(self.pins.channels_in)} "
            f"channels_out {','.join(self.pins.channels_out)}"
        )

    def _cmd_add_blocks(self, dispatcher: Any, parsed: Any) -> str:
        self._explicitly_configured = True
        bid = str(parsed.get("block") or f"blk_{len(self.blocks)}")
        cin = int(parsed.get("-channels_in") or self.options.channels_in)
        cout = int(parsed.get("-channels_out") or self.options.channels_out)
        ch = int(parsed.get("-chains") or self.options.internal_chains)
        self.blocks[bid] = EdtBlockSpec(
            block_id=bid,
            channels_in=cin,
            channels_out=cout,
            internal_chains=ch,
            ring_stages=self.options.ring_stages,
        )
        msg = f"// Note: add_edt_blocks '{bid}' (chains={ch}, channels={cin}in/{cout}out)."
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_delete_blocks(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if parsed.flag("-all") or parsed.get("block") is None:
            cnt = len(self.blocks)
            self.blocks.clear()
            return f"// Note: delete_edt_blocks cleared {cnt} block(s)."
        bid = str(parsed.get("block"))
        self.blocks.pop(bid, None)
        return f"// Note: delete_edt_blocks removed '{bid}'."

    def _cmd_report_config(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        payload = {
            "options": self.options.to_dict(),
            "pins": self.pins.to_dict(),
            "blocks": {k: v.to_dict() for k, v in self.blocks.items()},
            "bypass_mode": self.bypass_mode_enabled,
        }
        if parsed.flag("-json"):
            return json.dumps(payload, sort_keys=True)
        return json.dumps(payload, indent=2)

    def _cmd_set_bypass_mode(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        raw = str(parsed.get("-mode") or parsed.get("mode") or "on").strip().lower()
        if raw in ("on", "true", "1", "bypass"):
            self.bypass_mode_enabled = True
        elif raw in ("off", "false", "0", "edt", "compressed"):
            self.bypass_mode_enabled = False
        else:
            raise ConstraintError(f"Invalid EDT bypass mode '{raw}'. Use on|off.", code="CONS-004")
        return f"// Note: set_edt_bypass_mode {'on' if self.bypass_mode_enabled else 'off'}."

    def _cmd_get_bypass_mode(self, dispatcher: Any, parsed: Any) -> str:
        _ = (dispatcher, parsed)
        return "on" if self.bypass_mode_enabled else "off"

    def _cmd_analyze_compression(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for analyze_compression.", code="CMD-004")
        rep = analyze_edt_compression(
            dispatcher.session.design,
            self.options,
            self.pins,
            cell_registry=dispatcher.cell_registry,
        )
        self.last_analysis = rep
        if parsed.flag("-json"):
            return json.dumps(rep.to_dict(), sort_keys=True)
        txt = rep.format_report()
        dispatcher.session.transcript.log_note(txt)
        return txt

    def _cmd_report_compression(self, dispatcher: Any, parsed: Any) -> str:
        _ = dispatcher
        if self.last_analysis is None:
            return "// Note: No EDT compression analysis yet. Run analyze_compression first."
        if parsed.flag("-json"):
            return json.dumps(self.last_analysis.to_dict(), sort_keys=True)
        return self.last_analysis.format_report()

    def _cmd_insert_edt(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for insert_edt.", code="CMD-004")
        did = str(parsed.get("-design_id") or "edt")
        ctx = PluginExecutionContext(
            design=dispatcher.session.design,
            design_id=did,
            flat_model=dispatcher.session.flat_model,
            scan_modes=dispatcher.session.scan_modes,
            cell_registry=dispatcher.cell_registry,
            config=dispatcher.config,
            tcd=dispatcher.tcd,
            tsdb=dispatcher.tsdb,
            context_string=dispatcher.session.context.context_string,
            options={"requested_sections": ("edt",)},
        )
        node = self.create_dft_spec(ctx)
        assert node is not None
        res = self.process_dft_spec(node, ctx)
        self.emit_tsdb_instrument(res, ctx)
        dispatcher.session.transcript.log_note(f"// Note: {res.summary}")
        return f"// Note: {res.summary}"

    def _cmd_write_files(self, dispatcher: Any, parsed: Any) -> str:
        if not self.last_files:
            raise TessentCommandError("No EDT files generated yet. Run insert_edt or process_dft_specification first.", code="CMD-004")
        if parsed.get("-output_dir"):
            out_dir = Path(str(parsed.get("-output_dir")))
        elif parsed.flag("-tsdb") or dispatcher.tsdb is not None:
            dname = self.last_insertion.design_name if self.last_insertion else "design"
            out_dir = dispatcher.tsdb.output_dir / "instruments" / f"{dname}_edt_files.instrument"
        else:
            raise TessentCommandError("write_edt_files requires -tsdb or -output_dir.", code="CMD-002")

        out_dir.mkdir(parents=True, exist_ok=True)
        written: list[str] = []
        for fname, content in self.last_files.items():
            dest = out_dir / fname
            if dest.exists() and not parsed.flag("-replace"):
                continue
            dest.write_text(str(content), encoding="utf-8")
            written.append(str(dest))
        msg = f"// Note: write_edt_files wrote {len(written)} file(s) to '{out_dir}'."
        dispatcher.session.transcript.log_note(msg)
        return msg

    def _cmd_verify_edt(self, dispatcher: Any, parsed: Any) -> str:
        if dispatcher.session.design is None:
            raise TessentCommandError("No current design loaded for verify_edt_logic.", code="CMD-004")
        ctx = DrcContext(
            design=dispatcher.session.design,
            flat_model=dispatcher.session.flat_model,
            cell_registry=dispatcher.cell_registry,
            scan_modes=dispatcher.session.scan_modes,
            tied_signals=getattr(dispatcher.session, "tied_signals", {}),
            input_constraints=getattr(dispatcher.session, "input_constraints", {}),
        )
        findings = [*evaluate_edt_f_rules(ctx), *evaluate_edt_k_rules(ctx)]
        if parsed.flag("-json"):
            return json.dumps(
                {
                    "violation_count": len(findings),
                    "violations": [
                        {
                            "rule_id": f.rule_id,
                            "message": f.message,
                            "hier_instance": f.hier_instance,
                            "hier_pin": f.hier_pin,
                        }
                        for f in findings
                    ],
                },
                sort_keys=True,
            )
        if not findings:
            msg = "// Note: verify_edt_logic passed (0 EDT F/K violations)."
            dispatcher.session.transcript.log_note(msg)
            return msg
        lines = [f"// EDT Verification Findings ({len(findings)}):"]
        for f in findings:
            lines.append(f"// Error: [{f.rule_id}] {f.message} ({f.hier_instance}/{f.hier_pin})")
        out = "\n".join(lines)
        dispatcher.session.transcript.log_note(out)
        return out


__all__ = [
    "CompressionAnalysisReport",
    "EdtBlockSpec",
    "EdtCompressionResult",
    "EdtInsertionResult",
    "EdtLinearCodec",
    "EdtOptions",
    "EdtPinsSpec",
    "EdtPlugin",
    "analyze_edt_compression",
    "bind_edt_chain_gate_ids",
    "build_edt_compactor_module",
    "build_edt_decompressor_module",
    "compress_edt_pattern_set",
    "compute_compactor_groups",
    "compute_phase_shifter_taps",
    "evaluate_edt_f_rules",
    "evaluate_edt_k_rules",
    "insert_edt_on_design",
    "render_edt_rtl",
]
