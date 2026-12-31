"""A kernel panic or oops on the virtual Pi's console ends the VM test's wait at once, with the fault's lines.

The serial text is issue 499's own (run 52831770488 attempt 2, job 163566968605): the clean first boot, and the
third boot's oops and panic in ic_bootp_recv. No VM and no download.
"""

import pytest

from tests.vm import kernel_faults, run_tests

KERNEL = (b"[    0.000000] Linux version 6.12.119+rpt-rpi-v8 (serge@raspberrypi.com) (aarch64-linux-gnu-gcc-12 "
          b"(Debian 12.2.0-14+deb12u1) 12.2.0, GNU ld (GNU Binutils for Debian) 2.40) #1 SMP PREEMPT Debian "
          b"1:6.12.119-1+rpt1 (2026-11-27)\r\n")
CLEAN = KERNEL + b"""[    5.265814] Sending DHCP requests .\r
[    5.281133] , OK\r
[    5.295985] IP-Config: Got DHCP answer from 10.21.0.1, my address is 10.21.1.1\r
"""
FAULT = KERNEL + b"""[    5.241434] bcmgenet fd580000.ethernet eth0: Link is Up - 1Gbps/Full - flow control rx/tx\r
[    5.258838] Sending DHCP requests .,\r
[    5.279771] Unable to handle kernel NULL pointer dereference at virtual address 0000000000000008\r
[    5.305192] Internal error: Oops: 0000000096000005 [#1] PREEMPT SMP\r
[    5.310240] CPU: 0 UID: 0 PID: 103 Comm: modprobe Not tainted 6.12.119+rpt-rpi-v8 #1  Debian 1:6.12.119-1+rpt1\r
[    5.317168] pc : ic_bootp_recv+0x2d0/0x6b0\r
[    5.319968] lr : ic_bootp_recv+0x650/0x6b0\r
[    5.334824] Call trace:\r
[    5.335850]  ic_bootp_recv+0x2d0/0x6b0\r
[    5.337000]  __netif_receive_skb_core.constprop.0+0x710/0x1010\r
[    5.338416]  __netif_receive_skb_list_core+0xf0/0x228\r
[    5.339540]  netif_receive_skb_list_internal+0x1ec/0x2e8\r
[    5.340616]  napi_complete_done+0x6c/0x1b8\r
[    5.341627]  bcmgenet_rx_poll+0x4e4/0x660\r
[    5.342665]  __napi_poll+0x40/0x218\r
[    5.343664]  net_rx_action+0x318/0x378\r
[    5.362702] Kernel panic - not syncing: Oops: Fatal exception in interrupt\r
\xff\xfeU-Boot 2024.04 after the panic\r
"""
FIRST = "[    5.279771] Unable to handle kernel NULL pointer dereference at virtual address 0000000000000008"
PANIC = "[    5.362702] Kernel panic - not syncing: Oops: Fatal exception in interrupt"


def faults_on(log, before=b""):
    log.write_bytes(before)
    return kernel_faults.KernelFaults(log, sleep=lambda s: None)


def test_issue_499s_oops_and_panic_are_found_with_their_boot(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log")
    with (tmp_path / "pi-serial.log").open("ab") as f:
        f.write(FAULT)
    fault = faults.check()
    assert fault.lines[0] == FIRST and fault.lines[-1] == PANIC and len(fault.lines) == 15
    assert fault.kernel == "Linux version 6.12.119+rpt-rpi-v8"
    assert not any("U-Boot" in line for line in fault.lines)  # the block ends at the panic line


def test_a_clean_boot_is_no_fault(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log")
    (tmp_path / "pi-serial.log").write_bytes(CLEAN)
    assert faults.check() is None


def test_a_fault_from_before_the_wait_is_never_read(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log", before=FAULT)
    with (tmp_path / "pi-serial.log").open("ab") as f:
        f.write(CLEAN)
    assert faults.check() is None


def test_the_strings_count_only_after_a_kernel_timestamp(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log")
    (tmp_path / "pi-serial.log").write_bytes(b"pi@pi:~$ echo Kernel panic - not syncing\r\nKernel panic - not syncing\r\n"
                                             b"grep 'BUG: ' log; Internal error: Oops\r\n"
                                             b"pi@pi:~$ echo '[    5.1] Kernel panic - not syncing'\r\n"
                                             b"[    7.000000] BUG: sleeping function called from invalid context\r\n")
    assert faults.check() is None


def test_an_oops_without_a_panic_is_a_fault_and_the_block_is_capped(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log")
    trace = b"".join(b"[    6.%06d]  frame_%d+0x0/0x10\r\n" % (i, i) for i in range(100))
    (tmp_path / "pi-serial.log").write_bytes(KERNEL + b"[    5.990000] Internal error: Oops: 96000005 [#1]\r\n" + trace)
    fault = faults.check()
    assert fault.lines[0] == "[    5.990000] Internal error: Oops: 96000005 [#1]"
    assert len(fault.lines) == kernel_faults.MAX_FAULT_LINES


def test_the_rest_of_a_fault_is_waited_for(tmp_path):
    log = tmp_path / "pi-serial.log"
    head, tail = FAULT.split(b"[    5.305192]")
    log.write_bytes(b"")
    faults = kernel_faults.KernelFaults(log, sleep=lambda s: log.open("ab").write(b"[    5.305192]" + tail))
    with log.open("ab") as f:
        f.write(head)
    assert faults.check().lines[-1] == PANIC


def test_what_is_printed(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log")
    (tmp_path / "pi-serial.log").write_bytes(FAULT)
    out = faults.check().describe("boot of version X", "after the reset (the boot before was B)", 34.2)
    assert out[0] == "ERROR: boot of version X: the Pi's kernel faulted after the reset (the boot before was B), " \
                     "34 s after the wait began:"
    assert out[1] == f"  {FIRST}" and out[15] == f"  {PANIC}"
    assert out[16] == "  kernel: Linux version 6.12.119+rpt-rpi-v8"
    assert out[17] == ("::error title=Pi kernel fault::boot of version X: Unable to handle kernel NULL pointer "
                       "dereference at virtual address 0000000000000008 / Kernel panic - not syncing: Oops: Fatal "
                       "exception in interrupt")


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Monitor:
    def __init__(self):
        self.commands = []

    def command(self, name):
        self.commands.append(name)


class Pi:
    """A virtual Pi that never answers ssh; its console gets `text` at the first ssh try."""

    name = "pi"

    def __init__(self, log, clock, text=b""):
        self.serial_log = log
        self.monitor = Monitor()
        self.clock = clock
        self.text = text
        self.tries = []

    def wait_for_ssh(self, timeout, **ssh):
        self.tries.append(timeout)
        if self.text:
            with self.serial_log.open("ab") as f:
                f.write(self.text)
            self.text = b""
        self.clock.now += timeout
        raise TimeoutError("not up")


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(run_tests.time, "monotonic", c.monotonic)
    monkeypatch.setattr(run_tests.time, "sleep", c.sleep)
    monkeypatch.setattr(kernel_faults.time, "sleep", c.sleep)
    monkeypatch.setattr(run_tests, "dump_pi_serial_logs", lambda pi: None)
    return c


def test_second_boot_stops_at_a_panic_with_one_reset(tmp_path, clock, capsys):
    log = tmp_path / "pi-serial.log"
    log.write_bytes(CLEAN)  # the boot before the reset
    pi = Pi(log, clock, FAULT)
    assert run_tests.second_boot(pi, "old-boot", "10.21.1.1", tmp_path / "key", "proxy", label="boot of version X") \
        is None
    out = capsys.readouterr().out
    assert pi.monitor.commands == ["system_reset"]
    assert pi.tries == [run_tests.SSH_TRY_SECONDS]  # no ssh try after the fault is seen
    assert "the Pi's kernel faulted after the reset (the boot before was old-boot)" in out
    assert f"  {PANIC}" in out and "::error title=Pi kernel fault::boot of version X: " in out
    assert "did not come back" not in out


def test_second_boot_without_a_fault_waits_its_whole_deadline(tmp_path, clock, capsys):
    log = tmp_path / "pi-serial.log"
    log.write_bytes(FAULT)  # a fault before the reset is the old boot's, not this one's
    pi = Pi(log, clock)
    assert run_tests.second_boot(pi, "old-boot", "10.21.1.1", tmp_path / "key", "proxy", timeout=1200) is None
    out = capsys.readouterr().out
    assert pi.monitor.commands == ["system_reset"]
    assert clock.now >= 1200 and all(t == run_tests.SSH_TRY_SECONDS for t in pi.tries)
    assert "the Pi did not come back with a new boot id within 1200 s of the reset" in out
    assert "faulted" not in out


def test_the_first_boots_ssh_wait_stops_at_a_panic(tmp_path, clock, capsys):
    log = tmp_path / "pi-serial.log"
    log.write_bytes(b"")
    faults = kernel_faults.KernelFaults(log)
    pi = Pi(log, clock, FAULT)
    assert run_tests.wait_for_pi_ssh(pi, faults, "first boot", 600, host="10.21.1.1") is None
    assert pi.tries == [run_tests.SSH_TRY_SECONDS]
    assert "ERROR: first boot: the Pi's kernel faulted while the test waited for ssh" in capsys.readouterr().out


def test_the_first_boots_ssh_wait_keeps_its_total(tmp_path, clock):
    log = tmp_path / "pi-serial.log"
    log.write_bytes(b"")
    pi = Pi(log, clock)
    with pytest.raises(TimeoutError, match="after 600s"):
        run_tests.wait_for_pi_ssh(pi, kernel_faults.KernelFaults(log), "first boot", 600, host="10.21.1.1")
    assert sum(pi.tries) == 600 and max(pi.tries) == run_tests.SSH_TRY_SECONDS


def test_a_long_fault_keeps_its_head_and_its_panic_line(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log")
    regs = b"".join(b"[    5.3%05d] x%d : 0000000000000000\r\n" % (i, i) for i in range(60))
    head, tail = FAULT.split(b"[    5.334824] Call trace:")
    (tmp_path / "pi-serial.log").write_bytes(head + regs + b"[    5.334824] Call trace:" + tail)
    fault = faults.check()
    assert len(fault.lines) == kernel_faults.MAX_FAULT_LINES
    assert fault.lines[0] == FIRST and fault.lines[-1] == PANIC
    assert fault.lines[-2] == "... 36 lines left out ..."  # 75 lines: 38 kept, the panic line kept


def test_a_fault_after_a_loglevel_prefix_is_found(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log")
    (tmp_path / "pi-serial.log").write_bytes(b"<0>[    9.000000] Kernel panic - not syncing: VFS: Unable to mount root\r\n")
    assert faults.check().lines == ["<0>[    9.000000] Kernel panic - not syncing: VFS: Unable to mount root"]


def test_a_log_that_shrinks_is_an_error_not_a_quiet_miss(tmp_path):
    faults = faults_on(tmp_path / "pi-serial.log", before=CLEAN)
    (tmp_path / "pi-serial.log").write_bytes(b"")
    with pytest.raises(RuntimeError, match="shrank"):
        faults.check()


def test_the_annotation_is_escaped():
    fault = kernel_faults.Fault(["[    1.000000] Unable to handle kernel 100% \r odd\nbytes"], None)
    assert fault.describe("L", "c", 1)[-1] == ("::error title=Pi kernel fault::L: Unable to handle kernel 100%25 %0D odd"
                                               "%0Abytes")
