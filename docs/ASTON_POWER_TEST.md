# Aston power validation (OnePlus 12R, OOS16, Android 13-5.15.227 GKI)

Use the latest **matched** full kernel/DTBO/modules build. Record one baseline on the
previous known-good matched build and one on the new build if available.
The audit is read-only. It does not keep a process running between snapshots,
mount debugfs, reset batterystats, force memory pressure, change frequencies,
disable network services, or take a wake lock.

## Setup (Termux)

Install Python and curl if not present, then download the script from the public repository.

    pkg install python curl
    mkdir -p "$HOME/aston-power"
    cd "$HOME/aston-power"
    curl -fL https://raw.githubusercontent.com/terminal-beginner/Dragonw1nd-Kernels/dev/scripts/aston_power_audit.py -o audit.py
    snap() { su -c "$PREFIX/bin/python $HOME/aston-power/audit.py capture $1" > "$1.json"; }
    report() { python audit.py compare "$1.json" "$2.json" > "$1-$2-report.json"; }

Run these function definitions again if you close Termux. Do not enable a
Termux wake lock. Disconnect USB/charger; keep brightness, refresh settings,
temperature, workload, network signal, SIMs, location and app policies matched.
For each interval, take the start/end snapshots in the same boot. Endpoints
cannot prove those conditions persisted; avoid interruptions and charging.

## Test matrix

1. **Standby:** `snap idle_start`, turn screen off normally for 8 hours,
   wake it, then `snap idle_end; report idle_start idle_end`. Keep normal network
   and notifications. Compare against previous build under the same conditions.
2. **Screen-on:** `snap sot_start`, use a repeatable 60-minute non-gaming
   workload (same brightness, refresh mode, apps and content), then
   `snap sot_end; report sot_start sot_end`.
3. **Wi-Fi:** repeat the same 60-minute workload on Wi-Fi with mobile data
   disabled using Android settings (not airplane mode). `snap wifi_start`,
   then `snap wifi_end; report wifi_start wifi_end`.
4. **Mobile data:** repeat with Wi-Fi disabled and mobile data enabled, in the
   same location; record signal/5G or LTE manually. `snap mobile_start`, then
   `snap mobile_end; report mobile_start mobile_end`. Restore your own settings.
5. **CASS A/B:** save the previous value before changing it:
   `su -c 'cat /proc/sys/walt/sched_cass_enable' > cass-original.txt`.
   If the node is absent, skip. Set 0 for the first 60-min repeated workload
   (`su -c 'echo 0 > /proc/sys/walt/sched_cass_enable'`, then
   `snap cass_off_start` and `snap cass_off_end`). Set 1 and repeat exactly
   (`su -c 'echo 1 > /proc/sys/walt/sched_cass_enable'`, then
   `snap cass_on_start` and `snap cass_on_end`).
   Restore the initial value using `case "$(cat cass-original.txt)" in 0|1) su -c "echo $(cat cass-original.txt) > /proc/sys/walt/sched_cass_enable";; esac`.
   Generate both reports. If interruptions occur, repeat the relevant interval.

## What the report establishes

- Battery percentage points/hour and charge counter mAh/hour (gauge dependent).
- Kernel suspend estimate (CLOCK_BOOTTIME minus CLOCK_MONOTONIC), suspend
  successes/failures, wakeup sources and available Qualcomm raw sleep counters.
- CPU idle usage/time, cpufreq time-in-state shares, timer IRQ counts, CASS/RCU settings.
- GPU raw busy/frequency data and display snapshot information.
- WLAN/RMNET traffic, CNSS service status and matching recent kernel warnings.
- UFS runtime residency, ZRAM, Hybridswap, PSI and reclaim counters.

Missing nodes stay missing; a missing reading is not a zero. Kernel suspend
estimate is **not** Qualcomm SoC or modem deep sleep residency. Display/GPU
endpoint readings are not continuous residency measurements. The log buffer may
wrap, and CNSS status at two points does not establish continuous service uptime.
Use actual counter deltas and repeat tests before making any policy permanent.
Never disable emergency/telephony, touch, wireless or alarm wake sources to
make a battery report look better.

Compare the interval reports across boots/builds, never subtract raw counters
across reboots. Do not compare intervals with different workload, charging,
brightness or network conditions. The tool does not automatically choose or
change settings and does not certify ABI or battery improvements.
