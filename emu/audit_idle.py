"""The audit's control (PM_AUDIT=1 only): MPC restarted once and left running, no install or removal. What changes here is the
guest's own noise (logs, caches), to be set aside from what the uninstall scenarios leave."""
import time
from emu import slow
from run import route
from routes import mpc_pid, wait_mpc, real_mpc, guest
import sample


@route
def audit_idle(t):
    """The audit's control: MPC restarted, nothing installed or removed."""
    real_mpc(t); pid = mpc_pid(t)
    svc = sample.SERVICE if t.sample and hasattr(sample, "SERVICE") else "acvs"
    guest(t, "systemctl restart %s" % svc, "restart", 300)
    wait_mpc(t, other_than=pid, secs=300)
    time.sleep(slow(60))

