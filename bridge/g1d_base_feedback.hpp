#pragma once
// Read-only DDS observation, separate from AGV commands and control guards.
// Buffers hold one message each. The control thread never waits for a callback.
#include "g1d_dds_channel.hpp"
#include "g1d_recording.hpp"

#include <unitree/idl/ros2/Odometry_.hpp>
#include <unitree/idl/ros2/PoseStamped_.hpp>
#include <unitree/idl/ros2/String_.hpp>
#include <chrono>
#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <type_traits>

namespace g1d {
namespace base_feedback {
using Odometry = nav_msgs::msg::dds_::Odometry_;
using Localization = geometry_msgs::msg::dds_::PoseStamped_;
using SlamState = std_msgs::msg::dds_::String_;

inline double MonotonicSeconds() {
    return std::chrono::duration<double>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
}

inline void String(std::ostream& out, const std::string& text) {
    // Frame IDs and status text come from DDS, not from a JSON-safe constant.
    constexpr char hex[] = "0123456789abcdef";
    out << '"';
    for (unsigned char c : text) {
        if (c == '"' || c == '\\') out << '\\' << c;
        else if (c < 0x20) out << "\\u00" << hex[c >> 4] << hex[c & 15];
        else out << c;
    }
    out << '"';
}

template<class Vector> void Vector3(std::ostream& out, const Vector& value) {
    out << '['; JsonNumber(out, value.x());
    out << ','; JsonNumber(out, value.y());
    out << ','; JsonNumber(out, value.z()); out << ']';
}

template<class Pose> void PoseFields(std::ostream& out, const Pose& pose) {
    out << ",\"position_m\":"; Vector3(out, pose.position());
    const auto& q = pose.orientation();
    out << ",\"orientation_xyzw\":[";
    JsonNumber(out, q.x()); out << ','; JsonNumber(out, q.y()); out << ',';
    JsonNumber(out, q.z()); out << ','; JsonNumber(out, q.w()); out << ']';
}

struct StampProgress {
    int64_t stamp_ns = 0;
    double last_change_received_s = 0;
    unsigned repeated = 0, backwards = 0;
    const char* status = "missing";

    template<class Header> void Update(const Header& header, double received_s) {
        const auto sec = header.stamp().sec();
        const auto ns = header.stamp().nanosec();
        if (sec < 0 || ns >= 1000000000u || (sec == 0 && ns == 0)) {
            status = "invalid_or_zero";
            return;
        }
        const int64_t next = int64_t(sec)*1000000000LL + ns;
        if (!stamp_ns) status = "first";
        else if (next == stamp_ns) { status = "repeated"; ++repeated; }
        else if (next < stamp_ns) { status = "backward"; ++backwards; }
        else status = "advanced";
        if (next != stamp_ns) last_change_received_s = received_s;
        stamp_ns = next;
    }
};

template<class Message> struct Sample {
    Message message;
    uint64_t sample_id = 0;  // Local DDS callback count, not a sensor frame ID.
    double received_s = 0;
    StampProgress stamp;
};

template<class Message> class Latest {
public:
    void Receive(const Message& message, double received_s) {
        std::lock_guard<std::mutex> lock(mutex_);
        sample_.message = message;
        ++sample_.sample_id;
        sample_.received_s = received_s;
        if constexpr (!std::is_same<Message, SlamState>::value)
            sample_.stamp.Update(message.header(), received_s);
    }

    void TrySnapshot(std::optional<Sample<Message>>& previous) {
        std::unique_lock<std::mutex> lock(mutex_, std::try_to_lock);
        if (lock.owns_lock() && sample_.sample_id) previous = sample_;
        // Retain the previous snapshot and its ORIGINAL timestamp on contention.
    }
private:
    std::mutex mutex_;
    Sample<Message> sample_;
};

template<class Message> void Header(std::ostream& out, const Sample<Message>& sample,
                                   const char* topic) {
    out << "{\"topic\":"; String(out, topic);
    out << ",\"sample_id\":" << sample.sample_id
        << ",\"received_monotonic_s\":" << sample.received_s;
    const auto& h = sample.message.header();
    out << ",\"header\":{\"stamp\":{\"sec\":" << h.stamp().sec()
        << ",\"nanosec\":" << h.stamp().nanosec() << "},\"frame_id\":";
    String(out, h.frame_id()); out << '}';
    out << ",\"stamp_progress\":{\"status\":"; String(out, sample.stamp.status);
    out << ",\"last_change_received_monotonic_s\":" << sample.stamp.last_change_received_s
        << ",\"repeated_count\":" << sample.stamp.repeated
        << ",\"backward_count\":" << sample.stamp.backwards << '}';
}

inline void Write(std::ostream& out, const Sample<Odometry>& sample) {
    Header(out, sample, "rt/agv/odom");
    const auto& message = sample.message;
    out << ",\"child_frame_id\":"; String(out, message.child_frame_id());
    PoseFields(out, message.pose().pose());
    out << ",\"pose_covariance\":"; JsonOptionalArray(out, message.pose().covariance());
    out << ",\"linear_velocity_m_s\":"; Vector3(out, message.twist().twist().linear());
    out << ",\"angular_velocity_rad_s\":"; Vector3(out, message.twist().twist().angular());
    out << ",\"twist_covariance\":"; JsonOptionalArray(out, message.twist().covariance());
    out << '}';
}

inline void Write(std::ostream& out, const Sample<Localization>& sample) {
    Header(out, sample, "rt/robot_pose");
    PoseFields(out, sample.message.pose()); out << '}';
}

inline void Write(std::ostream& out, const Sample<SlamState>& sample) {
    out << "{\"topic\":\"rt/slamware_ros_sdk_server_node/state\",\"sample_id\":"
        << sample.sample_id << ",\"received_monotonic_s\":" << sample.received_s
        << ",\"source_stamp\":null,\"text\":";
    String(out, sample.message.data()); out << '}';
}

template<class Message> class Subscription {
public:
    void Start(const char* topic) noexcept {
        try {
            auto buffer = buffer_;
            channel_.Subscribe(topic, [buffer](const void* message) {
                try { buffer->Receive(*static_cast<const Message*>(message), MonotonicSeconds()); }
                catch (...) { /* Optional observation must never affect motion. */ }
            });
            subscribed_ = true;
        } catch (const std::exception& error) {
            error_ = error.what();
            std::cerr << "BASE FEEDBACK subscription unavailable: " << topic << ": " << error_ << '\n';
        }
    }

    void Snapshot(std::ostream& out) {
        buffer_->TrySnapshot(snapshot_);
        if (snapshot_) Write(out, *snapshot_);
        else out << "null";
    }

    void Status(std::ostream& out) const {
        out << "{\"subscribed\":" << (subscribed_ ? "true" : "false") << ",\"error\":";
        if (error_.empty()) out << "null";
        else String(out, error_);
        out << '}';
    }
private:
    // channel_ is destroyed first; callbacks keep their buffer alive until close.
    std::shared_ptr<Latest<Message>> buffer_ = std::make_shared<Latest<Message>>();
    std::optional<Sample<Message>> snapshot_;
    bool subscribed_ = false;
    std::string error_;
    ClosingChannel<Message> channel_;
};

class Observer {
public:
    explicit Observer(bool enabled) : enabled_(enabled) {
        if (!enabled_) return;
        odometry_.Start("rt/agv/odom");
        localization_.Start("rt/robot_pose");
        slam_.Start("rt/slamware_ros_sdk_server_node/state");
        std::cerr << "BASE FEEDBACK enabled (recording only): agv/odom, robot_pose, SLAM state; "
                     "receipt validity is not measurement verification.\n";
    }

    void Record(RecordingSink& sink) noexcept {
        if (!enabled_) return;
        try {
            std::ostringstream row;
            row << std::setprecision(17) << "{\"schema\":\"g1d-base-feedback-v1\",\"odometry\":";
            odometry_.Snapshot(row);
            row << ",\"localization\":"; localization_.Snapshot(row);
            row << ",\"slam_state\":"; slam_.Snapshot(row);
            row << ",\"subscriptions\":{\"odometry\":"; odometry_.Status(row);
            row << ",\"localization\":"; localization_.Status(row);
            row << ",\"slam_state\":"; slam_.Status(row);
            row << "}}";
            sink.Send("base_feedback", row.str(), MonotonicSeconds());
        } catch (...) { /* Drop this observation; no retries or control fault. */ }
    }
private:
    bool enabled_;
    Subscription<Odometry> odometry_;
    Subscription<Localization> localization_;
    Subscription<SlamState> slam_;
};
} // namespace base_feedback
} // namespace g1d
