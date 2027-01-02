"""Read-only description of the machine a measurement ran on.

`config` is what should be the same whenever two results are compared; `config_hash` is its
digest. `state` is what moves on its own (temperature, pressure, charge) and is not hashed.

Rules this file keeps:
  - It only reads files in /proc, /sys and /etc. It starts no program.
  - It does not wake a sleeping GPU. For a GPU it reads its PCI ids, its bound driver and the
    kernel's own runtime power records. It leaves PCI config space, link speed, hwmon, busy
    counters and nvidia-smi alone, because reading those can resume the device.
  - A path that is missing or unreadable becomes {"unavailable": why}. Never zero.
  - No serial numbers, host or user names, addresses or command lines. Boot parameters are
    reported only if they are in BOOT_PARAMS. `assert_sanitised` checks the finished text.
"""

from __future__ import annotations

import errno
import gzip
import json
import os
import platform
import pwd
import re
import socket

from schema import digest

MANIFEST_SCHEMA = 1

BOOT_PARAMS = ("amd_pstate", "intel_pstate", "intel_idle.max_cstate", "isolcpus", "mitigations", "nohz_full",
               "nvidia-drm.modeset", "pcie_aspm", "preempt", "processor.max_cstate", "rcu_nocbs",
               "rcutree.enable_rcu_lazy",
               "split_lock_detect", "threadirqs", "transparent_hugepage", "zswap.compressor", "zswap.enabled",
               "zswap.max_pool_percent")
KERNEL_CONFIG = ("CONFIG_HZ", "CONFIG_PREEMPT", "CONFIG_PREEMPT_LAZY", "CONFIG_PREEMPT_VOLUNTARY",
                 "CONFIG_PREEMPT_DYNAMIC", "CONFIG_PREEMPT_RT", "CONFIG_SCHED_BORE", "CONFIG_SCHED_CLASS_EXT",
                 "CONFIG_LTO_NONE", "CONFIG_NO_HZ_FULL")
VM_LIMITS = ("dirty_background_bytes", "dirty_background_ratio", "dirty_bytes", "dirty_ratio",
             "dirty_expire_centisecs", "dirty_writeback_centisecs", "page-cluster", "swappiness",
             "vfs_cache_pressure", "watermark_scale_factor")
MAC = re.compile(r"\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b", re.IGNORECASE)


def unavailable(why: str) -> dict:
    return {"unavailable": why}


def is_unavailable(value) -> bool:
    return isinstance(value, dict) and set(value) == {"unavailable"}


class Tree:
    """Reads below a root, so a test can hand in a fake /proc and /sys."""

    def __init__(self, root: str = "/"):
        self.root = root

    def path(self, rel: str) -> str:
        return os.path.join(self.root, rel)

    def text(self, rel: str):
        try:
            with open(self.path(rel), encoding="utf-8", errors="replace") as f:
                return f.read().strip()
        except FileNotFoundError:
            return unavailable("not present")
        except PermissionError:
            return unavailable("permission denied")
        except OSError as exc:
            return unavailable(f"read failed: {errno.errorcode.get(exc.errno, 'unknown')}")

    def number(self, rel: str):
        value = self.text(rel)
        if is_unavailable(value):
            return value
        try:
            return int(value)
        except ValueError:
            return unavailable("not a number")

    def chosen(self, rel: str):
        """The bracketed word of a file such as `none [bfq] kyber`; the text when there is none."""
        value = self.text(rel)
        if is_unavailable(value):
            return value
        found = re.search(r"\[([^\]]+)\]", value)
        return found.group(1) if found else value

    def names(self, rel: str) -> list[str]:
        try:
            return sorted(os.listdir(self.path(rel)))
        except OSError:
            return []

    def link_name(self, rel: str):
        try:
            return os.path.basename(os.readlink(self.path(rel)))
        except OSError:
            return unavailable("not present")


def cpu_list(text: str) -> list[int]:
    cpus = []
    for part in text.replace(",", " ").split():
        first, _, last = part.partition("-")
        cpus.extend(range(int(first), int(last or first) + 1))
    return cpus


def _kernel(t: Tree, uname) -> dict:
    boot = {}
    line = t.text("proc/cmdline")
    if is_unavailable(line):
        boot = line
    else:
        for word in line.split():
            key, _, value = word.partition("=")
            if key in BOOT_PARAMS:
                boot[key] = value or True
    build = {}
    try:
        with gzip.open(t.path("proc/config.gz"), "rt", encoding="utf-8") as f:
            for row in f:
                key, _, value = row.strip().partition("=")
                if key in KERNEL_CONFIG:
                    build[key] = value
    except (OSError, EOFError):
        build = unavailable("no readable /proc/config.gz")
    return {"release": uname.release, "build": uname.version, "machine": uname.machine,
            "boot_params": boot, "build_config": build}


def _scheduler(t: Tree) -> dict:
    # debugfs is root only; the boot parameter and the build config above are the fallback evidence.
    return {"preempt_mode": t.chosen("sys/kernel/debug/sched/preempt"),
            "bore": t.number("proc/sys/kernel/sched_bore"),
            "autogroup": t.number("proc/sys/kernel/sched_autogroup_enabled"),
            "sched_ext_state": t.text("sys/kernel/sched_ext/state"),
            "sched_ext_ops": t.text("sys/kernel/sched_ext/root/ops")}


def _core_types(t: Tree) -> dict[int, str]:
    types = {}
    for pmu, name in (("cpu_core", "performance"), ("cpu_atom", "efficiency"), ("cpu_lowpower", "low-power")):
        text = t.text(f"sys/devices/{pmu}/cpus")
        if not is_unavailable(text):
            types.update(dict.fromkeys(cpu_list(text), name))
    return types


def _cpu(t: Tree) -> dict:
    info = t.text("proc/cpuinfo")
    model = unavailable("no model name") if not is_unavailable(info) else info
    if not is_unavailable(info):
        found = re.search(r"^model name\s*:\s*(.+)$", info, re.MULTILINE)
        model = found.group(1) if found else model
    base = "sys/devices/system/cpu"
    types = _core_types(t)
    groups: dict[str, dict] = {}
    for policy in t.names(f"{base}/cpufreq"):
        if not re.fullmatch(r"policy\d+", policy):
            continue
        at = f"{base}/cpufreq/{policy}"
        cpus = t.text(f"{at}/affected_cpus")
        members = [] if is_unavailable(cpus) else cpu_list(cpus)
        kinds = sorted({types.get(c, "uniform" if not types else "unknown") for c in members}) or ["unknown"]
        settings = {name: t.text(f"{at}/{name}") for name in
                    ("scaling_driver", "scaling_governor", "energy_performance_preference")}
        settings |= {name: t.number(f"{at}/{name}") for name in
                     ("scaling_min_freq", "scaling_max_freq", "cpuinfo_max_freq", "boost")}
        # One row per distinct setting: a hybrid CPU keeps its core types apart, twenty equal
        # policies stay one line, and one policy that disagrees gets a row of its own.
        row = groups.setdefault(digest([kinds, settings]), {"core_type": "+".join(kinds), "cpus": [], **settings})
        row["cpus"] = sorted(row["cpus"] + members)
    return {"model": model, "online": t.text(f"{base}/online"), "smt": t.text(f"{base}/smt/control"),
            "policies": sorted(groups.values(), key=lambda g: g["cpus"]) or unavailable("no cpufreq policies"),
            "intel_pstate": t.text(f"{base}/intel_pstate/status"),
            "intel_no_turbo": t.number(f"{base}/intel_pstate/no_turbo"),
            "amd_pstate": t.text(f"{base}/amd_pstate/status"),
            "boost": t.number(f"{base}/cpufreq/boost"),
            "idle_driver": t.text(f"{base}/cpuidle/current_driver"),
            "idle_governor": t.text(f"{base}/cpuidle/current_governor"),
            "power_limits": _power_limits(t),
            "platform_profile": t.text("sys/firmware/acpi/platform_profile"),
            "nmi_watchdog": t.number("proc/sys/kernel/nmi_watchdog"),
            "rcu_lazy": t.text("sys/module/rcutree/parameters/enable_rcu_lazy"),
            "aspm_policy": t.chosen("sys/module/pcie_aspm/parameters/policy")}


def _power_limits(t: Tree):
    """The RAPL package limits in force. MSR and MMIO copies are separate zones; the lower one binds."""
    out = {}
    for zone in t.names("sys/class/powercap"):
        at = f"sys/class/powercap/{zone}"
        name = t.text(f"{at}/name")
        if is_unavailable(name) or not name.startswith("package-"):
            continue
        rows = {"enabled": t.number(f"{at}/enabled")}
        for file in t.names(at):
            found = re.fullmatch(r"constraint_(\d+)_name", file)
            if found:
                rows[f"{t.text(f'{at}/{file}')}_uw"] = t.number(f"{at}/constraint_{found[1]}_power_limit_uw")
        out[zone] = rows
    return out or unavailable("no RAPL package zone")


def package_energy(t: Tree) -> dict[str, tuple[int, int]]:
    """Each processor package's RAPL energy counter and its range in uJ. Empty when one cannot be read: root only.

    Only the intel-rapl zones (AMD's too): intel-rapl-mmio counts the same package a second time.
    """
    found = {}
    for zone in t.names("sys/class/powercap"):
        at = f"sys/class/powercap/{zone}"
        name = t.text(f"{at}/name")
        if not zone.startswith("intel-rapl:") or is_unavailable(name) or not name.startswith("package-"):
            continue
        used, span = t.number(f"{at}/energy_uj"), t.number(f"{at}/max_energy_range_uj")
        if is_unavailable(used) or is_unavailable(span):
            return {}
        found[zone] = (used, span)
    return found


def _meminfo(t: Tree) -> dict[str, int]:
    text = t.text("proc/meminfo")
    if is_unavailable(text):
        return {}
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+):\s+(\d+)", text, re.MULTILINE)}


def _swaps(t: Tree):
    text = t.text("proc/swaps")
    if is_unavailable(text):
        return text
    rows = []
    for line in text.splitlines()[1:]:
        # A swap file's path can hold a user name, so only zram devices are named.
        path, kind, size, _used, priority = line.rsplit(None, 4)
        rows.append({"backing": "zram" if path.startswith("/dev/zram") else kind,
                     "size_kib": int(size), "priority": int(priority)})
    return rows


def _memory(t: Tree) -> dict:
    total = _meminfo(t).get("MemTotal")
    zram = [{"device": d, "size_bytes": t.number(f"sys/block/{d}/disksize"),
             "algorithm": t.chosen(f"sys/block/{d}/comp_algorithm")}
            for d in t.names("sys/block") if d.startswith("zram")]
    zswap = {n: t.text(f"sys/module/zswap/parameters/{n}")
             for n in ("enabled", "compressor", "max_pool_percent", "shrinker_enabled")}
    thp = "sys/kernel/mm/transparent_hugepage"
    return {"total_gib": round(total / 1048576, 1) if total else unavailable("no MemTotal"),
            "swaps": _swaps(t), "zram": zram or unavailable("no zram device"), "zswap": zswap,
            "vm": {n: t.number(f"proc/sys/vm/{n}") for n in VM_LIMITS},
            "thp": t.chosen(f"{thp}/enabled"), "thp_defrag": t.chosen(f"{thp}/defrag"),
            "mglru": t.text("sys/kernel/mm/lru_gen/enabled")}


def _storage(t: Tree) -> dict:
    disks = {}
    for name in t.names("sys/block"):
        if re.match(r"loop|zram|ram|dm-|md|sr|nbd", name):
            continue
        at = f"sys/block/{name}/queue"
        disks[name] = {"scheduler": t.chosen(f"{at}/scheduler"), "rotational": t.number(f"{at}/rotational"),
                       "read_ahead_kb": t.number(f"{at}/read_ahead_kb"),
                       "nr_requests": t.number(f"{at}/nr_requests"), "wbt_lat_usec": t.number(f"{at}/wbt_lat_usec")}
    mounts = {}
    text = t.text("proc/self/mounts")
    if not is_unavailable(text):
        for line in text.splitlines():
            _dev, where, kind, options = line.split()[:4]
            if where in ("/", "/home", "/nix", "/nix/store", "/var", "/var/home"):
                mounts[where] = {"type": kind, "options": sorted(
                    o for o in options.split(",") if re.match(r"compress|discard|ssd|noatime|relatime|nodatacow", o))}
    return {"disks": disks or unavailable("no disks"), "mounts": mounts or unavailable("no mounts")}


def _gpus(t: Tree) -> list[str]:
    found = []
    for address in t.names("sys/bus/pci/devices"):
        kind = t.text(f"sys/bus/pci/devices/{address}/class")
        if isinstance(kind, str) and kind.startswith("0x03"):
            found.append(address)
    return found


def _gpu_config(t: Tree) -> dict:
    out = {}
    for address in _gpus(t):
        at = f"sys/bus/pci/devices/{address}"
        out[address] = {"vendor": t.text(f"{at}/vendor"), "device": t.text(f"{at}/device"),
                        "driver": t.link_name(f"{at}/driver"), "boot_vga": t.number(f"{at}/boot_vga"),
                        "runtime_control": t.text(f"{at}/power/control")}
    return out or unavailable("no display controller")


def _gpu_state(t: Tree) -> dict:
    return {address: {"runtime_status": t.text(f"sys/bus/pci/devices/{address}/power/runtime_status"),
                      "suspended_ms": t.number(f"sys/bus/pci/devices/{address}/power/runtime_suspended_time"),
                      "active_ms": t.number(f"sys/bus/pci/devices/{address}/power/runtime_active_time")}
            for address in _gpus(t)}


def _displays(t: Tree) -> dict:
    out = {}
    for name in t.names("sys/class/drm"):
        found = re.fullmatch(r"(card\d+)-(.+)", name)
        if not found:
            continue
        status = t.text(f"sys/class/drm/{name}/status")  # the kernel's cached answer; no probe
        if status == "disconnected":
            continue
        modes = t.text(f"sys/class/drm/{name}/modes")
        # Card numbers can swap between boots, so a connector is filed under its GPU's address.
        gpu = t.link_name(f"sys/class/drm/{found[1]}/device")
        key = f"{found[1] if is_unavailable(gpu) else gpu}/{found[2]}"
        out[key] = {"status": status, "enabled": t.text(f"sys/class/drm/{name}/enabled"),
                    "preferred_mode": modes.split("\n")[0] or unavailable("no modes")
                    if not is_unavailable(modes) else modes}
    return {"connectors": out or unavailable("no connected display"),
            "refresh_vrr_scale": unavailable("only the compositor knows; not read here")}


def _supplies(t: Tree) -> tuple[list[str], list[str]]:
    """(external supplies, system batteries). A mouse's battery has scope Device and is skipped."""
    mains, batteries = [], []
    for name in t.names("sys/class/power_supply"):
        at = f"sys/class/power_supply/{name}"
        if t.text(f"{at}/scope") == "Device":
            continue
        kind = t.text(f"{at}/type")
        if kind == "Battery":
            batteries.append(name)
        elif kind in ("Mains", "USB", "USB_PD", "USB_C"):
            mains.append(name)
    return mains, batteries


def power_source(t: Tree) -> str:
    """ac, ac-discharging (the adapter cannot keep up), battery, mains-only or unknown."""
    mains, batteries = _supplies(t)
    states = [t.text(f"sys/class/power_supply/{b}/status") for b in batteries]
    online = [t.text(f"sys/class/power_supply/{m}/online") for m in mains]
    if "1" in online:
        return "ac-discharging" if "Discharging" in states else "ac"
    if not batteries:
        return "unknown" if mains else "mains-only"
    return "battery" if "Discharging" in states else "unknown"


def battery_energy_uwh(t: Tree):
    """Energy left over all system batteries, or why it cannot be read."""
    _, batteries = _supplies(t)
    if not batteries:
        return unavailable("no battery")
    total = 0
    for name in batteries:
        value = t.number(f"sys/class/power_supply/{name}/energy_now")
        if is_unavailable(value):
            if not is_unavailable(t.number(f"sys/class/power_supply/{name}/charge_now")):
                return unavailable("the battery reports charge, not energy; that needs voltage integration")
            return value
        total += value
    return total


def _power(t: Tree) -> tuple[dict, dict]:
    _, batteries = _supplies(t)
    source = power_source(t)
    config = {"source": "ac" if source == "ac-discharging" else source, "batteries": {}}
    state = {"source": source, "batteries": {}}
    for name in batteries:
        at = f"sys/class/power_supply/{name}"
        config["batteries"][name] = {n: t.number(f"{at}/{n}") for n in
                                     ("charge_control_start_threshold", "charge_control_end_threshold")}
        now = {"status": t.text(f"{at}/status"), "capacity_percent": t.number(f"{at}/capacity"),
               "cycle_count": t.number(f"{at}/cycle_count")}
        full, design = unavailable("not reported"), unavailable("not reported")
        for unit in ("energy", "charge"):
            if not is_unavailable(t.number(f"{at}/{unit}_full")):
                full, design = t.number(f"{at}/{unit}_full"), t.number(f"{at}/{unit}_full_design")
        known = not is_unavailable(full) and not is_unavailable(design) and design > 0
        now["health_percent"] = round(100 * full / design, 1) if known else unavailable("not reported")
        state["batteries"][name] = now
    return config, state


def _store_version(path: str):
    """`0.52.1` from /nix/store/<hash>-hyprland-0.52.1/bin/Hyprland. Nothing is executed."""
    found = re.search(r"/nix/store/[a-z0-9]{32}-[A-Za-z][\w+.]*?(?:-[A-Za-z][\w+.]*)*-(\d[\w.+]*)", path)
    return found.group(1) if found else unavailable("not in a Nix store path; not run to find out")


def _versions(t: Tree) -> dict:
    release = {}
    text = t.text("etc/os-release")
    if not is_unavailable(text):
        for line in text.splitlines():
            key, _, value = line.partition("=")
            if key in ("ID", "VARIANT_ID", "VERSION_ID", "BUILD_ID", "IMAGE_VERSION", "OSTREE_VERSION"):
                release[key] = value.strip("\"'")
    out = {"os": release or unavailable("no os-release"),
           "nvidia_driver": t.text("sys/module/nvidia/version"), "python": platform.python_version()}
    # The system's store name can hold the host name, so only its hash is kept.
    system = t.link_name("run/current-system")
    out["system_generation"] = system if is_unavailable(system) else system.split("-")[0]
    for name in ("Hyprland", "niri", "gamescope", "systemctl", "mangohud"):
        path = t.path(f"run/current-system/sw/bin/{name}")
        out[name] = _store_version(os.path.realpath(path)) if os.path.lexists(path) else unavailable("not installed")
    return out


def pressure(t: Tree, resource: str) -> dict[str, dict[str, float]]:
    """{"some": {"avg10": 1.2, ..., "total": 99}, "full": ...}; empty when PSI is not readable."""
    text = t.text(f"proc/pressure/{resource}")
    if is_unavailable(text):
        return {}
    return {line.split()[0]: {k: float(v) for k, v in (w.split("=") for w in line.split()[1:])}
            for line in text.splitlines() if line.strip()}


def boot_label(t: Tree) -> str:
    """Tells two boots apart without publishing the boot id."""
    boot = t.text("proc/sys/kernel/random/boot_id")
    return "boot-unknown" if is_unavailable(boot) else "boot-" + digest(["perf-bench boot", boot])[:8]


def _state(t: Tree, power: dict) -> dict:
    memory = _meminfo(t)
    load = t.text("proc/loadavg")
    temperature = unavailable("no x86_pkg_temp zone")
    for zone in t.names("sys/class/thermal"):
        if t.text(f"sys/class/thermal/{zone}/type") == "x86_pkg_temp":
            temperature = t.number(f"sys/class/thermal/{zone}/temp")
    return {"boot": boot_label(t), "power": power, "gpu_runtime": _gpu_state(t),
            "loadavg": load if is_unavailable(load) else [float(x) for x in load.split()[:3]],
            "memory_kib": {n: memory.get(n, unavailable("not reported")) for n in
                           ("MemAvailable", "SwapTotal", "SwapFree", "Dirty", "Writeback")},
            "pressure": {r: pressure(t, r) or unavailable("not readable") for r in ("cpu", "io", "memory")},
            "package_millidegrees": temperature}


def assert_sanitised(text: str, t: Tree, names=None) -> None:
    """Refuse to hand out a manifest that holds something identifying, whatever put it there."""
    if MAC.search(text):
        raise ValueError("manifest holds something shaped like a MAC address")
    for rel in ("etc/machine-id", "proc/sys/kernel/random/boot_id"):
        value = t.text(rel)
        if isinstance(value, str) and value and value in text:
            raise ValueError(f"manifest holds the contents of /{rel}")
    if names is None:
        try:
            user = pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            user = ""
        names = [n for n in (user, socket.gethostname()) if n]
    # A machine named after its operating system or its model is not identified by that word.
    public = f"{t.text('etc/os-release')} {t.text('sys/class/dmi/id/product_name')} root localhost".lower()
    for name in names:
        if name.lower() not in public and re.search(rf"\b{re.escape(name)}\b", text, re.IGNORECASE):
            raise ValueError("manifest holds the host name or the user name")


def collect(root: str = "/", host: str | None = None, uname=None, names=None) -> dict:
    t = Tree(root)
    power_config, power_state = _power(t)
    config = {"hardware": t.text("sys/class/dmi/id/product_name"), "kernel": _kernel(t, uname or platform.uname()),
              "scheduler": _scheduler(t), "cpu": _cpu(t), "memory": _memory(t), "storage": _storage(t),
              "gpu": _gpu_config(t), "displays": _displays(t), "power": power_config, "versions": _versions(t)}
    out = {"manifest_schema": MANIFEST_SCHEMA,
           "host": host or "hw-" + digest([config["hardware"], config["cpu"]["model"]])[:8],
           "config_hash": digest([MANIFEST_SCHEMA, config]), "config": config, "state": _state(t, power_state)}
    assert_sanitised(json.dumps(out), t, names)
    return out


def flatten(tree, prefix: str = "") -> dict:
    if isinstance(tree, dict) and not is_unavailable(tree) and tree:
        out = {}
        for key, value in tree.items():
            out |= flatten(value, f"{prefix}{key}." if isinstance(value, dict) else f"{prefix}{key}")
        return out
    return {prefix.rstrip("."): tree}


def config_diff(a: dict, b: dict) -> dict[str, list]:
    """{"memory.vm.dirty_bytes": [value in a, value in b]} for every setting that differs."""
    left, right = flatten(a), flatten(b)
    absent = unavailable("not in this manifest")
    return {k: [left.get(k, absent), right.get(k, absent)] for k in sorted(left.keys() | right.keys())
            if left.get(k, absent) != right.get(k, absent)}
