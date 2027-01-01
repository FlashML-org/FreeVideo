import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import network, model_transfer as transfer, provider_resume, file_ops
from tests.test_network import server, PAYLOAD


class DownloadRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='FreeVideo 恢复 ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / 'models/weights/model.bin'
        self.partial = self.path.with_suffix('.bin.partial')
        self.path.parent.mkdir(parents=True)
        self.row = dict(repo=network.model_spec()['vdn_repo'], revision=network.model_spec()['vdn_revision'],
                        file='weights/model.bin', bytes=len(PAYLOAD), sha256=hashlib.sha256(PAYLOAD).hexdigest())
        self.plan = dict(root=str(self.root), network={'quiet': True})
        self.env = {k: v for k, v in os.environ.items() if k.lower() not in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')}
        self.env['NO_PROXY'] = '*'
        for manager in (patch.object(network, 'RETRY_DELAYS', (0, 0)), contextlib.redirect_stdout(io.StringIO())):
            manager.__enter__()
            self.addCleanup(manager.__exit__, None, None, None)

    def download(self, candidates, **options):
        network.download(candidates, self.path, self.row['sha256'], size=len(PAYLOAD), env=self.env,
                         category='models', network=dict(quiet=True, **options))

    def test_transient_disconnect_uses_next_source_and_resumes_prefix(self):
        events = []
        with server() as (httpd, url):
            self.download([('primary', url+'/drop-once'), ('backup', url+'/good')], event_callback=events.append)
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertEqual([p for p, _ in httpd.requests], ['/drop-once', '/good'])
        self.assertEqual(httpd.requests[1][1]['Range'], 'bytes=4096-')
        self.assertTrue(any(e['action'] == 'fallback' for e in events))

    def test_fallback_keeps_all_prefix_bytes_without_repeating_a_failed_source(self):
        with server() as (httpd, url):
            self.download([('primary', url+'/drop'), ('backup', url+'/good')])
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertEqual([p for p, _ in httpd.requests], ['/drop', '/good'])
        self.assertEqual(httpd.requests[-1][1]['Range'], 'bytes=4096-')

    def test_no_range_never_discards_progress_or_starts_from_zero_without_opt_in(self):
        self.partial.write_bytes(PAYLOAD[:4096])
        with server() as (httpd, url):
            with self.assertRaisesRegex(RuntimeError, 'download paused'):
                self.download([('unresumable', url+'/no-range'), ('missing', url+'/missing')])
        self.assertEqual(self.partial.read_bytes(), PAYLOAD[:4096])
        self.assertTrue(all(h.get('Range') == 'bytes=4096-' for _, h in httpd.requests))
        self.assertFalse(self.path.exists())

    def test_sources_that_all_fail_in_the_first_round_are_retried_with_the_retained_prefix(self):
        # Interrupted or slow transfers are not a refusal to resume: the next round
        # continues from the retained bytes instead of pausing the download.
        for allowed in (False, True):
            with self.subTest(allow_model_restart=allowed):
                self.partial.unlink(missing_ok=True)
                self.path.unlink(missing_ok=True)
                with server() as (httpd, url):
                    self.download([('first', url+'/flaky-a'), ('second', url+'/flaky-b')], allow_model_restart=allowed)
                self.assertEqual(self.path.read_bytes(), PAYLOAD)
                self.assertFalse(list(self.root.rglob('*.restart-approved-*')))
                self.assertTrue(all(h['Range'] != 'bytes=0-' for p, h in httpd.requests[1:] if 'Range' in h))

    def test_sources_that_keep_failing_pause_with_the_prefix_kept_and_an_accurate_reason(self):
        self.partial.write_bytes(PAYLOAD[:4096])
        with server() as (httpd, url):
            with self.assertRaises(network.DownloadError) as caught:
                self.download([('first', url+'/missing'), ('second', url+'/missing-too')])
        self.assertIn('Partial files retained', str(caught.exception))
        self.assertEqual(sorted(row['source'] for row in caught.exception.attempts), ['first', 'second'])
        self.assertIn('\nSources tried:\n', str(caught.exception))
        self.assertEqual(self.partial.read_bytes(), PAYLOAD[:4096])

    def test_a_line_that_breaks_again_and_again_is_not_given_up_while_it_brings_the_file(self):
        # Each request brings 4096 bytes and is cut off: far more breaks than there are rounds.
        with patch.object(network, 'ROUND_PROGRESS_BYTES', 8192, create=True), patch.object(network, 'PATIENT_WAITS', (0,)), \
                server() as (httpd, url):
            httpd.payload = PAYLOAD[:40 * 4096]
            network.download([('only', url+'/drop')], self.path, hashlib.sha256(httpd.payload).hexdigest(),
                             size=len(httpd.payload), env=self.env, category='models', network=dict(quiet=True),
                             cycles=4, patient=True)
        self.assertEqual(self.path.read_bytes(), PAYLOAD[:40 * 4096])
        self.assertGreater(len(httpd.requests), 12)

    def test_a_line_that_brings_nothing_more_is_given_up_after_the_same_rounds(self):
        events = []
        self.partial.write_bytes(PAYLOAD[:4096])
        with patch.object(network, 'ROUND_PROGRESS_BYTES', 8192, create=True), patch.object(network, 'PATIENT_WAITS', (0,)), \
                server() as (httpd, url), self.assertRaises(network.DownloadError):
            network.download([('only', url+'/missing')], self.path, self.row['sha256'], size=len(PAYLOAD), env=self.env,
                             category='models', network=dict(quiet=True, event_callback=events.append), cycles=4, patient=True)
        self.assertEqual([e['cycle'] for e in events if e['action'] == 'attempt'], [0, 1])
        self.assertEqual(self.partial.read_bytes(), PAYLOAD[:4096])

    def test_a_source_that_refuses_to_resume_does_not_stop_a_source_that_is_only_interrupted(self):
        # One source cannot continue the prefix, the other drops its first
        # connections and then recovers: the next round finishes from the kept bytes.
        for allowed in (False, True):
            with self.subTest(allow_model_restart=allowed):
                self.path.unlink(missing_ok=True)
                self.partial.with_name(self.partial.name+'.source.json').unlink(missing_ok=True)
                self.partial.write_bytes(PAYLOAD[:4096])
                with server() as (httpd, url):
                    self.download([('unresumable', url+'/no-range'), ('flaky', url+f'/flaky-{allowed}')],
                                  allow_model_restart=allowed)
                self.assertEqual(self.path.read_bytes(), PAYLOAD)
                self.assertFalse(list(self.root.rglob('*.restart-approved-*')))
                self.assertEqual(httpd.requests[-1][1]['Range'][:6], 'bytes=')
                self.assertNotEqual(httpd.requests[-1][1]['Range'], 'bytes=0-')

    def test_explicit_restart_retains_old_bytes_and_downloads_only_after_resume_fails(self):
        self.partial.write_bytes(PAYLOAD[:4096])
        with server() as (httpd, url):
            self.download([('unresumable', url+'/no-range')], allow_model_restart=True)
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertEqual(list(self.root.rglob('*.restart-approved-*')), [])  # the right file is in place: none stays
        self.assertEqual(httpd.requests[0][1]['Range'], 'bytes=4096-')
        self.assertNotIn('Range', httpd.requests[-1][1])

    def test_new_probe_ranking_does_not_override_source_of_retained_http_prefix(self):
        self.partial.write_bytes(PAYLOAD[:4096])
        self.partial.with_name(self.partial.name+'.source.json').write_text(json.dumps(dict(source='prior', expected=self.row['sha256'])))
        with server() as (httpd, url):
            self.download([('new-fastest', url+'/missing'), ('prior', url+'/good')])
        self.assertEqual(len(httpd.requests), 1)
        self.assertEqual(httpd.requests[0][0], '/good')
        self.assertEqual(self.path.read_bytes(), PAYLOAD)

    def test_cancellation_keeps_a_source_receipt_and_retry_uses_the_existing_prefix(self):
        def cancel(done, total, rate):
            if done:
                raise KeyboardInterrupt()
        with server() as (httpd, url):
            with self.assertRaises(KeyboardInterrupt):
                network.download([('prior', url+'/drip')], self.path, self.row['sha256'], cancel,
                    size=len(PAYLOAD), env=self.env, category='models', network={'quiet': True})
            prefix = self.partial.stat().st_size
            self.assertGreater(prefix, 0)
            receipt = json.loads(self.partial.with_name(self.partial.name+'.source.json').read_text())
            self.assertEqual(receipt['source'], 'prior')
            httpd.requests.clear()
            self.download([('new-fastest', url+'/missing'), ('prior', url+'/good')])
            self.assertEqual(httpd.requests[0][1]['Range'], 'bytes=%d-' % prefix)
        self.assertEqual(self.path.read_bytes(), PAYLOAD)

    def test_native_partial_survives_all_source_failures_without_unmapped_restart(self):
        stage = transfer.stage_directory('modelscope', self.row, self.path)
        part = stage / (self.row['file']+'_0_524291')
        part.parent.mkdir(parents=True)
        part.write_bytes(PAYLOAD[:4096])
        with patch.object(transfer, 'MIN_SDK_BYTES', 1), \
                patch.object(network, 'model_urls', return_value=[('official', 'unused'), ('modelscope', 'unused')]), \
                patch.object(transfer, 'run_sdk', side_effect=RuntimeError('stalled-transfer')) as native, \
                patch.object(network, 'download') as streaming:
            with self.assertRaisesRegex(RuntimeError, 'download paused'):
                transfer.download(self.row, self.path, self.plan, lambda *a, **k: None, lambda _: [])
        self.assertEqual([call.args[0] for call in native.call_args_list], ['modelscope']+['official']*3)
        streaming.assert_not_called()
        retained=transfer.stage_directory('manual',self.row,self.path)/(self.row['file']+'_0_524291')
        self.assertEqual(retained.read_bytes(), PAYLOAD[:4096])
        self.assertFalse(part.exists())

    def xet(self, written, url, **extra):
        """Hugging Face's own client, which writes `written` and loses its connection; what it is asked with the next time."""
        stage = self.root / 'stage'
        stage.mkdir(exist_ok=True)
        def broken(**kwargs):
            Path(kwargs['incomplete_path']).write_bytes(written)
            raise RuntimeError('connection lost')
        module = types.SimpleNamespace(is_xet_available=lambda: True, xet_get=Mock(side_effect=broken))
        request = dict(row=self.row, stage=str(stage), source='official', **extra)
        arguments = dict(incomplete_path=stage/'sdk.incomplete', destination_path=stage/'model.bin',
                         url_to_download=url, headers={}, expected_size=len(PAYLOAD),
                         filename='model.bin', force_download=False, etag=self.row['sha256'], xet_file_data=object())
        return stage, module, lambda: provider_resume.hf_download(request, module, lambda *a: None, **arguments)

    def test_what_hugging_faces_client_had_written_is_gone_on_with(self):
        self.row['file'] = 'model.bin'
        with server() as (httpd, url), patch.dict(os.environ, self.env, clear=True):
            stage, module, ask = self.xet(PAYLOAD[:4096], url+'/good')
            with self.assertRaisesRegex(RuntimeError, 'connection lost'):
                ask()
            ask()
        self.assertEqual(module.xet_get.call_count, 1)
        self.assertEqual([h.get('Range') for _, h in httpd.requests], ['bytes=4096-'])
        self.assertEqual((stage/'model.bin').read_bytes(), PAYLOAD)
        self.assertFalse(list(stage.glob('*.partial')) + list(stage.glob('*.incomplete')))

    def test_a_wrong_beginning_never_becomes_the_file(self):
        self.row['file'] = 'model.bin'
        with server() as (httpd, url), patch.dict(os.environ, self.env, clear=True):
            stage, module, ask = self.xet(b'\0' * 4096, url+'/good')
            with self.assertRaisesRegex(RuntimeError, 'connection lost'):
                ask()
            try:
                ask()
            except Exception:
                pass                       # it may stop here or fetch the file again; it may not pass the wrong one on
        self.assertTrue(not (stage/'model.bin').exists() or (stage/'model.bin').read_bytes() == PAYLOAD)

    def test_xet_asked_for_by_name_is_not_gone_on_with_another_way(self):
        self.row['file'] = 'model.bin'
        stage, module, ask = self.xet(PAYLOAD[:4096], 'https://unused', require_xet=True)
        with self.assertRaisesRegex(RuntimeError, 'connection lost'):
            ask()
        self.assertEqual((stage/'model.xet.incomplete').read_bytes(), PAYLOAD[:4096])
        with self.assertRaises(provider_resume.ResumeUnavailable):
            ask()
        self.assertEqual(module.xet_get.call_count, 1)

    def test_the_longer_beginning_is_kept_and_a_whole_or_empty_one_is_left_alone(self):
        stage = self.root / 'stage'
        written, partial = stage / 'model.xet.incomplete', stage / 'weights/model.bin.partial'
        for xet, http, kept in ((8192, None, 8192), (8192, 4096, 8192), (4096, 8192, 8192), (0, None, 0), (len(PAYLOAD), None, 0)):
            with self.subTest(xet=xet, http=http):
                partial.parent.mkdir(parents=True, exist_ok=True)
                partial.unlink(missing_ok=True)
                written.write_bytes(PAYLOAD[:xet])
                if http:
                    partial.write_bytes(PAYLOAD[:http])
                self.assertEqual(provider_resume.keep_beginning(stage, self.row), kept)
                self.assertEqual(partial.read_bytes() if partial.exists() else b'', PAYLOAD[:kept])
                self.assertEqual(written.exists(), not kept)

    def refused(self, times):
        """Windows while another program has the file open: renaming is refused `times` times."""
        real, left = Path.replace, [times]
        def replace(path, target):
            if left[0]:
                left[0] -= 1
                error = PermissionError(13, 'The process cannot access the file because it is being used by another process')
                error.winerror = 32
                raise error
            return real(path, target)
        return patch.object(Path, 'replace', replace)

    def test_a_beginning_another_program_has_open_is_waited_for_or_left_with_the_shorter_one(self):
        stage = self.root / 'stage'
        written, partial = stage / 'model.xet.incomplete', stage / 'weights/model.bin.partial'
        partial.parent.mkdir(parents=True)
        for times, kept in ((3, 8192), (99, 0)):
            with self.subTest(refused=times), self.refused(times), patch.object(file_ops, 'windows', lambda: True), \
                    patch('time.sleep') as sleep:
                written.write_bytes(PAYLOAD[:8192])
                partial.write_bytes(PAYLOAD[:4096])
                self.assertEqual(provider_resume.keep_beginning(stage, self.row), kept)
                self.assertEqual(partial.read_bytes(), PAYLOAD[:kept or 4096])
                self.assertEqual(written.exists(), not kept)
                self.assertLess(sum(c.args[0] for c in sleep.call_args_list), 4)

    def test_interrupted_merge_counts_unique_bytes_and_releases_identical_overlap(self):
        part_size = len(PAYLOAD)//4
        merged = self.path.with_suffix('.bin.parallel_tmp')
        merged.write_bytes(PAYLOAD[:2*part_size])
        duplicate = self.path.with_name(self.path.name+'_0_%d' % (part_size-1))
        duplicate.write_bytes(PAYLOAD[:part_size])
        self.assertEqual(provider_resume.ms_completed(self.path, len(PAYLOAD), part_size), 2*part_size)
        calls = []
        def download(task):
            calls.append(task[2])
            Path('%s_%d_%d' % (task[0], task[2], task[3])).write_bytes(PAYLOAD[task[2]:task[3]+1])
        module = types.SimpleNamespace(DOWNLOAD_PART_SIZE=part_size, DOWNLOAD_PARALLELS=4, _download_part_with_retry=download)
        result = provider_resume.ms_parallel(module, 'unused', self.path, len(PAYLOAD), {}, None)
        self.assertTrue(all(start >= 2*part_size for start in calls))
        self.assertFalse(duplicate.exists())
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertEqual(result, self.row['sha256'])

    def test_publication_sharing_violation_retries_only_rename_and_preserves_content(self):
        source = self.root / 'verified.tmp'
        source.write_bytes(PAYLOAD)
        original = Path.rename
        error = PermissionError('temporarily scanned by another Windows process')
        error.winerror = 32
        attempts = []
        def rename(path, target):
            attempts.append(path)
            if len(attempts) < 3:
                raise error
            return original(path, target)
        with patch.object(file_ops, 'windows', return_value=True), patch.object(file_ops.time, 'sleep'), \
                patch.object(Path, 'rename', rename):
            file_ops.publish(source, self.path)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        source.write_bytes(b'new file')
        with self.assertRaises(FileExistsError):
            file_ops.publish(source, self.path)
        self.assertEqual(self.path.read_bytes(), PAYLOAD)


if __name__ == '__main__':
    unittest.main()
