#!/usr/bin/env python3
"""Read-only, two-snapshot Android power audit. No wake lock or polling."""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

SYS = Path('/sys')
PROC = Path('/proc')


def read(path):
    try:
        return Path(path).read_text(errors='replace').strip()
    except OSError:
        return None


def number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def fields(directory, names):
    return {name: value for name in names.split() if (value := read(directory / name)) is not None}


def command(*args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=6, errors='replace')
        return p.stdout if p.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def counters(text):
    return {parts[0].rstrip(':'): int(parts[-1]) for line in (text or '').splitlines()
            if len(parts := line.split()) == 2 and re.fullmatch(r'\d+', parts[-1])}


def wakeups():
    result = {}
    for p in (SYS / 'class/wakeup').glob('wakeup*'):
        name = read(p / 'name')
        if name:
            # Include sysfs ID to avoid merging two sources named alike.
            result[f'{name} [{p.name}]'] = fields(p, 'active_count event_count wakeup_count expire_count total_time_ms prevent_suspend_time_ms')
    if not result:
        raw = read(SYS / 'kernel/debug/wakeup_sources')
        if raw:
            lines = raw.splitlines()
            keys = lines[0].split()
            for i, line in enumerate(lines[1:]):
                values = line.split()
                if len(values) == len(keys):
                    result[f'{values[0]} [{i}]'] = dict(zip(keys[1:], values[1:]))
    return result


def sleep_stats():
    result = {}
    for base in ('kernel/debug/qcom_sleep_stats', 'kernel/debug/rpm_stats',
                 'kernel/debug/rpmh_stats', 'kernel/debug/soc_sleep_stats',
                 'kernel/debug/subsystem_sleep_stats', 'power/system_sleep/stats',
                 'kernel/debug/qcom_cpuss_sleep_stats', 'kernel/debug/sleep_stats'):
        p = SYS / base
        candidates = [p] if p.is_file() else sorted(p.glob('*')) if p.is_dir() else []
        for f in candidates[:64]:
            if f.is_file():
                value = read(f)
                if value is not None:
                    result[str(f)] = value[:8192]
    return result


def capture(label):
    monotonic = time.monotonic()
    boottime = time.clock_gettime(time.CLOCK_BOOTTIME)
    power = SYS / 'class/power_supply/battery'
    cpu = SYS / 'devices/system/cpu'
    gpu = SYS / 'class/kgsl/kgsl-3d0'
    zram = SYS / 'block/zram0'
    memcg = Path('/dev/memcg')
    data = dict(schema=1, label=label, time=time.time(), monotonic=monotonic, boottime=boottime,
                boot_id=read(PROC / 'sys/kernel/random/boot_id'), kernel=read(PROC / 'sys/kernel/osrelease'),
                battery=fields(power, 'capacity charge_counter charge_full temp voltage_now current_now status'),
                suspend=fields(SYS / 'power/suspend_stats', 'success fail failed_freeze failed_prepare failed_suspend failed_suspend_late failed_suspend_noirq failed_resume last_failed_dev last_failed_errno last_failed_step'),
                settings={name: read(path) for name, path in {
                    'cass': PROC / 'sys/walt/sched_cass_enable', 'timer_migration': PROC / 'sys/kernel/timer_migration',
                    'rcu_normal': SYS / 'kernel/rcu_normal', 'rcu_expedited': SYS / 'kernel/rcu_expedited',
                    'rcu_lazy': SYS / 'module/rcutree/parameters/enable_rcu_lazy', 'mem_sleep': SYS / 'power/mem_sleep',
                    'mglru': SYS / 'kernel/mm/lru_gen/enabled', 'swappiness': PROC / 'sys/vm/swappiness',
                    'unprivileged_bpf_disabled': PROC / 'sys/kernel/unprivileged_bpf_disabled',
                    'chp_enabled': SYS / 'kernel/mm/chp/enabled', 'chp_anon_enable': SYS / 'kernel/mm/chp/anon_enable'}.items()},
                cpu_idle={}, cpu_freq={}, network={}, gpu=fields(gpu, 'gpuclk gpubusy gpu_busy_percentage thermal_pwrlevel'),
                zram=fields(zram, 'backing_dev disksize comp_algorithm mm_stat io_stat bd_stat hybridswap_enable hybridswap_core_enable hybridswap_swapd_pause hybridswap_meminfo hybridswap_report hybridswap_stat_snap hybridswap_vmstat'),
                chp=counters(read(PROC / 'cont_pte_hugepage/stat')),
                swaps=read(PROC / 'swaps'),
                hybrid_policy=fields(memcg, 'memory.avail_buffers memory.zram_wm_ratio memory.stored_wm_ratio memory.swapd_memcgs_param'),
                memory={k: v for k, v in counters(read(PROC / 'vmstat')).items() if k.startswith(('pgscan', 'pgsteal', 'pswp', 'allocstall', 'workingset', 'oom_kill'))},
                pressure=fields(PROC / 'pressure', 'cpu memory io'), wakeups=wakeups(), soc_sleep=sleep_stats(),
                last_wakeup=fields(SYS / 'kernel/wakeup_reasons', 'last_resume_reason last_suspend_time'),
                cnss=command('getprop', 'init.svc.cnss-daemon').strip(),
                brightness=command('settings', 'get', 'system', 'screen_brightness').strip(),
                refresh_settings={key: command('settings', 'get', 'system', key).strip() for key in ('min_refresh_rate', 'peak_refresh_rate')})
    for p in cpu.glob('cpu[0-9]*/cpuidle/state*'):
        data['cpu_idle'][str(p.relative_to(cpu))] = fields(p, 'name usage time disable')
    for p in (cpu / 'cpufreq').glob('policy*'):
        data['cpu_freq'][p.name] = dict(fields(p, 'scaling_governor scaling_min_freq scaling_max_freq'),
                                        time_in_state=counters(read(p / 'stats/time_in_state')))
    for p in (SYS / 'class/net').glob('*'):
        if p.name.startswith(('wlan', 'rmnet', 'ccmni', 'wwan')):
            data['network'][p.name] = fields(p / 'statistics', 'rx_bytes tx_bytes rx_packets tx_packets rx_dropped tx_dropped')
    for p in (SYS / 'bus/platform/devices').glob('*ufshc*'):
        data.setdefault('ufs', {})[p.name] = dict(fields(p, 'rpm_lvl spm_lvl'), **fields(p / 'power', 'control runtime_status runtime_active_time runtime_suspended_time'))
    # Filter output: no package, account, SSID, IP or complete log dumps.
    logs = command('dmesg').splitlines()
    data['errors'] = [line for line in logs if re.search(r'WARNING:.*(?:kgsl|walt|rcu|ufs)|RCU.*stall|cnss-daemon: (?:Fail to bind|Failed to init)', line, re.I)][-40:]
    data['display'] = [line.strip() for line in command('dumpsys', 'power').splitlines()
                       if re.search(r'^\s*(?:mWakefulness=|Display Power: state=)', line)][:10]
    data['screen_history'] = [line.strip() for line in command('dumpsys', 'batterystats', '--charged').splitlines()
                              if re.search(r'^\s*(?:Time on battery(?: screen off| screen doze)?:|Screen on:|Screen doze:|Amount discharged while screen (?:on|off|doze):)', line)][:20]
    data['gpu_frequency'] = fields(gpu / 'devfreq', 'trans_stat time_in_state')
    data['display_modes'] = [line.strip() for line in command('dumpsys', 'display').splitlines()
                             if re.search(r'^\s*(?:mActiveModeId=|mRefreshRate=|mActiveMode=|mDesiredDisplayModeSpecs=)', line)][:20]
    data['timer_irqs'] = {}
    for line in (read(PROC / 'interrupts') or '').splitlines():
        if re.search(r'arch_timer|IPI.*(?:Rescheduling|Timer broadcast)', line, re.I):
            tokens = line.split()
            if not tokens:
                continue
            count = 0
            for token in tokens[1:]:
                if not token.isdecimal():
                    break
                count += int(token)
            data['timer_irqs'][tokens[0] + ' ' + ' '.join(tokens[-3:])] = count
    data['capture_seconds'] = time.monotonic() - monotonic
    return data


def delta(a, b):
    x, y = number(a), number(b)
    return y - x if x is not None and y is not None and y >= x else None


def delta_map(a, b, names=None):
    return {k: d for k in sorted(a.keys() & b.keys()) if (names is None or k in names)
            and (d := delta(a[k], b[k])) is not None}


def compare(a, b):
    if a.get('schema') != 1 or b.get('schema') != 1 or not a.get('boot_id') or a['boot_id'] != b.get('boot_id'):
        raise ValueError('Snapshots must be schema 1 and from the same boot; compare separate interval reports across kernels.')
    elapsed = b['boottime'] - a['boottime']
    awake = b['monotonic'] - a['monotonic']
    if elapsed <= 0 or awake < 0 or awake > elapsed + 0.1:
        raise ValueError('Invalid snapshot time order or clock counters')
    h = elapsed / 3600
    report = {'start': a['label'], 'end': b['label'], 'kernel': a['kernel'], 'hours': round(h, 4),
              'system_suspend_estimate_pct': round(100 * max(0, elapsed - awake) / elapsed, 2),
              'warning': [], 'battery': {}, 'suspend_delta': delta_map(a['suspend'], b['suspend']),
              'wakeups_delta': {}, 'network_delta': {}, 'cpu_idle_delta': {}, 'cpu_frequency_share_pct': {},
              'memory_delta': delta_map(a['memory'], b['memory']), 'hybridswap_delta': {}, 'ufs_delta': {}}
    if h < 0.25:
        report['warning'].append('Short interval; battery gauge noise may dominate.')
    ba, bb = a['battery'], b['battery']
    for key, scale, unit in [('capacity', 1, 'percentage_points_per_hour'), ('charge_counter', 1000, 'mAh_per_hour')]:
        x, y = number(ba.get(key)), number(bb.get(key))
        if x is not None and y is not None:
            report['battery'][unit] = round((x-y)/scale/h, 3)
    report['battery']['endpoint_temp_deciC'] = [ba.get('temp'), bb.get('temp')]
    if ba.get('status') != 'Discharging' or bb.get('status') != 'Discharging':
        report['warning'].append('Battery not discharging at both endpoints; do not use drain result.')
    if a['settings'] != b['settings'] or a['brightness'] != b['brightness'] or a['refresh_settings'] != b['refresh_settings']:
        report['warning'].append('Settings changed during interval; not a controlled comparison.')
    for section, dest in [('wakeups', 'wakeups_delta'), ('network', 'network_delta'), ('cpu_idle', 'cpu_idle_delta'), ('ufs', 'ufs_delta')]:
        for key in a.get(section, {}).keys() & b.get(section, {}).keys():
            values = delta_map(a[section][key], b[section][key])
            if values:
                report[dest][key] = values
    for key in a['cpu_freq'].keys() & b['cpu_freq'].keys():
        diff = delta_map(a['cpu_freq'][key]['time_in_state'], b['cpu_freq'][key]['time_in_state'])
        total = sum(diff.values())
        if total:
            report['cpu_frequency_share_pct'][key] = {freq: round(100 * n / total, 2) for freq, n in diff.items()}
    for key in ('hybridswap_vmstat', 'hybridswap_report'):
        report['hybridswap_delta'][key] = delta_map(counters(a['zram'].get(key)), counters(b['zram'].get(key)))
    report['cnss_endpoint_status'] = [a['cnss'], b['cnss']]
    report['new_matching_log_lines'] = [line for line in b['errors'] if line not in a['errors']]
    report['soc_sleep_raw_endpoints'] = [a['soc_sleep'], b['soc_sleep']]
    report['display_endpoints'] = [a['display'], b['display']]
    report['gpu_raw_endpoints'] = [a['gpu'], b['gpu']]
    report['gpu_frequency_raw_endpoints'] = [a.get('gpu_frequency', {}), b.get('gpu_frequency', {})]
    report['display_mode_endpoints'] = [a.get('display_modes', []), b.get('display_modes', [])]
    report['timer_irq_delta'] = delta_map(a.get('timer_irqs', {}), b.get('timer_irqs', {}))
    report['screen_history_endpoints'] = [a.get('screen_history', []), b.get('screen_history', [])]
    report['zram_raw_endpoints'] = [a['zram'], b['zram']]
    report['chp_delta'] = delta_map(a.get('chp', {}), b.get('chp', {}))
    report['swap_endpoints'] = [a.get('swaps'), b.get('swaps')]
    if b['settings'].get('cass') == '0':
        report['warning'].append('CASS off at endpoint; check vendor module build and userspace policy.')
    if b['settings'].get('unprivileged_bpf_disabled') == '0':
        report['warning'].append('Unprivileged BPF enabled at endpoint despite hardened default; investigate userspace override.')
    if b['zram'].get('backing_dev') in ('chp', 'none', ''):
        report['warning'].append('No real ZRAM backing device reported; UFS writeback cannot be inferred from enable flags.')
    report['hybrid_policy_endpoints'] = [a['hybrid_policy'], b['hybrid_policy']]
    report['pressure_endpoints'] = [a['pressure'], b['pressure']]
    report['rcu_and_cass'] = [a['settings'], b['settings']]
    report['missing_sections'] = [key for key in ('wakeups', 'soc_sleep', 'cpu_idle', 'cpu_freq', 'network') if not a.get(key) or not b.get(key)]
    if not report['cpu_frequency_share_pct']:
        report['warning'].append('CPU time_in_state counters unavailable or unchanged.')
    if any(number(ba.get(k)) is not None and number(bb.get(k)) is not None and number(bb[k]) > number(ba[k])
           for k in ('capacity', 'charge_counter')):
        report['warning'].append('Battery gauge increased; this interval is unreliable for drain.')
    report['warning'].append('Suspend estimate is kernel clock difference, not proof of Qualcomm SoC deep sleep. Endpoints cannot prove the charger or settings stayed unchanged; dmesg is a limited ring buffer.')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    snap = sub.add_parser('capture'); snap.add_argument('label')
    diff = sub.add_parser('compare'); diff.add_argument('start'); diff.add_argument('end')
    args = parser.parse_args()
    try:
        if args.action == 'capture':
            data = capture(args.label)
        else:
            data = compare(json.loads(Path(args.start).read_text()), json.loads(Path(args.end).read_text()))
        print(json.dumps(data, indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError) as err:
        parser.exit(1, f'Power audit: {err}\n')


if __name__ == '__main__':
    main()
