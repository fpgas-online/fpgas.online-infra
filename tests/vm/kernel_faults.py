"""A kernel panic or oops on the virtual Pi's serial console, seen while the VM test waits for the Pi.

A wait for ssh or for a new boot id cannot tell a slow boot from a kernel that has died: issue 499's panic in
ic_bootp_recv showed only as "did not come back with a new boot id within 1200 s". A `KernelFaults` made when a
wait starts reads the serial log's bytes added since then (the log has bytes that are not UTF-8: grep -a), and
finds a line the kernel itself prints when it faults, after its own timestamp. The caller stops waiting at once
and fails with the fault's lines; nothing here retries, resets or hides anything.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# The kernel's own fixed strings, each straight after a printk timestamp that starts a line, so that a program's
# output on the console cannot match: panic(), and arm64's die() ("Internal error: Oops", which a fatal BUG() also
# prints as "Internal error: Oops - BUG") and fault path. A bare "BUG: " is left out: the kernel goes on after
# some of those (sleeping in atomic context), and only a panic or an oops is a fault here.
_LINE = rb"(?m)^\r?(?:<\d>)?\[\s*\d+\.\d+\] "
FAULT = re.compile(_LINE + rb"(?:Kernel panic - not syncing|Internal error: Oops|Unable to handle kernel )")
PANIC = re.compile(_LINE + rb"Kernel panic - not syncing")
VERSION = re.compile(rb"Linux version \S+")
# The most lines of a fault that are printed, from its first line through the panic line. A longer fault keeps
# its head and its panic line, with one line saying how many were left out between them.
MAX_FAULT_LINES = 40
# How long the rest of a fault is given to reach the log once its first line is seen: a whole oops and panic are
# a couple of KiB at the console's baud rate.
SETTLE_SECONDS = 5


@dataclass
class Fault:
    lines: list[str]  # from the first fault line, at most MAX_FAULT_LINES, decoded for printing only
    kernel: str | None  # the last "Linux version" line before the fault, since the wait began: the boot it is in

    def describe(self, label: str, context: str, seconds: float) -> list[str]:
        """What the test prints: an ERROR line, the fault's lines, the boot's kernel and a GitHub annotation."""
        out = [f"ERROR: {label}: the Pi's kernel faulted {context}, {seconds:.0f} s after the wait began:"]
        out += [f"  {line}" for line in self.lines]
        out.append(f"  kernel: {self.kernel}" if self.kernel else
                   "  kernel: no \"Linux version\" line since the wait began")
        first = re.sub(r"^\[\s*\d+\.\d+\] ", "", self.lines[0])
        panic = next((re.sub(r"^\[\s*\d+\.\d+\] ", "", x) for x in self.lines if "Kernel panic - not syncing" in x),
                     None)
        message = f"{label}: {first}" + (f" / {panic}" if panic and panic != first else "")
        message = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")  # workflow-command escaping
        out.append(f"::error title=Pi kernel fault::{message}")
        return out


class KernelFaults:
    """The serial log's bytes from now on, searched for a kernel fault."""

    def __init__(self, log: Path, sleep: Callable[[float], None] | None = None):
        self.log = log
        self.start = log.stat().st_size if log.exists() else 0
        self.sleep = sleep or (lambda seconds: time.sleep(seconds))

    def _since_start(self) -> bytes:
        if not self.log.exists():
            return b""
        size = self.log.stat().st_size
        if size < self.start:
            raise RuntimeError(f"{self.log} shrank to {size} bytes, below the {self.start} where the wait began: "
                               "it can no longer be read for a kernel fault")
        with self.log.open("rb") as f:
            f.seek(self.start)
            return f.read()

    def check(self) -> Fault | None:
        """The fault written since this object was made, or None. On a fault, waits SETTLE_SECONDS for the rest
        of it to reach the log before reading it again."""
        if not FAULT.search(self._since_start()):
            return None
        self.sleep(SETTLE_SECONDS)
        lines = [line.strip(b"\r") for line in self._since_start().split(b"\n")]
        first = next(i for i, line in enumerate(lines) if FAULT.search(line))
        panic = next((i for i in range(first, len(lines)) if PANIC.search(lines[i])), None)
        end = panic + 1 if panic is not None else min(len(lines), first + MAX_FAULT_LINES)
        block = lines[first:end]
        if len(block) > MAX_FAULT_LINES:  # only with a panic line: keep the head and the panic line
            left_out = len(block) - (MAX_FAULT_LINES - 1)
            block = block[:MAX_FAULT_LINES - 2] + [b"... %d lines left out ..." % left_out, block[-1]]
        kernel = next((m.group(0) for line in reversed(lines[:first]) for m in [VERSION.search(line)] if m), None)
        return Fault([line.decode(errors="replace") for line in block],
                     kernel.decode(errors="replace") if kernel else None)
