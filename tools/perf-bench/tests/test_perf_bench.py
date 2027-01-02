"""Deterministic tests for tools/perf-bench: no benchmark runs, no machine state is read or changed.

Run: python3 -I tools/perf-bench/tests/test_perf_bench.py
Known inputs with answers worked out by hand, plus simulated experiments with fixed seeds.
"""

import copy
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.dirname(HERE)
sys.path[:0] = [HERE, TOOL]
sys.dont_write_bytecode = True

import analyse
import make_fixtures as fx
import manifest
import runner
import schema
import stats
import workloads


def read(events, name="s") -> schema.Session:
    return schema.read_session([json.dumps(ev) for ev in events], name)


def verdict(events, **kw) -> dict:
    return analyse.analyse([read(events)], **kw)


class Quantiles(unittest.TestCase):
    def test_type_7_matches_the_standard_library(self):
        rng = random.Random(1)
        xs = [rng.random() for _ in range(1001)]
        cuts = statistics.quantiles(xs, n=100, method="inclusive")
        for percent in (50, 95, 99):
            self.assertAlmostEqual(stats.quantile(xs, percent / 100), cuts[percent - 1])
        self.assertEqual(stats.quantile([10, 20], 0.5), 15)
        self.assertEqual(stats.quantile([7], 0.99), 7)

    def test_tails_are_refused_without_enough_observations(self):
        self.assertEqual([stats.needed(q) for q in (0.5, 0.95, 0.99, 0.999)], [1, 200, 1000, 10000])
        with self.assertRaises(stats.TooFew):
            stats.reduce_run(list(range(999)), "p99")
        self.assertAlmostEqual(stats.reduce_run(list(range(1000)), "p99"), 989.01)
        with self.assertRaises(stats.TooFew):
            stats.reduce_run([], "mean")

    def test_a_p99_primary_from_a_few_launches_gives_no_verdict(self):
        primary = {"metric": "launch_warm", "unit": "ms", "reducer": "p99", "direction": "lower"}
        r = verdict(fx.session(fx.runs(0.5, 0.01), primary=primary))
        self.assertEqual(r["verdict"], "invalid")
        self.assertIn("p99 needs 1000 observations, this run has 5", r["notes"][0])

    def test_t_quantiles_match_the_tables(self):
        for p, df, want in ((0.975, 4, 2.776), (0.975, 9, 2.262), (0.95, 4, 2.132), (0.95, 29, 1.699)):
            self.assertAlmostEqual(stats.t_quantile(p, df), want, places=3)


class Frames(unittest.TestCase):
    def test_known_trace(self):
        frames = [10.0] * 990 + [50.0] * 10  # ten slow frames in a row are one stutter
        s = stats.frame_summary(frames)
        self.assertEqual((s["frames"], s["elapsed_s"], s["stutters"], s["max_ms"]), (1000, 10.4, 1, 50))
        self.assertAlmostEqual(s["fps"], 1000 / 10.4)
        self.assertEqual((s["p50_ms"], s["slowest1_mean_ms"], s["slowest1_fps"]), (10, 50, 20))
        self.assertAlmostEqual(s["stutters_per_min"], 60 / 10.4)
        self.assertIsNone(s["p999_ms"])

    def test_fps_is_frames_over_time_not_the_mean_rate(self):
        self.assertAlmostEqual(stats.fps([5.0, 15.0]), 100)

    def test_stutter_rule(self):
        self.assertEqual(stats.stutters([10] * 20 + [30] + [10] * 20 + [30] + [10] * 5), 2)
        self.assertEqual(stats.stutters([10] * 20 + [19.9] + [10] * 20), 0)  # not twice as long
        self.assertEqual(stats.stutters([1] * 20 + [4] + [1] * 20), 0)  # twice, but not 4 ms longer

    def log(self, body: str, head="fps,frametime,cpu_load,elapsed\n") -> str:
        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
        self.addCleanup(os.unlink, f.name)
        with f:
            f.write("os,cpu,gpu,ram,kernel,driver,cpuscheduler\nRime OS,x,y,1,z,d,s\n" + head + body)
        return f.name

    def rows(self, scale=1.0, step=10.0, count=50) -> str:
        return "".join(f"{1000 / 10.0},{10.0 * scale},5,{int(i * step * 1e6)}\n" for i in range(count))

    def test_mangohud_units_are_settled_by_the_fps_column(self):
        for scale in (1, 1000):
            values, stamps = workloads.read_mangohud(self.log(self.rows(scale)))
            self.assertEqual((values[0], len(values), stamps[1]), (10, 50, 10_000_000))
        with self.assertRaisesRegex(ValueError, "neither ms nor us"):
            workloads.read_mangohud(self.log(self.rows(7)))

    def test_mangohud_versioned_header_and_a_cut_last_line(self):
        path = self.log(self.rows() + "100.0,10", "---FRAME METRICS---\nfps,frametime,cpu_load,elapsed\n")
        self.assertEqual(len(workloads.read_mangohud(path)[0]), 50)

    def test_mangohud_sampled_log_is_refused(self):
        with self.assertRaisesRegex(ValueError, "log every frame"):
            workloads.read_mangohud(self.log(self.rows(step=100)))

    def test_mangohud_rejects_what_it_cannot_read(self):
        for body, why in ((self.rows() + self.rows(), "goes backwards"), ("a,b,c,d\n" * 3, "not numeric"), ("", "fewer")):
            with self.assertRaisesRegex(ValueError, why):
                workloads.read_mangohud(self.log(body))
        with self.assertRaisesRegex(ValueError, "not a MangoHud"):
            workloads.read_mangohud(self.log("", "a,b\n"))


class Intervals(unittest.TestCase):
    def test_seed_reproduces_the_interval(self):
        xs = [1.0, 4.0, 2.0, 5.0, 3.0, 9.0]
        self.assertEqual(stats.interval(xs, 3, 2000), stats.interval(xs, 3, 2000))
        self.assertNotEqual(stats.interval(xs, 3, 2000), stats.interval(xs, 4, 2000))

    def test_known_interval(self):
        # Ten pairs, mean 5.5, standard error 0.957: the t interval is 3.33 to 7.67.
        low, high = stats.interval([float(i) for i in range(1, 11)], 1, 20000)
        self.assertAlmostEqual(low, 3.33, delta=0.2)
        self.assertAlmostEqual(high, 7.67, delta=0.2)

    def test_no_effect_is_rarely_called_an_effect(self):
        """400 simulated A/A experiments of 6 pairs. A plain percentile interval fails this at about 12%."""
        rng = random.Random(2)
        wrong = 0
        for i in range(400):
            low, high = stats.interval([rng.gauss(0, 1) for _ in range(6)], i, 800)
            wrong += low > 0 or high < 0
        self.assertLessEqual(wrong, 400 * 0.075)

    def test_a_real_effect_is_found(self):
        rng = random.Random(3)
        found = sum(stats.interval([rng.gauss(2, 1) for _ in range(8)], i, 800)[0] > 0 for i in range(100))
        self.assertGreaterEqual(found, 95)


class Verdicts(unittest.TestCase):
    def test_fixtures_are_what_the_builder_makes(self):
        built = fx.build()
        folder = os.path.join(HERE, "fixtures")
        with open(os.path.join(folder, "expected.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {name: want for name, (_, want) in built.items()})
        for name, (events, _) in built.items():
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                self.assertEqual([json.loads(line) for line in f], events, name)

    def test_every_fixture_gets_its_verdict(self):
        for name, (events, want) in fx.build().items():
            check = analyse.battery_check if want["test"] == "battery" else analyse.analyse
            r = check([read(events)])
            self.assertEqual(r["verdict"], want["verdict"], name)
            self.assertIn(want["reason"], r["reason"], name)

    def test_a_noisy_gain_has_a_positive_mean_and_no_verdict(self):
        r = verdict(fx.build()["noisy-gain.jsonl"][0])
        self.assertGreater(r["change"]["mean"], 3)
        self.assertEqual(r["verdict"], "inconclusive")

    def test_change_is_signed_so_that_positive_is_better(self):
        r = verdict(fx.session(lambda p, a: [100 if a == "A" else 80]))
        self.assertEqual((r["change"]["mean"], r["change"]["interval95"], r["change"]["basis"]), (20, [20, 20], "percent of A"))
        higher = {"metric": "writeback_throughput", "unit": "MiB/s", "reducer": "p50", "direction": "higher"}
        r = verdict(fx.session(lambda p, a: [100 if a == "A" else 80], primary=higher))
        self.assertEqual((r["change"]["mean"], r["verdict"]), (-20, "regressed"))

    def test_zero_baseline_uses_absolute_change_for_every_pair(self):
        r = verdict(fx.session(lambda p, a: [0 if a == "A" and p == 3 else 10 if a == "A" else 12]))
        self.assertEqual(r["change"]["basis"], "absolute, ms")
        self.assertIsNone(r["pairs"][2]["change_percent"])
        self.assertEqual(r["change"]["median"], -2)
        near = {**fx.LAUNCH, "near_zero": 11}
        r = verdict(fx.session(lambda p, a: [10 if a == "A" else 12], primary=near))
        self.assertEqual(r["change"]["mean"], -2)

    def test_one_missing_run_drops_its_pair_and_is_counted(self):
        usual = fx.runs(0.9, 0.01)
        r = verdict(fx.session(lambda p, a: None if (p, a) == (4, "A") else usual(p, a)))
        self.assertEqual((r["complete_pairs"], r["incomplete_pairs"], r["failures"]), (7, 1, {"A": 1, "B": 0}))
        self.assertEqual((r["verdict"], r["attempts"]), ("improved", {"A": 8, "B": 8}))

    def test_a_candidate_that_fails_more_is_not_an_improvement(self):
        usual = fx.runs(0.9, 0.01)
        r = verdict(fx.session(lambda p, a: None if (p, a) == (4, "B") else usual(p, a)))
        self.assertEqual(r["verdict"], "inconclusive")
        self.assertIn("missing from the gain", r["reason"])

    def test_smallest_worthwhile_effect_limits_gains_not_losses(self):
        primary = {**fx.LAUNCH, "min_effect": 20}
        self.assertIn("worthwhile", verdict(fx.session(fx.runs(0.9, 0.01), primary=primary))["reason"])
        self.assertEqual(verdict(fx.session(fx.runs(1.1, 0.01), primary=primary))["verdict"], "regressed")

    def test_warmups_are_not_measured(self):
        events = fx.session(lambda p, a: [100])
        extra = []
        for ev in events:
            if ev["kind"] == "attempt" and ev["arm"] == "B":
                where = {k: ev[k] for k in ev if k not in ("seq", "kind", "t_ns")} | {"warmup": True}
                extra += [{**where, "seq": 0, "kind": "attempt", "t_ns": 1},
                          {**where, "seq": 0, "kind": "sample", "metric": "launch_warm", "unit": "ms", "status": "ok",
                           "source": "fixture", "clock_id": schema.CLOCK, "values": [9000], "t_ns": [2], "lost": 0},
                          {**where, "seq": 0, "kind": "result", "t_ns": 3, "status": "ok", "reason": None}]
            extra.append(ev)
        extra[-1] = {**extra[-1], "attempts": extra[-1]["attempts"] + 8}
        r = verdict(fx.renumber(extra))
        self.assertEqual((r["problems"], r["change"]["mean"]), ([], 0))

    def test_sessions_of_one_experiment_combine(self):
        first, second = fx.session(fx.runs(0.9, 0.01), pairs=4), fx.session(fx.runs(0.9, 0.01, seed=6), pairs=4)
        r = analyse.analyse([read(first, "one"), read(second, "two")])
        self.assertEqual((r["verdict"], r["complete_pairs"]), ("improved", 8))
        other = copy.deepcopy(second)
        for ev in other:
            ev["host"] = "hw-other"
        self.assertIn("mixed hosts", analyse.analyse([read(first, "one"), read(other, "two")])["reason"])
        other = fx.session(fx.runs(0.9, 0.01), pairs=5)
        self.assertIn("different experiment specs", analyse.analyse([read(first, "one"), read(other, "two")])["reason"])
        self.assertIn("given twice", analyse.analyse([read(first), read(first)])["reason"])

    def test_configuration_changes_between_arms_are_listed_and_within_an_arm_refused(self):
        events = fx.session(fx.runs(0.9, 0.01))
        self.assertEqual(verdict(events)["configuration_changes"], {"candidate": [False, True]})
        drifted = next(e for e in events if e["kind"] == "manifest" and e["arm"] == "B")
        r = verdict(fx.renumber([*events[:-1], {**drifted, "config_hash": "other"}, events[-1]]))
        self.assertIn("arm B ran under 2 different configurations", r["reason"])


class Files(unittest.TestCase):
    """Each kind of damage is named, and none of it is analysed as if it were whole."""

    def setUp(self):
        self.events = fx.session(fx.runs(0.9, 0.01), pairs=6)
        self.sample = next(e for e in self.events if e["kind"] == "sample")

    def problems(self) -> str:
        s = read(self.events)
        self.assertTrue(s.problems)
        self.assertEqual(analyse.analyse([s])["verdict"], "invalid")
        return "\n".join(s.problems)

    def test_whole_file_has_no_problems(self):
        self.assertEqual(read(self.events).problems, [])

    def test_duplicate_event(self):
        self.events.insert(5, self.events[4])
        self.assertIn("duplicate event 4", self.problems())

    def test_line_that_is_not_json(self):
        s = schema.read_session([*(json.dumps(e) for e in self.events), '{"schema":1,"se'], "s")
        self.assertIn("not JSON", s.problems[0])

    def test_other_schema(self):
        self.sample["schema"] = 2
        self.assertIn("schema 2", self.problems())

    def test_mixed_clocks(self):
        self.sample["clock_id"] = "CLOCK_BOOTTIME"
        self.assertIn("mixed clock_id", self.problems())

    def test_mixed_sources(self):
        self.sample["source"] = "another tool"
        self.assertIn("mixed source", self.problems())

    def test_timestamps(self):
        good = self.sample["t_ns"]
        self.sample["t_ns"] = good[::-1]
        self.assertIn("go backwards", self.problems())
        self.sample["t_ns"] = good[1:]
        self.assertIn("5 values but 4 timestamps", self.problems())
        self.sample["t_ns"] = [1, 2, 3, 4, 5]
        self.assertIn("outside the trial", self.problems())

    def test_bad_numbers(self):
        for value, why in ((float("nan"), "finite"), (True, "finite"), (-1, "negative"), ("7", "finite")):
            self.sample["values"][0] = value
            self.assertIn(why, self.problems())

    def test_lost_observations(self):
        self.sample["lost"] = 1
        self.assertIn("1 of 6 observations lost", self.problems())

    def test_aborted_and_miscounted_sessions(self):
        self.events[-1].update(status="aborted", reason="power source is battery")
        self.assertIn("aborted: power source is battery", self.problems())
        self.events[-1].update(status="complete", failures=3)
        self.assertIn("counts 12 attempts and 3 failures", self.problems())

    def test_unavailable_is_null_with_a_reason(self):
        ok = {"schema": 1, "seq": 0, "kind": "sample", "host": "l16", "revision": None, "boot": "anonymous-01",
              "scenario": "launcher", "pair": 1, "arm": "A", "trial": 1, "metric": "event_to_present", "unit": "ms",
              "value": None, "status": "unavailable", "reason": "presentation feedback absent",
              "source": "wp_presentation", "clock_id": None}
        self.assertEqual(schema.event_errors(ok), [])
        self.assertIn("carries a value", schema.event_errors({**ok, "value": 0})[0])
        self.assertIn("without a reason", schema.event_errors({**ok, "reason": None})[0])


class Battery(unittest.TestCase):
    def check(self, counters, value=fx.nothing, **more):
        return analyse.battery_check([read(fx.session(value, counters=counters, **{**fx.BATTERY, **more}))])

    def test_bound_includes_the_gauge(self):
        # Every pair saves exactly 15 mWh; a 10 mWh gauge can be wrong by 20 mWh a pair.
        def counters(pair, arm):
            return {"battery_energy": (50_000_000, 3_000_000 - (15_000 if arm == "B" else 0), 1800)}
        r = self.check(counters)
        self.assertEqual((r["mean_loss"], r["upper95"], r["verdict"]), (-15_000, 5_000, "unresolved"))
        r = self.check(counters, battery={"endpoint": "energy", "gauge_step": 5000})
        self.assertEqual((r["upper95"], r["verdict"]), (-5_000, "no loss"))

    def test_unequal_duration_is_not_compared(self):
        r = self.check(lambda p, a: {"battery_energy": (50_000_000, 3_000_000, 1800 if a == "A" else 1700)})
        self.assertIn("not equal duration", r["reason"])

    def test_on_ac_or_undeclared_is_invalid(self):
        self.assertIn("not recorded as running on battery", self.check(fx.drain(0.9, 0.01), source="ac")["reason"])
        self.assertIn("gauge_step", self.check(fx.drain(0.9, 0.01), battery={"endpoint": "energy"})["reason"])

    def test_charging_is_caught(self):
        r = self.check(lambda p, a: {"battery_energy": (50_000_000, -1000, 1800)})
        self.assertIn("the battery charged", r["reason"])

    def test_runtime_endpoint_and_unequal_service(self):
        primary = {"metric": "battery_runtime", "unit": "s", "reducer": "p50", "direction": "higher"}
        more = {"primary": primary, "battery": {"endpoint": "runtime", "gauge_step": 10}}
        self.assertEqual(self.check(None, lambda p, a: [9000 if a == "A" else 9500 + p], **more)["verdict"], "no loss")
        self.assertEqual(self.check(None, lambda p, a: [9500 + p if a == "A" else 9000], **more)["verdict"], "loss")
        events = fx.session(fx.nothing, counters=fx.drain(0.9, 0.01), **fx.BATTERY)
        out = []
        for ev in events:
            if ev["kind"] == "result":
                out.append({k: v for k, v in ev.items() if k not in ("status", "reason", "t_ns", "config_hash")}
                           | {"kind": "sample", "metric": "service", "unit": "count", "status": "ok", "source": "x",
                              "value": 10 if ev["arm"] == "A" else 9})
            out.append(ev)
        self.assertIn("same service", analyse.battery_check([read(fx.renumber(out))])["reason"])


class FakeMachine:
    """A small /proc and /sys on disk."""

    def __init__(self, case: unittest.TestCase, **files):
        folder = tempfile.TemporaryDirectory()
        case.addCleanup(folder.cleanup)
        self.root = folder.name
        self.write(**{"proc/meminfo": "MemTotal: 16777216 kB\nMemAvailable: 8388608 kB\nSwapFree: 0 kB\n",
                      "proc/pressure/memory": self.psi(0), "proc/pressure/cpu": self.psi(0), "proc/pressure/io": self.psi(0),
                      "sys/class/power_supply/AC/type": "Mains", "sys/class/power_supply/AC/online": "1",
                      "sys/class/power_supply/BAT0/type": "Battery", "sys/class/power_supply/BAT0/status": "Full", **files})

    @staticmethod
    def psi(avg10) -> str:
        return "".join(f"{kind} avg10={avg10} avg60=0 avg300=0 total=1000\n" for kind in ("some", "full"))

    def write(self, **files) -> None:
        for name, text in files.items():
            path = os.path.join(self.root, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".new", "w", encoding="utf-8") as f:
                f.write(text + ("" if text.endswith("\n") else "\n"))
            os.replace(path + ".new", path)

    @property
    def tree(self) -> manifest.Tree:
        return manifest.Tree(self.root)


UNAME = types.SimpleNamespace(release="7.0-test", version="#1 SMP", machine="x86_64")


class Manifest(unittest.TestCase):
    def collect(self, machine, names=()):
        return manifest.collect(machine.root, uname=UNAME, names=list(names))

    def test_missing_is_unavailable_and_never_zero(self):
        c = self.collect(FakeMachine(self))["config"]
        self.assertEqual(c["memory"]["vm"]["dirty_bytes"], {"unavailable": "not present"})
        self.assertEqual(c["scheduler"]["sched_ext_state"], {"unavailable": "not present"})
        self.assertEqual(c["gpu"], {"unavailable": "no display controller"})
        self.assertEqual(c["cpu"]["policies"], {"unavailable": "no cpufreq policies"})

    def test_hash_ignores_state_and_follows_configuration(self):
        m = FakeMachine(self, **{"proc/sys/vm/dirty_bytes": "1000", "sys/class/power_supply/BAT0/capacity": "80"})
        first = self.collect(m)["config_hash"]
        m.write(**{"sys/class/power_supply/BAT0/capacity": "20", "proc/loadavg": "9 9 9 1/1 1", "proc/pressure/cpu": m.psi(70)})
        self.assertEqual(self.collect(m)["config_hash"], first)
        m.write(**{"proc/sys/vm/dirty_bytes": "2000"})
        self.assertNotEqual(self.collect(m)["config_hash"], first)

    def test_core_types_keep_their_own_policy(self):
        files = {"sys/devices/cpu_core/cpus": "0-1", "sys/devices/cpu_atom/cpus": "2"}
        for cpu, epp in enumerate(("performance", "performance", "power")):
            at = f"sys/devices/system/cpu/cpufreq/policy{cpu}"
            files |= {f"{at}/affected_cpus": str(cpu), f"{at}/energy_performance_preference": epp}
        rows = self.collect(FakeMachine(self, **files))["config"]["cpu"]["policies"]
        self.assertEqual([(r["core_type"], r["cpus"], r["energy_performance_preference"]) for r in rows],
                         [("performance", [0, 1], "performance"), ("efficiency", [2], "power")])

    def test_gpu_is_read_from_runtime_records_only(self):
        at = "sys/bus/pci/devices/0000:01:00.0"
        m = FakeMachine(self, **{f"{at}/class": "0x030000", f"{at}/vendor": "0x10de", f"{at}/power/runtime_status": "suspended",
                                 f"{at}/config": "x", f"{at}/current_link_speed": "x", f"{at}/hwmon/hwmon0/temp1_input": "1"})
        opened = []
        real = manifest.Tree.text
        manifest.Tree.text = lambda tree, rel: (opened.append(rel), real(tree, rel))[1]
        self.addCleanup(setattr, manifest.Tree, "text", real)
        found = self.collect(m)
        self.assertEqual(found["state"]["gpu_runtime"]["0000:01:00.0"]["runtime_status"], "suspended")
        used = {rel.removeprefix(at + "/") for rel in opened if rel.startswith(at)}
        self.assertLessEqual(used, {"class", "vendor", "device", "boot_vga", "power/control", "power/runtime_status",
                                    "power/runtime_suspended_time", "power/runtime_active_time"})

    def test_nothing_identifying_gets_out(self):
        m = FakeMachine(self, **{
            "proc/cmdline": "root=UUID=1234-abcd luks.name=secret preempt=full systemd.hostname=mybox",
            "proc/swaps": "Filename Type Size Used Priority\n/home/someone/my swap file 1024 0 -2\n",
            "sys/class/power_supply/BAT0/serial_number": "SN12345"})
        text = json.dumps(self.collect(m, ["someone", "mybox"]))
        for secret in ("1234-abcd", "secret", "someone", "mybox", "SN12345"):
            self.assertNotIn(secret, text)
        self.assertIn('"preempt": "full"', text)
        m.write(**{"sys/class/dmi/id/product_name": "Laptop 00:11:22:33:44:55"})
        with self.assertRaisesRegex(ValueError, "MAC address"):
            self.collect(m)
        m.write(**{"sys/firmware/acpi/platform_profile": "mybox", "sys/class/dmi/id/product_name": "Laptop"})
        with self.assertRaisesRegex(ValueError, "host name"):
            self.collect(m, ["mybox"])

    def test_power_source(self):
        m = FakeMachine(self)
        self.assertEqual(manifest.power_source(m.tree), "ac")
        m.write(**{"sys/class/power_supply/BAT0/status": "Discharging"})
        self.assertEqual(manifest.power_source(m.tree), "ac-discharging")
        m.write(**{"sys/class/power_supply/AC/online": "0"})
        self.assertEqual(manifest.power_source(m.tree), "battery")
        m.write(**{"sys/class/power_supply/hidpp/type": "Battery", "sys/class/power_supply/hidpp/scope": "Device",
                   "sys/class/power_supply/hidpp/energy_now": "5", "sys/class/power_supply/BAT0/energy_now": "70"})
        self.assertEqual(manifest.battery_energy_uwh(m.tree), 70)


ADAPTER = ('import json,time;t=time.monotonic_ns();'
           'print(json.dumps(dict(metric="launch_warm",unit="ms",status="ok",source="t",clock_id="CLOCK_MONOTONIC",'
           'values=[5],t_ns=[t],lost=0)))')


class Running(unittest.TestCase):
    def session(self, machine, code=ADAPTER, **more):
        raw = {"experiment": "e", "scenario": "s", "primary": fx.LAUNCH, "pairs": 2, "settle_s": 0, "seed": 1, "timeout_s": 60,
               "warmups": 0, "workload": {"argv": [sys.executable, "-I", "-c", code]}, "arms": {"A": {}, "B": {}}, **more}
        out = os.path.join(machine.root, "out")
        work = runner.Runner(runner.load_spec(raw), out, tree=machine.tree,
                             collect=lambda: manifest.collect(machine.root, uname=UNAME, names=[]))
        try:
            work.run()
            error = None
        except runner.Abort as exc:
            error = str(exc)
        return schema.load_session(os.path.join(out, "session.jsonl")), error

    def test_schedule_is_balanced_and_seeded(self):
        orders = runner.make_schedule(40, 9)
        self.assertEqual(orders, runner.make_schedule(40, 9))
        self.assertNotEqual(orders, runner.make_schedule(40, 10))
        self.assertTrue(all(set(orders[i:i + 2]) == {"AB", "BA"} for i in range(0, 40, 2)))
        self.assertEqual({tuple(orders[i:i + 2]) for i in range(0, 40, 2)}, {("AB", "BA"), ("BA", "AB")})

    def test_a_session_reads_back_clean(self):
        s, error = self.session(FakeMachine(self), warmups=1)
        self.assertIsNone(error)
        self.assertEqual((s.problems, len(s.attempts), len(s.samples), s.header["seed"]), ([], 8, 8, 1))
        self.assertEqual({e["metric"] for e in s.counters},
                         {"psi_cpu_some", "psi_io_some", "psi_memory_some", "psi_memory_full"})

    def test_package_energy_survives_one_wrap_and_refuses_what_it_cannot_know(self):
        used = runner.package_energy_used
        span = 65_532_610_987
        self.assertEqual(used({"p0": (100, span), "p1": (5, span)}, {"p0": (400, span), "p1": (6, span)}, 60), 301)
        self.assertEqual(used({"p0": (span - 10, span)}, {"p0": (30, span)}, 60), 40)
        self.assertIsNone(used({"p0": (0, span)}, {"p0": (30, span)}, 200))
        self.assertIsNone(used({}, {}, 60))
        self.assertIsNone(used({"p0": (0, span)}, {}, 60))

    def test_package_energy_is_read_once_per_package(self):
        zone = {"name": "package-0", "energy_uj": "50", "max_energy_range_uj": "65532610987"}
        files = {f"sys/class/powercap/{z}/{k}": v for z in ("intel-rapl:0", "intel-rapl-mmio:0") for k, v in zone.items()}
        files["sys/class/powercap/intel-rapl:0:0/name"] = "core"
        m = FakeMachine(self, **files)
        paths = [os.path.join(m.root, f"sys/class/powercap/{z}/energy_uj") for z in ("intel-rapl:0", "intel-rapl-mmio:0")]
        s, error = self.session(m, ADAPTER + f"\nfor p in {paths!r}:\n f=open(p,'r+');n=int(f.read());f.seek(0);f.write(str(n+7));f.close()")
        self.assertIsNone(error)
        found = [e for e in s.counters if e["metric"] == "package_energy"]
        self.assertEqual(([(e["start"], e["end"], e["unit"]) for e in found], s.problems), ([(0, 7, "uJ")] * 4, []))
        os.unlink(paths[0])
        self.assertEqual(manifest.package_energy(m.tree), {})

    def test_setup_and_teardown_wrap_each_arm(self):
        m = FakeMachine(self)
        log = os.path.join(m.root, "order")
        step = ["sh", "-c", f'printf %s "$0$PERF_BENCH_ARM " >> {log}']
        self.session(m, arms={"A": {}, "B": {"setup": [*step, "on"], "teardown": [*step, "off"]}})
        with open(log, encoding="utf-8") as f:
            self.assertEqual(f.read(), "onB offB onB offB ")

    def test_failures_are_counted_with_a_reason(self):
        for code, status, why in (("raise SystemExit(4)", "failed", "exit status 4"), ("print('hi')", "failed", "not JSON"),
                                  ("pass", "failed", "reported no launch_warm"),
                                  (ADAPTER.replace('"ms"', '"us"'), "failed", "expected 'ms'"),
                                  ("import time;time.sleep(60)", "timeout", "still running after 0.5 s")):
            s, error = self.session(FakeMachine(self), code, pairs=1, timeout_s=0.5 if status == "timeout" else 60)
            self.assertIsNone(error)
            self.assertEqual((s.end["attempts"], s.end["failures"], s.problems), (2, 2, []))
            for result in s.results.values():
                self.assertEqual(result["status"], status)
                self.assertIn(why, result["reason"])

    def test_abort_before_and_during_a_run(self):
        cases = (({"proc/pressure/memory": FakeMachine.psi(50)}, "memory pressure"),
                 ({"proc/meminfo": "MemAvailable: 1024 kB"}, "1 MiB available"),
                 ({"sys/class/power_supply/AC/online": "0"}, "power source is"),
                 ({"sys/class/power_supply/BAT0/status": "Discharging"}, "ac-discharging"))
        for files, why in cases:
            s, error = self.session(FakeMachine(self, **files))
            self.assertIn(why, error)
            self.assertEqual((s.end["status"], len(s.attempts)), ("aborted", 0))
            # The same change made by the workload itself, while it is running.
            m = FakeMachine(self)
            name, text = next(iter(files.items()))
            code = (f"import os,time;p={os.path.join(m.root, name)!r};open(p+'.n','w').write({text!r}+chr(10));"
                    "os.replace(p+'.n',p);time.sleep(60)")
            start = time.monotonic()
            s, error = self.session(m, code)
            self.assertLess(time.monotonic() - start, 30)
            self.assertIn(why, error)
            self.assertEqual([r["status"] for r in s.results.values()], ["aborted"])
            self.assertEqual(analyse.analyse([s])["verdict"], "invalid")

    def test_guard_that_cannot_read_does_not_pass(self):
        m = FakeMachine(self)
        os.unlink(os.path.join(m.root, "proc/pressure/memory"))
        self.assertIn("cannot read memory pressure", self.session(m)[1])

    def test_a_failed_teardown_stops_the_session(self):
        s, error = self.session(FakeMachine(self), arms={"A": {"setup": ["true"], "teardown": ["false"]}, "B": {}})
        self.assertIn("arm A teardown: exit status 1", error)
        self.assertEqual(s.end["status"], "aborted")

    def test_specs_that_would_mislead_are_refused(self):
        good = {"experiment": "e", "scenario": "s", "primary": fx.LAUNCH, "workload": {"name": "launch"}, "arms": {"A": {}, "B": {}}}
        runner.load_spec(good)
        for change, why in (({"primary": {**fx.LAUNCH, "direction": "higher"}}, "lower is better"),
                            ({"primary": {**fx.LAUNCH, "unit": "s"}}, "is in ms"), ({"pair": 3}, "unknown keys"),
                            ({"arms": {"A": {}}}, "exactly A and B"), ({"guards": {"ac": True}}, "guards may set"),
                            ({"arms": {"A": {}, "B": {"setup": ["x"]}}}, "no teardown")):
            with self.assertRaisesRegex(runner.SpecError, why):
                runner.load_spec({**good, **change})


class Adapters(unittest.TestCase):
    """The parts of the adapters that need no particular machine."""

    def test_cyclictest_output(self):
        text = "Max CPUs = 4\n       0:       0:      37\n       1:       0:     851\nT: 0 (1) P: 0 I:1000 C: 2 Min: 1\n"
        self.assertEqual(workloads.parse_cyclictest(text, 4), ([37.0, 851.0], 2))

    def test_compile_source_is_fixed(self):
        text = workloads.compile_source(3, 5)
        self.assertEqual(text, workloads.compile_source(3, 5))
        self.assertNotEqual(text, workloads.compile_source(4, 5))
        self.assertEqual(schema.digest(text)[:16], "9efbf16ade3787f8")

    def test_memory_step_refuses_outside_its_scope(self):
        with self.assertRaisesRegex(workloads.Unavailable, "refusing to allocate"):
            next(workloads.memory_step(64, 1, 1, 1, 1))

    def test_replay_command(self):
        done = subprocess.run([sys.executable, "-I", TOOL, "replay"], capture_output=True, text=True, check=False)
        self.assertEqual((done.returncode, done.stdout.count("PASS"), done.stderr), (0, 15, ""))

    def test_games_become_a_paired_session(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = {"host": "hw-x", "schedule": ["AB", "BA"], "runs": []}
            for pair, arm in ((1, "A"), (1, "B"), (2, "B"), (2, "A")):
                ms = 10 if arm == "A" else 8
                name = f"{pair}{arm}.csv"
                with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                    f.write("fps,frametime,elapsed\n" + "".join(f"{1000 / ms},{ms},{i * ms * 10**6}\n" for i in range(1200)))
                plan["runs"].append({"pair": pair, "arm": arm, "csv": name})
            spec = {"experiment": "g", "scenario": "game", "workload": {"name": "mangohud"}, "arms": {"A": {}, "B": {}}, "pairs": 2,
                    "primary": {"metric": "frame_time", "unit": "fps", "reducer": "fps", "direction": "higher"}}
            for name, content in (("spec", spec), ("plan", plan)):
                with open(os.path.join(folder, f"{name}.json"), "w", encoding="utf-8") as f:
                    json.dump(content, f)
            subprocess.run([sys.executable, "-I", TOOL, "session-from-mangohud", f"{folder}/spec.json", f"{folder}/plan.json",
                            "--out", folder], check=True, capture_output=True)
            r = analyse.analyse([schema.load_session(os.path.join(folder, "session.jsonl"))])
        self.assertEqual((r["problems"], r["medians"], r["change"]["mean"]), ([], {"A": 100, "B": 125}, 25))
        self.assertIn("needs 5", r["reason"])


if __name__ == "__main__":
    unittest.main()
