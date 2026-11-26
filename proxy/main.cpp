#include "proxy.hpp"

#include <atomic>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <string>

namespace {

std::atomic<bool> g_stop {false};

void handle_signal(int) {
    g_stop.store(true);
}

void print_usage(const char* prog) {
    std::cout << "Usage: " << prog << " [options]\n"
              << "  --listen-host <ip>       Bind address (default: 0.0.0.0)\n"
              << "  --listen-port <port>     Listen port (default: 25577)\n"
              << "  --target-host <host>     Minecraft server host (default: 127.0.0.1)\n"
              << "  --target-port <port>     Minecraft server port (default: 25565)\n"
              << "  --delay-ms <ms>          Artificial forwarding delay in ms (default: 0)\n"
              << "  --jitter-ms <ms>         Random +/- jitter in ms (default: 0)\n"
              << "  --truncate-pct <pct>     Percent of C2S chunks to truncate (default: 0.0)\n"
              << "  --corrupt-pct <pct>      Percent of C2S chunks to bit-flip (default: 0.0)\n"
              << "  --seed <n>               RNG seed for fault injection (default: 42)\n"
              << "  --strict-framing         Drop malformed or oversized frames at proxy\n"
              << "  --stats-out <path>       Write periodic JSON telemetry to file\n";
}

}  // namespace

int main(int argc, char* argv[]) {
    blockprobe::ProxyConfig config;

    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        auto need_val = [&](const char* flag) -> std::string {
            if (i + 1 >= argc) {
                std::cerr << "Missing value for " << flag << "\n";
                std::exit(EXIT_FAILURE);
            }
            return argv[++i];
        };

        if (arg == "--help" || arg == "-h") {
            print_usage(argv[0]);
            return EXIT_SUCCESS;
        } else if (arg == "--listen-host") {
            config.listen_host = need_val("--listen-host");
        } else if (arg == "--listen-port") {
            config.listen_port = static_cast<uint16_t>(std::stoi(need_val("--listen-port")));
        } else if (arg == "--target-host") {
            config.target_host = need_val("--target-host");
        } else if (arg == "--target-port") {
            config.target_port = static_cast<uint16_t>(std::stoi(need_val("--target-port")));
        } else if (arg == "--delay-ms") {
            config.delay_ms = std::stoi(need_val("--delay-ms"));
        } else if (arg == "--jitter-ms") {
            config.jitter_ms = std::stoi(need_val("--jitter-ms"));
        } else if (arg == "--truncate-pct") {
            config.truncate_pct = std::stod(need_val("--truncate-pct"));
        } else if (arg == "--corrupt-pct") {
            config.corrupt_pct = std::stod(need_val("--corrupt-pct"));
        } else if (arg == "--seed") {
            config.seed = static_cast<uint32_t>(std::stoul(need_val("--seed")));
        } else if (arg == "--strict-framing") {
            config.strict_framing = true;
        } else if (arg == "--stats-out") {
            config.stats_out = need_val("--stats-out");
        } else {
            std::cerr << "Unknown argument: " << arg << "\n";
            print_usage(argv[0]);
            return EXIT_FAILURE;
        }
    }

    std::signal(SIGINT, handle_signal);
    std::signal(SIGTERM, handle_signal);
    std::signal(SIGPIPE, SIG_IGN);

    blockprobe::TcpProxy proxy(config);
    if (!proxy.start()) {
        return EXIT_FAILURE;
    }

    std::cout << "[blockprobe-proxy] Listening on " << config.listen_host
              << ":" << proxy.bound_port()
              << " -> " << config.target_host << ":" << config.target_port
              << " (delay=" << config.delay_ms << "ms, jitter=" << config.jitter_ms
              << "ms, truncate=" << config.truncate_pct
              << "%, corrupt=" << config.corrupt_pct << "%)\n" << std::flush;

    proxy.run(g_stop);
    std::cout << "[blockprobe-proxy] Stopped cleanly.\n";
    return EXIT_SUCCESS;
}
