# On the Pi: slice A at library rest, right after start with no pad, then
# with the uinput pad connected and the focus on each of the first six tiles.
# Restore the stand-in afterwards (run-pi.sh restore).
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m4lib
U = "couchmix-launcher-a.service"
subprocess.run(["systemctl", "--user", "stop", "couchmix-launcher.service"])
subprocess.run(["systemctl", "--user", "start", U])
time.sleep(15)
print("no pad, start focus:", m4lib.measure_cpu(U, 10)["cpu_pct_of_core"], flush=True)
pad = m4lib.Pad()
time.sleep(6)
for _ in range(3):
    pad.tap("up"); time.sleep(0.3)
pad.tap("down"); time.sleep(0.3)
for _ in range(6):
    pad.tap("left"); time.sleep(0.3)
for col in range(6):
    time.sleep(3)
    d = m4lib.measure_cpu(U, 10)
    print("tile", col, d["cpu_pct_of_core"], "% core", d["gpu_busy_pct"], "% gpu", flush=True)
    pad.tap("right")
pad.close()
