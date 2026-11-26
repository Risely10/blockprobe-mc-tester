#include "proxy.hpp"
#include "varint.hpp"

#include <arpa/inet.h>
#include <array>
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <netdb.h>
#include <poll.h>
#include <sstream>
#include <sys/socket.h>
#include <unistd.h>

namespace blockprobe {

namespace {

bool set_nonblocking(int fd) {
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags < 0) return false;
    return fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

}  // namespace

std::string ProxyStats::to_json() const {
    double avg_us = forward_samples > 0
        ? (total_forward_overhead_us / static_cast<double>(forward_samples))
        : 0.0;
    std::ostringstream oss;
    oss << "{\n"
        << "  \"total_connections\": " << total_connections << ",\n"
        << "  \"active_connections\": " << active_connections << ",\n"
        << "  \"packets_c2s\": " << packets_c2s << ",\n"
        << "  \"packets_s2c\": " << packets_s2c << ",\n"
        << "  \"bytes_c2s\": " << bytes_c2s << ",\n"
        << "  \"bytes_s2c\": " << bytes_s2c << ",\n"
        << "  \"malformed_frames\": " << malformed_frames << ",\n"
        << "  \"oversized_frames\": " << oversized_frames << ",\n"
        << "  \"dropped_strict_frames\": " << dropped_strict_frames << ",\n"
        << "  \"injected_truncations\": " << injected_truncations << ",\n"
        << "  \"injected_corruptions\": " << injected_corruptions << ",\n"
        << "  \"connect_errors\": " << connect_errors << ",\n"
        << "  \"avg_forward_overhead_us\": " << avg_us << ",\n"
        << "  \"max_forward_overhead_us\": " << max_forward_overhead_us << "\n"
        << "}\n";
    return oss.str();
}

FaultOutcome apply_fault_to_chunk(
    const uint8_t* data,
    size_t len,
    double truncate_pct,
    double corrupt_pct,
    std::mt19937& rng) {
    FaultOutcome outcome;
    if (data == nullptr || len == 0) {
        return outcome;
    }
    outcome.data.assign(data, data + len);

    std::uniform_real_distribution<double> pct_dist(0.0, 100.0);
    if (truncate_pct > 0.0 && len > 2 && pct_dist(rng) < truncate_pct) {
        std::uniform_int_distribution<size_t> cut_dist(1, len - 1);
        size_t new_len = cut_dist(rng);
        outcome.data.resize(new_len);
        outcome.truncated = true;
    }

    if (corrupt_pct > 0.0 && !outcome.data.empty() && pct_dist(rng) < corrupt_pct) {
        std::uniform_int_distribution<size_t> idx_dist(0, outcome.data.size() - 1);
        std::uniform_int_distribution<int> bit_dist(0, 7);
        size_t idx = idx_dist(rng);
        uint8_t mask = static_cast<uint8_t>(1u << bit_dist(rng));
        outcome.data[idx] ^= mask;
        outcome.corrupted = true;
    }

    return outcome;
}

TcpProxy::TcpProxy(ProxyConfig config)
    : config_(std::move(config)), rng_(config_.seed) {}

TcpProxy::~TcpProxy() {
    if (listen_fd_ >= 0) {
        close(listen_fd_);
        listen_fd_ = -1;
    }
}

bool TcpProxy::start() {
    struct addrinfo hints {};
    struct addrinfo* res = nullptr;
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_flags = AI_PASSIVE;

    std::string port_str = std::to_string(config_.listen_port);
    int rc = getaddrinfo(
        config_.listen_host.empty() ? nullptr : config_.listen_host.c_str(),
        port_str.c_str(),
        &hints,
        &res);
    if (rc != 0) {
        std::cerr << "[proxy] getaddrinfo failed: " << gai_strerror(rc) << "\n";
        return false;
    }

    int fd = -1;
    for (auto* p = res; p != nullptr; p = p->ai_next) {
        fd = socket(p->ai_family, p->ai_socktype, p->ai_protocol);
        if (fd < 0) continue;

        int yes = 1;
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));

        if (bind(fd, p->ai_addr, p->ai_addrlen) == 0) {
            break;
        }
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);

    if (fd < 0) {
        std::perror("[proxy] bind");
        return false;
    }

    if (!set_nonblocking(fd)) {
        std::perror("[proxy] nonblock");
        close(fd);
        return false;
    }

    if (listen(fd, 256) < 0) {
        std::perror("[proxy] listen");
        close(fd);
        return false;
    }

    struct sockaddr_in bound_addr {};
    socklen_t addr_len = sizeof(bound_addr);
    if (getsockname(fd, reinterpret_cast<struct sockaddr*>(&bound_addr), &addr_len) == 0) {
        bound_port_ = ntohs(bound_addr.sin_port);
    } else {
        bound_port_ = config_.listen_port;
    }

    listen_fd_ = fd;
    return true;
}

int TcpProxy::connect_upstream() const {
    struct addrinfo hints {};
    struct addrinfo* res = nullptr;
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;

    std::string port_str = std::to_string(config_.target_port);
    int rc = getaddrinfo(config_.target_host.c_str(), port_str.c_str(), &hints, &res);
    if (rc != 0) {
        return -1;
    }

    int fd = -1;
    for (auto* p = res; p != nullptr; p = p->ai_next) {
        fd = socket(p->ai_family, p->ai_socktype, p->ai_protocol);
        if (fd < 0) continue;
        if (connect(fd, p->ai_addr, p->ai_addrlen) == 0) {
            break;
        }
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);

    if (fd >= 0 && !set_nonblocking(fd)) {
        close(fd);
        return -1;
    }
    return fd;
}

int TcpProxy::compute_delay_ms() {
    if (config_.delay_ms <= 0 && config_.jitter_ms <= 0) {
        return 0;
    }
    int jitter = 0;
    if (config_.jitter_ms > 0) {
        std::uniform_int_distribution<int> dist(-config_.jitter_ms, config_.jitter_ms);
        jitter = dist(rng_);
    }
    int total = config_.delay_ms + jitter;
    return total > 0 ? total : 0;
}

void TcpProxy::queue_chunk(
    std::deque<PendingChunk>& queue,
    std::vector<uint8_t> bytes,
    bool inject_faults) {
    if (bytes.empty()) return;

    if (inject_faults && (config_.truncate_pct > 0.0 || config_.corrupt_pct > 0.0)) {
        FaultOutcome outcome = apply_fault_to_chunk(
            bytes.data(),
            bytes.size(),
            config_.truncate_pct,
            config_.corrupt_pct,
            rng_);
        if (outcome.truncated) ++stats_.injected_truncations;
        if (outcome.corrupted) ++stats_.injected_corruptions;
        bytes = std::move(outcome.data);
    }

    int delay = compute_delay_ms();
    PendingChunk chunk;
    chunk.bytes = std::move(bytes);
    chunk.offset = 0;
    chunk.ready_at = std::chrono::steady_clock::now() + std::chrono::milliseconds(delay);
    queue.push_back(std::move(chunk));
}

void TcpProxy::inspect_client_frames(Connection& conn, const uint8_t* data, size_t len) {
    conn.c2s_inspect_buf.insert(conn.c2s_inspect_buf.end(), data, data + len);

    // Keep bounded inspection buffer so huge flood streams cannot exhaust memory.
    while (!conn.c2s_inspect_buf.empty()) {
        FrameCheckResult check = inspect_frame(
            conn.c2s_inspect_buf.data(),
            conn.c2s_inspect_buf.size(),
            config_.max_frame_bytes);

        if (check.status == FrameStatus::Incomplete) {
            if (conn.c2s_inspect_buf.size() > static_cast<size_t>(config_.max_frame_bytes)) {
                conn.c2s_inspect_buf.clear();
            }
            break;
        }
        if (check.status == FrameStatus::MalformedVarInt) {
            ++stats_.malformed_frames;
            if (config_.strict_framing) {
                ++stats_.dropped_strict_frames;
                conn.close_requested = true;
            }
            conn.c2s_inspect_buf.clear();
            break;
        }
        if (check.status == FrameStatus::OversizedFrame) {
            ++stats_.oversized_frames;
            if (config_.strict_framing) {
                ++stats_.dropped_strict_frames;
                conn.close_requested = true;
            }
            conn.c2s_inspect_buf.clear();
            break;
        }

        // Valid Minecraft packet frame observed.
        ++stats_.packets_c2s;
        conn.c2s_inspect_buf.erase(
            conn.c2s_inspect_buf.begin(),
            conn.c2s_inspect_buf.begin() + static_cast<std::ptrdiff_t>(check.total_frame_bytes));
    }
}

void TcpProxy::accept_new_clients(std::vector<Connection>& conns) {
    while (true) {
        struct sockaddr_in cli_addr {};
        socklen_t cli_len = sizeof(cli_addr);
        int cfd = accept(listen_fd_, reinterpret_cast<struct sockaddr*>(&cli_addr), &cli_len);
        if (cfd < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
            break;
        }
        if (!set_nonblocking(cfd)) {
            close(cfd);
            continue;
        }

        int sfd = connect_upstream();
        if (sfd < 0) {
            ++stats_.connect_errors;
            close(cfd);
            continue;
        }

        Connection conn;
        conn.id = next_conn_id_++;
        conn.client_fd = cfd;
        conn.server_fd = sfd;
        conns.push_back(std::move(conn));
        ++stats_.total_connections;
        ++stats_.active_connections;
    }
}

void TcpProxy::close_connection(Connection& conn) {
    if (conn.client_fd >= 0) {
        close(conn.client_fd);
        conn.client_fd = -1;
    }
    if (conn.server_fd >= 0) {
        close(conn.server_fd);
        conn.server_fd = -1;
    }
}

bool TcpProxy::write_stats_file() const {
    if (config_.stats_out.empty()) return true;
    std::string tmp_path = config_.stats_out + ".tmp";
    std::ofstream out(tmp_path, std::ios::trunc);
    if (!out.is_open()) return false;
    out << stats_.to_json();
    out.close();
    return std::rename(tmp_path.c_str(), config_.stats_out.c_str()) == 0;
}

void TcpProxy::run(std::atomic<bool>& stop_flag) {
    std::vector<Connection> conns;
    auto last_stats_flush = std::chrono::steady_clock::now();
    std::array<uint8_t, 16384> io_buf {};

    while (!stop_flag.load()) {
        std::vector<pollfd> pfds;
        pfds.reserve(1 + conns.size() * 2);
        pfds.push_back({listen_fd_, POLLIN, 0});

        auto now = std::chrono::steady_clock::now();
        for (const auto& c : conns) {
            short c_events = c.client_eof ? 0 : POLLIN;
            if (!c.to_client.empty() && c.to_client.front().ready_at <= now) {
                c_events |= POLLOUT;
            }
            pfds.push_back({c.client_fd, c_events, 0});

            short s_events = c.server_eof ? 0 : POLLIN;
            if (!c.to_server.empty() && c.to_server.front().ready_at <= now) {
                s_events |= POLLOUT;
            }
            pfds.push_back({c.server_fd, s_events, 0});
        }

        int timeout_ms = (config_.delay_ms > 0) ? 5 : 25;
        int ready = poll(pfds.data(), static_cast<nfds_t>(pfds.size()), timeout_ms);
        if (ready < 0) {
            if (errno == EINTR) continue;
            break;
        }

        if (pfds[0].revents & POLLIN) {
            accept_new_clients(conns);
        }

        now = std::chrono::steady_clock::now();
        size_t existing_count = (pfds.size() - 1) / 2;
        for (size_t i = 0; i < existing_count; ++i) {
            auto& conn = conns[i];
            short c_rev = pfds[1 + i * 2].revents;
            short s_rev = pfds[2 + i * 2].revents;

            if ((c_rev & (POLLERR | POLLNVAL)) || (s_rev & (POLLERR | POLLNVAL))) {
                conn.close_requested = true;
            }

            // Read from client -> inspect -> queue to server (drain POLLIN before checking POLLHUP)
            if (!conn.close_requested && !conn.client_eof && (c_rev & POLLIN)) {
                auto t0 = std::chrono::steady_clock::now();
                ssize_t n = recv(conn.client_fd, io_buf.data(), io_buf.size(), 0);
                if (n > 0) {
                    size_t u_n = static_cast<size_t>(n);
                    stats_.bytes_c2s += u_n;
                    inspect_client_frames(conn, io_buf.data(), u_n);
                    if (!conn.close_requested) {
                        std::vector<uint8_t> chunk(io_buf.data(), io_buf.data() + u_n);
                        queue_chunk(conn.to_server, std::move(chunk), true);
                    }
                    auto t1 = std::chrono::steady_clock::now();
                    double us = std::chrono::duration<double, std::micro>(t1 - t0).count();
                    stats_.total_forward_overhead_us += us;
                    if (us > stats_.max_forward_overhead_us) {
                        stats_.max_forward_overhead_us = us;
                    }
                    ++stats_.forward_samples;
                } else if (n == 0) {
                    conn.client_eof = true;
                } else if (errno != EAGAIN && errno != EWOULDBLOCK) {
                    conn.close_requested = true;
                }
            }
            if ((c_rev & POLLHUP) && !(c_rev & POLLIN)) {
                conn.client_eof = true;
            }

            // Read from server -> queue to client (drain POLLIN before checking POLLHUP)
            if (!conn.close_requested && !conn.server_eof && (s_rev & POLLIN)) {
                ssize_t n = recv(conn.server_fd, io_buf.data(), io_buf.size(), 0);
                if (n > 0) {
                    size_t u_n = static_cast<size_t>(n);
                    stats_.bytes_s2c += u_n;
                    ++stats_.packets_s2c;
                    std::vector<uint8_t> chunk(io_buf.data(), io_buf.data() + u_n);
                    queue_chunk(conn.to_client, std::move(chunk), false);
                } else if (n == 0) {
                    conn.server_eof = true;
                } else if (errno != EAGAIN && errno != EWOULDBLOCK) {
                    conn.close_requested = true;
                }
            }
            if ((s_rev & POLLHUP) && !(s_rev & POLLIN)) {
                conn.server_eof = true;
            }

            // Flush ready chunks to server
            while (!conn.close_requested && !conn.to_server.empty()) {
                auto& front = conn.to_server.front();
                if (front.ready_at > now) break;
                ssize_t sent = send(
                    conn.server_fd,
                    front.bytes.data() + front.offset,
                    front.bytes.size() - front.offset,
                    0);
                if (sent > 0) {
                    front.offset += static_cast<size_t>(sent);
                    if (front.offset >= front.bytes.size()) {
                        conn.to_server.pop_front();
                    }
                } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    break;
                } else {
                    conn.close_requested = true;
                }
            }

            // Flush ready chunks to client
            while (!conn.close_requested && !conn.to_client.empty()) {
                auto& front = conn.to_client.front();
                if (front.ready_at > now) break;
                ssize_t sent = send(
                    conn.client_fd,
                    front.bytes.data() + front.offset,
                    front.bytes.size() - front.offset,
                    0);
                if (sent > 0) {
                    front.offset += static_cast<size_t>(sent);
                    if (front.offset >= front.bytes.size()) {
                        conn.to_client.pop_front();
                    }
                } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    break;
                } else {
                    conn.close_requested = true;
                }
            }

            // Close only after both EOFs or an EOF whose outbound queue has fully drained.
            if ((conn.client_eof && conn.to_server.empty() && conn.to_client.empty()) ||
                (conn.server_eof && conn.to_client.empty())) {
                conn.close_requested = true;
            }
        }

        // Remove closed connections cleanly.
        for (size_t i = conns.size(); i > 0; --i) {
            auto& conn = conns[i - 1];
            if (conn.close_requested) {
                close_connection(conn);
                conns.erase(conns.begin() + static_cast<std::ptrdiff_t>(i - 1));
                if (stats_.active_connections > 0) {
                    --stats_.active_connections;
                }
            }
        }

        if (!config_.stats_out.empty() &&
            std::chrono::duration_cast<std::chrono::milliseconds>(now - last_stats_flush).count() >= 500) {
            write_stats_file();
            last_stats_flush = now;
        }
    }

    for (auto& c : conns) {
        close_connection(c);
    }
    stats_.active_connections = 0;
    write_stats_file();
}

}  // namespace blockprobe
