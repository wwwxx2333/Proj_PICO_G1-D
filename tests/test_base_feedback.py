"""Offline base-feedback regression: missingness, clocks, export and recovery."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from g1d_pico.recording.base_feedback import source_quality
from g1d_pico.recording.dataset import snapshot_artifacts
from g1d_pico.recording.export import Index, add_event, export_episode, required_channels
from g1d_pico.recording.quality import QualitySummary, event_quality
from g1d_pico.recording.recovery import recover_episode
from g1d_pico.recording.storage import EpisodeStore, verify_episode


def sample(t=100., sample_id=1, frame='odom', child='', vx=0., x=0.):
    return {'topic': 'rt/agv/odom', 'sample_id': sample_id,
            'received_monotonic_s': t,
            'header': {'stamp': {'sec': 1796632853, 'nanosec': 471038423}, 'frame_id': frame},
            'child_frame_id': child, 'position_m': [x, 0., 0.], 'orientation_xyzw': [0., 0., 0., 1.],
            'linear_velocity_m_s': [vx, 0., 0.], 'angular_velocity_rad_s': [0., 0., 0.],
            'pose_covariance': [0.]*36, 'twist_covariance': [0.]*36,
            'stamp_progress': {'status': 'advanced', 'last_change_received_monotonic_s': t,
                               'repeated_count': 0, 'backward_count': 0}}


def event(t=100., sample_id=1, child='', vx=0., x=0.):
    odometry = sample(t, sample_id, child=child, vx=vx, x=x)
    localization = sample(t, sample_id, frame='robot_pose', x=x)
    localization['topic'] = 'rt/robot_pose'
    for key in ('child_frame_id', 'linear_velocity_m_s', 'angular_velocity_rad_s', 'pose_covariance', 'twist_covariance'):
        localization.pop(key)
    return {'stream': 'base_feedback', 'producer': 'fixture', 'seq': sample_id,
            'emitted_monotonic_s': t+.002, 'recorder_received_monotonic_s': t+.003,
            'data': {'schema': 'g1d-base-feedback-v1', 'odometry': odometry,
                     'localization': localization, 'slam_state': {
                         'topic': 'rt/slamware_ros_sdk_server_node/state', 'sample_id': sample_id,
                         'received_monotonic_s': t, 'source_stamp': None, 'text': 'connected'},
                     'subscriptions': {key: {'subscribed': True, 'error': None}
                                       for key in ('odometry', 'localization', 'slam_state')}}}


class BaseFeedbackTests(unittest.TestCase):
    def test_missing_feedback_keeps_null_and_has_no_control_effect(self):
        raw = event()
        raw['data'].update(odometry=None, localization=None, slam_state=None)
        before = copy.deepcopy(raw)
        quality = event_quality(raw)
        self.assertFalse(quality['all_sources_valid'])
        self.assertFalse(quality['sources']['velocity']['message_valid'])
        self.assertEqual(raw, before)

    def test_static_zero_is_a_received_value_but_unknown_frame_is_not_validated(self):
        raw = event()
        quality = event_quality(raw)['sources']
        self.assertTrue(quality['odometry_pose']['valid'])
        self.assertTrue(quality['localization']['valid'])
        self.assertTrue(quality['velocity']['message_valid'])
        self.assertFalse(quality['velocity']['valid'])
        self.assertEqual(quality['velocity']['reason'], 'velocity_frame_unknown')
        self.assertFalse(quality['velocity']['measured_source_verified'])
        self.assertEqual(raw['data']['odometry']['child_frame_id'], '')

    def test_stale_cache_cannot_be_refreshed_by_a_new_telemetry_packet(self):
        raw = event(child='base_link')
        raw.update(emitted_monotonic_s=101., recorder_received_monotonic_s=101.001)
        quality = event_quality(raw)['sources']
        self.assertFalse(quality['odometry_pose']['valid'])
        self.assertFalse(quality['velocity']['message_valid'])
        self.assertEqual(quality['velocity']['reason'], 'stale')
        self.assertTrue(quality['slam_state']['valid'])  # Separately paced ~1 Hz status.

    def test_repeated_and_backward_source_stamps_are_flagged_without_clock_conversion(self):
        raw = event(t=102., child='base_link')
        state = raw['data']['odometry']
        state['stamp_progress'].update(status='repeated', last_change_received_monotonic_s=100.)
        quality = event_quality(raw)['sources']['velocity']
        self.assertEqual(quality['reason'], 'source_stamp_not_advancing')
        state['stamp_progress']['status'] = 'backward'
        self.assertEqual(event_quality(raw)['sources']['velocity']['reason'], 'source_stamp_backward')
        state['stamp_progress'].update(status='advanced', last_change_received_monotonic_s=102.)
        # ROS epoch can differ arbitrarily from PC2 monotonic clock.
        self.assertTrue(event_quality(raw)['sources']['velocity']['valid'])

    def test_nonfinite_numbers_and_invalid_quaternions_do_not_become_zero(self):
        raw = event(child='base_link')
        raw['data']['odometry']['linear_velocity_m_s'][0] = None
        raw['data']['localization']['orientation_xyzw'] = [0.]*4
        quality = event_quality(raw)['sources']
        self.assertFalse(quality['velocity']['valid'])
        self.assertFalse(quality['localization']['valid'])
        self.assertIsNone(raw['data']['odometry']['linear_velocity_m_s'][0])

    def test_motion_summary_deduplicates_snapshots_and_preserves_distinct_frames(self):
        summary = QualitySummary()
        for raw in (event(), event(), event(100.05, 2, vx=.12, x=.006)):
            raw['quality'] = event_quality(raw)
            summary.observe(raw)
        report = summary.report()
        odometry = report['base_feedback']['sources']['odometry']
        self.assertEqual(odometry['observed_unique_samples'], 2)
        self.assertEqual(odometry['pose_changed_samples'], 1)
        self.assertEqual(odometry['nonzero_velocity_samples'], 1)
        self.assertEqual(odometry['ranges']['linear_velocity_m_s']['max'], [.12, 0., 0.])
        self.assertEqual(odometry['child_frame_ids'], [''])
        self.assertTrue(report['base_velocity_message_available'])
        self.assertTrue(report['base_localization_available'])
        self.assertFalse(report['base_feedback']['measured_velocity_verified'])

    def test_causal_alignment_keeps_commands_separate_and_feedback_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = Index(Path(tmp)/'index.sqlite')
            try:
                add_event(index, event(child='', vx=.08))
                add_event(index, {'stream': 'agv_state_action', 'emitted_monotonic_s': 100.01,
                    'data': {'mode': 'base', 'input_fresh': True, 'submitted': [.2, .1, 0.], 'move_result': 0}})
                index.ready()
                self.assertIsNone(index.select('base_velocity', 100.001, .1)['data'])
                velocity = index.select('base_velocity', 100.02, .1)
                self.assertFalse(velocity['valid'])
                self.assertEqual(velocity['data']['linear_velocity_m_s'][0], .08)
                self.assertEqual(index.select('action_base', 100., .1, True)['data']['vx'], .2)
                self.assertIsNone(index.select('base_velocity', 101., .1)['data'])
                observations, _ = required_channels(index, {'recording_settings': {'cameras': []}})
                self.assertNotIn('base_velocity', observations)
            finally:
                index.close()

    def test_storage_recovery_and_export_keep_feedback_file_and_old_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata = snapshot_artifacts({'instruction': '移动验证', 'scene': 'lab209', 'object_ids': '',
                'arm_joint_order': [], 'arm_config': {}, 'body_config': {},
                'recording_started_monotonic_s': 100., 'recording_settings': {'cameras': []}}, [])
            store = EpisodeStore(root/'raw', 8_000_000, 0, metadata)
            for i in range(4):
                store.event(event(100.+i*.05, i+1, vx=.1 if i else 0., x=i*.005))
            store.finish('L3_STOP', extra={'recording_requested_stop_monotonic_s': 100.2})
            manifest = verify_episode(store.path)
            self.assertEqual(manifest['stream_counts']['base_feedback'], 4)
            relative = 'observations/robot/base_feedback.jsonl'
            self.assertIn(relative, manifest['files'])
            report = json.loads((store.path/'quality/summary.json').read_text())
            self.assertTrue(report['base_localization_available'])
            recovered = recover_episode(store.path, root/'recovered', notice=lambda _: None)
            copy_path = Path(recovered['recovered_episode'])
            verify_episode(copy_path)
            self.assertEqual((copy_path/relative).read_bytes(), (store.path/relative).read_bytes())
            exported = export_episode(store.path, root/'training', notice=lambda _: None)
            export_path = Path(exported['directory'])
            schema = json.loads((export_path/'schema.json').read_text())
            self.assertEqual(schema['base_feedback_channels_present'], ['base_localization', 'base_odometry', 'base_velocity'])
            rows = [json.loads(line) for line in (export_path/'data/samples.jsonl').read_text().splitlines()]
            velocity = rows[1]['observation']['base_velocity']
            self.assertIsNotNone(velocity['data'])
            self.assertFalse(velocity['valid'])
            self.assertEqual(velocity['data']['header']['frame_id'], 'odom')
            self.assertEqual(rows[1]['observation']['base_localization']['data']['header']['frame_id'], 'robot_pose')

    def test_cpp_serializer_uses_real_sdk_types_preserves_precision_and_escapes(self):
        binary = os.environ.get('G1D_BASE_FEEDBACK_TEST_BIN')
        if not binary:
            self.skipTest('Compile tests/base_feedback_test.cpp and set G1D_BASE_FEEDBACK_TEST_BIN')
        result = subprocess.run([binary], capture_output=True, text=True, check=True, timeout=5)
        data = json.loads(result.stdout)
        odometry = data['odometry']
        self.assertEqual(odometry['header']['frame_id'], 'odom"\\\n')
        self.assertEqual(odometry['child_frame_id'], '')
        self.assertEqual(odometry['position_m'][0], -0.18556820020117926)
        self.assertEqual(odometry['linear_velocity_m_s'][0], .123456789123456)
        self.assertIsNone(odometry['angular_velocity_rad_s'][2])
        self.assertEqual(data['slam_state']['text'], 'connected\n"status"')


if __name__ == '__main__':
    unittest.main()
