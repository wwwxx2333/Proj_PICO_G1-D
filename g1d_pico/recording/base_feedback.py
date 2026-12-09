"""Quality and motion-range summaries for read-only base observations.

Receipt/numeric validity never establishes sensor accuracy or a calibrated frame.
Source ROS stamps are archived without assuming their clock matches PC2.
"""
import math
from collections import Counter


def finite_vector(value, size):
    return (isinstance(value, list) and len(value) == size
            and all(type(x) in (int, float) and math.isfinite(x) for x in value))


def receipt_status(sample, when, max_age):
    source = sample.get('received_monotonic_s') if isinstance(sample, dict) else None
    if (type(source) not in (float, int) or not math.isfinite(source) or source <= 0
            or type(when) not in (float, int) or not math.isfinite(when)):
        return {'valid': False, 'age_s': None, 'reason': 'not_received'}
    age = when - source
    return {'valid': 0 <= age <= max_age, 'age_s': age,
            'reason': 'ok' if 0 <= age <= max_age else 'future_time' if age < 0 else 'stale'}


def stamped_status(sample, when, max_age):
    result = receipt_status(sample, when, max_age)
    progress = (sample or {}).get('stamp_progress', {})
    stamp_state = progress.get('status', 'missing')
    result['source_stamp_status'] = stamp_state
    result['source_clock_sync_verified'] = False
    if stamp_state not in ('first', 'advanced', 'repeated'):
        result.update(valid=False, reason='source_stamp_' + stamp_state)
    elif result['valid']:
        changed = receipt_status({'received_monotonic_s': progress.get(
            'last_change_received_monotonic_s')}, when, max_age)
        if not changed['valid']:
            result.update(valid=False, reason='source_stamp_not_advancing')
    return result


def pose_status(sample, when, max_age):
    result = stamped_status(sample, when, max_age)
    sample = sample or {}
    quaternion = sample.get('orientation_xyzw')
    numeric = (finite_vector(sample.get('position_m'), 3)
               and finite_vector(quaternion, 4)
               and abs(sum(x*x for x in quaternion) - 1) <= .02)
    frame = sample.get('header', {}).get('frame_id')
    result.update(value_valid=numeric, frame_known=isinstance(frame, str) and bool(frame.strip()),
                  physical_accuracy_verified=False)
    if not numeric:
        result.update(valid=False, reason='invalid_or_missing_pose')
    elif not result['frame_known']:
        result.update(valid=False, reason='pose_frame_unknown')
    return result


def velocity_status(sample, when, max_age):
    result = stamped_status(sample, when, max_age)
    sample = sample or {}
    numeric = (finite_vector(sample.get('linear_velocity_m_s'), 3)
               and finite_vector(sample.get('angular_velocity_rad_s'), 3))
    frame = sample.get('child_frame_id')
    result.update(value_valid=numeric, message_valid=result['valid'] and numeric,
                  frame_known=isinstance(frame, str) and bool(frame.strip()),
                  measured_source_verified=False)
    if not numeric:
        result.update(valid=False, reason='invalid_or_missing_velocity')
    elif not result['frame_known']:
        # Preserve the raw velocity even if its coordinate frame is unspecified.
        result.update(valid=False, reason='velocity_frame_unknown')
    return result


def source_quality(data, when, max_age):
    odometry = data.get('odometry')
    localization = data.get('localization')
    slam = data.get('slam_state')
    status = receipt_status(slam, when, max(2.5, max_age))  # SLAM status is about 1 Hz.
    status['reported_state'] = (slam or {}).get('text')
    # "connected" is not evidence of tracking accuracy; do not gate pose on it.
    return {'odometry_pose': pose_status(odometry, when, max_age),
            'velocity': velocity_status(odometry, when, max_age),
            'localization': pose_status(localization, when, max_age),
            'slam_state': status}


class BaseFeedbackSummary:
    """Bounded per-episode statistics; repeated cached snapshots are not new samples."""
    def __init__(self):
        self.rows = 0
        self.sources = {}
        self.last_identity = {}
        self.last_received = {}
        self.last_pose = {}
        self.subscriptions = {}

    def observe(self, event):
        if event.get('stream') != 'base_feedback':
            return
        self.rows += 1
        data = event['data']
        self.subscriptions = data.get('subscriptions', {})
        quality = event.get('quality', {}).get('sources', {})
        for name in ('odometry', 'localization', 'slam_state'):
            stats = self.sources.setdefault(name, {
                'observed_unique_samples': 0, 'missing_snapshot_rows': 0,
                'frame_ids': [], 'child_frame_ids': [], 'source_stamp_status_counts': Counter(),
                'ranges': {}, 'pose_changed_samples': 0, 'nonzero_velocity_samples': 0,
                'velocity_message_valid_rows': 0, 'pose_message_valid_rows': 0,
                'zero_covariance_samples': 0, 'max_observed_receive_gap_s': 0.0,
                'reported_states': Counter(),
            })
            sample = data.get(name)
            if not isinstance(sample, dict):
                stats['missing_snapshot_rows'] += 1
                continue
            if name == 'odometry':
                stats['velocity_message_valid_rows'] += bool(quality.get('velocity', {}).get('message_valid'))
            pose_key = 'odometry_pose' if name == 'odometry' else 'localization'
            if name != 'slam_state':
                stats['pose_message_valid_rows'] += bool(quality.get(pose_key, {}).get('valid'))
            identity = (event.get('producer'), sample.get('sample_id'))
            if self.last_identity.get(name) == identity:
                continue
            self.last_identity[name] = identity
            stats['observed_unique_samples'] += 1
            received = sample.get('received_monotonic_s')
            if type(received) in (float, int) and math.isfinite(received):
                previous = self.last_received.get(name, received)
                stats['max_observed_receive_gap_s'] = max(stats['max_observed_receive_gap_s'], received - previous)
                self.last_received[name] = received
            for key, frame in (('frame_ids', sample.get('header', {}).get('frame_id')),
                               ('child_frame_ids', sample.get('child_frame_id'))):
                if frame is not None and frame not in stats[key] and len(stats[key]) < 32:
                    stats[key].append(frame)  # Empty string is preserved as evidence.
            progress = sample.get('stamp_progress', {}).get('status')
            if progress:
                stats['source_stamp_status_counts'][progress] += 1
            if name == 'slam_state':
                text = sample.get('text', '')
                # Status values are diagnostic and must not grow without bound.
                label = text if len(text) <= 256 and (text in stats['reported_states'] or len(stats['reported_states']) < 32) else '<other>'
                stats['reported_states'][label] += 1
                continue
            for field, size in (('position_m', 3), ('linear_velocity_m_s', 3), ('angular_velocity_rad_s', 3)):
                vector = sample.get(field)
                if not finite_vector(vector, size):
                    continue
                bounds = stats['ranges'].setdefault(field, {'min': vector[:], 'max': vector[:]})
                bounds['min'] = [min(a, b) for a, b in zip(bounds['min'], vector)]
                bounds['max'] = [max(a, b) for a, b in zip(bounds['max'], vector)]
            position, rotation = sample.get('position_m'), sample.get('orientation_xyzw')
            if finite_vector(position, 3) and finite_vector(rotation, 4):
                pose = position + rotation
                previous = self.last_pose.get(name, pose)
                stats['pose_changed_samples'] += any(abs(a-b) > 1e-6 for a, b in zip(previous, pose))
                self.last_pose[name] = pose
            if name == 'odometry':
                vectors = [sample.get('linear_velocity_m_s'), sample.get('angular_velocity_rad_s')]
                stats['nonzero_velocity_samples'] += (all(finite_vector(v, 3) for v in vectors)
                    and any(abs(x) > 1e-4 for v in vectors for x in v))
                covariance = [sample.get('pose_covariance'), sample.get('twist_covariance')]
                stats['zero_covariance_samples'] += (all(finite_vector(v, 36) for v in covariance)
                    and all(x == 0 for v in covariance for x in v))

    def report(self):
        return {'snapshot_rows': self.rows, 'sources': self.sources,
                'subscriptions': self.subscriptions,
                'measured_velocity_verified': False, 'map_frame_transform_verified': False,
                'note': 'Ranges describe received messages, not independent motion truth. Zero covariance is not validated zero error. Empty child_frame_id stays unknown.'}
