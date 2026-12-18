"""Phase 22 / Milestone M028 verification tests.

Tests Tessent-compatible Tcl lexer/interpreter: quoting, command/variable
substitutions, legacy ``//`` dofile comments, arrays, ``proc``, control flow,
lists, safe ``expr``, ``format``, ``glob``, ``catch``, ``source``, ``>`` /
``>>`` output redirection, and multi-line ``.do`` execution with
``proc tessent_scan_setup``.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from agent_mama.errors import TclRuntimeError
from agent_mama.shell import (
    TclInterpreter,
    TessentSession,
    eval_tcl_expr,
    format_tcl_list,
    parse_tcl_list,
)


class TestPhase22TclInterpreter(unittest.TestCase):
    """Milestone M028 Tcl runtime test suite."""

    def test_quoting_substitutions_legacy_comments_and_expr(self) -> None:
        interp = TclInterpreter()
        res = interp.eval(
            r"""
            # Standard Tcl hash comment
            // Legacy Tessent C++ style comment at start of line
            set x 10 // trailing dofile comment
            set braced {$x [expr {1 + 2}]}
            set quoted "x=$x, \
                sum=[expr {$x + 5}], \
                nested=[lindex {"alpha" "beta"} 1]"
            set arr(k1) 42
            set key k1
            set via_arr $arr($key)
            set math [expr {(($x ** 2) - 4) / 6 + (1 && [string equal $key "k1"])}]
            set cond_cmp [expr {"chip" eq "chip" ? 100 : 0}]
            list $braced $quoted $via_arr $math $cond_cmp
            """
        )
        items = parse_tcl_list(res)
        self.assertEqual(items[0], "$x [expr {1 + 2}]")
        self.assertIn("x=10", items[1])
        self.assertIn("sum=15", items[1])
        self.assertIn("nested=beta", items[1])
        self.assertEqual(items[2], "42")
        self.assertEqual(items[3], "17")
        self.assertEqual(items[4], "100")

        # Disabling -legacy_dofile_comments rejects standalone '//' command lines
        interp.eval("set_tcl_shell_options -legacy_dofile_comments off")
        with self.assertRaises(TclRuntimeError):
            interp.eval("// should fail when legacy comments disabled")

        self.assertEqual(eval_tcl_expr("int(sqrt(81)) + max(2, 7, 3)"), 16)

    def test_procs_control_flow_arrays_lists_and_format(self) -> None:
        interp = TclInterpreter()
        out = interp.eval(
            """
            set g_tag "DFT"
            array set cfg {mode scan chains 4}

            proc build_chains {prefix count {suffix "_ch"} args} {
                global g_tag
                upvar 1 local_sum total_ref
                set names [list]
                for {set i 0} {$i < $count} {incr i} {
                    if {$i == 1} {
                        continue
                    } elseif {$i >= 4} {
                        break
                    }
                    lappend names [format "%s_%s_%02d%s" $g_tag $prefix $i $suffix]
                    incr total_ref $i
                }
                if {[llength $args] > 0} {
                    lappend names [join $args ","]
                }
                return $names
            }

            set local_sum 0
            set chains [build_chains "core" 6 "_s" "extraA" "extraB"]

            set acc [list]
            foreach {k v} {a 1 b 2 c 3} {
                switch -glob -- $k {
                    "a" { lappend acc "A=$v" }
                    "b" { lappend acc "B=$v" }
                    default { lappend acc "OTHER=$v" }
                }
            }

            set nums [lsort -integer -decreasing -unique {3 10 2 10 1}]
            set w 0
            while {$w < 3} {
                incr w
            }
            list $chains $local_sum $acc $nums [lindex $nums end-1] $w [array size cfg]
            """
        )
        parts = parse_tcl_list(out)
        # i=0 (skip 1), 2, 3 -> total = 0+2+3 = 5
        self.assertEqual(
            parse_tcl_list(parts[0]),
            ["DFT_core_00_s", "DFT_core_02_s", "DFT_core_03_s", "extraA,extraB"],
        )
        self.assertEqual(parts[1], "5")
        self.assertEqual(parse_tcl_list(parts[2]), ["A=1", "B=2", "OTHER=3"])
        self.assertEqual(parse_tcl_list(parts[3]), ["10", "3", "2", "1"])
        self.assertEqual(parts[4], "2")
        self.assertEqual(parts[5], "3")
        self.assertEqual(parts[6], "2")

    def test_glob_catch_source_redirection_and_tessent_dofile_proc(self) -> None:
        recorded_cmds: list[list[str]] = []

        def stub_tessent_cmd(argv: list[str]) -> str:
            recorded_cmds.append(list(argv))
            if argv[0] == "report_summary":
                return f"SUMMARY: chains={argv[1]}"
            return "OK"

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "rtl_a.v").write_text("module a; endmodule\n", encoding="utf-8")
            (root / "rtl_b.v").write_text("module b; endmodule\n", encoding="utf-8")

            helper_do = root / "scan_procs.do"
            helper_do.write_text(
                """
                // Reusable Tessent setup procedure
                proc tessent_scan_setup {mode num_chains} {
                    set_context dft -scan
                    set_scan_insertion_options -chain_count $num_chains -mode $mode
                    for {set c 0} {$c < $num_chains} {incr c} {
                        add_scan_chains "ch_${c}" "si_${c}" "so_${c}"
                    }
                    return [report_summary $num_chains]
                }
                """,
                encoding="utf-8",
            )

            log_path = root / "run.log"
            redir_path = root / "redir_out.txt"
            main_do = root / "run_flow.do"
            main_do.write_text(
                f"""
                // Main Tessent Dofile
                source "{helper_do.as_posix()}"
                set rtl_files [lsort [glob -directory "{root.as_posix()}" -types f *.v]]
                foreach f $rtl_files {{
                    read_verilog $f
                }}
                set rc [catch {{error "intentional_boom"}} err_msg]
                if {{$rc == 1}} {{
                    echo "CAUGHT=$err_msg" > "{redir_path.as_posix()}"
                }}
                set res [tessent_scan_setup "mux_scan" 2]
                puts $res >> "{redir_path.as_posix()}"
                set res
                """,
                encoding="utf-8",
            )

            with TessentSession() as session:
                session.set_logfile_handling(log_path)
                session.set_screen_display(False)
                interp = TclInterpreter(session=session, unknown_handler=stub_tessent_cmd)
                final_val = interp.eval_file(main_do)

                self.assertEqual(final_val, "SUMMARY: chains=2")
                self.assertEqual(
                    recorded_cmds,
                    [
                        ["read_verilog", str(root / "rtl_a.v")],
                        ["read_verilog", str(root / "rtl_b.v")],
                        ["set_context", "dft", "-scan"],
                        ["set_scan_insertion_options", "-chain_count", "2", "-mode", "mux_scan"],
                        ["add_scan_chains", "ch_0", "si_0", "so_0"],
                        ["add_scan_chains", "ch_1", "si_1", "so_1"],
                        ["report_summary", "2"],
                    ],
                )
                redir_text = redir_path.read_text(encoding="utf-8")
                self.assertIn("CAUGHT=intentional_boom", redir_text)
                self.assertIn("SUMMARY: chains=2", redir_text)

            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("// command:", log_text)
            self.assertIn("tessent_scan_setup", log_text)


if __name__ == "__main__":
    unittest.main()
