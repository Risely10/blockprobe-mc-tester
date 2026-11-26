#include "proxy.hpp"
#include "varint.hpp"

#include <arpa/inet.h>
#include <atomic>
#include <chrono>
#include <cstring>
#include <iostream>
#include <limits>
#include <netinet/in.h>
#include <sys/socket.h>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

int g_failures = 0;

#define ASSERT_TRUE(cond, msg)                                                 \
    do {                                                                       \
        if (!(cond)) {                                                         \
            std::cerr << "FAIL [" << __FILE__ << ":" << __LINE__ << "] "       \
                      << (msg) << "\n";                                        \
            ++g_failures;                                                      \
        }                                                                      \
    } while (0)

void test_varint_roundtrips() {
    const std::vector<int32_t> values = {
        0, 1, 2, 127, 128, 255, 2097151, 25565,
        std::numeric_limits<int32_t>::max(),
        -1, -2147483648
    };
    for (int32_t v : values) {
        auto encoded = blockprobe::encode_varint(v);
        ASSERT_TRUE(!encoded.empty() && encoded.size() <= 5, "VarInt length 1..5");
        auto decoded = blockprobe::decode_varint(encoded.data(), encoded.size());
        ASSERT_TRUE(decoded.ok, "VarInt decode ok");
        ASSERT_TRUE(!decoded.incomplete, "VarInt decode complete");
        ASSERT_TRUE(decoded.value == v, "VarInt roundtrip value match");
        ASSERT_TRUE(decoded.bytes_read == encoded.size(), "VarInt bytes_read match");
    }
}

void test_varint_errors_and_incomplete() {
    // 6-byte overlong VarInt should fail immediately.
    const uint8_t overlong[6] = {0x80, 0x80, 0x80, 0x80, 0x80, 0x01};
    auto res = blockprobe::decode_varint(overlong, sizeof(overlong));
    ASSERT_TRUE(!res.ok && !res.incomplete, "Overlong VarInt rejected");

    // 5th byte overflow bits set (0xF0) should fail.
    const uint8_t overflow_5th[5] = {0x80, 0x80, 0x80, 0x80, 0x10};
    auto res_ov = blockprobe::decode_varint(overflow_5th, sizeof(overflow_5th));
    ASSERT_TRUE(!res_ov.ok && !res_ov.incomplete, "5th-byte VarInt overflow rejected");

    // Incomplete VarInt (continuation bit set, truncated stream).
    const uint8_t partial[2] = {0x80, 0x81};
    auto res_part = blockprobe::decode_varint(partial, sizeof(partial));
    ASSERT_TRUE(!res_part.ok && res_part.incomplete, "Incomplete VarInt flagged");
}

void test_frame_inspection() {
    // Valid frame: length=3, payload={0x00, 0x01, 0x02}
    const uint8_t valid_frame[4] = {0x03, 0x00, 0x01, 0x02};
    auto f1 = blockprobe::inspect_frame(valid_frame, sizeof(valid_frame), 1024);
    ASSERT_TRUE(f1.status == blockprobe::FrameStatus::Valid, "Valid frame status");
    ASSERT_TRUE(f1.payload_length == 3, "Valid frame payload length");
    ASSERT_TRUE(f1.total_frame_bytes == 4, "Valid frame total bytes");

    // Oversized frame: length=5000 when max=1024
    auto len_bytes = blockprobe::encode_varint(5000);
    auto f2 = blockprobe::inspect_frame(len_bytes.data(), len_bytes.size(), 1024);
    ASSERT_TRUE(f2.status == blockprobe::FrameStatus::OversizedFrame, "Oversized frame flagged");

    // Truncated frame: length=10, only 2 payload bytes available
    const uint8_t trunc_frame[3] = {0x0A, 0x01, 0x02};
    auto f3 = blockprobe::inspect_frame(trunc_frame, sizeof(trunc_frame), 1024);
    ASSERT_TRUE(f3.status == blockprobe::FrameStatus::Incomplete, "Truncated frame incomplete");
}

void test_deterministic_fault_injection() {
    const uint8_t sample[8] = {0x07, 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06};
    std::mt19937 rng_a(1337);
    std::mt19937 rng_b(1337);
    auto out_a = blockprobe::apply_fault_to_chunk(sample, sizeof(sample), 100.0, 100.0, rng_a);
    auto out_b = blockprobe::apply_fault_to_chunk(sample, sizeof(sample), 100.0, 100.0, rng_b);
    ASSERT_TRUE(out_a.truncated && out_a.corrupted, "Fault flags set at 100%");
    ASSERT_TRUE(out_a.data == out_b.data, "Same seed yields identical fault bytes");
    ASSERT_TRUE(out_a.data.size() < sizeof(sample), "Truncated size smaller than input");
}

void test_loopback_tcp_forwarding() {
    // Ephemeral echo server on 127.0.0.1:0
    int srv_fd = socket(AF_INET, SOCK_STREAM, 0);
    ASSERT_TRUE(srv_fd >= 0, "Create echo server socket");
    struct sockaddr_in srv_addr {};
    srv_addr.sin_family = AF_INET;
    srv_addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    srv_addr.sin_port = 0;
    ASSERT_TRUE(bind(srv_fd, reinterpret_cast<struct sockaddr*>(&srv_addr), sizeof(srv_addr)) == 0, "Bind echo server");
    socklen_t len = sizeof(srv_addr);
    ASSERT_TRUE(getsockname(srv_fd, reinterpret_cast<struct sockaddr*>(&srv_addr), &len) == 0, "Get echo server port");
    ASSERT_TRUE(listen(srv_fd, 4) == 0, "Listen echo server");
    uint16_t echo_port = ntohs(srv_addr.sin_port);

    std::atomic<bool> echo_done {false};
    std::thread echo_thread([&]() {
        int c = accept(srv_fd, nullptr, nullptr);
        if (c >= 0) {
            uint8_t buf[64];
            ssize_t n = recv(c, buf, sizeof(buf), 0);
            if (n > 0) {
                send(c, buf, static_cast<size_t>(n), 0);
            }
            close(c);
        }
        close(srv_fd);
        echo_done.store(true);
    });

    blockprobe::ProxyConfig cfg;
    cfg.listen_host = "127.0.0.1";
    cfg.listen_port = 0;
    cfg.target_host = "127.0.0.1";
    cfg.target_port = echo_port;
    blockprobe::TcpProxy proxy(cfg);
    ASSERT_TRUE(proxy.start(), "Start proxy on ephemeral port");

    std::atomic<bool> stop_proxy {false};
    std::thread proxy_thread([&]() { proxy.run(stop_proxy); });

    // Connect client through proxy and send a valid 4-byte Minecraft-framed packet
    int cli_fd = socket(AF_INET, SOCK_STREAM, 0);
    ASSERT_TRUE(cli_fd >= 0, "Create client socket");
    struct sockaddr_in p_addr {};
    p_addr.sin_family = AF_INET;
    p_addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    p_addr.sin_port = htons(proxy.bound_port());
    ASSERT_TRUE(connect(cli_fd, reinterpret_cast<struct sockaddr*>(&p_addr), sizeof(p_addr)) == 0, "Connect to proxy");

    const uint8_t frame[4] = {0x03, 0x00, 0x2A, 0x01};
    ASSERT_TRUE(send(cli_fd, frame, sizeof(frame), 0) == sizeof(frame), "Send frame via proxy");

    uint8_t recv_buf[4] {};
    ssize_t got = recv(cli_fd, recv_buf, sizeof(recv_buf), MSG_WAITALL);
    ASSERT_TRUE(got == 4, "Receive echoed frame from proxy");
    ASSERT_TRUE(std::memcmp(frame, recv_buf, 4) == 0, "Echoed frame matches byte-for-byte");

    close(cli_fd);
    std::this_thread::sleep_for(std::chrono::milliseconds(40));
    stop_proxy.store(true);
    proxy_thread.join();
    echo_thread.join();

    ASSERT_TRUE(proxy.stats().total_connections == 1, "Stats recorded 1 connection");
    ASSERT_TRUE(proxy.stats().packets_c2s == 1, "Stats recorded 1 valid C2S packet");
    ASSERT_TRUE(proxy.stats().bytes_c2s == 4 && proxy.stats().bytes_s2c == 4, "Stats recorded 4 bytes each way");
}

}  // namespace

int main() {
    test_varint_roundtrips();
    test_varint_errors_and_incomplete();
    test_frame_inspection();
    test_deterministic_fault_injection();
    test_loopback_tcp_forwarding();

    if (g_failures == 0) {
        std::cout << "ALL C++ PROXY TESTS PASSED (5/5 suites)\n";
        return 0;
    }
    std::cerr << g_failures << " assertion(s) failed.\n";
    return 1;
}
