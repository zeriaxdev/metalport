"""tools/dashboard.py helpers: log problem hints, the log-file allow-list and version detection. No server, no game."""
import importlib.util, os, re, tempfile, unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('dashboard', os.path.join(os.path.dirname(__file__), '..', 'tools', 'dashboard.py'))
dashboard = importlib.util.module_from_spec(spec); spec.loader.exec_module(dashboard)


class DashboardHelpers(unittest.TestCase):
    def log(self, text):
        handle = tempfile.NamedTemporaryFile('w', suffix='.log', delete=False); handle.write(text); handle.close()
        self.addCleanup(os.unlink, handle.name); return handle.name

    def test_scan_names_known_problems_with_counts(self):
        path = self.log('ok\nDllNotFoundException: AudioPluginDissonance x\nDllNotFoundException: AudioPluginDissonance y\nNetworkConfig mismatch\n')
        found = {hint['meaning']: hint for hint in dashboard.scan(path)}
        native = found['A Windows-only native plugin has no Mac version']
        self.assertEqual((native['count'], native['sample']), (2, 'AudioPluginDissonance'))
        self.assertIn('A joining player has a different mod list or versions', found)
        self.assertEqual(dashboard.scan(self.log('all good\n')), [])
        self.assertEqual(dashboard.scan(None), [])

    def test_version_is_read_from_the_start_of_a_long_log(self):
        path = self.log('boot\nVERSION: v0.5.4\n' + 'noise\n' * 50000)
        self.assertEqual(dashboard.head_match(path, r'VERSION: (\S+)'), 'v0.5.4')

    def test_parse_ref_accepts_the_links_people_paste_and_nothing_else(self):
        parse = dashboard.parse_ref
        self.assertEqual(parse('vibez-UsableValuables-0.2.0'), ('vibez-UsableValuables-0.2.0', None))
        self.assertEqual(parse('ror2mm://v1/install/thunderstore.io/vibez/UsableValuables/0.2.0/'), ('vibez-UsableValuables-0.2.0', None))
        self.assertEqual(parse('https://thunderstore.io/c/repo/p/MAreboot/MAPortableRadio/'), ('MAreboot-MAPortableRadio', 'repo'))
        self.assertEqual(parse('https://thunderstore.io/c/repo/p/vibez/UsableValuables/v/0.2.0/'), ('vibez-UsableValuables-0.2.0', 'repo'))
        for bad in ('', 'rm -rf /', 'a-b; ls', 'https://evil.example/c/repo/p/A/B/', 'ror2mm://v1/install/evil.io/A/B/1.0.0/', 'ror2mm://v1/install/thunderstore.io/A/B/1.0.0/../x'):
            self.assertIsNone(parse(bad), bad)

    def test_only_log_files_under_known_folders_can_be_read(self):
        self.assertFalse(dashboard.allowed('/etc/passwd'))
        self.assertFalse(dashboard.allowed(self.log('x')))                              # a .log, but outside the allowed folders
        self.assertTrue(dashboard.allowed(str(dashboard.LOGS / 'REPO.log')))
        self.assertFalse(dashboard.allowed(str(dashboard.LOGS / '..' / '..' / 'secret.txt')))


if __name__ == '__main__':
    unittest.main()


class UiFiles(unittest.TestCase):
    def test_page_files_exist_and_are_the_only_ones_served(self):
        for name in dashboard.TYPES:
            self.assertTrue((dashboard.UI / name).is_file(), name)
        html = (dashboard.UI / 'index.html').read_text()
        for ref in re.findall(r'(?:href|src)="/ui/([^"]+)"', html):
            self.assertIn(ref, dashboard.TYPES)


class StartJob(unittest.TestCase):
    def test_runs_several_commands_in_order_and_stops_at_the_first_failure(self):
        import time
        def run(commands):
            self.assertTrue(dashboard.start_job('t', commands))
            while dashboard.JOB['state'] == 'running': time.sleep(0.02)
            return dashboard.JOB['state'], dashboard.JOB['output']
        self.assertEqual(run([['echo', 'a'], ['echo', 'b']]), ('done', 'a\nb\n'))
        state, out = run([['echo', 'a'], ['false'], ['echo', 'never']])
        self.assertEqual(state, 'failed'); self.assertNotIn('never', out)
