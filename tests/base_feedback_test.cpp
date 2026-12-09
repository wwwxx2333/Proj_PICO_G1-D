// Pure message/cache/serialization checks. No ChannelFactory init or DDS traffic.
#include "../bridge/g1d_base_feedback.hpp"
#include <cassert>
#include <limits>

int main() {
    namespace bf = g1d::base_feedback;
    bf::Latest<bf::Odometry> cache;
    std::optional<bf::Sample<bf::Odometry>> sample;
    cache.TrySnapshot(sample);
    assert(!sample);
    bf::Odometry odometry;
    odometry.header().stamp().sec(1796632853);
    odometry.header().stamp().nanosec(471038423);
    odometry.header().frame_id("odom\"\\\n");
    odometry.child_frame_id("");
    odometry.pose().pose().position().x(-0.18556820020117926);
    odometry.pose().pose().orientation().w(1.0);
    odometry.twist().twist().linear().x(.123456789123456);
    odometry.twist().twist().angular().z(std::numeric_limits<double>::quiet_NaN());
    cache.Receive(odometry, 100.0);
    cache.TrySnapshot(sample);
    assert(sample->sample_id == 1 && sample->received_s == 100);
    assert(std::string(sample->stamp.status) == "first");
    cache.TrySnapshot(sample);  // No new packet: must not invent a new receipt.
    assert(sample->sample_id == 1 && sample->received_s == 100);
    cache.Receive(odometry, 100.1);
    cache.TrySnapshot(sample);
    assert(sample->sample_id == 2 && sample->stamp.repeated == 1);
    assert(sample->stamp.last_change_received_s == 100);
    odometry.header().stamp().sec(1796632800);
    cache.Receive(odometry, 100.2);
    cache.TrySnapshot(sample);
    assert(sample->stamp.backwards == 1);
    assert(std::string(sample->stamp.status) == "backward");
    odometry.header().stamp().sec(0);
    odometry.header().stamp().nanosec(0);
    cache.Receive(odometry, 100.3);
    cache.TrySnapshot(sample);
    assert(std::string(sample->stamp.status) == "invalid_or_zero");
    odometry.header().stamp().sec(1796632854);
    cache.Receive(odometry, 100.4);
    cache.TrySnapshot(sample);
    assert(std::string(sample->stamp.status) == "advanced");

    std::ostringstream payload;
    payload << std::setprecision(17) << "{\"odometry\":";
    bf::Write(payload, *sample);
    bf::Sample<bf::Localization> pose;
    pose.sample_id = 1; pose.received_s = 100.4;
    pose.message.header().stamp().sec(1796632854);
    pose.message.header().frame_id("robot_pose");
    pose.message.pose().orientation().w(1);
    pose.stamp.Update(pose.message.header(), pose.received_s);
    payload << ",\"localization\":"; bf::Write(payload, pose);
    bf::Sample<bf::SlamState> slam;
    slam.sample_id = 1; slam.received_s = 100.3;
    slam.message.data("connected\n\"status\"");
    payload << ",\"slam_state\":"; bf::Write(payload, slam);
    payload << '}';
    std::cout << payload.str() << '\n';
    return 0;
}
