import copy
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('audit', Path(__file__).parents[1] / 'aston_power_audit.py')
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

def snapshot():
    return dict(schema=1, label='start', boot_id='boot-1', kernel='5.15.227', boottime=100,
                monotonic=50, battery={'capacity':'90','charge_counter':'4000000','status':'Discharging'},
                settings={'cass':'0'}, brightness='50', refresh_settings={}, suspend={'success':'2'},
                wakeups={'alarm':{'event_count':'1','total_time_ms':'10'}},
                network={'wlan0':{'rx_bytes':'100','tx_bytes':'100'}},
                cpu_idle={'cpu0/cpuidle/state0':{'usage':'10','time':'100'}},
                cpu_freq={'policy0':{'time_in_state':{'300000':10,'1000000':10}}},
                memory={'pswpin':1}, zram={'hybridswap_vmstat':'swapd_wakeup 1'},
                soc_sleep={}, cnss='running', errors=[], display=[], gpu={}, hybrid_policy={}, pressure={})

class TestAudit(unittest.TestCase):
    def test_interval(self):
        a = snapshot(); b = copy.deepcopy(a)
        b.update(label='end', boottime=3700, monotonic=410)
        b['battery'].update(capacity='89',charge_counter='3960000')
        b['suspend']['success']='12'
        b['cpu_freq']['policy0']['time_in_state']={'300000':100,'1000000':20}
        b['wakeups']['alarm']['event_count']='5'
        b['network']['wlan0']['rx_bytes']='500'
        b['zram']['hybridswap_vmstat']='swapd_wakeup 9'
        r = audit.compare(a,b)
        self.assertEqual(r['system_suspend_estimate_pct'],90)
        self.assertEqual(r['battery']['mAh_per_hour'],40)
        self.assertEqual(r['battery']['percentage_points_per_hour'],1)
        self.assertEqual(r['suspend_delta']['success'],10)
        self.assertEqual(r['cpu_frequency_share_pct']['policy0']['300000'],90)
        self.assertEqual(r['wakeups_delta']['alarm']['event_count'],4)
        self.assertEqual(r['network_delta']['wlan0']['rx_bytes'],400)
        self.assertEqual(r['hybridswap_delta']['hybridswap_vmstat']['swapd_wakeup'],8)
        self.assertIn('soc_sleep',r['missing_sections'])
    def test_invalid_boot(self):
        a=snapshot();b=copy.deepcopy(a);b['boot_id']='another'
        with self.assertRaises(ValueError): audit.compare(a,b)
    def test_invalid_time(self):
        a=snapshot();b=copy.deepcopy(a)
        with self.assertRaises(ValueError): audit.compare(a,b)
    def test_counter_reset(self):
        self.assertIsNone(audit.delta('100','2'))
        self.assertIsNone(audit.delta(None,'2'))
        self.assertEqual(audit.delta('5','5'),0)
    def test_charging_and_changed_settings(self):
        a=snapshot();b=copy.deepcopy(a);b.update(boottime=3700,monotonic=410)
        b['battery'].update(status='Charging',capacity='91')
        b['settings']['cass']='1'
        r=audit.compare(a,b)
        self.assertTrue(any('not discharging' in w for w in r['warning']))
        self.assertTrue(any('Settings changed' in w for w in r['warning']))
        self.assertTrue(any('increased' in w for w in r['warning']))

if __name__ == '__main__':
    unittest.main()
