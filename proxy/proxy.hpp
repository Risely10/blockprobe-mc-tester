#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <deque>
#include <random>
#include <string>
#include <vector>

namespace blockprobe {

struct ProxyConfig {
    std::string listen_host = "0.0.0.0";
    uint16_t listen_port = 25577;
    std::string target_host = "127.0.0.1";
    uint16_t target_port = 25565;
    int delay_ms = 0;
    int jitter_ms = 0;
    double truncate_pct = 0.0;
    double corrupt_pct = 0.0;
    uint32_t seed = 42;
    int32_t max_frame_bytes = 2 * 1024 * 1024;
    bool strict_framing = false;
    std::string stats_out;
};

struct ProxyStats {
    uint64_t total_connections = 0;
    uint64_t active_connections = 0;
    uint64_t packets_c2s = 0;
    uint64_t packets_s2c = 0;
    uint64_t bytes_c2s = 0;
    uint64_t bytes_s2c = 0;
    uint64_t malformed_frames = 0;
    uint64_t oversized_frames = 0;
    uint64_t dropped_strict_frames = 0;
    uint64_t injected_truncations = 0;
    uint64_t injected_corruptions = 0;
    uint64_t connect_errors = 0;
    uint64_t forward_samples = 0;
    double total_forward_overhead_us = 0.0;
    double max_forward_overhead_us = 0.0;

    std::string to_json() const;
};

struct FaultOutcome {
    std::vector<uint8_t> data;
    bool truncated = false;
    bool corrupted = false;
};

FaultOutcome apply_fault_to_chunk(
    const uint8_t* data,
    size_t len,
    double truncate_pct,
    double corrupt_pct,
    std::mt19937& rng);

class TcpProxy {
public:
    explicit TcpProxy(ProxyConfig config);
    ~TcpProxy();

    TcpProxy(const TcpProxy&) = delete;
    TcpProxy& operator=(const TcpProxy&) = delete;

    // Bind listening socket (returns false on error). Useful so callers/tests can bind ephemeral port 0.
    bool start();
    uint16_t bound_port() const { return bound_port_; }

    // Run poll loop until stop_flag becomes true (or stop() is called).
    void run(std::atomic<bool>& stop_flag);

    const ProxyStats& stats() const { return stats_; }
    bool write_stats_file() const;

private:
    struct PendingChunk {
        std::vector<uint8_t> bytes;
        size_t offset = 0;
        std::chrono::steady_clock::time_point ready_at;
    };

    struct Connection {
        int id = 0;
        int client_fd = -1;
        int server_fd = -1;
        bool client_eof = false;
        bool server_eof = false;
        bool close_requested = false;
        std::vector<uint8_t> c2s_inspect_buf;
        std::deque<PendingChunk> to_server;
        std::deque<PendingChunk> to_client;
    };

    ProxyConfig config_;
    ProxyStats stats_;
    int listen_fd_ = -1;
    uint16_t bound_port_ = 0;
    int next_conn_id_ = 1;
    std::mt19937 rng_;

    int connect_upstream() const;
    void accept_new_clients(std::vector<Connection>& conns);
    void inspect_client_frames(Connection& conn, const uint8_t* data, size_t len);
    void queue_chunk(
        std::deque<PendingChunk>& queue,
        std::vector<uint8_t> bytes,
        bool inject_faults);
    int compute_delay_ms();
    static void close_connection(Connection& conn);
};

}  // namespace blockprobe
